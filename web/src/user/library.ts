// The person's documents (GET /api/documents), the Library page's requests and what the pages derive
// from them.
import type { Doc, Progress } from "./chat/types";

const JSON_HEADERS = { Accept: "application/json" };

/** Fallbacks for the upload rules when GET /api/me does not carry them (api settings and files.py). */
const DEFAULT_TYPES = [".pdf", ".txt", ".md", ".markdown"];
const DEFAULT_MAX_BYTES = 20 * 1024 * 1024;

export type UploadRules = { maxBytes: number; types: string[] };

/** The upload rules from /api/me (upload_max_bytes, accepted_types), or the fallbacks. */
export function uploadRules(me: { upload_max_bytes?: number | null; accepted_types?: string[] | null }): UploadRules {
  const max = me.upload_max_bytes;
  const types = Array.isArray(me.accepted_types)
    ? me.accepted_types.filter((t): t is string => typeof t === "string" && t.startsWith(".")).map((t) => t.toLowerCase())
    : [];
  return { maxBytes: typeof max === "number" && max > 0 ? max : DEFAULT_MAX_BYTES, types: types.length ? types : DEFAULT_TYPES };
}

/** "20 MB", "2.5 MB". */
export function sizeLabel(bytes: number): string {
  const mb = bytes / (1024 * 1024);
  return `${Number.isInteger(mb) ? mb : Math.round(mb * 10) / 10} MB`;
}

const TYPE_NAMES: Record<string, string> = { ".pdf": "PDF", ".txt": "TXT", ".md": "Markdown", ".markdown": "Markdown" };

/** "PDF, TXT or Markdown". */
export function typesLabel(types: readonly string[]): string {
  const names = [...new Set(types.map((t) => TYPE_NAMES[t] ?? t.slice(1).toUpperCase()))];
  return names.length <= 1 ? names.join("") : `${names.slice(0, -1).join(", ")} or ${names[names.length - 1]}`;
}

/** Why a file is refused before it is sent, or null. A name with no ending is left to the server. */
export function precheck(file: File, rules: UploadRules): string | null {
  if (file.size > rules.maxBytes) return `The file is larger than ${sizeLabel(rules.maxBytes)}.`;
  const dot = file.name.lastIndexOf(".");
  const ending = dot > 0 ? file.name.slice(dot).toLowerCase() : "";
  if (ending && !rules.types.includes(ending)) return `Only ${typesLabel(rules.types)} files can be added.`;
  return null;
}

const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

function progressOf(v: unknown): Progress | null {
  if (!v || typeof v !== "object") return null;
  const p = v as Record<string, unknown>;
  const done = num(p.pages_done);
  if (done === null) return null;
  return { pages_done: done, page_count: num(p.page_count), seconds_left: num(p.seconds_left) };
}

function docOf(r: Record<string, unknown>): Doc {
  return {
    id: r.id as string,
    title: r.title as string,
    page_count: num(r.page_count),
    status: String(r.status),
    kind: r.kind === "label" ? "label" : "upload",
    mime_type: typeof r.mime_type === "string" ? r.mime_type : undefined,
    error: typeof r.error === "string" ? r.error : null,
    section_count: num(r.section_count),
    times_cited: num(r.times_cited) ?? 0,
    progress: progressOf(r.progress),
    created_at: typeof r.created_at === "string" ? r.created_at : undefined,
  };
}

const isRow = (r: unknown): r is Record<string, unknown> =>
  !!r && typeof r === "object" && typeof (r as Doc).id === "string" && typeof (r as Doc).title === "string";

/** The list, or null when it could not be read (a poll then keeps what is shown). */
export async function fetchDocuments(): Promise<Doc[] | null> {
  try {
    const response = await fetch("/api/documents", { credentials: "same-origin", headers: JSON_HEADERS });
    if (!response.ok) return null;
    const rows: unknown = await response.json();
    if (!Array.isArray(rows)) return null;
    return rows.filter(isRow).map(docOf);
  } catch {
    return null;
  }
}

export type Section = { label: string; page: number };
export type DocDetail = Doc & { sections: Section[] | null };

/** GET /api/documents/{id}; null when it could not be read. */
export async function loadDocument(id: string, signal?: AbortSignal): Promise<DocDetail | null> {
  try {
    const response = await fetch(`/api/documents/${encodeURIComponent(id)}`, { credentials: "same-origin", headers: JSON_HEADERS, signal });
    if (!response.ok) return null;
    const row: unknown = await response.json();
    if (!isRow(row)) return null;
    const sections = Array.isArray(row.sections)
      ? row.sections
          .filter((s): s is Section => !!s && typeof s === "object" && typeof s.label === "string" && typeof s.page === "number")
          .map((s) => ({ label: s.label, page: s.page }))
      : null;
    return { ...docOf(row), sections };
  } catch {
    return null;
  }
}

/** The message the API sent ({"error": ...}), or a fallback. */
async function errorOf(response: Response, fallback: string): Promise<string> {
  try {
    const body: unknown = await response.json();
    const message = body && typeof body === "object" ? (body as { error?: unknown }).error : null;
    return typeof message === "string" && message ? message : fallback;
  } catch {
    return fallback;
  }
}

export type Done = { ok: true } | { ok: false; error: string };

/** DELETE /api/documents/{id}: deletes an own upload, or takes a shared label out of the library. */
export async function removeDocument(id: string): Promise<Done> {
  const fallback = "The document could not be removed. Try again in a moment.";
  try {
    const response = await fetch(`/api/documents/${encodeURIComponent(id)}`, { method: "DELETE", credentials: "same-origin" });
    return response.ok ? { ok: true } : { ok: false, error: await errorOf(response, fallback) };
  } catch {
    return { ok: false, error: fallback };
  }
}

export type CatalogueItem = { id: string; title: string; page_count: number | null };

export type Catalogue = { rows: CatalogueItem[]; total: number };
export type CatalogueQuery = { q: string; offset: number };

/** The catalogue as shown: the search it answers, and the labels loaded so far. */
export type CatalogueView = Catalogue & { q: string };

/**
 * The catalogue after a page arrives for search q at offset. A first page replaces what is shown; a later
 * page is added only when it answers the search already shown, so a "Show more" page for an older search
 * never replaces the list (earlier pages would be lost) or mixes two searches.
 */
export function mergeCataloguePage(cur: CatalogueView | null, q: string, offset: number, page: Catalogue): CatalogueView | null {
  if (offset === 0) return { q, rows: page.rows, total: page.total };
  if (!cur || cur.q !== q) return cur;
  const seen = new Set(cur.rows.map((r) => r.id));
  return { q, rows: [...cur.rows, ...page.rows.filter((r) => !seen.has(r.id))], total: page.total };
}

/** Labels per page of the catalogue, the API's default. */
export const CATALOGUE_PAGE = 24;

/**
 * GET /api/library/catalogue?q=&limit=&offset=: public labels not yet in the library whose title matches q,
 * ordered by title, with the total that match. null when it could not be read.
 */
export async function loadCatalogue(query: CatalogueQuery = { q: "", offset: 0 }, signal?: AbortSignal): Promise<Catalogue | null> {
  const params = new URLSearchParams({ limit: String(CATALOGUE_PAGE), offset: String(query.offset) });
  if (query.q) params.set("q", query.q);
  try {
    const response = await fetch(`/api/library/catalogue?${params.toString()}`, { credentials: "same-origin", headers: JSON_HEADERS, signal });
    if (!response.ok) return null;
    const raw: unknown = await response.json();
    const body = raw && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {};
    if (!Array.isArray(body.rows)) return null;
    const rows = body.rows.filter(isRow).map((r) => ({ id: r.id as string, title: r.title as string, page_count: num(r.page_count) }));
    const total = num(body.total);
    return { rows, total: total ?? rows.length };
  } catch {
    return null;
  }
}

/** POST /api/library/{id}: puts a public label into the library. */
export async function addFromCatalogue(id: string): Promise<Done> {
  const fallback = "The label could not be added. Try again in a moment.";
  try {
    const response = await fetch(`/api/library/${encodeURIComponent(id)}`, { method: "POST", credentials: "same-origin", headers: JSON_HEADERS });
    return response.ok ? { ok: true } : { ok: false, error: await errorOf(response, fallback) };
  } catch {
    return { ok: false, error: fallback };
  }
}

export type Uploaded = { ok: true; doc: Doc } | { ok: false; error: string };

/** POST /api/documents (multipart, field "file") with upload progress from 0 to 1. */
export function uploadFile(file: File, maxBytes: number, onProgress: (fraction: number) => void): Promise<Uploaded> {
  const fallback = "The file could not be uploaded. Check your connection and try again.";
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/documents");
    xhr.setRequestHeader("Accept", "application/json");
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) onProgress(event.loaded / event.total);
    };
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        body = null;
      }
      if (xhr.status >= 200 && xhr.status < 300 && isRow(body)) {
        resolve({ ok: true, doc: docOf(body) });
        return;
      }
      const message = body && typeof body === "object" ? (body as { error?: unknown }).error : null;
      if (typeof message === "string" && message) resolve({ ok: false, error: message });
      else if (xhr.status === 413) resolve({ ok: false, error: `The file is larger than ${sizeLabel(maxBytes)}.` });
      else resolve({ ok: false, error: fallback });
    };
    xhr.onerror = () => resolve({ ok: false, error: fallback });
    const form = new FormData();
    form.append("file", file, file.name);
    xhr.send(form);
  });
}

/** Being read: uploaded and waiting, queued in a bulk import, or processing. */
export const isReading = (doc: Doc) => doc.status === "uploaded" || doc.status === "queued" || doc.status === "processing";

/** "FDA label" for a shared label; for an upload, what the file is. */
export function kindLabel(doc: Doc): string {
  if (doc.kind === "label") return "FDA label";
  if (doc.mime_type === "text/markdown") return "Uploaded Markdown file";
  if (doc.mime_type === "text/plain") return "Uploaded text file";
  return "Uploaded PDF";
}

/** "About 20 seconds left", "About 3 minutes left". */
export function timeLeft(seconds: number): string {
  if (seconds < 60) {
    const s = Math.max(5, Math.ceil(seconds / 5) * 5);
    return `About ${s} seconds left`;
  }
  const m = Math.ceil(seconds / 60);
  return m === 1 ? "About a minute left" : `About ${m} minutes left`;
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

/** "December 3, 2026" in the person's own time zone. */
export function longDate(iso: string): string {
  const d = new Date(iso);
  return `${MONTHS[d.getMonth()]} ${d.getDate()}, ${d.getFullYear()}`;
}

/** "Added today", "Added yesterday", "Added December 3". */
export function addedLabel(iso: string | undefined, now: Date = new Date()): string {
  if (!iso) return "Added recently";
  const d = new Date(iso);
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86_400_000);
  if (diff <= 0) return "Added today";
  if (diff === 1) return "Added yesterday";
  return `Added ${MONTHS[d.getMonth()]} ${d.getDate()}`;
}

/** The short name used in "Remove Glucophage?": a label's brand name, an upload's full title. */
export function shortName(doc: Doc): string {
  if (doc.kind !== "label") return doc.title;
  return doc.title.replace(/\s*\(.*\)\s*$/, "") || doc.title;
}

// Header colours of the decorative page drawings, from the mockups (olive is the default).
const TONES = [undefined, "#3E5A6B", "#7A4E2D", "#8A8F7E"] as const;
// The catalogue's own tones, from library.html.
const CATALOGUE_TONES = ["#5B4A7A", "#2F5D50", "#8C5A2B"] as const;

/** The same tone for a document everywhere it is drawn, picked from its id. */
export function toneOf(documentId: string, docs: readonly Doc[]): string | undefined {
  const index = docs.findIndex((d) => d.id === documentId);
  if (index >= 0) return TONES[index % TONES.length];
  let hash = 0;
  for (const ch of documentId) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return TONES[hash % TONES.length];
}

export const catalogueTone = (index: number) => CATALOGUE_TONES[index % CATALOGUE_TONES.length];

export type Starter = { question: string; doc: Doc };

// Fixed starter questions per shared label. The first three are the mockup's wording.
const STARTERS: { match: RegExp; question: string }[] = [
  { match: /glucophage|metformin/i, question: "What is the starting dose of metformin?" },
  { match: /coumadin|warfarin/i, question: "Which foods change how warfarin works?" },
  { match: /lipitor|atorvastatin/i, question: "Can atorvastatin be taken with grapefruit?" },
  { match: /lisinopril|zestril|prinivil/i, question: "Can lisinopril be taken during pregnancy?" },
  { match: /sertraline|zoloft/i, question: "What should I know before stopping sertraline?" },
];

/** Starters only for labels the person can see and that are ready, at most four (two rows). */
export function startersFor(docs: readonly Doc[]): Starter[] {
  const ready = docs.filter((d) => d.status === "ready");
  const out: Starter[] = [];
  for (const starter of STARTERS) {
    const doc = ready.find((d) => starter.match.test(d.title));
    if (doc) out.push({ question: starter.question, doc });
  }
  return out.slice(0, 4);
}
