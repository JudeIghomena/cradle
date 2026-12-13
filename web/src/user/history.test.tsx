// History, Search, the sidebar Recent list and reopening a saved conversation, through the whole user app
// with every /api request answered by URL.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { dayLabel, groupOf, grouped, marked, rememberSearch, recentSearches, turnsFrom, whenLabel, type ConversationItem } from "./history";

const CID = "0f8fad5b-d9cb-469f-a165-70867728950e";
const OTHER = "6ec0bd7f-11c0-43da-975e-2a8ad9ebae0b";
const ME = { id: "1", name: "Ada Obi", email: "ada@example.com", kind: "user", session_expires_at: "2026-12-12T15:42:00Z", questions_left_today: 18, daily_question_limit: 50 };
const DOCS = [
  { id: "d1", title: "Glucophage (metformin)", page_count: 38, status: "ready" },
  { id: "d2", title: "Coumadin (warfarin)", page_count: 42, status: "ready" },
];

// Thursday 10 December 2026, 15:00 local time.
const NOW = new Date(2026, 11, 10, 15, 0);
const at = (day: number, h: number, m = 0) => new Date(2026, 11, day, h, m).toISOString();

const conv = (id: string, title: string, last_at: string, extra: Partial<ConversationItem> = {}): ConversationItem => ({
  id,
  title,
  last_at,
  questions: 2,
  outcome: "cited",
  first_question: `${title}?`,
  documents: ["Glucophage (metformin)"],
  ...extra,
});

const ITEMS = [
  conv(CID, "Metformin starting dose", at(10, 10, 42)),
  conv("c2", "Is metformin safe for dogs", at(10, 9, 5), { outcome: "refused", questions: 1, documents: [] }),
  conv("c3", "Warfarin and vitamin K", at(9, 16, 5), { questions: 4, documents: ["Coumadin (warfarin)"] }),
  conv("c4", "Lactic acidosis warning signs", at(8, 11)),
  conv("c5", "Trial protocol exclusions", at(7, 9)),
  conv("c6", "Old one", at(4, 9), { outcome: null }),
];

const PASSAGE = {
  number: 1,
  document_id: "d1",
  document_title: "Glucophage (metformin)",
  section: "5.1 Lactic acidosis",
  page_start: 6,
  page_end: 6,
  excerpt: "Postmarketing cases of metformin associated lactic acidosis have resulted in death. Risk factors include renal impairment.",
  text: "Postmarketing cases of metformin associated lactic acidosis have resulted in death. Risk factors include renal impairment.",
  chip: "5.1",
};

type Call = { url: string; method: string; body: string | null };
type Route = (url: URL, call: Call) => Response | Promise<Response> | undefined;

function serve(route: Route = () => undefined) {
  const calls: Call[] = [];
  const spy = vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const call = { url: String(input), method: init?.method ?? "GET", body: typeof init?.body === "string" ? init.body : null };
    calls.push(call);
    const url = new URL(call.url, "http://cradle.test");
    const own = route(url, call);
    if (own) return Promise.resolve(own);
    if (url.pathname === "/api/me") return Promise.resolve(new Response(JSON.stringify(ME)));
    if (url.pathname === "/api/documents") return Promise.resolve(new Response(JSON.stringify(DOCS)));
    if (url.pathname === "/api/conversations" && call.method === "GET") {
      const limit = Number(url.searchParams.get("limit"));
      return Promise.resolve(new Response(JSON.stringify({ items: ITEMS.slice(0, limit), next_cursor: null, total_30_days: ITEMS.length })));
    }
    return Promise.resolve(new Response("{}", { status: 404 }));
  });
  return { spy, calls };
}

// The search boxes wait 250 ms before searching. A test fakes setTimeout and clearTimeout just before the
// keystroke, steps past the debounce, then goes back to real timers: Testing Library's findBy and waitFor
// wait on a real setTimeout and would never finish under fake ones.
const fakeDebounce = () => vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
async function settle() {
  await act(() => vi.advanceTimersByTimeAsync(250));
  vi.useRealTimers();
}

/** A response the test releases when it chooses. */
function later() {
  let release: (response: Response) => void = () => undefined;
  const promise = new Promise<Response>((resolve) => (release = resolve));
  return { promise, release };
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const go = (path: string) => window.history.replaceState(null, "", path);

beforeEach(() => {
  localStorage.clear();
  go("/");
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
  go("/");
  document.body.className = "";
});

describe("dates in the person's own time zone", () => {
  it("groups by local day: today, yesterday, earlier this week (since Monday), older", () => {
    expect(groupOf(at(10, 0, 5), NOW)).toBe("Today");
    expect(groupOf(at(9, 23, 59), NOW)).toBe("Yesterday");
    expect(groupOf(at(8, 9), NOW)).toBe("Earlier this week");
    expect(groupOf(at(7, 0, 1), NOW)).toBe("Earlier this week"); // Monday
    expect(groupOf(at(6, 23), NOW)).toBe("Older"); // Sunday, last week
    expect(grouped(ITEMS, NOW).map((g) => [g.group, g.items.length])).toEqual([
      ["Today", 2],
      ["Yesterday", 1],
      ["Earlier this week", 2],
      ["Older", 1],
    ]);
  });

  it("labels times as in the mockup: 24 hour clock, short weekday, then month and day", () => {
    expect(whenLabel(at(10, 10, 42), NOW)).toBe("10:42");
    expect(whenLabel(at(9, 16, 5), NOW)).toBe("16:05");
    expect(whenLabel(at(8, 11), NOW)).toBe("Tue");
    expect(whenLabel(at(4, 9), NOW)).toBe("Dec 4");
    expect(dayLabel(at(8, 11), NOW)).toBe("Tuesday");
    expect(dayLabel(at(10, 1), NOW)).toBe("Today");
  });

  it("on a Monday, Sunday is yesterday and nothing is earlier this week", () => {
    const monday = new Date(2026, 11, 7, 12);
    expect(groupOf(new Date(2026, 11, 6, 12).toISOString(), monday)).toBe("Yesterday");
    expect(groupOf(new Date(2026, 11, 5, 12).toISOString(), monday)).toBe("Older");
  });

  it("marks the words of the query", () => {
    expect(marked("Metformin associated lactic acidosis.", "lactic acidosis")).toEqual([
      { text: "Metformin associated ", mark: false },
      { text: "lactic acidosis", mark: true },
      { text: ".", mark: false },
    ]);
    expect(marked("No match here", "x")).toEqual([{ text: "No match here", mark: false }]);
    expect(marked("Metabolic acidosis and ketoacidosis.", "lactic acidosis").some((p) => p.mark)).toBe(false);
    expect(marked("Diabetic ketoacidosis.", "acidosis").some((p) => p.mark)).toBe(false);
  });
});

describe("History", () => {
  it("shows the count, the day groups, badges, questions and the document line", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(NOW);
    go("/history");
    serve();
    render(<App />);
    expect(await screen.findByText("6 conversations in the last 30 days.")).toBeTruthy();
    const days = [...document.querySelectorAll(".day")].map((d) => d.textContent);
    expect(days).toEqual(["Today", "Yesterday", "Earlier this week", "Older"]);
    const first = screen.getByText("Metformin starting dose", { selector: ".conv b" }).closest("a")!;
    expect(first.getAttribute("href")).toBe(`/c/${CID}`);
    expect(within(first).getByText("Cited")).toBeTruthy();
    expect(within(first).getByText("10:42")).toBeTruthy();
    expect(within(first).getByText("2 questions")).toBeTruthy();
    expect(within(first).getByText("Glucophage (metformin)")).toBeTruthy();
    const dogs = screen.getByText("Is metformin safe for dogs", { selector: ".conv b" }).closest("a")!;
    expect(within(dogs).getByText("Not in documents")).toBeTruthy();
    expect(within(dogs).getByText("1 question")).toBeTruthy();
    expect(within(dogs).getByText("All 2 documents")).toBeTruthy();
    expect(document.body.classList.contains("page-history")).toBe(true);
    expect(document.querySelector(".tabbar a.on")?.textContent).toBe("History");
  });

  it("filters by tab and by the search box, and pages with Show older conversations", async () => {
    const { calls } = serve((url, call) => {
      if (url.pathname !== "/api/conversations" || call.method !== "GET" || url.searchParams.get("limit") === "3") return undefined;
      if (url.searchParams.get("before") === "cur1") return json({ items: [conv("c9", "Much older", at(1, 9))], next_cursor: null, total_30_days: 7 });
      return json({ items: ITEMS.slice(0, 2), next_cursor: "cur1", total_30_days: 7 });
    });
    go("/history");
    render(<App />);
    await screen.findByText("Metformin starting dose", { selector: ".conv b" });
    fireEvent.click(screen.getByRole("button", { name: "With sources" }));
    await waitFor(() => expect(calls.some((c) => c.url.includes("filter=cited"))).toBe(true));
    expect(screen.getByRole("button", { name: "With sources" }).className).toBe("chip on");
    fakeDebounce();
    fireEvent.change(screen.getByPlaceholderText("Search your conversations"), { target: { value: "warfarin" } });
    await settle();
    await waitFor(() => expect(calls.some((c) => c.url.includes("q=warfarin") && c.url.includes("filter=cited"))).toBe(true));
    fireEvent.click(await screen.findByRole("button", { name: "Show older conversations" }));
    expect(await screen.findByText("Much older")).toBeTruthy();
    expect(calls.some((c) => c.url.includes("before=cur1"))).toBe(true);
    expect(screen.queryByRole("button", { name: "Show older conversations" })).toBeNull();
  });

  it("drops a page of older conversations that arrives after the filter changed", async () => {
    const old = later();
    serve((url, call) => {
      if (url.pathname !== "/api/conversations" || call.method !== "GET" || url.searchParams.get("limit") === "3") return undefined;
      if (url.searchParams.get("before") === "cur1") return old.promise;
      if (url.searchParams.get("filter") === "refused") return json({ items: [ITEMS[1]], next_cursor: null, total_30_days: 7 });
      return json({ items: ITEMS.slice(0, 2), next_cursor: "cur1", total_30_days: 7 });
    });
    go("/history");
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Show older conversations" }));
    fireEvent.click(screen.getByRole("button", { name: "Not in documents" }));
    await waitFor(() => expect(screen.queryByText("Metformin starting dose", { selector: ".conv b" })).toBeNull());
    await act(async () => old.release(json({ items: [conv("c9", "Much older", at(1, 9))], next_cursor: "cur2", total_30_days: 7 })));
    expect(screen.queryByText("Much older")).toBeNull();
    expect(screen.queryByRole("button", { name: "Show older conversations" })).toBeNull();
    expect(screen.getByText("Is metformin safe for dogs", { selector: ".conv b" })).toBeTruthy();
  });

  it("deletes one conversation after its dialog, and refreshes Recent", async () => {
    const { calls } = serve((_url, call) => (call.method === "DELETE" ? new Response(null, { status: 204 }) : undefined));
    go("/history");
    render(<App />);
    const row = (await screen.findByText("Warfarin and vitamin K", { selector: ".conv b" })).closest("a")!;
    fireEvent.click(within(row).getByRole("button", { name: "Delete conversation" }));
    const dialog = document.getElementById("del") as HTMLDialogElement;
    expect(dialog.open).toBe(true);
    expect(within(dialog).getByText("Warfarin and vitamin K, 4 questions")).toBeTruthy();
    expect(window.location.pathname).toBe("/history"); // the row link did not open
    const recentBefore = calls.filter((c) => c.url.includes("limit=3")).length;
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete conversation" }));
    await waitFor(() => expect(screen.queryByText("Warfarin and vitamin K", { selector: ".conv b" })).toBeNull());
    expect(calls.find((c) => c.method === "DELETE")?.url).toBe("/api/conversations/c3");
    expect(screen.getByText("5 conversations in the last 30 days.")).toBeTruthy();
    await waitFor(() => expect(calls.filter((c) => c.url.includes("limit=3")).length).toBe(recentBefore + 1));
  });

  it("deletes all with the fixed confirm body, then shows the empty history card", async () => {
    const { calls } = serve((_url, call) => (call.method === "DELETE" ? new Response(null, { status: 204 }) : undefined));
    go("/history");
    render(<App />);
    await screen.findByText("Metformin starting dose", { selector: ".conv b" });
    fireEvent.click(screen.getByRole("button", { name: "Delete all" }));
    const dialog = document.getElementById("del-all") as HTMLDialogElement;
    expect(within(dialog).getByText("Delete all 6 conversations?")).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete all conversations" }));
    expect(await screen.findByText("No conversations yet")).toBeTruthy();
    const sent = calls.find((c) => c.method === "DELETE")!;
    expect(sent.url).toBe("/api/conversations");
    expect(JSON.parse(sent.body!)).toEqual({ confirm: "delete all" });
  });

  it("cancel closes the dialog without deleting", async () => {
    const { calls } = serve();
    go("/history");
    render(<App />);
    await screen.findByText("Metformin starting dose", { selector: ".conv b" });
    fireEvent.click(screen.getByRole("button", { name: "Delete all" }));
    fireEvent.click(within(document.getElementById("del-all")!).getByRole("button", { name: "Cancel" }));
    expect((document.getElementById("del-all") as HTMLDialogElement).open).toBe(false);
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
  });
});

describe("sidebar Recent", () => {
  it("lists the three newest conversations and marks the open one", async () => {
    go(`/c/${CID}`);
    serve((url) => (url.pathname === `/api/conversations/${CID}` ? json({ id: CID, title: "Metformin starting dose", messages: [] }) : undefined));
    render(<App />);
    const list = await waitFor(() => {
      const ul = document.querySelector("ul.recent");
      if (!ul) throw new Error("no recent list yet");
      return ul as HTMLElement;
    });
    expect([...list.querySelectorAll("li")].map((li) => li.textContent)).toEqual(["Metformin starting dose", "Is metformin safe for dogs", "Warfarin and vitamin K"]);
    expect(list.querySelector("li.on")?.textContent).toBe("Metformin starting dose");
  });
});

const SEARCH = {
  passages: [
    PASSAGE,
    { ...PASSAGE, number: 2, section: "Boxed warning", page_start: 1, chip: "Boxed warning", excerpt: "Risk factors for metformin associated lactic acidosis include renal impairment." },
  ],
  conversations: [conv("c4", "Lactic acidosis warning signs", at(8, 11))],
};

function searchRoute(url: URL): Response | undefined {
  if (url.pathname !== "/api/search") return undefined;
  const kind = url.searchParams.get("kind");
  return json({ passages: kind === "conversations" ? [] : SEARCH.passages, conversations: kind === "passages" ? [] : SEARCH.conversations });
}

describe("Search", () => {
  it("opens with Cmd K from anywhere, searches, and switches tabs", async () => {
    const { calls } = serve(searchRoute);
    render(<App />);
    await screen.findByText("What do you want to check?");
    fireEvent.keyDown(document, { key: "k", metaKey: true });
    await waitFor(() => expect(window.location.pathname).toBe("/search"));
    const box = screen.getByRole("searchbox", { name: "Search documents and conversations" });
    fakeDebounce();
    fireEvent.change(box, { target: { value: "lactic acidosis" } });
    await settle();
    expect(await screen.findByText("3 results", undefined)).toBeTruthy();
    expect(calls.some((c) => c.url === "/api/search?q=lactic+acidosis&kind=all")).toBe(true);
    expect(screen.getByText("2 in 1 document")).toBeTruthy();
    expect(document.querySelectorAll(".res mark")[0]?.textContent).toBe("lactic acidosis");
    // Ask shows on the selected row only.
    expect(screen.getAllByRole("button", { name: "Ask" })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Conversations" }));
    await waitFor(() => expect(calls.some((c) => c.url.includes("kind=conversations"))).toBe(true));
    await waitFor(() => expect(screen.queryByText("Passages", { selector: "h2" })).toBeNull());
    expect(document.querySelector(".res.conv-r b")?.textContent).toBe("Lactic acidosis warning signs");
    expect(document.querySelector(".res.conv-r mark")?.textContent).toBe("Lactic acidosis");
  });

  it("moves with the arrows, opens the page with Enter and goes back with Esc", async () => {
    serve(searchRoute);
    go("/");
    render(<App />);
    await screen.findByText("What do you want to check?");
    fireEvent.keyDown(document, { key: "k", ctrlKey: true });
    const box = await screen.findByRole("searchbox", { name: "Search documents and conversations" });
    fakeDebounce();
    fireEvent.change(box, { target: { value: "lactic acidosis" } });
    await settle();
    await screen.findByText("3 results", undefined);
    const rows = () => [...document.querySelectorAll(".res")];
    expect(rows()[0]!.className).toContain("sel");
    fireEvent.keyDown(box, { key: "ArrowDown" });
    expect(rows()[1]!.className).toContain("sel");
    fireEvent.keyDown(box, { key: "ArrowDown" });
    fireEvent.keyDown(box, { key: "ArrowDown" }); // stays on the last row
    expect(rows()[2]!.className).toContain("sel");
    fireEvent.keyDown(box, { key: "ArrowUp" });
    fireEvent.keyDown(box, { key: "Enter" });
    const viewer = document.getElementById("viewer") as HTMLDialogElement;
    expect(viewer.open).toBe(true);
    expect(within(viewer).getByText("Section Boxed warning, page 1 of 38")).toBeTruthy();
    expect(recentSearches()).toEqual(["lactic acidosis"]);
    fireEvent.click(within(viewer).getByRole("button", { name: "Close" }));
    fireEvent.keyDown(box, { key: "Escape" });
    await waitFor(() => expect(window.location.pathname).toBe("/"));
  });

  it("Cmd Enter asks the query within the passage's document and moves to the new conversation", async () => {
    const stream = `event: stage\ndata: ${JSON.stringify({ stage: "checking", conversation_id: OTHER })}\n\nevent: refusal\ndata: ${JSON.stringify({ title: "Not in your documents", body: "No.", suggestions: [] })}\n\nevent: done\ndata: ${JSON.stringify({ outcome: "refused", citations: [], metrics: {} })}\n\n`;
    const { calls } = serve((url) => searchRoute(url) ?? (url.pathname === "/api/chat" ? new Response(stream) : undefined));
    go("/search");
    render(<App />);
    const box = await screen.findByRole("searchbox", { name: "Search documents and conversations" });
    fakeDebounce();
    fireEvent.change(box, { target: { value: "lactic acidosis" } });
    await settle();
    await screen.findByText("3 results", undefined);
    fireEvent.keyDown(box, { key: "Enter", metaKey: true });
    await waitFor(() => expect(window.location.pathname).toBe(`/c/${OTHER}`));
    const sent = JSON.parse(calls.find((c) => c.url === "/api/chat")!.body!);
    expect(sent).toEqual({ question: "lactic acidosis", document_ids: ["d1"] });
    expect((await screen.findAllByText("Not in your documents")).length).toBeGreaterThan(0);
    // A new conversation that is being answered is never fetched as a saved one.
    expect(calls.some((c) => c.url === `/api/conversations/${OTHER}`)).toBe(false);
  });

  it("keeps recent searches in this browser only, at most five, and never sends them", async () => {
    for (const q of ["one", "two", "three", "four", "five", "six"]) rememberSearch(q);
    expect(recentSearches()).toEqual(["six", "five", "four", "three", "two"]);
    rememberSearch("FOUR");
    expect(recentSearches()).toEqual(["FOUR", "six", "five", "three", "two"]);
    const { calls } = serve(searchRoute);
    go("/search");
    render(<App />);
    const chips = await screen.findAllByRole("button", { name: /^(FOUR|six|five|three|two)$/ });
    expect(chips).toHaveLength(5);
    fakeDebounce();
    fireEvent.click(screen.getByRole("button", { name: "six" }));
    expect((screen.getByRole("searchbox") as HTMLInputElement).value).toBe("six");
    await settle();
    await waitFor(() => expect(calls.some((c) => c.url.startsWith("/api/search?q=six"))).toBe(true));
    const others = ["FOUR", "five", "three", "two"];
    expect(calls.some((c) => others.some((o) => c.url.includes(o) || (c.body ?? "").includes(o)))).toBe(false);
  });

  it("shows no stale no results card while another tab's results load", async () => {
    const pending = later();
    // Everything finds passages only; the Conversations tab then has its own answer, still on its way.
    serve((url) => {
      if (url.pathname !== "/api/search") return undefined;
      return url.searchParams.get("kind") === "conversations" ? pending.promise : json({ passages: SEARCH.passages, conversations: [] });
    });
    go("/search");
    render(<App />);
    const box = await screen.findByRole("searchbox", { name: "Search documents and conversations" });
    fakeDebounce();
    fireEvent.change(box, { target: { value: "lactic acidosis" } });
    await settle();
    await screen.findByText("2 results");
    fireEvent.click(screen.getByRole("button", { name: "Conversations" }));
    expect(screen.queryByText('Nothing matches "lactic acidosis"')).toBeNull();
    expect(screen.queryByText("2 results")).toBeNull();
    await act(async () => pending.release(json({ passages: [], conversations: SEARCH.conversations })));
    expect(await screen.findByText("1 result")).toBeTruthy();
  });

  it("shows the approved no results card", async () => {
    serve((url) => (url.pathname === "/api/search" ? json({ passages: [], conversations: [] }) : undefined));
    go("/search");
    render(<App />);
    const box = await screen.findByRole("searchbox");
    fakeDebounce();
    fireEvent.change(box, { target: { value: "insulin glargine" } });
    await settle();
    expect(await screen.findByText('Nothing matches "insulin glargine"', undefined)).toBeTruthy();
  });
});

const SAVED = {
  id: CID,
  title: "Metformin starting dose",
  messages: [
    { role: "user", content: "What is the starting dose of metformin?", outcome: null, citations: [], metrics: {} },
    {
      role: "assistant",
      content: "Metformin starting dose\n\nAdults start on 500 mg twice a day.[1]\n\n- Avoid with severe renal impairment.[2]",
      outcome: "answered",
      citations: [
        { number: 1, chunk_id: "k1", document_id: "d1" },
        { number: 2, chunk_id: "k2", document_id: "d9" },
      ],
      metrics: { latency_ms: 1800, input_tokens: 2000, output_tokens: 310, cost_usd: 0.011 },
    },
    { role: "user", content: "Is metformin safe for dogs?", outcome: null, citations: [], metrics: {} },
    {
      role: "assistant",
      content: "Not in your documents\nNone of your 2 documents cover use in animals.",
      outcome: "refused",
      citations: [],
      metrics: {},
    },
    { role: "user", content: "<img src=x onerror=alert(1)>", outcome: null, citations: [], metrics: {} },
    {
      role: "assistant",
      content: "You don't have to go through this alone\nPeople are ready to listen.\nCall or text 988\nText HOME to 741741\nOutside the US: findahelpline.com",
      outcome: "flagged",
      citations: [],
      metrics: { moderation: "safety" },
    },
  ],
  // The passage of citation 2 was in a document that has since been deleted: it is not here.
  passages: [{ ...PASSAGE, chunk_id: "k1", section: "2.1 Adult dosage", chip: "2.1", page_start: 3, text: "The recommended starting dose is 500 mg orally twice a day." }],
};

describe("reopening a conversation at /c/<id>", () => {
  it("renders stored answers, refusal and safety cards, and drops citations whose passage is gone", async () => {
    go(`/c/${CID}`);
    const { calls } = serve((url) => (url.pathname === `/api/conversations/${CID}` ? json(SAVED) : undefined));
    render(<App />);
    expect(await screen.findByText("Metformin starting dose", { selector: "h2" })).toBeTruthy();
    expect(screen.getByText("answered from 1 passage", { exact: false })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "Source 2.1" }).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: /Source d9|Source 2$/ })).toBeNull();
    expect(screen.getByText("Avoid with severe renal impairment.")).toBeTruthy();
    expect(screen.getByText("Not in your documents")).toBeTruthy();
    expect(screen.getByText("None of your 2 documents cover use in animals.")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toContain("You don't have to go through this alone");
    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
    // The work panel shows the cited passage of the selected answer.
    const panel = screen.getByRole("complementary", { name: "How Cradle answered" });
    expect(within(panel).getByText("Section 2.1 Adult dosage")).toBeTruthy();
    expect(calls.filter((c) => c.url === `/api/conversations/${CID}`)).toHaveLength(1);
  });

  it("continues the same conversation with a new question", async () => {
    go(`/c/${CID}`);
    const stream = `event: stage\ndata: ${JSON.stringify({ stage: "checking", conversation_id: CID })}\n\n`;
    const { calls } = serve((url) =>
      url.pathname === `/api/conversations/${CID}` ? json(SAVED) : url.pathname === "/api/chat" ? new Response(stream) : undefined,
    );
    render(<App />);
    await screen.findByText("Metformin starting dose", { selector: "h2" });
    fireEvent.change(document.getElementById("q")!, { target: { value: "And for children?" } });
    fireEvent.keyDown(document.getElementById("q")!, { key: "Enter" });
    await waitFor(() => expect(calls.some((c) => c.url === "/api/chat")).toBe(true));
    expect(JSON.parse(calls.find((c) => c.url === "/api/chat")!.body!)).toEqual({ question: "And for children?", conversation_id: CID });
    expect(screen.getByText("Is metformin safe for dogs?")).toBeTruthy(); // earlier turns stay
  });

  it("waits for the saved conversation before a new question can be sent", async () => {
    go(`/c/${CID}`);
    const pending = later();
    const { calls } = serve((url) => (url.pathname === `/api/conversations/${CID}` ? pending.promise : undefined));
    render(<App />);
    const field = await screen.findByRole("textbox", { name: "Your question" });
    fireEvent.change(field, { target: { value: "And for children?" } });
    expect((screen.getByRole("button", { name: "Ask" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.keyDown(field, { key: "Enter" });
    expect(calls.some((c) => c.url === "/api/chat")).toBe(false);
    await act(async () => pending.release(json(SAVED)));
    expect(await screen.findByText("Metformin starting dose", { selector: "h2" })).toBeTruthy();
    expect((screen.getByRole("button", { name: "Ask" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("shows the not found state for another person's or a missing conversation", async () => {
    go(`/c/${CID}`);
    serve((url) => (url.pathname === `/api/conversations/${CID}` ? json({ error: "Conversation not found." }, 404) : undefined));
    render(<App />);
    expect(await screen.findByText("This page is not here")).toBeTruthy();
  });

  it("matches each answer's passages by its message id and number, then by chunk id", () => {
    const answer = (id: string, chunk: string) => ({ id, role: "assistant", content: "Title\n\nBody.[1]", outcome: "answered", citations: [{ number: 1, chunk_id: chunk }], metrics: {} });
    const turns = turnsFrom(
      [{ role: "user", content: "a" }, answer("m1", "k1"), { role: "user", content: "b" }, answer("m2", "k2"), { role: "user", content: "c" }, answer("m3", "k1")],
      [
        { ...PASSAGE, message_id: "m2", chunk_id: "k2", number: 1, section: "Second" },
        { ...PASSAGE, message_id: "m1", chunk_id: "k1", number: 1, section: "First" },
      ],
    );
    expect(turns.map((t) => t.passages.map((p) => p.section))).toEqual([["First"], ["Second"], ["First"]]);
    // A passage on the message itself is not read: the API sends passages only at the top level.
    const own = turnsFrom([{ role: "user", content: "a" }, { ...answer("m9", "k9"), passages: [{ ...PASSAGE, number: 1 }] }]);
    expect(own[0]!.passages).toEqual([]);
  });

  it("maps stored outcomes: declined, stopped and failed", () => {
    const turns = turnsFrom([
      { role: "user", content: "a" },
      { role: "assistant", content: "Cradle can't help with that\nTry one of these.", outcome: "flagged", metrics: { moderation: "declined" } },
      { role: "user", content: "b" },
      { role: "assistant", content: "Partial", outcome: "error", metrics: { stopped: true } },
      { role: "user", content: "c" },
      { role: "assistant", content: "", outcome: "error", metrics: {} },
      { role: "user", content: "d" },
    ]);
    expect(turns.map((t) => t.status)).toEqual(["declined", "stopped", "error", "stopped"]);
    expect(turns[0]!.notice).toEqual({ title: "Cradle can't help with that", body: "Try one of these.", suggestions: [] });
    expect(turns[1]!.text).toBe("Partial");
  });
});
