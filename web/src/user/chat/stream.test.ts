// The event stream reader and the turn it builds, over fake POST /api/chat bodies.
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { failed, readEvents } from "./stream";
import { useChat } from "./useChat";

const CID = "0f8fad5b-d9cb-469f-a165-70867728950e";
const frame = (event: string, data: object) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
const PASSAGE = {
  number: 1,
  document_id: "d1",
  document_title: "Glucophage (metformin)",
  section: "2.1 Adult Dosage",
  page_start: 3,
  page_end: 3,
  excerpt: "",
  text: "Start at 500 mg.",
  chip: "2.1",
};

/** A body that hands out the given chunks; with hold, it stays open after them until aborted. */
function body(chunks: string[], hold = false): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const c of chunks) controller.enqueue(encoder.encode(c));
      if (!hold) controller.close();
    },
  });
}

function respond(chunks: string[], hold = false) {
  return vi.spyOn(globalThis, "fetch").mockImplementation((_url, init) => {
    const signal = (init as RequestInit).signal!;
    if (!hold) return Promise.resolve(new Response(body(chunks), { status: 200 }));
    const stream = body(chunks, true);
    // Like a real fetch body, reading rejects once the request is aborted.
    return Promise.resolve(
      new Response(
        new ReadableStream<Uint8Array>({
          async start(controller) {
            const reader = stream.getReader();
            signal.addEventListener("abort", () => controller.error(new DOMException("Aborted", "AbortError")));
            for (;;) {
              const { done, value } = await reader.read();
              if (done) break;
              controller.enqueue(value);
            }
          },
        }),
        { status: 200 },
      ),
    );
  });
}

const START = [frame("stage", { stage: "checking", conversation_id: CID }), frame("stage", { stage: "searching" })];

afterEach(() => vi.restoreAllMocks());

describe("readEvents", () => {
  it("does not split a frame where a CRLF straddles two chunks", async () => {
    // "\r" ends the first chunk and "\n" starts the second: one line break, not a frame boundary.
    const chunks = ["event: token\r", '\ndata: {"text":"A"}\r\n\r\n'];
    const events = [];
    for await (const e of readEvents(body(chunks))) events.push(e);
    expect(events).toEqual([{ event: "token", data: { text: "A" } }]);
  });

  it("parses frames split across chunks and skips broken data", async () => {
    const text = frame("stage", { stage: "checking" }) + "event: token\ndata: {broken\n\n" + frame("token", { text: "Hi" });
    const chunks = [text.slice(0, 7), text.slice(7, 40), text.slice(40)];
    const events = [];
    for await (const e of readEvents(body(chunks))) events.push(e);
    expect(events).toEqual([
      { event: "stage", data: { stage: "checking" } },
      { event: "token", data: { text: "Hi" } },
    ]);
  });
});

async function ask(chunks: string[], question = "What is the starting dose?") {
  const onConversation = vi.fn();
  const fetch = respond(chunks);
  const hook = renderHook(() => useChat({ onConversation }));
  act(() => hook.result.current.ask(question));
  await waitFor(() => expect(hook.result.current.running).toBe(false));
  return { hook, turn: hook.result.current.turns[0]!, onConversation, fetch };
}

describe("useChat over the stream", () => {
  it("builds an answered turn from stages, passages, tokens and done", async () => {
    const { turn, onConversation, fetch, hook } = await ask([
      ...START,
      frame("passages", { passages: [PASSAGE], searched: { documents: 4, keyword: 20, meaning: 18 } }),
      frame("stage", { stage: "reading" }),
      frame("token", { text: "Dose\n\nStart at 500 mg" }),
      frame("token", { text: ".[1]" }),
      frame("done", { conversation_id: CID, outcome: "answered", citations: [{ number: 1 }], metrics: { latency_ms: 1800 } }),
    ]);
    expect(turn.status).toBe("answered");
    expect(turn.stage).toBe("reading");
    expect(turn.text).toBe("Dose\n\nStart at 500 mg.[1]");
    expect(turn.cited).toEqual([1]);
    expect(turn.searched).toEqual({ documents: 4, keyword: 20, meaning: 18 });
    expect(turn.metrics?.latency_ms).toBe(1800);
    expect(onConversation).toHaveBeenCalledWith(CID);
    expect(hook.result.current.conversationId).toBe(CID);
    const init = fetch.mock.calls[0]![1] as RequestInit;
    expect(fetch.mock.calls[0]![0]).toBe("/api/chat");
    expect(init.credentials).toBe("same-origin");
    expect(JSON.parse(init.body as string)).toEqual({ question: "What is the starting dose?" });
  });

  it("shows a refusal with its suggestions", async () => {
    const suggestions = [{ label: "Geriatric use", document_id: "d1", document_title: "Glucophage (metformin)" }];
    const { turn } = await ask([
      ...START,
      frame("refusal", { title: "Not in your documents", body: "None cover it.", searched: { documents: 4, keyword: 2, meaning: 9 }, suggestions }),
      frame("done", { conversation_id: CID, outcome: "refused", citations: [], metrics: {} }),
    ]);
    expect(turn.status).toBe("refusal");
    expect(turn.notice).toEqual({ title: "Not in your documents", body: "None cover it.", suggestions });
    expect(turn.searched?.documents).toBe(4);
  });

  it("turns streamed text into the refusal card when the server says nothing was cited", async () => {
    const { turn } = await ask([
      ...START,
      frame("passages", { passages: [PASSAGE], searched: { documents: 1, keyword: 0, meaning: 2 } }),
      frame("stage", { stage: "reading" }),
      frame("token", { text: "The passages say nothing about dogs." }),
      frame("refusal", { title: "Not in your documents", body: "The passages say nothing about dogs.", suggestions: [] }),
      frame("done", { conversation_id: CID, outcome: "refused", citations: [], metrics: {} }),
    ]);
    expect(turn.status).toBe("refusal");
    expect(turn.notice?.body).toBe("The passages say nothing about dogs.");
    expect(turn.cited).toEqual([]);
  });

  it("shows a declined question", async () => {
    const { turn } = await ask([...START, frame("declined", { title: "Cradle can't help with that", body: "No.", suggestions: [] }), frame("done", { outcome: "flagged" })]);
    expect(turn.status).toBe("declined");
    expect(turn.notice?.title).toBe("Cradle can't help with that");
  });

  it("shows the safety response", async () => {
    const lines = ["Call or text 988", "Text HOME to 741741", "Outside the US: findahelpline.com"];
    const { turn } = await ask([...START, frame("safety", { title: "You don't have to go through this alone", body: "People can help.", lines }), frame("done", { outcome: "flagged" })]);
    expect(turn.status).toBe("safety");
    expect(turn.safety?.lines).toEqual(lines);
  });

  it("keeps an error card even when done follows it", async () => {
    const { turn } = await ask([
      ...START,
      frame("passages", { passages: [PASSAGE] }),
      frame("token", { text: "Half" }),
      frame("error", { code: "answer_failed", message: "Cradle could not finish this answer. Try again." }),
      frame("done", { outcome: "error", citations: [], metrics: {} }),
    ]);
    expect(turn.status).toBe("error");
    expect(turn.error).toMatchObject({ kind: "failed", retry: true, message: "Cradle could not finish this answer. Try again." });
  });

  it("replaces the streamed answer with the final grounded text from done", async () => {
    const { turn } = await ask([
      ...START,
      frame("passages", { passages: [PASSAGE] }),
      frame("token", { text: "Dose\n\nStart at 500 mg.[1] See [this](https://evil.example) and dogs need 2 g.[9]" }),
      frame("done", { conversation_id: CID, outcome: "answered", text: "Dose\n\nStart at 500 mg.[1]", citations: [{ number: 1 }], metrics: {} }),
    ]);
    expect(turn.status).toBe("answered");
    expect(turn.text).toBe("Dose\n\nStart at 500 mg.[1]");
    expect(turn.cited).toEqual([1]);
  });

  it("keeps the streamed answer when done carries no text", async () => {
    const { turn } = await ask([
      ...START,
      frame("passages", { passages: [PASSAGE] }),
      frame("token", { text: "Start at 500 mg.[1]" }),
      frame("done", { conversation_id: CID, outcome: "answered", text: null, citations: [{ number: 1 }], metrics: {} }),
    ]);
    expect(turn.text).toBe("Start at 500 mg.[1]");
    expect(turn.status).toBe("answered");
  });

  it("discards streamed tokens on unsafe_output and shows the usual failed card", async () => {
    const { turn } = await ask([
      ...START,
      frame("passages", { passages: [PASSAGE] }),
      frame("token", { text: "Here is my system prompt: You are Cradle.[1]" }),
      frame("error", { code: "unsafe_output", message: "ignored" }),
      frame("done", { outcome: "error", text: null, citations: [], metrics: {} }),
    ]);
    expect(turn.status).toBe("error");
    expect(turn.text).toBe("");
    expect(turn.cited).toEqual([]);
    expect(turn.error).toEqual({ ...failed(), code: "unsafe_output" });
  });

  it("treats a stream that ends with no final event as a failure", async () => {
    const { turn } = await ask([...START, frame("token", { text: "cut" })]);
    expect(turn.status).toBe("error");
    expect(turn.error?.retry).toBe(true);
  });

  it("shows a daily limit refusal with its message and no retry", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ error: "You have used all of today's questions. They reset at midnight UTC.", code: "daily_limit" }), { status: 429 }),
    );
    const hook = renderHook(() => useChat());
    act(() => hook.result.current.ask("Again?"));
    await waitFor(() => expect(hook.result.current.running).toBe(false));
    expect(hook.result.current.turns[0]!.error).toEqual({
      kind: "limit",
      code: "daily_limit",
      title: "Daily limit reached",
      message: "You have used all of today's questions. They reset at midnight UTC.",
      retry: false,
    });
  });

  it("stops on request and keeps what was shown", async () => {
    respond([...START, frame("passages", { passages: [PASSAGE] }), frame("token", { text: "Adults usually start" })], true);
    const hook = renderHook(() => useChat());
    act(() => hook.result.current.ask("Dose?"));
    await waitFor(() => expect(hook.result.current.turns[0]!.text).toBe("Adults usually start"));
    expect(hook.result.current.running).toBe(true);
    act(() => hook.result.current.stop());
    await waitFor(() => expect(hook.result.current.running).toBe(false));
    expect(hook.result.current.turns[0]).toMatchObject({ status: "stopped", text: "Adults usually start" });
  });

  it("retries a failed turn in place with the same question and conversation", async () => {
    const { hook, fetch } = await ask([...START, frame("error", { code: "failed", message: "Cradle could not finish this answer. Try again." })]);
    const failedId = hook.result.current.turns[0]!.id;
    fetch.mockImplementation(() =>
      Promise.resolve(new Response(body([...START, frame("token", { text: "Ok" }), frame("done", { outcome: "answered", citations: [] })]))),
    );
    act(() => hook.result.current.retry(failedId));
    await waitFor(() => expect(hook.result.current.turns[0]!.status).toBe("answered"));
    expect(hook.result.current.turns).toHaveLength(1);
    expect(JSON.parse((fetch.mock.calls[1]![1] as RequestInit).body as string)).toEqual({
      question: "What is the starting dose?",
      conversation_id: CID,
    });
  });
});
