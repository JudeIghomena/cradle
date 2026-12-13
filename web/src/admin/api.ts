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
  /** This person's External check setting and today's checks; null when the API did not send it. */
  externalCheck: { mode: CheckMode; usedToday: number; limit: number | null } | null;
};

/** default: same as everyone (the app setting). on and off override it for this person. */
export type CheckMode = "default" | "on" | "off";
const modeOf = (v: unknown): CheckMode => (v === "on" || v === "off" ? v : "default");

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
    externalCheck: isObj(r.external_check)
      ? { mode: modeOf(r.external_check.mode), usedToday: int(r.external_check.used_today), limit: num(r.external_check.limit) }
      : null,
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

// External check (PR 12 contract): the switch for everyone and the per person setting.

export type CheckSetting = { enabled: boolean; updatedAt: string | null; updatedBy: string | null; limit: number | null };

export function checkSettingOf(v: unknown): CheckSetting {
  const r = obj(v);
  const by = r.updated_by;
  return {
    enabled: r.enabled === true,
    updatedAt: str(r.updated_at),
    updatedBy: str(by) ?? str(obj(by).email),
    // Not in the contract's GET: shown in the strip only if the API sends it.
    limit: num(r.limit),
  };
}

const CHECK_SETTING = "/api/admin/settings/external-check";

export const loadCheckSetting = async (signal?: AbortSignal) => checkSettingOf(await getJson(CHECK_SETTING, signal));

export const setCheckForEveryone = (enabled: boolean) =>
  send("PUT", CHECK_SETTING, { enabled }, "External check could not be changed. Try again in a moment.");

export const setCheckForPerson = (id: string, mode: CheckMode) =>
  send("PATCH", userPath(id, "/external-check"), { mode }, "The setting could not be saved. Try again in a moment.");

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

// PR 10: shared library and search index, the Questions page and the Activity log (PR 10 contract).

/** The person on a row (PersonRef in api/cradle/admin/common.py). */
export type PersonRef = { id: string; name: string; email: string; initials: string; avatarUrl: string | null };

function personRefOf(v: unknown): PersonRef | null {
  if (!isObj(v)) return null;
  return { id: str(v.id) ?? "", name: str(v.name) ?? "", email: str(v.email) ?? "", initials: str(v.initials) ?? "", avatarUrl: str(v.avatar_url) };
}

export type LibraryFilter = "all" | "shared" | "people" | "failed";
export type DocStatus = "ready" | "reading" | "failed";

const docStatusOf = (v: unknown): DocStatus => (v === "ready" ? "ready" : v === "failed" ? "failed" : "reading");

export type LibraryRow = {
  id: string;
  title: string;
  /** "DailyMed, set 4a0166c7" or "Upload, 3.1 MB", written by the API. */
  source: string;
  /** null for a shared label. */
  owner: PersonRef | null;
  shared: boolean;
  pages: number | null;
  passages: number | null;
  cited14d: number;
  status: DocStatus;
  error: string | null;
  addedAt: string | null;
};

export type Library = {
  summary: {
    shared: number;
    people: number;
    peopleThisPeriod: number;
    passages: number;
    storageBytes: number;
    storageCapBytes: number | null;
  };
  counts: Record<LibraryFilter, number>;
  items: LibraryRow[];
  total: number;
};

export function libraryOf(v: unknown): Library {
  const r = obj(v);
  const s = obj(r.summary);
  const c = obj(r.counts);
  return {
    summary: {
      shared: int(s.shared),
      people: int(s.people),
      peopleThisPeriod: int(s.people_this_period),
      passages: int(s.passages),
      storageBytes: int(s.storage_bytes),
      storageCapBytes: num(s.storage_cap_bytes),
    },
    counts: { all: int(c.all), shared: int(c.shared), people: int(c.people), failed: int(c.failed) },
    total: int(r.total),
    items: rows(r.rows).map((d, i) => {
      const owner = personRefOf(d.owner);
      return {
        id: str(d.id) ?? String(i),
        title: str(d.title) ?? "",
        source: str(d.source) ?? "",
        owner,
        // A row is a shared label only when the API says so and names no owner.
        shared: d.visibility === "shared" && owner === null,
        pages: num(d.pages),
        passages: num(d.passages),
        cited14d: int(d.cited_14d),
        status: docStatusOf(d.status),
        error: str(d.error),
        addedAt: str(d.added),
      };
    }),
  };
}

export type SearchIndex = {
  model: string;
  dimensions: number | null;
  passages: number;
  splitting: string;
  search: string;
  lastRebuilt: { finishedAt: string | null; seconds: number | null; passages: number | null; actor: string | null } | null;
  running: { startedAt: string | null; done: number; total: number } | null;
  estimate: { seconds: number | null; costUsd: number | null };
  /** The latest rebuild that failed after the last one that finished, or null. */
  lastFailed: { finishedAt: string | null; error: string | null; actor: string | null } | null;
  /** Rebuild is refused until this time (ISO), or null. */
  cooldownUntil: string | null;
};

export function indexOf(v: unknown): SearchIndex {
  const r = obj(v);
  const last = isObj(r.last_rebuilt) ? r.last_rebuilt : null;
  const running = isObj(r.running) ? r.running : null;
  const estimate = obj(r.estimate);
  const actor = last ? last.actor : null;
  return {
    model: str(r.model) ?? "",
    dimensions: num(r.dimensions),
    passages: int(r.passages),
    splitting: str(r.splitting) ?? "",
    search: str(r.search) ?? "",
    lastRebuilt: last
      ? {
          finishedAt: str(last.finished_at),
          seconds: num(last.seconds),
          passages: num(last.passages),
          actor: isObj(actor) ? str(actor.email) : str(actor),
        }
      : null,
    running: running ? { startedAt: str(running.started_at), done: int(running.done), total: int(running.total) } : null,
    estimate: { seconds: num(estimate.seconds), costUsd: num(estimate.cost_usd) },
    lastFailed: isObj(r.last_failed)
      ? {
          finishedAt: str(r.last_failed.finished_at),
          error: str(r.last_failed.error),
          actor: isObj(r.last_failed.actor) ? str(r.last_failed.actor.email) : str(r.last_failed.actor),
        }
      : null,
    cooldownUntil: str(r.cooldown_until),
  };
}

export type QuestionFilter = "all" | "cited" | "not_in_documents" | "safety" | "failed";

export type QuestionRow = {
  id: string;
  at: string;
  /** null for a safety response or a declined request: the person and the question are hidden. */
  user: PersonRef | null;
  question: string | null;
  outcome: Outcome;
  hidden: boolean;
  sources: number;
  latencyMs: number | null;
  tokens: number | null;
  costUsd: number | null;
};

export type QuestionList = { counts: Record<QuestionFilter, number>; items: QuestionRow[]; total: number; q: string };

/** Safety responses and declined requests are folded together on the Questions page (amendment 3). */
const isHidden = (o: Outcome) => o === "safety" || o === "declined";

function questionRowOf(q: Row, i: number): QuestionRow {
  const outcome = outcomeOf(q.outcome);
  const hidden = isHidden(outcome);
  return {
    id: str(q.id) ?? String(i),
    at: str(q.at) ?? str(q.created_at) ?? "",
    // Hidden even if a name or the question text were sent by mistake.
    user: hidden ? null : personRefOf(q.user),
    question: hidden ? null : str(q.question),
    outcome: hidden ? "safety" : outcome,
    hidden,
    sources: int(q.sources),
    latencyMs: num(q.latency_ms),
    tokens: num(q.tokens),
    costUsd: num(q.cost_usd) ?? num(q.cost),
  };
}

export function questionsOf(v: unknown): Omit<QuestionList, "q"> {
  const r = obj(v);
  const c = obj(r.counts);
  return {
    counts: {
      all: int(c.all),
      cited: int(c.cited),
      not_in_documents: int(c.not_in_documents),
      safety: int(c.safety),
      failed: int(c.failed),
    },
    total: int(r.total),
    items: rows(r.rows).map(questionRowOf),
  };
}

export type QuestionSource = { n: number; documentTitle: string; section: string; page: number | null };

export type QuestionDetail = {
  id: string;
  at: string;
  user: PersonRef | null;
  question: string;
  answer: string;
  outcome: Outcome;
  sources: QuestionSource[];
  timing: { safetyMs: number | null; searchMs: number | null; writeMs: number | null; totalMs: number | null };
  model: string | null;
  tokensIn: number | null;
  tokensOut: number | null;
  costUsd: number | null;
  requestId: string | null;
  documentsSearched: number | null;
};

export function questionDetailOf(v: unknown): QuestionDetail | null {
  const r = obj(v);
  const outcome = outcomeOf(r.outcome);
  // A safety response or declined request never has a detail; refuse one sent by mistake.
  if (!str(r.id) || isHidden(outcome)) return null;
  const t = obj(r.timing);
  return {
    id: str(r.id)!,
    at: str(r.at) ?? str(r.created_at) ?? "",
    user: personRefOf(r.user),
    question: str(r.question) ?? "",
    answer: str(r.answer) ?? "",
    outcome,
    sources: rows(r.sources).map((s, i) => ({
      n: num(s.n) ?? i + 1,
      documentTitle: str(s.document_title) ?? str(s.title) ?? "",
      section: str(s.section) ?? "",
      page: num(s.page),
    })),
    timing: { safetyMs: num(t.safety_ms), searchMs: num(t.search_ms), writeMs: num(t.write_ms), totalMs: num(t.total_ms) },
    model: str(r.model),
    tokensIn: num(r.tokens_in),
    tokensOut: num(r.tokens_out),
    costUsd: num(r.cost_usd) ?? num(r.cost),
    requestId: str(r.request_id),
    documentsSearched: num(r.documents_searched),
  };
}

export type ActivityFilter = "all" | "signins" | "people" | "limits" | "documents" | "settings";

export type ActivityRow = {
  id: string;
  at: string;
  actor: { name: string; email: string } | null;
  action: string;
  target: { type: string | null; id: string | null; label: string | null };
  reason: string | null;
  details: Record<string, unknown>;
  city: string | null;
  browser: string | null;
  os: string | null;
};

export function activityOf(v: unknown): { items: ActivityRow[]; total: number } {
  const r = obj(v);
  return {
    total: int(r.total),
    items: rows(r.rows).map((a, i) => {
      const actor = isObj(a.actor) ? a.actor : null;
      const target = obj(a.target);
      return {
        id: a.id === undefined || a.id === null ? String(i) : String(a.id),
        at: str(a.at) ?? str(a.created_at) ?? "",
        actor: actor ? { name: str(actor.name) ?? "", email: str(actor.email) ?? "" } : null,
        action: str(a.action) ?? "",
        target: { type: str(target.type), id: str(target.id), label: str(target.label) },
        reason: str(a.reason),
        details: obj(a.details),
        city: str(a.city),
        browser: str(a.browser),
        os: str(a.os),
      };
    }),
  };
}

type ListQuery<F> = { filter: F; q: string; limit: number; offset: number };

function listParams<F extends string>(query: ListQuery<F>, extra: Record<string, string> = {}): URLSearchParams {
  const params = new URLSearchParams({ ...extra, filter: query.filter, limit: String(query.limit), offset: String(query.offset) });
  if (query.q) params.set("q", query.q);
  return params;
}

/** The filters a CSV export carries: the page's own, without paging. */
function exportParams(filter: string, q: string, extra: Record<string, string> = {}): string {
  const params = new URLSearchParams({ ...extra, filter });
  if (q) params.set("q", q);
  return params.toString();
}

export const loadLibrary = async (query: ListQuery<LibraryFilter>, signal?: AbortSignal) =>
  libraryOf(await getJson(`/api/admin/library?${listParams(query).toString()}`, signal));

export const loadIndex = async (signal?: AbortSignal) => indexOf(await getJson("/api/admin/index", signal));

export async function loadQuestions(query: ListQuery<QuestionFilter> & { days: Period }, signal?: AbortSignal): Promise<QuestionList> {
  const params = listParams(query, { days: String(query.days) });
  return { ...questionsOf(await getJson(`/api/admin/questions?${params.toString()}`, signal)), q: query.q };
}

/** null when the question has no detail (404: missing, or a safety response); throws on other failures. */
export async function loadQuestion(id: string, signal?: AbortSignal): Promise<QuestionDetail | null> {
  const response = await fetch(`/api/admin/questions/${encodeURIComponent(id)}`, { credentials: "same-origin", headers: JSON_HEADERS, signal });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return questionDetailOf(await response.json());
}

export const questionsCsv = (days: Period, filter: QuestionFilter, q: string) =>
  `/api/admin/questions/export.csv?${exportParams(filter, q, { days: String(days) })}`;

export const loadActivity = async (query: ListQuery<ActivityFilter>, signal?: AbortSignal) =>
  activityOf(await getJson(`/api/admin/activity?${listParams(query).toString()}`, signal));

export const activityCsv = (filter: ActivityFilter, q: string) => `/api/admin/activity/export.csv?${exportParams(filter, q)}`;

/** A DailyMed set ID: a UUID, compared in lower case. */
export const SET_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export const setIdOf = (text: string): string | null => {
  const id = text.trim().toLowerCase();
  return SET_ID.test(id) ? id : null;
};

const docPath = (id: string, rest = "") => `/api/admin/documents/${encodeURIComponent(id)}${rest}`;

export const addDailyMed = (setId: string) =>
  send("POST", "/api/admin/documents/dailymed", { set_id: setId }, "The label could not be added. Try again in a moment.");

/** POST /api/admin/documents (multipart, field "file"): a label PDF as a shared document. */
export async function uploadSharedPdf(file: File): Promise<Done> {
  const fallback = "The label could not be added. Try again in a moment.";
  const form = new FormData();
  form.append("file", file, file.name);
  try {
    const response = await fetch("/api/admin/documents", { method: "POST", credentials: "same-origin", headers: JSON_HEADERS, body: form });
    return response.ok ? { ok: true } : { ok: false, error: await errorOf(response, fallback) };
  } catch {
    return { ok: false, error: fallback };
  }
}

/** PATCH a shared label's title. The API trims it and keeps the source line. */
export const renameDocument = (id: string, title: string) =>
  send("PATCH", docPath(id), { title }, "The label could not be renamed. Try again in a moment.");

/** Why the API skipped a set ID in a bulk import. */
export type SkipReason = "invalid" | "duplicate" | "already_shared" | "other";
export type BulkResult = { ok: true; accepted: string[]; skipped: { setId: string; reason: SkipReason }[] } | { ok: false; error: string };

const skipReasonOf = (v: unknown): SkipReason =>
  v === "invalid" ? "invalid" : v === "duplicate" ? "duplicate" : v === "already_shared" || v === "already shared" ? "already_shared" : "other";

export function bulkResultOf(v: unknown): { accepted: string[]; skipped: { setId: string; reason: SkipReason }[] } {
  const r = obj(v);
  return {
    accepted: Array.isArray(r.accepted) ? r.accepted.filter((x): x is string => typeof x === "string") : [],
    skipped: rows(r.skipped).map((x) => ({ setId: str(x.set_id) ?? "", reason: skipReasonOf(x.reason) })),
  };
}

/** The lines of the Add several field, trimmed and in lower case, blank lines left out. */
export const setIdLines = (text: string): string[] =>
  text
    .split(/\r?\n/)
    .map((line) => line.trim().toLowerCase())
    .filter(Boolean);

export const BULK_MAX = 50;

/** POST /api/admin/documents/dailymed/bulk: up to 50 set IDs, each imported in turn by the server. */
export async function addDailyMedBulk(setIds: string[]): Promise<BulkResult> {
  const fallback = "The labels could not be added. Try again in a moment.";
  try {
    const response = await fetch("/api/admin/documents/dailymed/bulk", {
      method: "POST",
      credentials: "same-origin",
      headers: { ...JSON_HEADERS, "Content-Type": "application/json" },
      body: JSON.stringify({ set_ids: setIds }),
    });
    if (!response.ok) return { ok: false, error: await errorOf(response, fallback) };
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    return { ok: true, ...bulkResultOf(body) };
  } catch {
    return { ok: false, error: fallback };
  }
}

export const reprocessDocument = (id: string) =>
  send("POST", docPath(id, "/reprocess"), {}, "The label could not be reprocessed. Try again in a moment.");

export async function deleteDocument(id: string): Promise<Done> {
  const fallback = "The label could not be deleted. Try again in a moment.";
  try {
    const response = await fetch(docPath(id), { method: "DELETE", credentials: "same-origin", headers: JSON_HEADERS });
    return response.ok ? { ok: true } : { ok: false, error: await errorOf(response, fallback) };
  } catch {
    return { ok: false, error: fallback };
  }
}

export const rebuildIndex = () => send("POST", "/api/admin/index/rebuild", {}, "The index could not be rebuilt. Try again in a moment.");

// PR 13: Answer quality (GET /api/admin/quality, POST /api/admin/quality/runs).

export type RunStatus = "running" | "done" | "error";

export type EvalRun = {
  id: string;
  status: RunStatus;
  createdAt: string | null;
  finishedAt: string | null;
  error: string | null;
  /** 0 to 1 scores from the judge model. */
  faithful: number | null;
  relevant: number | null;
  /** Shares from 0 to 1. */
  citationsCorrect: number | null;
  refusalsCorrect: number | null;
  passed: boolean | null;
  gold: { name: string; count: number | null };
};

export type Quality = {
  days: Period;
  answersWithSources: { value: number | null; previous: number | null; series: (number | null)[]; prevSeries: (number | null)[]; labels: string[] };
  latest: EvalRun | null;
  runs: EvalRun[];
  running: EvalRun | null;
  canRun: { ok: boolean; reason: string | null };
  estimate: { minutes: number | null; costUsd: number | null };
  gold: { name: string; count: number | null };
  /** The last seven finished runs, oldest first; empty when the API sends none (the page then uses runs). */
  spark: { faithful: number[]; refusalsCorrect: number[] };
};

const runStatusOf = (v: unknown): RunStatus => (v === "running" ? "running" : v === "error" ? "error" : "done");

/** One run; the metrics may sit in run.metrics (as stored) or on the run itself. */
export function evalRunOf(v: unknown): EvalRun | null {
  if (!isObj(v)) return null;
  const m = isObj(v.metrics) ? v.metrics : v;
  const pick = (k: string) => num(m[k]) ?? num(v[k]);
  const g = obj(isObj(m.gold) ? m.gold : v.gold);
  const result = str(m.result) ?? str(v.result);
  return {
    id: str(v.id) ?? (num(v.id) !== null ? String(v.id) : ""),
    status: runStatusOf(v.status),
    createdAt: str(v.started_at) ?? str(v.created_at),
    finishedAt: str(v.finished_at),
    error: str(v.error),
    faithful: pick("faithful"),
    relevant: pick("relevant"),
    citationsCorrect: pick("citations_correct"),
    refusalsCorrect: pick("refusals_correct"),
    passed: result === "passed" ? true : result === "below_target" ? false : null,
    gold: { name: str(g.name) ?? "", count: num(g.count) },
  };
}

export function qualityOf(v: unknown): Quality {
  const r = obj(v);
  const a = obj(r.answers_with_sources);
  const days = num(r.period_days);
  const c = obj(r.can_run);
  const e = obj(r.estimate);
  const g = obj(r.gold);
  return {
    days: days === 7 || days === 30 ? days : 14,
    answersWithSources: {
      value: num(a.value),
      previous: num(a.previous),
      series: sparkOf(a.series),
      prevSeries: sparkOf(a.prev_series),
      labels: Array.isArray(a.labels) ? a.labels.map((x) => str(x) ?? "") : [],
    },
    latest: evalRunOf(r.latest),
    runs: (Array.isArray(r.runs) ? r.runs : []).map(evalRunOf).filter((x): x is EvalRun => x !== null),
    running: evalRunOf(r.running),
    canRun: { ok: c.ok === true, reason: str(c.reason) },
    estimate: { minutes: num(e.minutes), costUsd: num(e.cost_usd) },
    gold: { name: str(g.name) ?? "", count: num(g.count) },
    spark: {
      faithful: sparkOf(obj(r.spark).faithful).filter((x): x is number => x !== null),
      refusalsCorrect: sparkOf(obj(r.spark).refusals_correct).filter((x): x is number => x !== null),
    },
  };
}

export const loadQuality = async (days: Period, signal?: AbortSignal) => qualityOf(await getJson(`/api/admin/quality?days=${days}`, signal));

export type RunStarted = { ok: true; run: EvalRun | null } | { ok: false; error: string };

/** POST /api/admin/quality/runs: starts one evaluation on the server; 409, 429 and 503 carry a plain message. */
export async function startQualityRun(): Promise<RunStarted> {
  const fallback = "The evaluation could not start. Try again in a moment.";
  try {
    const response = await fetch("/api/admin/quality/runs", {
      method: "POST",
      credentials: "same-origin",
      headers: { ...JSON_HEADERS, "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    if (!response.ok) return { ok: false, error: await errorOf(response, fallback) };
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    return { ok: true, run: evalRunOf(obj(body).run) };
  } catch {
    return { ok: false, error: fallback };
  }
}
