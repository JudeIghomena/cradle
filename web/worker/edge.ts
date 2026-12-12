// Routing rules and headers for the edge Worker. Kept out of index.ts because workerd treats every
// named export of the main module as an entrypoint.

export type Scope = "user" | "admin";

// The API refuses files over 20 MB; anything declaring more than that plus room for the form is refused
// here, before the body reaches Railway.
export const MAX_API_BODY_BYTES = 21 * 1024 * 1024;

const UPLOAD_PATHS = new Set(["/api/documents", "/api/admin/documents"]);

// Uploads must say how large they are (browsers always do); other bodies only need to fit.
export function bodyTooLarge(request: Request, path: string): boolean {
  const header = request.headers.get("Content-Length");
  if (request.method === "POST" && UPLOAD_PATHS.has(path) && header === null) return true;
  const declared = Number(header ?? "0");
  return !Number.isFinite(declared) || declared > MAX_API_BODY_BYTES;
}

// Any spelling that starts with /api/admin and is not a longer word counts (/api/admin;x, /API/admin).
const ADMIN_API = /^\/api\/admin(?![a-z0-9_-])/i;
const ADMIN_HOST_API = [/^\/api\/auth\//, /^\/api\/me$/, ADMIN_API];
// Never forwarded to the API: headers the Worker sets itself (a client could spoof them), the browser's
// Host (the API is reached on its own origin), and Cloudflare's own hop headers.
export const NOT_FORWARDED = /^(x-cradle-|x-request-id$|x-forwarded-|host$|cf-|cdn-loop$)/i;

// CSP is self only: fonts, images and scripts are all served from this Worker.
export const CSP = [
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
].join("; ");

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
