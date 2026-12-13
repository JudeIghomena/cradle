// Netops requests (PR 9 contract: /api/admin overview, questions, users, admins) and the parsing of their
// answers. Every reader is tolerant: a missing or odd field becomes null, 0 or an empty list, never a
// thrown error, so one bad field cannot take a whole page down. Every write returns ok or the API's message.

const JSON_HEADERS = { Accept: "application/json" };

export type Period = 7 | 14 | 30;
export type Outcome = "answered" | "refused" | "safety" | "declined" | "failed" | "other";

type Row = Record<string, unknown>;

const isObj = (v: unknown): v is Row => !!v && typeof v === "object" && !Array.isArray(v);
const obj = (v: unknown): Row => (isObj(v) ? v : {});
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const int = (v: unknown): number => num(v) ?? 0;
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const nums = (v: unknown): number[] => (Array.isArray(v) ? v.map((x) => num(x) ?? 0) : []);
/** A sparkline series, one entry per day; a day without a value stays null and is drawn as a gap. */
const sparkOf = (v: unknown): (number | null)[] => (Array.isArray(v) ? v.map(num) : []);
const rows = (v: unknown): Row[] => (Array.isArray(v) ? v.filter(isObj) : []);

/** The stored outcome codes the API may send, folded into the four the pages show. */
export function outcomeOf(v: unknown): Outcome {
  switch (v) {
    case "answered":
    case "cited":
      return "answered";
    case "refused":
    case "not_in_documents":
      return "refused";
    case "safety":
    case "flagged":
      return "safety";
    case "declined":
      return "declined";
    case "failed":
    case "error":
      return "failed";
    default:
      return "other";
  }
}

export type Outcomes = { answered: number; refused: number; safety: number; failed: number };

function outcomesOf(v: unknown): Outcomes {
  const o = obj(v);
  // Declined requests count with safety responses, as the user app shows both as flagged.
  return {
    answered: int(o.answered),
    refused: int(o.not_in_documents) + int(o.refused),
    safety: int(o.safety) + int(o.declined),
    failed: int(o.failed),
  };
}

export type Card = { value: number | null; previous: number | null; spark: (number | null)[] };

function cardOf(v: unknown, spark: (number | null)[] = []): Card {
  const c = obj(v);
  return { value: num(c.value), previous: num(c.previous), spark: Array.isArray(c.spark) && c.spark.length ? sparkOf(c.spark) : spark };
}

export type Overview = {
  days: Period;
  environment: string;
  greeting: { yesterdayQuestions: number; busiestDay: boolean; atLimitToday: number; failedYesterday: number };
  cards: {
    questions: Card;
    activeUsers: Card;
    /** A share from 0 to 1. */
    citedShare: Card;
    medianAnswerMs: Card;
    spendUsd: Card & { perQuestion: number | null };
  };
  perDay: { date: string; questions: number; previous: number | null }[];
  outcomes: Outcomes;
  /** Seven rows, Monday first, of 12 two hour blocks (24 hourly values are folded in pairs). */
  heatmap: number[][];
  answerTime: { step: number; bins: number[]; median: number | null; p95: number | null };
  topDocuments: { id: string; title: string; citations: number; pages: number | null }[];
};

function heatOf(v: unknown): number[][] {
  const days = Array.isArray(v) ? v.slice(0, 7).map(nums) : [];
  while (days.length < 7) days.push([]);
  return days.map((d) => {
    const blocks = d.length >= 24 ? Array.from({ length: 12 }, (_, b) => d[b * 2]! + d[b * 2 + 1]!) : d.slice(0, 12);
    while (blocks.length < 12) blocks.push(0);
    return blocks;
  });
}

export function overviewOf(v: unknown): Overview {
  const r = obj(v);
  const g = obj(r.greeting);
  const c = obj(r.cards);
  const t = obj(r.answer_times);
  const days = num(r.days);
  const perDay = rows(r.per_day).map((d) => ({ date: str(d.date) ?? "", questions: int(d.questions), previous: num(d.previous) }));
  const ms = (x: unknown) => (num(x) === null ? null : num(x)! / 1000);
  return {
    days: days === 7 || days === 30 ? days : 14,
    environment: str(r.environment) ?? "",
    greeting: {
      yesterdayQuestions: int(g.yesterday_questions),
      busiestDay: g.yesterday_busiest === true,
      atLimitToday: int(g.users_at_limit_today),
      failedYesterday: int(g.failed_yesterday),
    },
    cards: {
      // Only the questions card has a daily series to draw from.
      questions: cardOf(c.questions, perDay.map((d) => d.questions)),
      activeUsers: cardOf(c.active_users),
      citedShare: cardOf(c.cited_share),
      medianAnswerMs: cardOf(c.median_answer_ms),
      spendUsd: { ...cardOf(c.spend_usd), perQuestion: num(obj(c.spend_per_question_usd).value) },
    },
    perDay,
    outcomes: outcomesOf(r.outcomes),
    heatmap: heatOf(r.heatmap),
    answerTime: { step: ms(t.step_ms) ?? 0.5, bins: nums(t.bins), median: ms(t.median_ms), p95: ms(t.p95_ms) },
    topDocuments: rows(r.top_documents).map((d) => ({
      id: str(d.id) ?? "",
      title: str(d.title) ?? "",
      citations: int(d.citations),
      pages: num(d.pages),
    })),
  };
}

export type Person = { id: string; name: string; initials: string; avatarUrl: string | null };

export type RecentQuestion = {
  id: string;
  /** null for a safety response: the person and the question are hidden. */
  user: Person | null;
  question: string | null;
  outcome: Outcome;
  label: string | null;
  sources: number;
  latencyMs: number | null;
  costUsd: number | null;
  createdAt: string;
};

function questionOf(q: Row, i: number): RecentQuestion {
  const u = isObj(q.user) ? q.user : null;
  const outcome = outcomeOf(q.outcome);
  // A safety row stays hidden even if a name or the question text were sent by mistake.
  const hidden = outcome === "safety";
  return {
    id: str(q.id) ?? String(i),
    user:
      hidden || !u
        ? null
        : { id: str(u.id) ?? "", name: str(u.name) ?? "", initials: str(u.initials) ?? "", avatarUrl: str(u.avatar_url) },
    question: hidden ? null : str(q.question),
    outcome,
    label: str(q.outcome_label),
    sources: int(q.sources),
    latencyMs: num(q.latency_ms),
    costUsd: num(q.cost_usd),
    createdAt: str(q.created_at) ?? "",
  };
}

export function recentOf(v: unknown): { items: RecentQuestion[]; total: number } {
  const r = obj(v);
  return { total: int(r.total), items: rows(r.rows).map(questionOf) };
}

export type UserFilter = "all" | "active" | "at_limit" | "suspended";
export type Status = "active" | "at_limit" | "suspended";

const statusOf = (v: unknown): Status => (v === "suspended" ? "suspended" : v === "at_limit" ? "at_limit" : "active");

export type UserRow = {
  id: string;
  name: string;
  email: string;
  avatarUrl: string | null;
  status: Status;
  usedToday: number;
  limit: number | null;
  questions7d: number;
  joinedAt: string | null;
  lastSeenAt: string | null;
};

export type UserList = {
  counts: Record<UserFilter, number>;
  items: UserRow[];
  total: number;
  signupOpen: boolean;
  /** The search this page answers ("" for none). */
  q: string;
};

function userOf(u: Row): UserRow {
  return {
    id: str(u.id) ?? "",
    name: str(u.name) ?? "",
    email: str(u.email) ?? "",
    avatarUrl: str(u.avatar_url),
    status: statusOf(u.status),
    usedToday: int(u.today_used),
    limit: num(u.today_limit),
    questions7d: int(u.questions_7d),
    joinedAt: str(u.joined),
    lastSeenAt: str(u.last_seen),
  };
}

export function usersOf(v: unknown): UserList {
  const r = obj(v);
  const c = obj(r.counts);
  return {
    counts: { all: int(c.all), active: int(c.active), at_limit: int(c.at_limit), suspended: int(c.suspended) },
    total: int(r.total),
    signupOpen: r.signup_mode !== "invite",
    q: "",
    items: rows(r.rows).map(userOf),
  };
}

export type PersonDetail = {
  id: string;
  name: string;
  email: string;
  avatarUrl: string | null;
  status: Status;
  joinedAt: string | null;
  lastSeenAt: string | null;
  questions7d: number;
  limit: number | null;
  limitIsDefault: boolean;
  limitSetBy: string | null;
  defaultLimit: number | null;
  questions14d: number;
  /** Their questions in the 14 days before, or null when there is nothing to compare. */
  usual14d: number | null;
  questionsSpark: (number | null)[];
  citedSpark: (number | null)[];
  week: { questions: number; citedShare: number | null; documents: number; spendUsd: number | null } | null;
  citedShare: number | null;
  appCitedShare: number | null;
  documentsAdded: number;
  documentsReading: number;
  spend14dUsd: number | null;
  perQuestionUsd: number | null;
  perDay: { date: string; questions: number }[];
  outcomes: Outcomes;
  recent: RecentQuestion[];
  documents: { id: string; title: string; status: string; pages: number | null; timesCited: number }[];
  actions: { action: string; actor: string | null; reason: string | null; createdAt: string; from: number | null; to: number | null }[];
};

export function personOf(v: unknown): PersonDetail | null {
  const r = obj(v);
  if (!isObj(r.user) || !str(r.user.id)) return null;
  const u = userOf(r.user);
  const limit = obj(r.limit);
  const asked = obj(r.questions_14d);
  const cited = obj(r.cited_share);
  const docs = obj(r.documents);
  const spend = obj(r.spend_14d);
  return {
    id: u.id,
    name: u.name,
    email: u.email,
    avatarUrl: u.avatarUrl,
    status: u.status,
    joinedAt: u.joinedAt,
    lastSeenAt: u.lastSeenAt,
    questions7d: u.questions7d,
    limit: num(limit.value),
    limitIsDefault: limit.custom !== true,
    limitSetBy: str(obj(limit.set_by).email),
    defaultLimit: num(limit.default),
    questions14d: int(asked.value),
    usual14d: num(asked.compare),
    questionsSpark: sparkOf(asked.spark),
    citedSpark: sparkOf(cited.spark),
    week: isObj(r.week)
      ? { questions: int(r.week.questions), citedShare: num(r.week.cited_share), documents: int(r.week.documents), spendUsd: num(r.week.spend_usd) }
      : null,
    citedShare: num(cited.value),
    appCitedShare: num(cited.compare),
    documentsAdded: int(docs.added),
    documentsReading: int(docs.reading),
    spend14dUsd: num(spend.total_usd),
    perQuestionUsd: num(spend.per_question_usd),
    perDay: rows(r.per_day).map((d) => ({ date: str(d.date) ?? "", questions: int(d.questions) })),
    outcomes: outcomesOf(r.outcomes),
    recent: rows(r.recent_questions).map(questionOf),
    documents: rows(r.document_list).map((d) => ({
      id: str(d.id) ?? "",
      title: str(d.title) ?? "",
      status: str(d.status) ?? "",
      pages: num(d.pages),
      timesCited: int(d.times_cited),
    })),
    actions: rows(r.admin_actions).map((a) => {
      const details = obj(a.details);
      return {
        action: str(a.action) ?? "",
        actor: str(obj(a.actor).email),
        reason: str(a.reason),
        createdAt: str(a.created_at) ?? "",
        // A null "from" means the person was on the default, which the audit entry records beside it.
        from: num(details.from) ?? num(details.default),
        to: num(details.to),
      };
    }),
  };
}

export type AdminRow = {
  email: string;
  name: string;
  avatarUrl: string | null;
  owner: boolean;
  removable: boolean;
  addedBy: string | null;
  addedAt: string | null;
  lastSeenAt: string | null;
};

export type Admins = { isOwner: boolean; count: number; max: number | null; items: AdminRow[] };

export function adminsOf(v: unknown): Admins {
  const r = obj(v);
  const items = rows(r.admins).map((a) => ({
    email: str(a.email) ?? "",
    name: str(a.name) ?? "",
    avatarUrl: str(a.avatar_url),
    owner: a.role === "owner",
    removable: a.removable === true && a.role !== "owner",
    addedBy: str(obj(a.added_by).email),
    addedAt: str(a.added_at),
    lastSeenAt: str(a.last_seen),
  }));
  return { isOwner: r.is_owner === true, count: num(r.count) ?? items.length, max: num(r.max), items };
}

/** GET with JSON; throws on any failure so callers can show their error state. */
async function getJson(path: string, signal?: AbortSignal): Promise<unknown> {
  const response = await fetch(path, { credentials: "same-origin", headers: JSON_HEADERS, signal });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

export const loadOverview = async (days: Period, signal?: AbortSignal) =>
  overviewOf(await getJson(`/api/admin/overview?days=${days}`, signal));

export const loadRecentQuestions = async (limit: number, offset: number, signal?: AbortSignal) =>
  recentOf(await getJson(`/api/admin/questions/recent?limit=${limit}&offset=${offset}`, signal));

export async function loadUsers(
  query: { filter: UserFilter; q: string; limit: number; offset: number },
  signal?: AbortSignal,
): Promise<UserList> {
  const params = new URLSearchParams({ filter: query.filter, limit: String(query.limit), offset: String(query.offset) });
  if (query.q) params.set("q", query.q);
  return { ...usersOf(await getJson(`/api/admin/users?${params.toString()}`, signal)), q: query.q };
}

/** null when the person does not exist (404); throws on other failures. */
export async function loadPerson(id: string, signal?: AbortSignal): Promise<PersonDetail | null> {
  const response = await fetch(`/api/admin/users/${encodeURIComponent(id)}`, { credentials: "same-origin", headers: JSON_HEADERS, signal });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const person = personOf(await response.json());
  if (!person) throw new Error("Unreadable person");
  return person;
}

export const loadAdmins = async (signal?: AbortSignal) => adminsOf(await getJson("/api/admin/admins", signal));

export type Done = { ok: true } | { ok: false; error: string };

async function errorOf(response: Response, fallback: string): Promise<string> {
  try {
    const body: unknown = await response.json();
    const message = isObj(body) ? body.error : null;
    return typeof message === "string" && message ? message : fallback;
  } catch {
    return fallback;
  }
}

async function send(method: string, path: string, body: object, fallback: string): Promise<Done> {
  try {
    const response = await fetch(path, {
      method,
      credentials: "same-origin",
      headers: { ...JSON_HEADERS, "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return response.ok ? { ok: true } : { ok: false, error: await errorOf(response, fallback) };
  } catch {
    return { ok: false, error: fallback };
  }
}

const userPath = (id: string, rest = "") => `/api/admin/users/${encodeURIComponent(id)}${rest}`;

/** PATCH the daily limit: a number, or null for the default. */
export const setLimit = (id: string, limit: number | null, reason: string) =>
  send("PATCH", userPath(id, "/limit"), { limit, reason }, "The limit could not be saved. Try again in a moment.");

export const suspendUser = (id: string, reason: string) =>
  send("POST", userPath(id, "/suspend"), { reason }, "The account could not be suspended. Try again in a moment.");

export const unsuspendUser = (id: string, reason: string) =>
  send("POST", userPath(id, "/unsuspend"), { reason }, "The suspension could not be lifted. Try again in a moment.");

export const removeAdmin = (email: string, reason: string) =>
  send("POST", "/api/admin/admins/remove", { email, reason }, "The admin could not be removed. Try again in a moment.");

export function isGoogleSignIn(url: string): boolean {
  try {
    const u = new URL(url);
    return u.protocol === "https:" && u.hostname === "accounts.google.com";
  } catch {
    return false;
  }
}

export type Started = { ok: true; url: string } | { ok: false; error: string };

/** POST /api/admin/admins/start: the Google sign in URL that confirms the owner before the grant. */
export async function startAddAdmin(email: string): Promise<Started> {
  const fallback = "The admin could not be added. Try again in a moment.";
  try {
    const response = await fetch("/api/admin/admins/start", {
      method: "POST",
      credentials: "same-origin",
      headers: { ...JSON_HEADERS, "Content-Type": "application/json" },
      body: JSON.stringify({ email }),
    });
    if (!response.ok) return { ok: false, error: await errorOf(response, fallback) };
    const url = str(obj(await response.json()).url);
    // Only ever Google's own sign in page over https, never another host or scheme.
    return url && isGoogleSignIn(url) ? { ok: true, url } : { ok: false, error: fallback };
  } catch {
    return { ok: false, error: fallback };
  }
}
