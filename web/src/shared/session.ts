// Who is signed in, from GET /api/me. 401 means signed out; anything else unexpected is an error.
export type Me = { id: string; name: string; email: string; kind: "user" | "admin"; session_expires_at: string };
export type SessionState = { status: "loading" } | { status: "signed_out" } | { status: "signed_in"; me: Me } | { status: "error" };

export async function loadSession(): Promise<SessionState> {
  try {
    const response = await fetch("/api/me", { credentials: "same-origin", headers: { Accept: "application/json" } });
    if (response.status === 401) return { status: "signed_out" };
    if (!response.ok) return { status: "error" };
    return { status: "signed_in", me: (await response.json()) as Me };
  } catch {
    return { status: "error" };
  }
}
