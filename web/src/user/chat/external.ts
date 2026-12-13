// External check (PR 12 contract, 4.6b): POST /api/messages/{id}/external-check and the reading of its
// result. Web text is untrusted: it is parsed into plain strings here, rendered only as React text nodes
// in the External check card, and never merged into the answer. A source link survives only when it is
// an https URL; anything else is dropped, and a finding with no source left is dropped with it.
import { list, plural } from "./answer";
import type { CheckItem, CheckSource, CheckState, ExternalCheck, Verdict } from "./types";

export const CHECK_ERROR = "Cradle could not check external sources this time. Your answer is unchanged.";

export const CHECK_BUSY = "Cradle is busy. Try the check again in a minute.";

export const limitText = (limit: number) => `You have used today's ${limit} external checks. They reset at midnight UTC.`;

const isObj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);
const str = (v: unknown): string => (typeof v === "string" ? v.trim() : "");
const num = (v: unknown): number | undefined => (typeof v === "number" && Number.isFinite(v) ? v : undefined);
const VERDICTS: readonly Verdict[] = ["agrees", "adds", "differs"];

/** The https URL, or null for any other scheme, a URL with credentials, or one that does not parse. */
export function safeHref(raw: unknown): URL | null {
  if (typeof raw !== "string" || raw.length > 500) return null;
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:" || url.username || url.password || !url.hostname) return null;
    return url;
  } catch {
    return null;
  }
}

function sourceOf(raw: unknown): CheckSource | null {
  if (!isObj(raw)) return null;
  const url = safeHref(raw.url);
  if (!url) return null;
  const domain = str(raw.domain) || url.hostname.replace(/^www\./, "");
  return { url: url.href, title: str(raw.title), domain };
}

/** The first page of each site, so two pages of one site show as one chip (rows stored before PR 12b). */
function onePerSite(sources: CheckSource[]): CheckSource[] {
  const seen = new Set<string>();
  return sources.filter((s) => {
    const site = s.domain.toLowerCase();
    if (seen.has(site)) return false;
    seen.add(site);
    return true;
  });
}

function itemOf(raw: unknown): CheckItem | null {
  if (!isObj(raw)) return null;
  const verdict = VERDICTS.find((v) => v === raw.verdict);
  const claim = str(raw.claim);
  const note = str(raw.note);
  const sources = onePerSite((Array.isArray(raw.sources) ? raw.sources : []).map(sourceOf).filter((s): s is CheckSource => s !== null)).slice(0, 3);
  if (!verdict || !claim || !sources.length) return null;
  return { claim, verdict, note, sources };
}

/** A stored or returned External check, or null when the body is not one. */
export function externalCheckOf(raw: unknown): ExternalCheck | null {
  if (!isObj(raw) || typeof raw.id !== "string") return null;
  const items = (Array.isArray(raw.items) ? raw.items : []).map(itemOf).filter((i): i is CheckItem => i !== null).slice(0, 4);
  const m = isObj(raw.metrics) ? raw.metrics : {};
  return {
    id: raw.id,
    message_id: str(raw.message_id),
    // A done check with no readable finding left is shown as the error sentence.
    status: raw.status === "done" && items.length ? "done" : "error",
    items,
    metrics: { latency_ms: num(m.latency_ms), searches: num(m.searches), cost_usd: num(m.cost_usd) },
    used: num(raw.used) ?? null,
    limit: num(raw.limit) ?? null,
    created_at: str(raw.created_at),
  };
}

/** The card a stored check shows. */
export const stateOf = (check: ExternalCheck): CheckState => (check.status === "done" ? { status: "done", result: check } : { status: "error" });

export type CheckReply = { state: CheckState; used?: number; limit?: number };

/** Asks the API to check one stored answer. Never throws: every failure is the error sentence or the limit. */
export async function runExternalCheck(messageId: string): Promise<CheckReply> {
  let response: Response;
  try {
    response = await fetch(`/api/messages/${encodeURIComponent(messageId)}/external-check`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: "{}",
    });
  } catch {
    return { state: { status: "error" } };
  }
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  // The daily cap is the API's 429 with its own code and sentence. Any other 429 (a check still running,
  // or the per minute or edge rate limit) is short lived: say so rather than show the error sentence.
  if (response.status === 429) {
    const daily = isObj(body) && (body.code === "daily_limit" || (typeof body.error === "string" && body.error.includes("external checks")));
    return { state: { status: daily ? "limit" : "busy" } };
  }
  if (!response.ok) return { state: { status: "error" } };
  const check = externalCheckOf(body);
  if (!check) return { state: { status: "error" } };
  return { state: stateOf(check), used: check.used ?? undefined, limit: check.limit ?? undefined };
}

// ---------------------------------------------------------------------------------------------------------
// Words for the card and the work panel

export const VERDICT_VIEW: Record<Verdict, { className: string; label: string }> = {
  agrees: { className: "status ok", label: "Agrees" },
  adds: { className: "pill olive", label: "Adds" },
  differs: { className: "status warn", label: "Differs" },
};

export const searchesText = (n: number) => plural(n, "search", "searches");

/** The distinct domains of a check's sources, in the order first shown. */
export function domainsOf(check: ExternalCheck): string[] {
  const out: string[] = [];
  for (const item of check.items) for (const s of item.sources) if (!out.includes(s.domain)) out.push(s.domain);
  return out;
}

/** The distinct pages a check cites. */
export function pagesOf(check: ExternalCheck): number {
  return new Set(check.items.flatMap((i) => i.sources.map((s) => s.url))).size;
}

/** "1 agrees, 1 adds, 1 differs": only the verdicts that occur. */
export function verdictSummary(check: ExternalCheck): string {
  return VERDICTS.map((v) => [v, check.items.filter((i) => i.verdict === v).length] as const)
    .filter(([, n]) => n > 0)
    .map(([v, n]) => `${n} ${v}`)
    .join(", ");
}

export type PanelStep = { icon: string; title: string; small: string };

/** "How the external check ran", in the mockup's wording. */
export function checkSteps(check: ExternalCheck): PanelStep[] {
  const searches = check.metrics.searches ?? 0;
  return [
    { icon: "mouse-pointer-click", title: "You asked for it", small: "Checks run only when you press Check sources" },
    { icon: "search", title: `Searched the web ${plural(searches, "time")}`, small: "One search for each key finding" },
    { icon: "file-text", title: `Read ${plural(pagesOf(check), "page")}`, small: list(domainsOf(check)) },
    { icon: "check", title: "Compared with your answer", small: verdictSummary(check) },
  ];
}
