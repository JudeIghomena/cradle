// Conversational answers (PR 7b): live steps, panda faces, replies, clarifying question and follow-ups,
// over fake POST /api/chat bodies that the test feeds one frame at a time.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { listConversations, turnsFrom } from "../history";
import { pandaSvg } from "../../shared/ui/assets";
import { applyEvent } from "./stream";
import { TurnView } from "./Thread";
import { WorkPanel } from "./WorkPanel";
import type { Turn } from "./types";

const CID = "0f8fad5b-d9cb-469f-a165-70867728950e";
const ME = {
  id: "1",
  name: "Ada Obi",
  email: "ada.obi@example.com",
  kind: "user",
  session_expires_at: "2026-12-12T15:42:00Z",
  questions_left_today: 18,
  daily_question_limit: 50,
};
const doc = (id: string, title: string, page_count = 38) => ({ id, title, page_count, status: "ready", filename: "x.pdf" });
const DOCS = [doc("d1", "Glucophage (metformin)"), doc("d2", "Coumadin (warfarin)", 42)];
const passage = (number: number, section: string, page: number, text: string) => ({
  number,
  document_id: "d2",
  document_title: "Coumadin (warfarin)",
  section,
  page_start: page,
  page_end: page,
  excerpt: "",
  text,
  chip: section.split(" ")[0],
});
const PASSAGES = [
  passage(1, "7.1 Drug and food interactions", 18, "Vitamin K reduces the effect of warfarin."),
  passage(2, "2.2 Target INR ranges", 4, "For most uses, the target INR is 2.0 to 3.0."),
];
const STEPS = [
  { kind: "looking", text: "Looking for how vitamin K affects INR on warfarin" },
  { kind: "searching", text: "Searching your Coumadin (warfarin) label, 9 matches" },
  { kind: "reading", text: "Reading 7.1 Drug and food interactions, page 18, for vitamin K" },
  { kind: "reading", text: "Reading 2.2 Target INR ranges, page 4, for vitamin K" },
  { kind: "weighing", text: "Weighing what both sections say about diet changes" },
  { kind: "writing", text: "Writing the answer" },
];
const ANSWER = "How vitamin K changes the INR\n\nKeep vitamin K steady.[1]\n\n- The target INR is 2.0 to 3.0.[2]";
const frame = (event: string, data: object) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
const start = frame("stage", { stage: "checking", conversation_id: CID });
const done = (outcome: string, extra: object = {}) => frame("done", { conversation_id: CID, outcome, citations: [], ...extra });

/** Lets the stream reader and React take the frames just written (promise turns only, no clock). */
async function settle() {
  for (let i = 0; i < 20; i++) await Promise.resolve();
}

/** A chat body the test writes to frame by frame, then closes. */
function live() {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({ start: (c) => void (controller = c) });
  const encoder = new TextEncoder();
  return {
    response: () => new Response(stream, { status: 200 }),
    push: async (...frames: string[]) => {
      await act(async () => {
        for (const f of frames) controller.enqueue(encoder.encode(f));
        await settle();
      });
    },
    close: async () => {
      await act(async () => {
        controller.close();
        await settle();
      });
    },
  };
}

function serve(chat: () => Response) {
  return vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
    const url = String(input);
    if (url === "/api/me") return Promise.resolve(new Response(JSON.stringify(ME)));
    if (url === "/api/documents") return Promise.resolve(new Response(JSON.stringify(DOCS)));
    if (url === "/api/chat") return Promise.resolve(chat());
    return Promise.resolve(new Response("{}", { status: 404 }));
  });
}

const chatBodies = (fetch: ReturnType<typeof serve>) =>
  fetch.mock.calls.filter(([url]) => url === "/api/chat").map(([, init]) => JSON.parse((init as RequestInit).body as string) as Record<string, unknown>);

async function ask(question = "What is the starting dose of metformin?") {
  render(<App />);
  fireEvent.click(await screen.findByText(question));
}

const headMood = () => document.querySelector(".working .work-head .panda")?.getAttribute("class");
const panel = () => screen.getByRole("complementary", { name: "How Cradle answered" });

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
  document.body.className = "";
});

const blank = (over: Partial<Turn> = {}): Turn => ({ id: 1, question: "q", status: "running", stage: "checking", text: "", passages: [], steps: [], cited: [], ...over });

describe("stream events", () => {
  it("adds each step in order, and drops a step whose kind is not one of the six", () => {
    let turn = blank();
    turn = applyEvent(turn, { event: "step", data: { id: 1, kind: "looking", text: "Looking for the dose" } });
    turn = applyEvent(turn, { event: "step", data: { id: 2, kind: "panda-x\" onload=\"x", text: "Bad kind" } });
    turn = applyEvent(turn, { event: "step", data: { id: 3, kind: "searching", text: "" } });
    turn = applyEvent(turn, { event: "step", data: { id: 4, kind: "searching", text: "Searching 2 documents, 5 matches" } });
    expect(turn.steps).toEqual([
      { kind: "looking", text: "Looking for the dose" },
      { kind: "searching", text: "Searching 2 documents, 5 matches" },
    ]);
  });

  it("a reply or clarify sets the turn's card, and the done that follows keeps it", () => {
    const suggestions = [{ label: "Glucophage (metformin)", question: "What is the starting dose of metformin?" }, { label: "x" }];
    let reply = applyEvent(blank(), { event: "reply", data: { kind: "greeting", text: "Hi Ada.", suggestions } });
    reply = applyEvent(reply, { event: "done", data: { outcome: "reply", metrics: {} } });
    expect(reply.status).toBe("reply");
    expect(reply.reply).toEqual({ kind: "greeting", text: "Hi Ada.", suggestions: [suggestions[0]] });

    const options = [{ document_id: "d1", title: "Glucophage (metformin)", page_count: 38 }, { title: "no id" }];
    let clarify = applyEvent(blank(), { event: "clarify", data: { text: "Which label do you mean?", options } });
    clarify = applyEvent(clarify, { event: "done", data: { outcome: "clarify" } });
    expect(clarify.status).toBe("clarify");
    expect(clarify.clarify).toEqual({ text: "Which label do you mean?", options: [options[0]] });
  });

  it("keeps at most two follow-ups with a label, document id and title", () => {
    const s = (label: string) => ({ label, document_id: "d2", document_title: "Coumadin (warfarin)" });
    const turn = applyEvent(blank(), { event: "followups", data: { suggestions: [{ label: 3 }, s("Monitoring"), s("Other medicines"), s("Third")] } });
    expect(turn.followups?.map((f) => f.label)).toEqual(["Monitoring", "Other medicines"]);
  });
});

describe("live steps", () => {
  it("lists the steps in order with done ticks and one current line, and the panda follows the current step", async () => {
    const body = live();
    serve(body.response);
    await ask();
    await body.push(start);
    // Before the first step the working card is unchanged.
    expect(screen.getByText("Checking your question")).toBeTruthy();
    expect(headMood()).toContain("panda-working");

    const moods = ["panda-thinking", "panda-searching", "panda-working", "panda-working", "panda-thinking", "panda-writing"];
    const heads = ["Working out what you need", "Searching your documents", "Reading your documents", "Reading your documents", "Thinking it through", "Writing the answer"];
    for (const [i, step] of STEPS.entries()) {
      if (step.kind === "reading" && i === 2) await body.push(frame("passages", { passages: PASSAGES, searched: { documents: 2, keyword: 9, meaning: 9 } }));
      await body.push(frame("step", { id: i + 1, ...step }));
      const lines = [...document.querySelectorAll(".working .live li")];
      expect(lines.map((li) => li.querySelector(".txt")?.textContent)).toEqual(STEPS.slice(0, i + 1).map((s) => s.text));
      expect(lines.map((li) => li.className)).toEqual([...Array(i).fill("done"), "now"]);
      expect(headMood()).toContain(moods[i]);
      expect(document.querySelector(".working .work-head .h3")?.textContent).toBe(heads[i]);
    }
    expect(document.querySelector(".working .work-head .small")?.textContent).toBe("From 2 sections of Coumadin (warfarin)");

    // The work panel mirrors the steps, and its page follows the section being read.
    const rows = [...panel().querySelectorAll(".steps li")];
    expect(rows.map((r) => r.className)).toEqual(["done", "done", "done", "done", "done", "done", "now"]);
    expect(within(panel()).getByText("Reading 7.1 Drug and food interactions")).toBeTruthy();
    expect(within(panel()).getByText("Coumadin (warfarin), page 18")).toBeTruthy();
    expect(within(panel()).getByText("Keyword and meaning search across 2 documents")).toBeTruthy();
    expect(within(panel()).getByText("Streaming now")).toBeTruthy();
    expect(within(panel()).getByText("Section 2.2 Target INR ranges")).toBeTruthy();
    expect(within(panel()).getByText("Passage 2 of 2")).toBeTruthy();

    await body.push(frame("token", { text: ANSWER }));
    await body.push(frame("followups", { suggestions: [{ label: "Monitoring", document_id: "d2", document_title: "Coumadin (warfarin)" }] }));
    await body.push(done("answered", { citations: [{ number: 1 }, { number: 2 }], metrics: { latency_ms: 3400, input_tokens: 2000, output_tokens: 140, cost_usd: 0.01 } }));
    await body.close();

    // After the answer: a pleased face, every step done, and the metrics on the writing line.
    expect(await screen.findByRole("heading", { level: 2, name: "How vitamin K changes the INR" })).toBeTruthy();
    expect(document.querySelector(".who .panda")?.getAttribute("class")).toContain("panda-pleased");
    expect([...panel().querySelectorAll(".steps li")].every((r) => r.className === "done")).toBe(true);
    expect(within(panel()).getByText("3.4 s, 2,140 tokens, $0.010")).toBeTruthy();
    expect(within(panel()).getByText("Section 7.1 Drug and food interactions")).toBeTruthy();
  });

  it("matches the contract mapping for every step kind", async () => {
    const body = live();
    serve(body.response);
    await ask();
    await body.push(start);
    const expected = { looking: "thinking", searching: "searching", reading: "working", weighing: "thinking", summarizing: "thinking", writing: "writing" };
    for (const [kind, mood] of Object.entries(expected)) {
      await body.push(frame("step", { kind, text: `Step ${kind}` }));
      expect(headMood()).toBe(`panda panda-${mood}`);
    }
    // A summary writes "Writing the summary".
    expect(document.querySelector(".working .work-head .h3")?.textContent).toBe("Writing the summary");
  });

  it("counts the sections a summary read, not just the ones it cited", async () => {
    const body = live();
    serve(body.response);
    await ask();
    await body.push(start, frame("passages", { passages: PASSAGES, searched: { documents: 1, keyword: 0, meaning: 0 } }));
    for (const [i, text] of ["Reading 1 Indications, page 2", "Reading 2.2 Target INR ranges, page 4", "Reading 7.1 Drug and food interactions, page 18"].entries())
      await body.push(frame("step", { kind: "reading", text, passage: i + 1 }));
    await body.push(frame("step", { kind: "summarizing", text: "Pulling the key points together" }), frame("step", { kind: "writing", text: "Writing the summary" }));
    await body.push(frame("token", { text: ANSWER }));
    await body.push(done("answered", { citations: [{ number: 1 }, { number: 2 }] }));
    await body.close();
    expect(await screen.findByText(/summarized 3 sections/)).toBeTruthy();
  });

  it("renders step text as text, never as markup", async () => {
    const body = live();
    serve(body.response);
    await ask();
    const evil = '<img src=x onerror="alert(1)">';
    await body.push(start, frame("step", { kind: "looking", text: `Looking for ${evil}` }));
    expect(screen.getAllByText(`Looking for ${evil}`).length).toBe(2); // working card and panel
    expect(document.querySelector(".live img, .steps img")).toBeNull();
  });
});

describe("replies", () => {
  it("a greeting shows the hello face and its starters, which ask their question", async () => {
    const suggestions = [{ label: "Coumadin (warfarin)", question: "Which foods change how warfarin works?" }];
    let calls = 0;
    const fetch = serve(() => {
      calls += 1;
      if (calls === 1) return new Response(start + frame("reply", { kind: "greeting", text: "Hi Ada, try one of these:", suggestions }) + done("reply"));
      return new Response(start);
    });
    await ask();
    const card = (await screen.findByText("Hi Ada, try one of these:")).closest(".notice")!;
    expect(card.querySelector(".panda")?.getAttribute("class")).toContain("panda-hello");
    expect(card.querySelector(".suggest.four")).toBeTruthy();
    fireEvent.click(within(card as HTMLElement).getByRole("button", { name: "Which foods change how warfarin works?" }));
    await waitFor(() => expect(chatBodies(fetch)).toHaveLength(2));
    expect(chatBodies(fetch)[1]).toEqual({ question: "Which foods change how warfarin works?", conversation_id: CID });
  });

  it("thanks gets one line with the pleased face, and no error card", async () => {
    serve(() => new Response(start + frame("reply", { kind: "ack", text: "You're welcome, Ada." }) + done("reply")));
    await ask();
    const card = (await screen.findByText("You're welcome, Ada.")).closest(".notice")!;
    expect(card.className).toContain("brief");
    expect(card.querySelector(".panda")?.getAttribute("class")).toContain("panda-pleased");
    expect(screen.queryByText("That answer did not finish")).toBeNull();
  });

  it("a clarify option asks the same question again within that document", async () => {
    const options = [
      { document_id: "d1", title: "Glucophage (metformin)", page_count: 38 },
      { document_id: "d2", title: "Coumadin (warfarin)", page_count: 42 },
    ];
    let calls = 0;
    const fetch = serve(() => {
      calls += 1;
      if (calls === 1) return new Response(start + frame("clarify", { text: "Which label do you mean?", options }) + done("clarify"));
      return new Response(start);
    });
    await ask();
    const card = (await screen.findByRole("heading", { name: "Which label do you mean?" })).closest(".notice") as HTMLElement;
    expect(card.querySelector(".panda")?.getAttribute("class")).toContain("panda-thinking");
    expect(within(card).getByText("42 pages")).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: /Coumadin \(warfarin\)/ }));
    await waitFor(() => expect(chatBodies(fetch)).toHaveLength(2));
    expect(chatBodies(fetch)[1]).toEqual({ question: "What is the starting dose of metformin?", conversation_id: CID, document_ids: ["d2"] });
  });

  it("a follow-up chip asks about its section within its own document", async () => {
    const followups = [{ label: "Monitoring", document_id: "d2", document_title: "Coumadin (warfarin)" }];
    let calls = 0;
    const fetch = serve(() => {
      calls += 1;
      if (calls === 1) {
        return new Response(
          start + frame("passages", { passages: PASSAGES }) + frame("token", { text: ANSWER }) + frame("followups", { suggestions: followups }) + done("answered", { citations: [{ number: 1 }] }),
        );
      }
      return new Response(start);
    });
    await ask();
    expect(await screen.findByText("You could also ask")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Monitoring Coumadin (warfarin)" }));
    await waitFor(() => expect(chatBodies(fetch)).toHaveLength(2));
    expect(chatBodies(fetch)[1]).toEqual({ question: "What does Coumadin (warfarin) say about Monitoring?", conversation_id: CID, document_ids: ["d2"] });
  });

  it("refusal keeps the unsure face, and the safety card shows the caring face", async () => {
    let calls = 0;
    serve(() => {
      calls += 1;
      if (calls === 1) return new Response(start + frame("refusal", { title: "Not in your documents", body: "None cover it.", suggestions: [] }) + done("refused"));
      return new Response(start + frame("safety", { title: "You don't have to go through this alone", body: "People are ready to listen.", lines: [] }) + done("flagged"));
    });
    await ask();
    const notice = (await screen.findByText("Not in your documents", { selector: ".notice h3" })).closest(".notice")!;
    expect(notice.querySelector(".panda")?.getAttribute("class")).toContain("panda-unsure");
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "help" } });
    fireEvent.submit(screen.getByLabelText("Your question").closest("form")!);
    const safety = await screen.findByRole("alert");
    expect(safety.querySelector(".head .panda")?.getAttribute("class")).toContain("panda-caring");
  });
});

describe("reopened conversations", () => {
  const saved = turnsFrom([
    { role: "user", content: "hi" },
    { role: "assistant", content: "Hi Ada, ask me about your documents.", outcome: "reply", metrics: { kind: "greeting" } },
    { role: "user", content: "thanks" },
    { role: "assistant", content: "You're welcome.", outcome: "reply", metrics: { kind: "ack" } },
    { role: "user", content: "What's the dose?" },
    {
      role: "assistant",
      content: "Which label do you mean?",
      outcome: "clarify",
      metrics: { options: [{ document_id: "d1", title: "Glucophage (metformin)", page_count: 38 }] },
    },
    { role: "user", content: "Vitamin K?" },
    {
      role: "assistant",
      content: ANSWER,
      outcome: "answered",
      citations: [{ number: 1 }],
      metrics: { latency_ms: 3400, steps: [...STEPS, { kind: "dancing", text: "Bad" }] },
    },
  ]);

  it("maps reply and clarify outcomes and the stored steps", () => {
    expect(saved.map((t) => t.status)).toEqual(["reply", "reply", "clarify", "answered"]);
    expect(saved[0]!.reply).toEqual({ kind: "greeting", text: "Hi Ada, ask me about your documents.", suggestions: [] });
    expect(saved[1]!.reply?.kind).toBe("ack");
    expect(saved[2]!.clarify).toEqual({ text: "Which label do you mean?", options: [{ document_id: "d1", title: "Glucophage (metformin)", page_count: 38 }] });
    expect(saved[3]!.steps).toEqual(STEPS);
  });

  it("shows the stored steps in the work panel, all done, with the metrics on the writing line", () => {
    render(<WorkPanel turn={{ ...saved[3]!, id: 9 }} docs={DOCS} selected={null} onSelect={() => {}} onHide={() => {}} collapsed={false} />);
    const rows = [...panel().querySelectorAll(".steps li")];
    expect(rows.map((r) => r.className)).toEqual(Array(7).fill("done"));
    expect(rows[1]!.textContent).toBe("Looking for how vitamin K affects INR on warfarin");
    // Passage 1 is gone from this reopened answer's passages (nothing shared), so the step keeps its own text.
    expect(rows[3]!.textContent).toBe("Reading 7.1 Drug and food interactions, page 18, for vitamin K");
    expect(rows[6]!.textContent).toBe("Writing the answer3.4 s, 0 tokens, $0.000");
  });

  it("picks a reading step's passage by its number when a middle step was dropped on reopen", () => {
    const shared = PASSAGES.map((p, i) => ({ ...p, message_id: "m1", chunk_id: `k${i + 1}`, number: i === 0 ? 1 : 3 }));
    const [turn] = turnsFrom(
      [
        { role: "user", content: "Vitamin K?" },
        {
          id: "m1",
          role: "assistant",
          content: "Title\n\nKeep it steady.[1] Target 2.0 to 3.0.[3]",
          outcome: "answered",
          citations: [{ number: 1 }, { number: 3 }],
          // The step reading passage 2 (a document no longer visible) was removed by the server.
          metrics: {
            steps: [
              { kind: "reading", text: "Reading 7.1 Drug and food interactions, page 18", passage: 1 },
              { kind: "reading", text: "Reading 2.2 Target INR ranges, page 4", passage: 3 },
              { kind: "writing", text: "Writing the answer" },
            ],
          },
        },
      ],
      shared,
    );
    expect(turn!.steps[1]).toEqual({ kind: "reading", text: "Reading 2.2 Target INR ranges, page 4", passage: 3 });
    render(<WorkPanel turn={{ ...turn!, id: 9 }} docs={DOCS} selected={null} onSelect={() => {}} onHide={() => {}} collapsed={false} />);
    const rows = [...panel().querySelectorAll(".steps li")].map((r) => r.textContent);
    expect(rows[2]).toBe("Reading 2.2 Target INR rangesCoumadin (warfarin), page 4");
  });

  it("uses the passage a live step names, and ignores it on other kinds", () => {
    let turn = blank({ passages: PASSAGES.map((p) => ({ ...p, document_id: "d2" })) });
    turn = applyEvent(turn, { event: "step", data: { kind: "reading", text: "Reading 2.2", passage: 2 } });
    turn = applyEvent(turn, { event: "step", data: { kind: "writing", text: "Writing the answer", passage: 1 } });
    expect(turn.steps).toEqual([{ kind: "reading", text: "Reading 2.2", passage: 2 }, { kind: "writing", text: "Writing the answer" }]);
  });

  it("renders the reply and clarify cards, and a clarify option still asks", () => {
    const onAsk = vi.fn();
    const props = { docs: DOCS, selected: null, onSelect: () => {}, onAsk, busy: false, onRetry: () => {}, onFollowUp: () => {} };
    render(
      <>
        {saved.slice(0, 3).map((t, i) => (
          <TurnView key={i} {...props} turn={{ ...t, id: i + 1 }} />
        ))}
      </>,
    );
    expect(screen.getByText("Hi Ada, ask me about your documents.").closest(".notice")?.querySelector(".panda-hello")).toBeTruthy();
    expect(screen.getByText("You're welcome.").closest(".notice.brief")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Glucophage \(metformin\)/ }));
    expect(onAsk).toHaveBeenCalledWith("What's the dose?", ["d1"]);
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("history list", () => {
  it("shows no badge for a conversation whose last reply was a greeting or a clarifying question", async () => {
    const row = (id: string, outcome: string) => ({ id, title: "t", last_at: "2026-12-12T10:00:00Z", questions: 1, outcome, first_question: "hi", documents: [] });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ items: [row("a", "reply"), row("b", "clarify"), row("c", "cited")], next_cursor: null, total_30_days: 3 })),
    );
    const page = await listConversations({});
    expect(page.items.map((c) => c.outcome)).toEqual([null, null, "cited"]);
  });
});

describe("reduced motion", () => {
  const css = (path: string) => readFileSync(join(__dirname, path), "utf8");

  it("stops every animation and keeps each mood's still pose", () => {
    expect(css("../../shared/styles/cradle.css")).toMatch(
      /@media \(prefers-reduced-motion: reduce\) \{\s*\*, \*::before, \*::after \{ animation: none !important; transition: none !important; \}/,
    );
    const chat = css("../pages/chat.css");
    expect(chat).not.toMatch(/animation[^;]*!important/);
    // The still faces differ without motion: static transforms, not only keyframes.
    expect(chat).toContain(".panda-searching .pupils { transform: translateX(1.6px);");
    expect(chat).toContain(".panda-thinking .body { transform: rotate(6deg);");
    expect(chat).toContain(".panda-writing .pupils { transform: translateX(0.8px);");
    expect(chat).toContain(".panda-hello .paw { transform-box: fill-box; transform-origin: 50% 100%; transform: rotate(8deg);");
  });

  it("draws each mood as its own still face", () => {
    const faces = (["hello", "searching", "thinking", "writing", "pleased", "caring"] as const).map((m) => pandaSvg(m, 48));
    expect(new Set(faces).size).toBe(faces.length);
    expect(faces.every((f, i) => f.startsWith(`<svg class="panda panda-${["hello", "searching", "thinking", "writing", "pleased", "caring"][i]}"`))).toBe(true);
  });
});
