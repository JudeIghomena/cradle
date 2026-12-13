// Conversations and search (PR 7 contract): GET /api/conversations, GET /api/conversations/{id},
// DELETE /api/conversations[/{id}], GET /api/search, plus the local only recent searches and the
// conversion of a saved conversation into the chat thread's turns. Plain strings only; components
// render them as React text nodes.
import { citedNumbers } from "./chat/answer";
import { clarifyOptionsOf, failed, replyKindOf, stepsOf } from "./chat/stream";
import { externalCheckOf, stateOf } from "./chat/external";
import type { Metrics, Passage, Turn } from "./chat/types";

export type Badge = "cited" | "refused" | null;
export type Filter = "all" | "cited" | "refused";

export type ConversationItem = {
  id: string;
  title: string;
  last_at: string;
  questions: number;
  outcome: Badge;
  first_question: string;
  /** Titles of cited documents, up to 3; empty means the "All N documents" label. */
  documents: string[];
};

export type ConversationPage = { items: ConversationItem[]; next_cursor: string | null; total_30_days: number };

const JSON_HEADERS = { Accept: "application/json" };

const str = (v: unknown): string => (typeof v === "string" ? v : "");
const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : 0);
const isObj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);

function item(raw: unknown): ConversationItem | null {
  if (!isObj(raw) || typeof raw.id !== "string") return null;
  const outcome = raw.outcome === "cited" || raw.outcome === "refused" ? raw.outcome : null;
  return {
    id: raw.id,
    title: str(raw.title),
    last_at: str(raw.last_at),
    questions: num(raw.questions),
    outcome,
    first_question: str(raw.first_question),
    documents: Array.isArray(raw.documents) ? raw.documents.filter((d): d is string => typeof d === "string") : [],
  };
}

function items(raw: unknown): ConversationItem[] {
  return Array.isArray(raw) ? raw.map(item).filter((c): c is ConversationItem => c !== null) : [];
}

/** One page of the person's conversations, newest first. Throws when the request fails. */
export async function listConversations(
  { q = "", filter = "all", before = null, limit = 20 }: { q?: string; filter?: Filter; before?: string | null; limit?: number },
  signal?: AbortSignal,
): Promise<ConversationPage> {
  const params = new URLSearchParams({ filter, limit: String(limit) });
  if (q.trim()) params.set("q", q.trim());
  if (before) params.set("before", before);
  const response = await fetch(`/api/conversations?${params}`, { credentials: "same-origin", headers: JSON_HEADERS, signal });
  if (!response.ok) throw new Error(`conversations ${response.status}`);
  const body: unknown = await response.json();
  if (!isObj(body)) throw new Error("conversations body");
  return {
    items: items(body.items),
    next_cursor: typeof body.next_cursor === "string" && body.next_cursor ? body.next_cursor : null,
    total_30_days: num(body.total_30_days),
  };
}

/** The three newest conversations for the sidebar; an empty list when anything fails. */
export async function loadRecent(): Promise<ConversationItem[]> {
  try {
    return (await listConversations({ limit: 3 })).items.slice(0, 3);
  } catch {
    return [];
  }
}

export async function deleteConversation(id: string): Promise<boolean> {
  try {
    const response = await fetch(`/api/conversations/${encodeURIComponent(id)}`, { method: "DELETE", credentials: "same-origin" });
    return response.ok;
  } catch {
    return false;
  }
}

/** Deletes every conversation of the caller. The fixed body stops a stray request from wiping history. */
export async function deleteAllConversations(): Promise<boolean> {
  try {
    const response = await fetch("/api/conversations", {
      method: "DELETE",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm: "delete all" }),
    });
    return response.ok;
  } catch {
    return false;
  }
}

// ---------------------------------------------------------------------------------------------------------
// Saved conversation into turns

type StoredMessage = {
  id: string;
  role: string;
  content: string;
  outcome: string | null;
  metrics: Record<string, unknown>;
  citations: Record<string, unknown>[];
  /** The External check saved for this answer, as the API sent it (parsed by externalCheckOf). */
  external_check?: unknown;
};

export type Loaded = { status: "ok"; id: string; title: string; turns: Omit<Turn, "id">[] } | { status: "missing" } | { status: "failed" };

function passageFrom(raw: Record<string, unknown>, number: number): Passage | null {
  if (typeof raw.document_id !== "string") return null;
  const page = (v: unknown) => (typeof v === "number" ? v : null);
  return {
    number,
    document_id: raw.document_id,
    document_title: str(raw.document_title),
    section: str(raw.section),
    page_start: page(raw.page_start),
    page_end: page(raw.page_end),
    excerpt: str(raw.excerpt),
    text: typeof raw.text === "string" ? raw.text : undefined,
    chip: typeof raw.chip === "string" ? raw.chip : undefined,
  };
}

/**
 * The cited passages of one stored answer, numbered as the answer cites them. A passage comes from the
 * conversation's list: by message id and number, else by chunk id. A citation whose passage
 * is missing (document deleted or no longer shared) is dropped, and so is its chip.
 */
function rebuild(message: StoredMessage, shared: Record<string, unknown>[]): Passage[] {
  const out: Passage[] = [];
  for (const c of message.citations) {
    const number = num(c.number);
    if (!number || out.some((p) => p.number === number)) continue;
    const chunk = typeof c.chunk_id === "string" ? c.chunk_id : null;
    const found =
      shared.find((p) => message.id !== "" && p.message_id === message.id && num(p.number) === number) ??
      (chunk ? shared.find((p) => p.chunk_id === chunk) : undefined);
    const passage = found ? passageFrom(found, number) : null;
    if (passage) out.push(passage);
  }
  return out;
}

const lines = (text: string) =>
  text
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);

function metricsOf(raw: Record<string, unknown>): Metrics {
  const pick = (k: string) => (typeof raw[k] === "number" ? (raw[k] as number) : undefined);
  return { latency_ms: pick("latency_ms"), input_tokens: pick("input_tokens"), output_tokens: pick("output_tokens"), cost_usd: pick("cost_usd") };
}

/** One stored question and its stored reply (if any) as the thread's turn. */
export function turnFrom(question: string, reply: StoredMessage | null, shared: Record<string, unknown>[] = []): Omit<Turn, "id"> {
  const base: Omit<Turn, "id"> = { question, status: "stopped", stage: "reading", text: "", passages: [], steps: [], cited: [] };
  if (!reply) return base; // asked, then stopped before any reply was saved
  const metrics = metricsOf(reply.metrics);
  const [title = "", ...rest] = lines(reply.content);
  base.steps = stepsOf(reply.metrics.steps);
  switch (reply.outcome) {
    case "reply":
      // Starter questions are not stored: a reopened greeting shows its text only.
      return { ...base, status: "reply", metrics, reply: { kind: replyKindOf(reply.metrics.kind), text: reply.content.trim(), suggestions: [] } };
    case "clarify":
      return { ...base, status: "clarify", metrics, clarify: { text: reply.content.trim(), options: clarifyOptionsOf(reply.metrics.options) } };
    case "answered": {
      const passages = rebuild(reply, shared);
      const cited = citedNumbers(reply.content, passages);
      for (const p of passages) if (!cited.includes(p.number)) cited.push(p.number);
      const check = externalCheckOf(reply.external_check);
      return {
        ...base,
        status: "answered",
        text: reply.content,
        passages,
        cited,
        metrics,
        ...(reply.id ? { messageId: reply.id } : {}),
        ...(check ? { externalCheck: stateOf(check) } : {}),
      };
    }
    case "refused":
      return { ...base, status: "refusal", metrics, notice: { title, body: rest.join(" "), suggestions: [] } };
    case "flagged": {
      // The stored moderation verdict says which card was shown; the safety text also carries its three lines.
      const verdict = reply.metrics.moderation;
      const safety = verdict === "safety" || (verdict !== "declined" && rest.length > 1);
      if (safety) return { ...base, status: "safety", metrics, safety: { title, body: rest[0] ?? "", lines: rest.slice(1) } };
      return { ...base, status: "declined", metrics, notice: { title, body: rest.join(" "), suggestions: [] } };
    }
    default: {
      if (reply.metrics.stopped === true) return { ...base, status: "stopped", text: reply.content, metrics };
      return { ...base, status: "error", text: reply.content, metrics, error: failed() };
    }
  }
}

function toMessage(raw: unknown): StoredMessage | null {
  if (!isObj(raw)) return null;
  return {
    id: str(raw.id),
    role: str(raw.role),
    content: str(raw.content),
    outcome: typeof raw.outcome === "string" ? raw.outcome : null,
    metrics: isObj(raw.metrics) ? raw.metrics : {},
    citations: Array.isArray(raw.citations) ? raw.citations.filter(isObj) : [],
    external_check: raw.external_check,
  };
}

/** The saved messages, in order, paired into turns: each question with the reply that follows it. */
export function turnsFrom(rawMessages: unknown, shared: unknown = []): Omit<Turn, "id">[] {
  const all = (Array.isArray(rawMessages) ? rawMessages : []).map(toMessage).filter((m): m is StoredMessage => m !== null);
  const pool = Array.isArray(shared) ? shared.filter(isObj) : [];
  const turns: Omit<Turn, "id">[] = [];
  for (let i = 0; i < all.length; i++) {
    const m = all[i]!;
    if (m.role !== "user") continue;
    const next = all[i + 1];
    const reply = next && next.role === "assistant" ? next : null;
    turns.push(turnFrom(m.content, reply, pool));
    if (reply) i++;
  }
  return turns;
}

export async function loadConversation(id: string, signal?: AbortSignal): Promise<Loaded> {
  let response: Response;
  try {
    response = await fetch(`/api/conversations/${encodeURIComponent(id)}`, { credentials: "same-origin", headers: JSON_HEADERS, signal });
  } catch {
    return { status: "failed" };
  }
  if (response.status === 404) return { status: "missing" };
  if (!response.ok) return { status: "failed" };
  try {
    const body: unknown = await response.json();
    if (!isObj(body)) return { status: "failed" };
    return { status: "ok", id, title: str(body.title), turns: turnsFrom(body.messages, body.passages) };
  } catch {
    return { status: "failed" };
  }
}

// ---------------------------------------------------------------------------------------------------------
// Search

export type SearchKind = "all" | "passages" | "conversations";
export type SearchResult = { passages: Passage[]; conversations: ConversationItem[] };

/** GET /api/search. Passages come flat or grouped by document; either way they keep the server's order. */
export async function search(q: string, kind: SearchKind, signal?: AbortSignal): Promise<SearchResult> {
  const params = new URLSearchParams({ q, kind });
  const response = await fetch(`/api/search?${params}`, { credentials: "same-origin", headers: JSON_HEADERS, signal });
  if (!response.ok) throw new Error(`search ${response.status}`);
  const body: unknown = await response.json();
  if (!isObj(body)) throw new Error("search body");
  const flat: Record<string, unknown>[] = [];
  for (const entry of Array.isArray(body.passages) ? body.passages.filter(isObj) : []) {
    if (Array.isArray(entry.passages)) flat.push(...entry.passages.filter(isObj));
    else flat.push(entry);
  }
  const passages = flat.map((p, i) => passageFrom(p, num(p.number) || i + 1)).filter((p): p is Passage => p !== null);
  return { passages, conversations: items(body.conversations) };
}

const RECENT_KEY = "cradle-recent-searches";

/** Recent searches live in this browser only and are never sent to the server. */
export function recentSearches(): string[] {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
    return Array.isArray(raw) ? raw.filter((s): s is string => typeof s === "string").slice(0, 5) : [];
  } catch {
    return [];
  }
}

export function rememberSearch(q: string): string[] {
  const text = q.trim();
  if (!text) return recentSearches();
  const next = [text, ...recentSearches().filter((s) => s.toLowerCase() !== text.toLowerCase())].slice(0, 5);
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(next));
  } catch {
    // Private mode: nothing is kept.
  }
  return next;
}

// ---------------------------------------------------------------------------------------------------------
// Dates, in the person's own time zone

export type Group = "Today" | "Yesterday" | "Earlier this week" | "Older";

const DAY = 24 * 60 * 60 * 1000;
const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** Whole local days between the two dates' calendar days (daylight saving safe). */
function daysBetween(then: Date, now: Date): number {
  return Math.round((startOfDay(now).getTime() - startOfDay(then).getTime()) / DAY);
}

/** Today, Yesterday, Earlier this week (since Monday) or Older. */
export function groupOf(iso: string, now: Date = new Date()): Group {
  const then = new Date(iso);
  const days = daysBetween(then, now);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  const sinceMonday = (now.getDay() + 6) % 7;
  return days <= sinceMonday ? "Earlier this week" : "Older";
}

const pad = (n: number) => String(n).padStart(2, "0");

/** "10:42" today and yesterday, "Tue" earlier this week, "Dec 3" before that. */
export function whenLabel(iso: string, now: Date = new Date()): string {
  const then = new Date(iso);
  const group = groupOf(iso, now);
  if (group === "Today" || group === "Yesterday") return `${pad(then.getHours())}:${pad(then.getMinutes())}`;
  if (group === "Earlier this week") return WEEKDAYS[then.getDay()]!.slice(0, 3);
  return `${MONTHS[then.getMonth()]} ${then.getDate()}`;
}

/** "Today", "Yesterday", "Tuesday" or "Dec 3", for a search result line. */
export function dayLabel(iso: string, now: Date = new Date()): string {
  const then = new Date(iso);
  const group = groupOf(iso, now);
  if (group === "Today" || group === "Yesterday") return group;
  if (group === "Earlier this week") return WEEKDAYS[then.getDay()]!;
  return `${MONTHS[then.getMonth()]} ${then.getDate()}`;
}

/** Conversations grouped by day, in the order they came (newest first). */
export function grouped(list: readonly ConversationItem[], now: Date = new Date()): { group: Group; items: ConversationItem[] }[] {
  const out: { group: Group; items: ConversationItem[] }[] = [];
  for (const c of list) {
    const group = groupOf(c.last_at, now);
    const last = out[out.length - 1];
    if (last && last.group === group) last.items.push(c);
    else out.push({ group, items: [c] });
  }
  return out;
}

export type Piece = { text: string; mark: boolean };

/**
 * Splits text so the query can be wrapped in mark elements. As in search.html, the whole query is marked
 * where it appears as words of its own ("lactic acidosis"), never a lone word of it or part of a word.
 */
export function marked(text: string, q: string): Piece[] {
  const words = q.trim().split(/\s+/).filter(Boolean);
  if (!words.length || q.trim().length < 2) return [{ text, mark: false }];
  const phrase = words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
  const pattern = new RegExp(`(?<![\\p{L}\\p{N}])${phrase}(?![\\p{L}\\p{N}])`, "giu");
  const out: Piece[] = [];
  let last = 0;
  for (const m of text.matchAll(pattern)) {
    if (m.index > last) out.push({ text: text.slice(last, m.index), mark: false });
    out.push({ text: m[0], mark: true });
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push({ text: text.slice(last), mark: false });
  return out.length ? out : [{ text, mark: false }];
}
