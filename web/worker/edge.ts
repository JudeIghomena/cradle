// Routing rules and headers for the edge Worker. Kept out of index.ts because workerd treats every
// named export of the main module as an entrypoint.

export type Scope = "user" | "admin";

// The API refuses files over 20 MB; anything declaring more than that plus room for the form is refused
// here, before the body reaches Railway.
export const MAX_API_BODY_BYTES = 21 * 1024 * 1024;

const UPLOAD_PATHS = new Set(["/api/documents", "/api/admin/documents"]);

// The API's session cookie (api/cradle/auth/sessions.py SESSION_COOKIE).
export const SESSION_COOKIE = "__Host-cradle_session";

export function hasSessionCookie(request: Request): boolean {
  const header = request.headers.get("Cookie") ?? "";
  return header.split(";").some((pair) => {
    const eq = pair.indexOf("=");
    return eq > 0 && pair.slice(0, eq).trim() === SESSION_COOKIE && pair.slice(eq + 1).trim() !== "";
  });
}

export type Refusal = { status: number; message: string };

// The API parses an upload's form before it checks the session, so an upload is refused here unless it
// carries a session cookie and says how large it is (browsers always do). A chunked body never says, and
// could otherwise stream into the parser without limit. The API still checks the session and the size.
export function uploadRefusal(request: Request, path: string): Refusal | null {
  if (request.method !== "POST" || !UPLOAD_PATHS.has(path)) return null;
  if (!hasSessionCookie(request)) return { status: 401, message: "Sign in to continue." };
  const chunked = (request.headers.get("Transfer-Encoding") ?? "").toLowerCase().includes("chunked");
  if (chunked || request.headers.get("Content-Length") === null) {
    return { status: 411, message: "The upload did not say how large it is. Try again from the app." };
  }
  return null;
}

// Every other API body is a small JSON object (the largest: 50 DailyMed set ids, or a 2,000 character
// question). The API applies the same cap (api/cradle/main.py JSON_MAX_BYTES).
export const MAX_JSON_BODY_BYTES = 64 * 1024;

const BODY_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

// An upload must fit in what an upload can be; any other body in the JSON cap. A chunked body that is
// not an upload is refused (411): it never says how large it is. Browsers send a length for JSON.
export function bodyRefusal(request: Request, path: string): Refusal | null {
  const upload = request.method === "POST" && UPLOAD_PATHS.has(path);
  const declared = Number(request.headers.get("Content-Length") ?? "0");
  const cap = upload ? MAX_API_BODY_BYTES : MAX_JSON_BODY_BYTES;
  if (!Number.isFinite(declared) || declared > cap) {
    return { status: 413, message: upload ? "The file is larger than 20 MB." : "This request is too large." };
  }
  const chunked = (request.headers.get("Transfer-Encoding") ?? "").toLowerCase().includes("chunked");
  if (!upload && BODY_METHODS.has(request.method) && chunked) {
    return { status: 411, message: "The request did not say how large it is. Try again from the app." };
  }
  return null;
}

// Headers the hosting platform adds that say what serves the API. Removed with Server and X-Powered-By.
export const INTERNAL_HEADERS = /^x-(railway|hikari)/i;

// A redirect that names the API's own host is pointed at the same path on the public host, so the
// API's origin never reaches the browser. Hostnames are compared, not origins: the leaked Location was
// http:// while API_ORIGIN is https://. Relative and third party locations (sign in) are left alone.
// Returns null when the Location cannot be read, so it is dropped rather than passed on.
export function publicLocation(location: string, apiOrigin: string, publicOrigin: string): string | null {
  let target: URL;
  try {
    target = new URL(location, publicOrigin);
  } catch {
    return null;
  }
  if (target.hostname.toLowerCase() !== new URL(apiOrigin).hostname.toLowerCase()) return location;
  return new URL(target.pathname + target.search + target.hash, publicOrigin).toString();
}

// Any spelling that starts with /api/admin and is not a longer word counts (/api/admin;x, /API/admin).
const ADMIN_API = /^\/api\/admin(?![a-z0-9_-])/i;
const ADMIN_HOST_API = [/^\/api\/auth\//, /^\/api\/me$/, ADMIN_API];
// Never forwarded to the API: headers the Worker sets itself (a client could spoof them), the browser's
// Host (the API is reached on its own origin), and Cloudflare's own hop headers.
export const NOT_FORWARDED = /^(x-cradle-|x-request-id$|x-forwarded-|host$|cf-|cdn-loop$)/i;

// CSP is self only: fonts, images and scripts are all served from this Worker.
const BASE_CSP = [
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
export const CSP = BASE_CSP.join("; ");

// The user app alone also allows Cloudflare's real user measurements (RUM) beacon, which Cloudflare adds at the
// edge: its script path and the host it reports page timing to. netops keeps the self only CSP and sends
// no-transform so Cloudflare adds no beacon there (admin pages can carry an email in the address).
export const RUM_SCRIPT = "https://static.cloudflareinsights.com/beacon.min.js/";
export const RUM_REPORT = "https://cloudflareinsights.com";
export const APP_CSP = BASE_CSP.map((d) =>
  d === "script-src 'self'" ? `${d} ${RUM_SCRIPT}` : d === "connect-src 'self'" ? `${d} ${RUM_REPORT}` : d,
).join("; ");

export const SECURITY_HEADERS: Record<string, string> = {
  "Content-Security-Policy": CSP,
  "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
  "Cross-Origin-Opener-Policy": "same-origin",
};

export function scopeFor(host: string, env: Pick<Env, "APP_HOST" | "ADMIN_HOST">): Scope | null {
  if (host === env.APP_HOST) return "user";
  if (host === env.ADMIN_HOST) return "admin";
  return null;
}

/** Which API paths each host may reach. Everything else is a 404 at the edge. */
export function apiAllowed(scope: Scope, path: string): boolean {
  // The API decodes the path before routing, so /api/%61dmin would reach /api/admin past these rules.
  // No API path needs percent encoding (ids are UUIDs, user text goes in the query or the body).
  if (path.includes("%")) return false;
  // Same for empty segments: /api//admin is not /api/admin to these rules. No API path has one.
  if (path.includes("//")) return false;
  // Matrix style parameters (/api/admin;x) mean nothing to the API; refuse rather than reason about them.
  if (path.includes(";")) return false;
  if (scope === "user") return !ADMIN_API.test(path);
  return ADMIN_HOST_API.some((rule) => rule.test(path));
}

// An External check runs a model with web search for one answer, which can take most of a minute. Its
// request gets an explicit 120 second budget, above the API's own 90 second limit on the model call, so
// the API always gets to store the result (or the error) before the edge gives up; every other route keeps
// no Worker timeout, so the chat stream is never cut short here.
const EXTERNAL_CHECK = /^\/api\/messages\/[0-9a-f-]{36}\/external-check$/i;
export const EXTERNAL_CHECK_TIMEOUT_MS = 120_000;

export function proxyTimeoutMs(method: string, path: string): number | null {
  return method === "POST" && EXTERNAL_CHECK.test(path) ? EXTERNAL_CHECK_TIMEOUT_MS : null;
}

// The city Cloudflare located the visitor in, percent encoded for the X-Cradle-City header (the API decodes
// it and keeps at most 80 characters). null when there is no cf object or no city, or on any failure.
export function cityHeader(request: Request): string | null {
  try {
    const city = (request as Request & { cf?: { city?: unknown } }).cf?.city;
    if (typeof city !== "string" || city.trim() === "") return null;
    return encodeURIComponent(city.trim().slice(0, 200));
  } catch {
    return null;
  }
}
