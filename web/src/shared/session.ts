// Who is signed in, from GET /api/me. 401 means signed out; anything else unexpected is an error.
export type Me = {
  id: string;
  name: string;
  email: string;
  kind: "user" | "admin";
  session_expires_at: string;
  /** The saved Google profile photo (our own relative /api/avatars/ route), or null: initials then. */
  avatar_url?: string | null;
  /** User accounts only (null for admins): questions left today and the daily limit. */
  questions_left_today?: number | null;
  daily_question_limit?: number | null;
  /** User accounts only: the upload size limit in bytes and the accepted file name endings (".pdf"). */
  upload_max_bytes?: number | null;
  accepted_types?: string[] | null;
  /** User accounts only: whether External check is on for this person, and today's checks of the limit. */
  external_check?: { enabled: boolean; used: number; limit: number } | null;
};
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
