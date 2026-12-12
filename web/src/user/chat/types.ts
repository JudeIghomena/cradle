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
  status: "running" | "answered" | "refusal" | "declined" | "safety" | "error" | "stopped";
  stage: Stage;
  text: string;
  passages: Passage[];
  searched?: Searched;
  notice?: { title: string; body: string; suggestions: Suggestion[] };
  safety?: { title: string; body: string; lines: string[] };
  /** Cited passage numbers, in the order first cited. */
  cited: number[];
  metrics?: Metrics;
  error?: TurnError;
};

export type Doc = {
  id: string;
  title: string;
  page_count: number | null;
  status: string;
};

export type ChatEvent = { event: string; data: Record<string, unknown> };
