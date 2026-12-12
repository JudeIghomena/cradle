// The person's documents (GET /api/documents) and what the pages derive from them.
import type { Doc } from "./chat/types";

export async function loadDocuments(): Promise<Doc[]> {
  try {
    const response = await fetch("/api/documents", { credentials: "same-origin", headers: { Accept: "application/json" } });
    if (!response.ok) return [];
    const rows: unknown = await response.json();
    if (!Array.isArray(rows)) return [];
    return rows
      .filter((r): r is Doc => !!r && typeof r === "object" && typeof r.id === "string" && typeof r.title === "string")
      .map((r) => ({ id: r.id, title: r.title, page_count: typeof r.page_count === "number" ? r.page_count : null, status: String(r.status) }));
  } catch {
    return [];
  }
}

// Header colours of the decorative page drawings, from the mockups (olive is the default).
const TONES = [undefined, "#3E5A6B", "#7A4E2D", "#8A8F7E"] as const;

/** The same tone for a document everywhere it is drawn, picked from its id. */
export function toneOf(documentId: string, docs: readonly Doc[]): string | undefined {
  const index = docs.findIndex((d) => d.id === documentId);
  if (index >= 0) return TONES[index % TONES.length];
  let hash = 0;
  for (const ch of documentId) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return TONES[hash % TONES.length];
}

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
