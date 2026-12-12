// New question and chat pages through the whole user app, with GET /api/me, GET /api/documents and
// POST /api/chat answered by URL.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { NewQuestion } from "./pages/NewQuestion";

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
const doc = (id: string, title: string, status = "ready") => ({ id, title, page_count: 38, status, filename: "x.pdf" });
const DOCS = [doc("d1", "Glucophage (metformin)"), doc("d2", "Lipitor (atorvastatin)"), doc("d3", "My trial protocol.pdf"), doc("d4", "Coumadin (warfarin)", "processing")];

const PASSAGES = [
  {
    number: 1,
    document_id: "d1",
    document_title: "Glucophage (metformin)",
    section: "2.1 Adult Dosage",
    page_start: 3,
    page_end: 3,
    excerpt: "",
    text: "The recommended starting dose is 500 mg orally twice a day, given with meals. Patients may need dosing three times a day.",
    chip: "2.1",
  },
  {
    number: 2,
    document_id: "d1",
    document_title: "Glucophage (metformin)",
    section: "4 Contraindications",
    page_start: 5,
    page_end: 5,
    excerpt: "",
    text: "Do not use in severe renal impairment with eGFR below 30.",
    chip: "4",
  },
];
const ANSWER = "Metformin starting dose\n\nAdults usually start on 500 mg twice a day, given with meals.[1]\n\n- Avoid with severe renal impairment, eGFR below 30.[2]";
const frame = (event: string, data: object) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
const STREAM = [
  frame("stage", { stage: "checking", conversation_id: CID }),
  frame("stage", { stage: "searching" }),
  frame("passages", { passages: PASSAGES, searched: { documents: 3, keyword: 20, meaning: 20 } }),
  frame("stage", { stage: "reading" }),
  frame("token", { text: ANSWER }),
  frame("done", {
    conversation_id: CID,
    outcome: "answered",
    citations: [{ number: 1 }, { number: 2 }],
    metrics: { latency_ms: 1800, input_tokens: 2000, output_tokens: 310, cost_usd: 0.011 },
  }),
].join("");

function serve(chat: () => Response = () => new Response(STREAM, { status: 200 })) {
  return vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
    const url = String(input);
    if (url === "/api/me") return Promise.resolve(new Response(JSON.stringify(ME)));
    if (url === "/api/documents") return Promise.resolve(new Response(JSON.stringify(DOCS)));
    if (url === "/api/chat") return Promise.resolve(chat());
    return Promise.resolve(new Response("{}", { status: 404 }));
  });
}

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

describe("new question page", () => {
  it("shows no document count while the list is still loading", () => {
    render(<NewQuestion docs={[]} docsLoaded={false} left={18} limit={50} onAsk={() => {}} />);
    expect(screen.queryByText(/All 0 documents/)).toBeNull();
    expect(screen.getByText(/answers only from your documents and shows/)).toBeTruthy();
  });

  it("shows questions left, ready documents and starters only for labels the person can see", async () => {
    serve();
    render(<App />);
    expect(await screen.findByText("18 of 50 questions left today")).toBeTruthy();
    expect(screen.getByText("18 questions left today")).toBeTruthy(); // rail footer
    expect(await screen.findByText("All 3 documents")).toBeTruthy();
    expect(screen.getByText(/answers only from your 3 documents/)).toBeTruthy();
    expect(screen.getByText("What is the starting dose of metformin?")).toBeTruthy();
    expect(screen.getByText("Can atorvastatin be taken with grapefruit?")).toBeTruthy();
    // Coumadin is still being read, and there is no lisinopril or sertraline label.
    expect(screen.queryByText("Which foods change how warfarin works?")).toBeNull();
    expect(screen.queryByText(/lisinopril|sertraline/)).toBeNull();
    // Sidebar documents with their page counts, and a progress bar for the one being read.
    const docs = document.querySelector(".docs")!;
    expect(within(docs as HTMLElement).getAllByText("38 pages")).toHaveLength(3);
    expect(docs.querySelectorAll(".progress")).toHaveLength(1);
  });

  it("asks a starter, moves to the conversation and selects a passage from its citation", async () => {
    const fetch = serve();
    render(<App />);
    fireEvent.click(await screen.findByText("What is the starting dose of metformin?"));
    await waitFor(() => expect(window.location.pathname).toBe(`/c/${CID}`));
    expect(document.body.classList.contains("page-chat")).toBe(true);
    const chat = fetch.mock.calls.find(([url]) => url === "/api/chat")!;
    expect(JSON.parse((chat[1] as RequestInit).body as string)).toEqual({ question: "What is the starting dose of metformin?" });

    // The answer card.
    expect(await screen.findByRole("heading", { level: 2, name: "Metformin starting dose" })).toBeTruthy();
    expect(screen.getByText(/answered from 2 passages/)).toBeTruthy();
    expect(screen.getByText("Key findings")).toBeTruthy();
    expect(screen.getByText("1.8 s")).toBeTruthy();
    expect(screen.getByText("2,310 tokens")).toBeTruthy();
    expect(screen.getByText("$0.011")).toBeTruthy();

    // The work panel starts on the first cited passage, with the citing sentence highlighted.
    const panel = screen.getByRole("complementary", { name: "How Cradle answered" });
    expect(within(panel).getByText("Safety check passed")).toBeTruthy();
    expect(within(panel).getByText("Searched 3 documents")).toBeTruthy();
    expect(within(panel).getByText("20 keyword and 20 meaning matches")).toBeTruthy();
    expect(within(panel).getByText("Chose 2 passages")).toBeTruthy();
    expect(within(panel).getByText("Sections 2.1 and 4 of Glucophage (metformin)")).toBeTruthy();
    expect(within(panel).getByText("1.8 s, 2,310 tokens, $0.011")).toBeTruthy();
    expect(within(panel).getByText("Passage 1 of 2")).toBeTruthy();
    expect(within(panel).getByText("Page 3 of 38")).toBeTruthy();
    expect(screen.getByText("Section 2.1 Adult Dosage, page 3 of 38")).toBeTruthy(); // viewer header
    expect(panel.querySelector("mark")?.textContent).toBe("The recommended starting dose is 500 mg orally twice a day, given with meals. ");
    const [cite1, cite2] = screen.getAllByRole("button", { name: /^Source / });
    expect(cite1!.getAttribute("aria-pressed")).toBe("true");
    expect(cite2!.getAttribute("aria-pressed")).toBe("false");

    // Clicking the second citation selects passage 2 everywhere.
    fireEvent.click(cite2!);
    expect(cite2!.getAttribute("aria-pressed")).toBe("true");
    expect(cite1!.getAttribute("aria-pressed")).toBe("false");
    expect(within(panel).getByText("Passage 2 of 2")).toBeTruthy();
    expect(within(panel).getByText("Section 4 Contraindications")).toBeTruthy();
    expect(panel.querySelector("mark")?.textContent).toBe("Do not use in severe renal impairment with eGFR below 30.");
    expect(document.querySelectorAll(".src.on")).toHaveLength(1);
    expect(document.querySelector(".src.on b")?.textContent).toBe("4 Contraindications");

    // Previous passage goes back to the first.
    fireEvent.click(within(panel).getByRole("button", { name: "Previous passage" }));
    expect(within(panel).getByText("Passage 1 of 2")).toBeTruthy();
    expect(cite1!.getAttribute("aria-pressed")).toBe("true");
  });

  it("shows the page without a total when the page count is unknown", async () => {
    const notes = { ...PASSAGES[0]!, document_id: "d5", document_title: "Notes.md", page_start: 2 };
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url === "/api/me") return Promise.resolve(new Response(JSON.stringify(ME)));
      if (url === "/api/documents")
        return Promise.resolve(new Response(JSON.stringify([...DOCS, { ...doc("d5", "Notes.md"), page_count: null }])));
      return Promise.resolve(
        new Response(
          [
            frame("stage", { stage: "checking", conversation_id: CID }),
            frame("passages", { passages: [notes] }),
            frame("token", { text: "Title\n\nA note.[1]" }),
            frame("done", { outcome: "answered", citations: [{ number: 1 }] }),
          ].join(""),
        ),
      );
    });
    render(<App />);
    fireEvent.click(await screen.findByText("What is the starting dose of metformin?"));
    const panel = await screen.findByRole("complementary", { name: "How Cradle answered" });
    expect(await within(panel).findByText("Page 2")).toBeTruthy();
    expect(within(panel).queryByText(/^Page \d+ of \d+$/)).toBeNull();
    expect(screen.getByText("Section 2.1 Adult Dosage, page 2")).toBeTruthy();
  });

  it("asks a suggestion within its own document, and disables suggestions while an answer streams", async () => {
    const suggestions = [{ label: "Geriatric use", document_id: "d1", document_title: "Glucophage (metformin)" }];
    const refusal = [
      frame("stage", { stage: "checking", conversation_id: CID }),
      frame("refusal", { title: "Not in your documents", body: "None cover it.", suggestions }),
      frame("done", { outcome: "refused", citations: [] }),
    ].join("");
    let calls = 0;
    const fetch = serve(() => {
      calls += 1;
      if (calls === 1) return new Response(refusal);
      // The second answer stays open, so the thread is busy.
      return new Response(new ReadableStream({ start: (c) => c.enqueue(new TextEncoder().encode(frame("stage", { stage: "checking", conversation_id: CID }))) }));
    });
    render(<App />);
    fireEvent.click(await screen.findByText("What is the starting dose of metformin?"));
    const suggestion = await screen.findByRole("button", { name: "Geriatric use" });
    expect((suggestion as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(suggestion);
    await waitFor(() => expect(fetch.mock.calls.filter(([url]) => url === "/api/chat")).toHaveLength(2));
    const second = fetch.mock.calls.filter(([url]) => url === "/api/chat")[1]!;
    expect(JSON.parse((second[1] as RequestInit).body as string)).toEqual({
      question: "What does Glucophage (metformin) say about Geriatric use?",
      conversation_id: CID,
      document_ids: ["d1"],
    });
    await waitFor(() => expect((screen.getByRole("button", { name: "Geriatric use" }) as HTMLButtonElement).disabled).toBe(true));
  });

  it("marks starters disabled while an answer streams and ignores their clicks", () => {
    const onAsk = vi.fn();
    render(<NewQuestion docs={DOCS} left={18} limit={50} onAsk={onAsk} busy />);
    const starter = screen.getByText("What is the starting dose of metformin?").closest("a")!;
    expect(starter.getAttribute("aria-disabled")).toBe("true");
    fireEvent.click(starter);
    expect(onAsk).not.toHaveBeenCalled();
  });

  it("renders model text as text, never as markup", async () => {
    const evil = '<img src=x onerror="alert(1)">';
    serve(
      () =>
        new Response(
          [
            frame("stage", { stage: "checking", conversation_id: CID }),
            frame("passages", { passages: PASSAGES }),
            frame("token", { text: `Title ${evil}\n\nBody ${evil}[1]` }),
            frame("done", { outcome: "answered", citations: [{ number: 1 }] }),
          ].join(""),
        ),
    );
    render(<App />);
    fireEvent.click(await screen.findByText("What is the starting dose of metformin?"));
    expect(await screen.findByRole("heading", { level: 2, name: `Title ${evil}` })).toBeTruthy();
    expect(document.querySelector(".answer img")).toBeNull();
  });
});
