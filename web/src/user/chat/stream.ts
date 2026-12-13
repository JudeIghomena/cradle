// POST /api/chat and its server sent events. fetch with a streaming reader (EventSource cannot POST).
import { citedNumbers } from "./answer";
import { type ChatEvent, type ClarifyOption, type Metrics, type Passage, type Reply, type ReplySuggestion, STEP_KINDS, type Searched, type Step, type Suggestion, type Turn, type TurnError } from "./types";

export const FAILED_TITLE = "That answer did not finish";
const FAILED_MESSAGE = "Cradle could not finish this answer. Try again.";
const DAILY_TITLE = "Daily limit reached";

/** Frames of an event stream body: "event: x" and "data: {...}" lines, a blank line between frames. */
export async function* readEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<ChatEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  const parse = (frame: string): ChatEvent | null => {
    let event = "message";
    const data: string[] = [];
    for (const line of frame.split("\n")) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
    }
    if (!data.length) return null;
    try {
      const value: unknown = JSON.parse(data.join("\n"));
      return value && typeof value === "object" ? { event, data: value as Record<string, unknown> } : null;
    } catch {
      return null;
    }
  };
  try {
    for (;;) {
      const { done, value } = await reader.read();
      // Line endings are normalised on the joined buffer: a "\r" ending one chunk may pair with a "\n"
      // starting the next, so a trailing "\r" waits for the next chunk (or the end) before it counts.
      buffer = (buffer + decoder.decode(value, { stream: !done })).replace(/\r\n/g, "\n").replace(done ? /\r/g : /\r(?!$)/g, "\n");
      let cut: number;
      while ((cut = buffer.indexOf("\n\n")) !== -1) {
        const frame = parse(buffer.slice(0, cut));
        buffer = buffer.slice(cut + 2);
        if (frame) yield frame;
      }
      if (done) break;
    }
    const tail = buffer.trim() ? parse(buffer) : null;
    if (tail) yield tail;
  } finally {
    reader.releaseLock();
  }
}

const str = (v: unknown): string => (typeof v === "string" ? v : "");
const arr = <T>(v: unknown): T[] => (Array.isArray(v) ? (v as T[]) : []);
const obj = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);

/** A step from the server, or null when its kind is not one of the fixed six (the kind picks a face and an icon). */
export function stepOf(raw: unknown): Step | null {
  if (!obj(raw)) return null;
  const kind = STEP_KINDS.find((k) => k === raw.kind);
  const text = str(raw.text).trim();
  if (!kind || !text) return null;
  const passage = raw.passage;
  return kind === "reading" && typeof passage === "number" && Number.isInteger(passage) && passage > 0 ? { kind, text, passage } : { kind, text };
}

export function stepsOf(raw: unknown): Step[] {
  return arr<unknown>(raw).map(stepOf).filter((s): s is Step => s !== null);
}

export function replySuggestionsOf(raw: unknown): ReplySuggestion[] {
  return arr<unknown>(raw)
    .filter(obj)
    .map((s) => ({ label: str(s.label), question: str(s.question).trim() }))
    .filter((s) => s.question)
    .slice(0, 4);
}

export function clarifyOptionsOf(raw: unknown): ClarifyOption[] {
  return arr<unknown>(raw)
    .filter(obj)
    .filter((o) => typeof o.document_id === "string" && o.document_id)
    .map((o) => ({ document_id: o.document_id as string, title: str(o.title), page_count: typeof o.page_count === "number" ? o.page_count : null }))
    .slice(0, 6);
}

export function replyKindOf(raw: unknown): Reply["kind"] {
  return raw === "help" || raw === "ack" ? raw : "greeting";
}

/** The turn after one event. A done event never overwrites a card or error already shown. */
export function applyEvent(turn: Turn, { event, data }: ChatEvent): Turn {
  switch (event) {
    case "stage": {
      const stage = data.stage;
      return stage === "checking" || stage === "searching" || stage === "reading" ? { ...turn, stage } : turn;
    }
    case "passages":
      return { ...turn, passages: arr<Passage>(data.passages), searched: (data.searched as Searched) ?? turn.searched };
    case "step": {
      const step = stepOf(data);
      return step && turn.status === "running" ? { ...turn, steps: [...turn.steps, step] } : turn;
    }
    case "reply":
      return turn.status === "running"
        ? { ...turn, status: "reply", reply: { kind: replyKindOf(data.kind), text: str(data.text), suggestions: replySuggestionsOf(data.suggestions) } }
        : turn;
    case "clarify":
      return turn.status === "running"
        ? { ...turn, status: "clarify", clarify: { text: str(data.text), options: clarifyOptionsOf(data.options) } }
        : turn;
    case "followups":
      return { ...turn, followups: arr<unknown>(data.suggestions).filter(suggestion).slice(0, 2) };
    case "token":
      return turn.status === "running" ? { ...turn, text: turn.text + str(data.text) } : turn;
    case "refusal":
    case "declined":
      return {
        ...turn,
        status: event,
        searched: (data.searched as Searched) ?? turn.searched,
        notice: { title: str(data.title), body: str(data.body), suggestions: arr<Suggestion>(data.suggestions) },
      };
    case "safety":
      return {
        ...turn,
        status: "safety",
        safety: { title: str(data.title), body: str(data.body), lines: arr<string>(data.lines).map(str) },
      };
    case "error":
      // unsafe_output: the answer that streamed failed the server's final check, so none of it is kept.
      if (data.code === "unsafe_output") return { ...turn, text: "", cited: [], status: "error", error: { ...failed(), code: "unsafe_output" } };
      return {
        ...turn,
        status: "error",
        error: { kind: "failed", code: str(data.code), title: FAILED_TITLE, message: str(data.message) || FAILED_MESSAGE, retry: true },
      };
    case "done": {
      // The stored message an External check asks about, when the done event names it.
      const saved = typeof data.message_id === "string" && data.message_id ? { messageId: data.message_id } : {};
      return { ...afterDone(turn, data), ...saved };
    }
    default:
      return turn;
  }
}

/** The turn after a done event. A done event never overwrites a card or error already shown. */
function afterDone(turn: Turn, data: Record<string, unknown>): Turn {
  const metrics = (data.metrics as Metrics) ?? turn.metrics;
  if (turn.status !== "running") return { ...turn, metrics };
  if (data.outcome !== "answered") return { ...turn, metrics, status: "error", error: failed() };
  // The final grounded answer can be shorter than what streamed (uncited points, links and markup
  // removed): when the done event carries it, it replaces the streamed text.
  const text = typeof data.text === "string" && data.text ? data.text : turn.text;
  const fromDone = arr<{ number?: unknown }>(data.citations)
    .map((c) => Number(c.number))
    .filter((n) => turn.passages.some((p) => p.number === n));
  const cited = citedNumbers(text, turn.passages);
  for (const n of fromDone) if (!cited.includes(n)) cited.push(n);
  return { ...turn, text, metrics, status: "answered", cited };
}

function suggestion(s: unknown): s is Suggestion {
  return obj(s) && typeof s.label === "string" && !!s.label && typeof s.document_id === "string" && typeof s.document_title === "string";
}

export function failed(message = FAILED_MESSAGE): TurnError {
  return { kind: "failed", code: "failed", title: FAILED_TITLE, message, retry: true };
}

/** The error card for a refusal that came back before the stream opened (JSON {error, code}). */
export function refused(status: number, body: { error?: unknown; code?: unknown }): TurnError {
  const code = str(body.code);
  const message = str(body.error) || FAILED_MESSAGE;
  if (status === 429) return { kind: "limit", code, title: code === "daily_limit" ? DAILY_TITLE : message, message, retry: false };
  return { kind: "failed", code, title: FAILED_TITLE, message, retry: status >= 500 };
}

export type Ask = { question: string; conversationId: string | null; documentIds?: string[] };

/**
 * Sends one question and feeds every event to onEvent. Resolves to the error card to show when the request
 * was refused or the stream ended with no final event, else null. An abort rejects with the AbortError.
 */
export async function postChat(
  { question, conversationId, documentIds }: Ask,
  signal: AbortSignal,
  onEvent: (event: ChatEvent) => void,
): Promise<TurnError | null> {
  let response: Response;
  try {
    response = await fetch("/api/chat", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify({
        question,
        ...(conversationId ? { conversation_id: conversationId } : {}),
        ...(documentIds?.length ? { document_ids: documentIds } : {}),
      }),
      signal,
    });
  } catch (error) {
    if (signal.aborted) throw error;
    return failed();
  }
  if (!response.ok || !response.body) {
    let body: { error?: unknown; code?: unknown } = {};
    try {
      body = (await response.json()) as typeof body;
    } catch {
      body = {};
    }
    return refused(response.status, body);
  }
  let finished = false;
  try {
    for await (const event of readEvents(response.body)) {
      if (event.event === "done" || event.event === "error") finished = true;
      onEvent(event);
    }
  } catch (error) {
    if (signal.aborted) throw error;
    return failed();
  }
  return finished ? null : failed();
}
