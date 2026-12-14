// Shapes of the POST /api/chat events and GET /api/documents rows (PR 6 contract).

export type Searched = { documents: number; keyword: number; meaning: number };

export type Passage = {
  number: number;
  document_id: string;
  document_title: string;
  section: string;
  page_start: number | null;
  page_end: number | null;
  excerpt: string;
  /** Full passage text, capped at 4000 characters. */
  text?: string;
  /** "2.1", "4", "Boxed warning" or the passage number. */
  chip?: string;
};

export type Suggestion = { label: string; document_id: string; document_title: string };

export type Metrics = {
  latency_ms?: number;
  input_tokens?: number;
  output_tokens?: number;
  cost_usd?: number;
};

export type Citation = { number: number };

/** The live steps of an answer (PR 7b contract section 3). Each new step means the previous one is done. */
export const STEP_KINDS = ["looking", "searching", "reading", "weighing", "writing", "summarizing"] as const;
export type StepKind = (typeof STEP_KINDS)[number];
/** passage: on a reading step, the number of the passage it reads (in the passages event). */
export type Step = { kind: StepKind; text: string; passage?: number };

/** A starter question on a greeting or help reply. */
export type ReplySuggestion = { label: string; question: string };

/** A short reply that needed no search: greeting, help or thanks. */
export type Reply = { kind: "greeting" | "help" | "ack"; text: string; suggestions: ReplySuggestion[] };

export type ClarifyOption = { document_id: string; title: string; page_count: number | null };

/** Cradle asks which document is meant instead of guessing. */
export type Clarify = { text: string; options: ClarifyOption[] };

export type Stage = "sending" | "checking" | "searching" | "reading";

export type TurnError = {
  /** limit: a 429 with no retry. failed: the answer did not finish; retry offered when retry is true. */
  kind: "limit" | "failed";
  code: string;
  title: string;
  message: string;
  retry: boolean;
};

export type Turn = {
  id: number;
  question: string;
  /** Documents the question was limited to (a suggestion asks within its own document). */
  documentIds?: string[];
  status: "running" | "answered" | "refusal" | "declined" | "safety" | "error" | "stopped" | "reply" | "clarify";
  stage: Stage;
  text: string;
  passages: Passage[];
  searched?: Searched;
  notice?: { title: string; body: string; suggestions: Suggestion[] };
  safety?: { title: string; body: string; lines: string[] };
  /** Live steps, in order. While running, the last one is the current step. */
  steps: Step[];
  reply?: Reply;
  clarify?: Clarify;
  /** "You could also ask" under an answer. */
  followups?: Suggestion[];
  /** Cited passage numbers, in the order first cited. */
  cited: number[];
  metrics?: Metrics;
  error?: TurnError;
  /** The stored assistant message (from the done event, or the saved conversation). */
  messageId?: string;
  /** The External check under this answer, when one was asked for. */
  externalCheck?: CheckState;
};

/** A source of an External check finding: an https link only, shown as its domain. */
export type CheckSource = { url: string; title: string; domain: string };
export type Verdict = "agrees" | "adds" | "differs";
export type CheckItem = { claim: string; verdict: Verdict; note: string; sources: CheckSource[] };

/** POST /api/messages/{id}/external-check and the saved conversation's external_check (PR 12 contract). */
export type ExternalCheck = {
  id: string;
  message_id: string;
  status: "done" | "error";
  items: CheckItem[];
  metrics: { latency_ms?: number; searches?: number; cost_usd?: number };
  used: number | null;
  limit: number | null;
  created_at: string;
};

/** checking: waiting for the API. limit: the daily cap was reached. error: no result, the answer is unchanged. */
export type CheckState = { status: "checking" } | { status: "done"; result: ExternalCheck } | { status: "error" } | { status: "limit" } | { status: "busy" };

/** Reading progress of a document being read (GET /api/documents, null unless uploaded or processing).
 * page_count is null for text and Markdown files, which have no pages. */
export type Progress = { pages_done: number; page_count: number | null; seconds_left: number | null };

export type Doc = {
  id: string;
  title: string;
  page_count: number | null;
  status: string;
  /** The library fields; absent in older answers and in fixtures that only need the four above. */
  kind?: "label" | "upload";
  mime_type?: string;
  error?: string | null;
  section_count?: number | null;
  times_cited?: number;
  progress?: Progress | null;
  created_at?: string;
};

export type ChatEvent = { event: string; data: Record<string, unknown> };
