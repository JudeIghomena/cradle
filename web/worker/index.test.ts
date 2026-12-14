// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import { APP_CSP, apiAllowed, CSP, EXTERNAL_CHECK_TIMEOUT_MS, proxyTimeoutMs, scopeFor } from "./edge";
import worker from "./index";

const SECRET = "s".repeat(48);

function makeEnv(overrides: Partial<{ limited: boolean; assets: Record<string, string> }> = {}) {
  const assets = overrides.assets ?? {
    "/user/index.html": "<html>user</html>",
    "/user/assets/app.js": "user js",
    "/admin/index.html": "<html>admin</html>",
  };
  const limit = vi.fn(async (_: { key: string }) => ({ success: !overrides.limited }));
  const env = {
    APP_HOST: "app.test",
    ADMIN_HOST: "netops.test",
    API_ORIGIN: "https://api.internal.test",
    PROXY_SHARED_SECRET: SECRET,
    API_LIMITER: { limit },
    ASSETS: {
      fetch: async (req: Request) => {
        const body = assets[new URL(req.url).pathname];
        return body === undefined ? new Response("missing", { status: 404 }) : new Response(body, { status: 200 });
      },
    },
  } as unknown as Env;
  return { env, limit };
}

function mockApi(response: Response = new Response('{"ok":true}', { status: 200 })) {
  const calls: Request[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push(new Request(input, init));
      return response;
    }),
  );
  return calls;
}

const call = (url: string, init?: RequestInit, env = makeEnv().env) => worker.fetch(new Request(url, init), env);

afterEach(() => vi.unstubAllGlobals());

describe("host routing", () => {
  it("maps each host to its scope and refuses unknown hosts", async () => {
    const { env } = makeEnv();
    expect(scopeFor("app.test", env)).toBe("user");
    expect(scopeFor("netops.test", env)).toBe("admin");
    expect(scopeFor("evil.test", env)).toBeNull();
    expect((await call("https://evil.test/")).status).toBe(404);
  });

  it("serves each host its own build", async () => {
    expect(await (await call("https://app.test/", { headers: { Accept: "text/html" } })).text()).toContain("user");
    expect(await (await call("https://netops.test/", { headers: { Accept: "text/html" } })).text()).toContain("admin");
  });

  it("never serves the admin build on the user host", async () => {
    const response = await call("https://app.test/admin/index.html");
    expect(response.status).toBe(404);
  });

  it("falls back to the app shell for client routes but not for missing files", async () => {
    const page = await call("https://app.test/library", { headers: { Accept: "text/html" } });
    expect(page.status).toBe(200);
    expect(await page.text()).toContain("user");
    expect((await call("https://app.test/assets/missing.js")).status).toBe(404);
  });
});

describe("API access rules", () => {
  it("blocks the admin API on the user host", () => {
    expect(apiAllowed("user", "/api/admin/users")).toBe(false);
    expect(apiAllowed("user", "/api/admin")).toBe(false);
    expect(apiAllowed("user", "/api/chat")).toBe(true);
  });

  it("lets the admin host reach only sign in, /api/me and the admin API", () => {
    expect(apiAllowed("admin", "/api/auth/google/start")).toBe(true);
    expect(apiAllowed("admin", "/api/me")).toBe(true);
    expect(apiAllowed("admin", "/api/admin/users")).toBe(true);
    expect(apiAllowed("admin", "/api/chat")).toBe(false);
    expect(apiAllowed("admin", "/api/documents")).toBe(false);
    expect(apiAllowed("admin", "/api/administrator")).toBe(false);
  });

  it("refuses percent encoded API paths, which the API would decode past these rules", () => {
    expect(apiAllowed("user", "/api/%61dmin/users")).toBe(false);
    expect(apiAllowed("user", "/api/admin%2Fusers")).toBe(false);
    expect(apiAllowed("admin", "/api/%6De")).toBe(false);
    expect(apiAllowed("user", "/api/me")).toBe(true);
  });

  it("returns 404 for an encoded admin path on the user host without calling the API", async () => {
    const calls = mockApi();
    const response = await call("https://app.test/api/%61dmin/users");
    expect(response.status).toBe(404);
    expect(calls).toHaveLength(0);
  });

  it("returns 404 at the edge without calling the API", async () => {
    const calls = mockApi();
    expect((await call("https://app.test/api/admin/users")).status).toBe(404);
    expect(calls).toHaveLength(0);
  });
});

describe("proxy", () => {
  it("adds the shared secret, public host, client IP and request id, and drops spoofed ones", async () => {
    const calls = mockApi();
    const response = await call("https://app.test/api/me?x=1", {
      headers: {
        Cookie: "__Host-cradle_session=abc",
        "CF-Connecting-IP": "203.0.113.9",
        "X-Cradle-Proxy": "attacker",
        "X-Cradle-Host": "netops.test",
        "X-Cradle-Client-IP": "10.0.0.1",
        "X-Forwarded-Host": "evil.test",
        "CF-Ray": "abc-LHR",
        "CDN-Loop": "cloudflare",
      },
    });
    expect(response.status).toBe(200);
    const [sent] = calls;
    expect(sent!.url).toBe("https://api.internal.test/api/me?x=1");
    expect(sent!.headers.get("X-Cradle-Proxy")).toBe(SECRET);
    expect(sent!.headers.get("X-Cradle-Host")).toBe("app.test");
    expect(sent!.headers.get("X-Cradle-Client-IP")).toBe("203.0.113.9");
    expect(sent!.headers.get("X-Forwarded-Host")).toBeNull();
    expect(sent!.headers.get("CF-Ray")).toBeNull();
    expect(sent!.headers.get("CDN-Loop")).toBeNull();
    expect(sent!.headers.get("CF-Connecting-IP")).toBeNull();
    expect(sent!.headers.get("Host")).not.toBe("app.test");
    expect(sent!.headers.get("Cookie")).toBe("__Host-cradle_session=abc");
    expect(sent!.headers.get("X-Request-Id")).toBe(response.headers.get("X-Request-Id"));
  });

  it("passes API redirects and cookies to the browser instead of following them", async () => {
    const calls = mockApi(
      new Response(null, {
        status: 302,
        headers: { Location: "https://accounts.google.com/o/oauth2/v2/auth?x", "Set-Cookie": "__Host-cradle_signin=v" },
      }),
    );
    const response = await call("https://app.test/api/auth/google/start");
    expect(response.status).toBe(302);
    expect(response.headers.get("Location")).toContain("accounts.google.com");
    expect(response.headers.get("Set-Cookie")).toContain("__Host-cradle_signin");
    expect(calls[0]!.redirect).toBe("manual");
  });

  it("never shows the browser a redirect to the API's own origin", async () => {
    // Grand Masters phase 2: a slash redirect named the Railway origin in its Location.
    for (const leaked of ["http://api.internal.test/api/documents?x=1", "https://API.internal.test:8443/api/documents"]) {
      mockApi(new Response(null, { status: 307, headers: { Location: leaked } }));
      const response = await call("https://app.test/api/documents/");
      expect(response.status).toBe(307);
      const location = response.headers.get("Location")!;
      expect(location).not.toContain("internal");
      expect(location.startsWith("https://app.test/api/documents")).toBe(true);
    }
  });

  it("returns a generic 502 when the API is unreachable", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new Error("connect ECONNREFUSED 10.1.2.3"))));
    vi.spyOn(console, "error").mockImplementation(() => {});
    const response = await call("https://app.test/api/me");
    expect(response.status).toBe(502);
    expect(await response.text()).not.toContain("10.1.2.3");
  });

  it("sends a failed sign in navigation back to the sign in page instead of JSON", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new Error("down"))));
    vi.spyOn(console, "error").mockImplementation(() => {});
    const response = await call("https://netops.test/api/auth/google/callback?code=x&state=y");
    expect(response.status).toBe(302);
    expect(response.headers.get("Location")).toBe("/?signin=try_again");
  });
});

const SIGNED_IN = { Cookie: "theme=dark; __Host-cradle_session=abc" };

describe("request size", () => {
  it("refuses a body declared larger than an upload can be, without calling the API", async () => {
    const calls = mockApi();
    const big = { method: "POST", headers: { ...SIGNED_IN, "Content-Length": String(22 * 1024 * 1024) }, body: "x" };
    const response = await call("https://app.test/api/documents", big);
    expect(response.status).toBe(413);
    expect(calls).toHaveLength(0);
  });

  it("refuses an upload that does not say how large it is with 411", async () => {
    const calls = mockApi();
    const response = await call("https://app.test/api/documents", { method: "POST", headers: SIGNED_IN });
    expect(response.status).toBe(411);
    expect(((await response.json()) as { error: string }).error).toContain("did not say how large");
    expect(calls).toHaveLength(0);
  });

  it("refuses a chunked upload with 411, even when it also claims a length", async () => {
    const calls = mockApi();
    const headers = { ...SIGNED_IN, "Transfer-Encoding": "gzip, chunked", "Content-Length": "10" };
    expect((await call("https://app.test/api/documents", { method: "POST", headers })).status).toBe(411);
    const admin = { ...SIGNED_IN, "Transfer-Encoding": "chunked" };
    expect((await call("https://netops.test/api/admin/documents", { method: "POST", headers: admin })).status).toBe(411);
    expect(calls).toHaveLength(0);
  });

  it("lets an upload that declares a normal size through", async () => {
    const calls = mockApi();
    const init = { method: "POST", headers: { ...SIGNED_IN, "Content-Length": "0" } };
    const response = await call("https://app.test/api/documents", init);
    expect(response.status).toBe(200);
    expect(calls).toHaveLength(1);
  });

  it("caps every other body at 64 KB, without calling the API", async () => {
    const calls = mockApi();
    const big = { method: "POST", headers: { ...SIGNED_IN, "Content-Length": String(64 * 1024 + 1) }, body: "x" };
    const response = await call("https://app.test/api/chat", big);
    expect(response.status).toBe(413);
    expect(((await response.json()) as { error: string }).error).toBe("This request is too large.");
    const bulk = { ...big, method: "POST" };
    expect((await call("https://netops.test/api/admin/documents/dailymed/bulk", bulk)).status).toBe(413);
    const rename = { ...big, method: "PATCH" };
    expect((await call("https://netops.test/api/admin/documents/x", rename)).status).toBe(413);
    expect(calls).toHaveLength(0);
  });

  it("lets a normal JSON body through and refuses a chunked one with 411", async () => {
    const calls = mockApi();
    const ok = { method: "POST", headers: { ...SIGNED_IN, "Content-Length": String(64 * 1024) } };
    expect((await call("https://app.test/api/chat", ok)).status).toBe(200);
    const chunked = { method: "POST", headers: { ...SIGNED_IN, "Transfer-Encoding": "chunked" } };
    expect((await call("https://app.test/api/chat", chunked)).status).toBe(411);
    expect(calls).toHaveLength(1);
  });

  it("does not ask other API calls to declare a size", async () => {
    mockApi();
    expect((await call("https://app.test/api/auth/signout", { method: "POST" })).status).not.toBe(413);
  });
});

describe("signed out uploads", () => {
  // Grand Masters phase 2: a signed out upload reached the API's form parser before its sign in check.
  it("are refused with 401 before the API sees the body, on both hosts", async () => {
    const calls = mockApi();
    const sized = { "Content-Length": "100" };
    for (const url of ["https://app.test/api/documents", "https://netops.test/api/admin/documents"]) {
      const response = await call(url, { method: "POST", headers: sized, body: "x".repeat(100) });
      expect(response.status).toBe(401);
      expect(await response.json()).toMatchObject({ error: "Sign in to continue." });
    }
    expect(calls).toHaveLength(0);
  });

  it("are refused when the session cookie is empty or only a look alike", async () => {
    const calls = mockApi();
    for (const cookie of ["__Host-cradle_session=", "x__Host-cradle_session=abc", "__Host-cradle_signin=abc"]) {
      const headers = { Cookie: cookie, "Content-Length": "0" };
      expect((await call("https://app.test/api/documents", { method: "POST", headers })).status).toBe(401);
    }
    expect(calls).toHaveLength(0);
  });

  it("do not affect reading the library", async () => {
    const calls = mockApi();
    expect((await call("https://app.test/api/documents")).status).toBe(200);
    expect(calls).toHaveLength(1);
  });
});

describe("rate limit", () => {
  it("keys the limit by host scope and client IP, and answers 429 when exceeded", async () => {
    const calls = mockApi();
    const { env, limit } = makeEnv({ limited: true });
    const response = await call("https://app.test/api/me", { headers: { "CF-Connecting-IP": "198.51.100.4" } }, env);
    expect(response.status).toBe(429);
    expect(limit).toHaveBeenCalledWith({ key: "user:198.51.100.4" });
    expect(calls).toHaveLength(0);
  });

  it("answers a rate limited sign in start with the try again state", async () => {
    mockApi();
    const { env } = makeEnv({ limited: true });
    const response = await call("https://app.test/api/auth/google/start", undefined, env);
    expect(response.status).toBe(302);
    expect(response.headers.get("Location")).toBe("/?signin=try_again");
  });
});

describe("security headers", () => {
  it("are set on pages, API responses and errors", async () => {
    mockApi();
    for (const url of ["https://app.test/", "https://app.test/api/me", "https://app.test/api/admin/x"]) {
      const response = await call(url, { headers: { Accept: "text/html" } });
      expect(response.headers.get("Content-Security-Policy")).toBe(APP_CSP);
      expect(response.headers.get("Strict-Transport-Security")).toContain("max-age=63072000");
      expect(response.headers.get("X-Frame-Options")).toBe("DENY");
      expect(response.headers.get("X-Content-Type-Options")).toBe("nosniff");
      expect(response.headers.get("X-Powered-By")).toBeNull();
    }
  });

  it("drop headers that say what serves the API", async () => {
    // Grand Masters phase 2.
    mockApi(
      new Response("{}", {
        status: 200,
        headers: { "X-Railway-Edge": "railway/us-east4", "X-Railway-Request-Id": "abc", "X-Hikari-Pool": "p1" },
      }),
    );
    const response = await call("https://app.test/api/me");
    expect(response.status).toBe(200);
    for (const name of response.headers.keys()) expect(name).not.toMatch(/^x-(railway|hikari)/i);
    expect(response.headers.get("X-Request-Id")).not.toBeNull();
  });

  it("keep the admin console out of search engines", async () => {
    const response = await call("https://netops.test/", { headers: { Accept: "text/html" } });
    expect(response.headers.get("X-Robots-Tag")).toBe("noindex, nofollow");
  });

  it("pin the whole CSP: self only on netops, plus only Cloudflare's RUM beacon on the app", () => {
    const self = [
      "default-src 'self'",
      "script-src 'self'",
      "style-src 'self'",
      "img-src 'self' data: blob:",
      "font-src 'self'",
      "connect-src 'self'",
      "object-src 'none'",
      "base-uri 'none'",
      "form-action 'self'",
      "frame-ancestors 'none'",
    ];
    expect(CSP).toBe(self.join("; "));
    expect(APP_CSP).toBe(
      self
        .map((d) =>
          d === "script-src 'self'"
            ? "script-src 'self' https://static.cloudflareinsights.com/beacon.min.js/"
            : d === "connect-src 'self'"
              ? "connect-src 'self' https://cloudflareinsights.com"
              : d,
        )
        .join("; "),
    );
  });

  it("send netops the self only CSP and no-transform, so Cloudflare adds no RUM beacon to admin pages", async () => {
    mockApi();
    for (const url of ["https://netops.test/", "https://netops.test/api/me"]) {
      const response = await call(url, { headers: { Accept: "text/html" } });
      expect(response.headers.get("Content-Security-Policy")).toBe(CSP);
      expect(response.headers.get("Cache-Control")).toContain("no-transform");
    }
    const app = await call("https://app.test/", { headers: { Accept: "text/html" } });
    expect(app.headers.get("Content-Security-Policy")).toBe(APP_CSP);
    expect(app.headers.get("Cache-Control") ?? "").not.toContain("no-transform");
  });
});

describe("phase 1 gate", () => {
  it("redirects plain HTTP to HTTPS, keeping the path, query and method, without calling the API", async () => {
    const calls = mockApi();
    const response = await call("http://app.test/api/auth/google/start?x=1");
    expect(response.status).toBe(308);
    expect(response.headers.get("Location")).toBe("https://app.test/api/auth/google/start?x=1");
    expect(calls).toHaveLength(0);
  });

  it("leaves plain HTTP alone on localhost for wrangler dev", async () => {
    const { env } = makeEnv();
    const local = { ...env, APP_HOST: "localhost:8787" } as Env;
    const response = await call("http://localhost:8787/", { headers: { Accept: "text/html" } }, local);
    expect(response.status).toBe(200);
  });

  it("serves the app at / whatever the client accepts", async () => {
    for (const accept of ["*/*", "application/json", ""]) {
      const response = await call("https://app.test/", { headers: { Accept: accept } });
      expect(response.status).toBe(200);
      expect(await response.text()).toContain("user");
    }
  });

  it("never lets an admin API path from the user host reach the API, whatever the spelling", async () => {
    const calls = mockApi();
    for (const path of ["/API/admin/users", "/api//admin/users", "/api/x/../admin/users", "/api/./admin/users", "/api/admin/../admin/users"]) {
      await call(`https://app.test${path}`, { headers: { Accept: "application/json" } });
    }
    const reached = calls.map((c) => new URL(c.url).pathname);
    expect(reached.filter((p) => p.toLowerCase().replace(/\/+/g, "/").startsWith("/api/admin"))).toEqual([]);
  });

  it("answers an unknown host with 404 before any redirect", async () => {
    expect((await call("http://evil.localhost/")).status).toBe(404);
  });

  it("does not serve the app shell to a POST to /", async () => {
    const response = await call("https://app.test/", { method: "POST", headers: { Origin: "https://app.test" } });
    expect(await response.text()).not.toContain("user");
  });

  it("refuses matrix parameters and lookalike admin paths on the user host", async () => {
    const calls = mockApi();
    for (const path of ["/api/admin;x/users", "/api/me;x", "/api/admin..", "/API/ADMIN/users"]) {
      expect((await call(`https://app.test${path}`, { headers: { Accept: "application/json" } })).status).toBe(404);
    }
    expect(calls).toHaveLength(0);
  });
});

describe("PR 10: visitor city and CSV exports", () => {
  const withCf = (url: string, cf: unknown, init?: RequestInit) => {
    const request = new Request(url, init);
    Object.defineProperty(request, "cf", typeof cf === "function" ? { get: cf as () => unknown } : { value: cf });
    return request;
  };

  it("sends Cloudflare's city percent encoded and overwrites any client value, on both hosts", async () => {
    for (const host of ["app.test", "netops.test"]) {
      const calls = mockApi();
      const request = withCf(`https://${host}/api/me`, { city: "São Paulo" }, { headers: { "X-Cradle-City": "Spoofed" } });
      await worker.fetch(request, makeEnv().env);
      expect(calls[0]!.headers.get("X-Cradle-City")).toBe("S%C3%A3o%20Paulo");
      expect(decodeURIComponent(calls[0]!.headers.get("X-Cradle-City")!)).toBe("São Paulo");
      vi.unstubAllGlobals();
    }
  });

  it("encodes a city outside Latin-1, which a raw header could not carry", async () => {
    const calls = mockApi();
    await worker.fetch(withCf("https://netops.test/api/me", { city: "東京" }), makeEnv().env);
    expect(calls[0]!.headers.get("X-Cradle-City")).toBe(encodeURIComponent("東京"));
  });

  it("sends no city header when cf is missing or broken, and still drops a client supplied one", async () => {
    const cases = [
      undefined,
      {},
      { city: "" },
      { city: 42 },
      { city: "\uD800" }, // a lone surrogate makes encodeURIComponent throw
      () => {
        throw new Error("no cf here");
      },
    ];
    for (const cf of cases) {
      const calls = mockApi();
      const request =
        cf === undefined
          ? new Request("https://app.test/api/me", { headers: { "X-Cradle-City": "Spoofed" } })
          : withCf("https://app.test/api/me", cf, { headers: { "X-Cradle-City": "Spoofed" } });
      const response = await worker.fetch(request, makeEnv().env);
      expect(response.status).toBe(200);
      expect(calls[0]!.headers.get("X-Cradle-City")).toBeNull();
      vi.unstubAllGlobals();
    }
  });

  it("lets the admin host reach the two CSV exports, and the user host neither", async () => {
    expect(apiAllowed("admin", "/api/admin/questions/export.csv")).toBe(true);
    expect(apiAllowed("admin", "/api/admin/activity/export.csv")).toBe(true);
    expect(apiAllowed("user", "/api/admin/questions/export.csv")).toBe(false);
    const calls = mockApi(new Response("time_utc\n", { status: 200, headers: { "Content-Type": "text/csv" } }));
    const response = await call("https://netops.test/api/admin/activity/export.csv?filter=all");
    expect(response.status).toBe(200);
    expect(calls[0]!.url).toBe("https://api.internal.test/api/admin/activity/export.csv?filter=all");
  });
});

describe("PR 12: External check routes", () => {
  const MID = "7d444840-9dc0-11d1-b245-5ffdce74fad2";
  const CHECK = `/api/messages/${MID}/external-check`;
  // No body: the test's Request copy cannot hold a streamed body. The proxy forwards request.body as is.
  const post = { method: "POST", headers: { "Content-Type": "application/json", "Content-Length": "0" } };

  it("passes the check request on the user host to the API, method and path intact", async () => {
    const calls = mockApi(new Response('{"status":"done"}', { status: 200 }));
    const response = await call(`https://app.test${CHECK}`, post);
    expect(response.status).toBe(200);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.url).toBe(`https://api.internal.test${CHECK}`);
    expect(calls[0]!.method).toBe("POST");
    expect(calls[0]!.headers.get("Content-Type")).toBe("application/json");
  });

  it("gives the check request a 120 second timeout, past the API's 90 second model call, and no other route a timeout", async () => {
    expect(EXTERNAL_CHECK_TIMEOUT_MS).toBe(120_000);
    expect(proxyTimeoutMs("POST", CHECK)).toBe(EXTERNAL_CHECK_TIMEOUT_MS);
    expect(proxyTimeoutMs("POST", "/api/chat")).toBeNull();
    expect(proxyTimeoutMs("GET", "/api/me")).toBeNull();
    expect(proxyTimeoutMs("POST", "/api/messages/not-a-uuid/external-check")).toBeNull();
    const signals: (AbortSignal | null | undefined)[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_: RequestInfo | URL, init?: RequestInit) => {
        signals.push(init?.signal);
        return new Response("{}", { status: 200 });
      }),
    );
    await call(`https://app.test${CHECK}`, post);
    await call("https://app.test/api/chat", post);
    expect(signals[0]).toBeInstanceOf(AbortSignal);
    expect(signals[1]).toBeUndefined();
  });

  it("answers 504 when the check runs past its timeout", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new DOMException("The operation timed out.", "TimeoutError");
      }),
    );
    const response = await call(`https://app.test${CHECK}`, post);
    expect(response.status).toBe(504);
  });

  it("keeps the check route off the admin host, and lets the admin host reach the new admin routes", async () => {
    expect(apiAllowed("user", CHECK)).toBe(true);
    expect(apiAllowed("admin", CHECK)).toBe(false);
    expect(apiAllowed("admin", "/api/admin/settings/external-check")).toBe(true);
    expect(apiAllowed("admin", `/api/admin/users/${MID}/external-check`)).toBe(true);
    expect(apiAllowed("user", "/api/admin/settings/external-check")).toBe(false);
    const calls = mockApi();
    expect((await call(`https://netops.test${CHECK}`, post)).status).toBe(404);
    expect((await call("https://app.test/api/admin/settings/external-check", { method: "PUT", headers: { "Content-Length": "0" } })).status).toBe(404);
    expect(calls).toHaveLength(0);
    const put = await call("https://netops.test/api/admin/settings/external-check", { method: "PUT", headers: { "Content-Length": "0" } });
    const patch = await call(`https://netops.test/api/admin/users/${MID}/external-check`, { method: "PATCH", headers: { "Content-Length": "0" } });
    expect([put.status, patch.status]).toEqual([200, 200]);
    expect(calls.map((c) => `${c.method} ${new URL(c.url).pathname}`)).toEqual([
      "PUT /api/admin/settings/external-check",
      `PATCH /api/admin/users/${MID}/external-check`,
    ]);
  });
});
