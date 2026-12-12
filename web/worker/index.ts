// Cradle edge Worker. One Worker serves two hosts:
//   APP_HOST   (cradlenest.app)        user app, dist/user, every /api route except /api/admin/*
//   ADMIN_HOST (netops.cradlenest.app) admin console, dist/admin, only sign in, /api/me and /api/admin/*
// It proxies /api to the Railway API on the same origin (so no CORS), adds the shared secret, the
// public host, the client IP and a request id, applies a burst rate limit, and sets security headers.

import { apiAllowed, bodyTooLarge, NOT_FORWARDED, type Scope, scopeFor, SECURITY_HEADERS } from "./edge";

const SIGN_IN_FLOW = /^\/api\/auth\/google\/(start|callback)$/;
const LOCAL_HOSTS = /^(127\.0\.0\.1|(.+\.)?localhost)$/;

function json(status: number, error: string, requestId: string): Response {
  return new Response(JSON.stringify({ error, request_id: requestId }), {
    status,
    headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

function withSecurityHeaders(response: Response, scope: Scope | null, requestId: string): Response {
  const out = new Response(response.body, response); // keeps status, Set-Cookie and the streamed body
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) out.headers.set(name, value);
  out.headers.delete("X-Powered-By");
  out.headers.delete("Server");
  out.headers.set("X-Request-Id", requestId);
  if (scope !== "user") out.headers.set("X-Robots-Tag", "noindex, nofollow");
  return out;
}

async function proxy(request: Request, url: URL, env: Env, requestId: string): Promise<Response> {
  const headers = new Headers();
  for (const [name, value] of request.headers) if (!NOT_FORWARDED.test(name)) headers.set(name, value);
  headers.set("X-Cradle-Proxy", env.PROXY_SHARED_SECRET);
  headers.set("X-Cradle-Host", url.host);
  headers.set("X-Cradle-Client-IP", request.headers.get("CF-Connecting-IP") ?? "unknown");
  headers.set("X-Request-Id", requestId);

  const target = new URL(url.pathname + url.search, env.API_ORIGIN);
  try {
    return await fetch(target, {
      method: request.method,
      headers,
      body: request.method === "GET" || request.method === "HEAD" ? null : request.body, // streamed
      redirect: "manual", // sign in redirects must reach the browser, not be followed here
    });
  } catch (error) {
    console.error(JSON.stringify({ event: "proxy.failed", requestId, message: String(error) }));
    return json(502, "Cradle is unreachable right now. Try again in a minute.", requestId);
  }
}

async function asset(request: Request, url: URL, env: Env, scope: Scope): Promise<Response> {
  const dir = scope === "admin" ? "/admin" : "/user";
  const found = await env.ASSETS.fetch(new Request(new URL(dir + url.pathname, url), request));
  if (found.status !== 404) return found;
  // Client side routes (/library, /history ...) get the app shell; missing files stay 404.
  // "/" is always the app for a read, whatever the client accepts (uptime checks and curl send no text/html).
  const isRead = request.method === "GET" || request.method === "HEAD";
  const wantsPage = url.pathname === "/" || (request.headers.get("Accept") ?? "").includes("text/html");
  if (!isRead || !wantsPage || /\.[a-z0-9]+$/i.test(url.pathname)) return found;
  const shell = await env.ASSETS.fetch(new Request(new URL(`${dir}/index.html`, url), request));
  const out = new Response(shell.body, shell);
  out.headers.set("Cache-Control", "no-cache");
  return out;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    const requestId = crypto.randomUUID();
    const scope = scopeFor(url.host, env);
    if (scope === null) return withSecurityHeaders(json(404, "Not found", requestId), null, requestId);
    // Plain HTTP never reaches the app or the API. Only configured hosts get here, so the exception
    // applies only when the configured host is itself local (wrangler dev). 308 keeps the method and body.
    if (url.protocol === "http:" && !LOCAL_HOSTS.test(url.hostname)) {
      url.protocol = "https:";
      return Response.redirect(url.toString(), 308);
    }

    let response: Response;
    if (url.pathname === "/api" || url.pathname.startsWith("/api/")) {
      if (!apiAllowed(scope, url.pathname)) {
        response = json(404, "Not found", requestId);
      } else if (bodyTooLarge(request, url.pathname)) {
        response = json(413, "The file is larger than 20 MB, or did not say how large it is.", requestId);
      } else {
        const ip = request.headers.get("CF-Connecting-IP") ?? "unknown";
        const { success } = await env.API_LIMITER.limit({ key: `${scope}:${ip}` });
        response = success
          ? await proxy(request, url, env, requestId)
          : json(429, "Too many requests. Wait a minute, then try again.", requestId);
        // Sign in routes are browser navigations: show the sign in page's own state instead of raw JSON.
        if (SIGN_IN_FLOW.test(url.pathname) && (response.status === 429 || response.status === 502)) {
          response = new Response(null, { status: 302, headers: { Location: "/?signin=try_again" } });
        }
      }
    } else {
      response = await asset(request, url, env, scope);
    }
    return withSecurityHeaders(response, scope, requestId);
  },
} satisfies ExportedHandler<Env>;
