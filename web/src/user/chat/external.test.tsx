// External check (PR 12, 4.6b): the offer under a cited answer, the checking card, the result card with
// its https only source links, the limit and error lines, and "How the external check ran", through the
// whole user app with every /api request answered by URL.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { turnsFrom } from "../history";
import { CHECK_BUSY, CHECK_ERROR, checkSteps, externalCheckOf, safeHref } from "./external";
import { applyEvent } from "./stream";
import type { Turn } from "./types";

const CID = "0f8fad5b-d9cb-469f-a165-70867728950e";
const MID = "7d444840-9dc0-11d1-b245-5ffdce74fad2";
const ME = { id: "1", name: "Ada Obi", email: "ada@example.com", kind: "user", session_expires_at: "2026-12-12T15:42:00Z", questions_left_today: 18, daily_question_limit: 50 };
const DOCS = [{ id: "d1", title: "Glucophage (metformin)", page_count: 38, status: "ready" }];
const PASSAGE = {
  number: 1,
  document_id: "d1",
  document_title: "Glucophage (metformin)",
  section: "2.1 Adult dosage",
  page_start: 3,
  page_end: 3,
  excerpt: "The recommended starting dose is 500 mg orally twice a day.",
  text: "The recommended starting dose is 500 mg orally twice a day.",
  chip: "2.1",
  chunk_id: "k1",
  message_id: MID,
};
const ANSWER = "Metformin starting dose\n\nAdults usually start on 500 mg twice a day.[1]\n\n- Start low and increase weekly.[1]\n- Avoid with eGFR below 30.[1]";
const saved = (externalCheck: unknown = null) => ({
  id: CID,
  title: "Metformin starting dose",
  messages: [
    { id: "u1", role: "user", content: "What is the starting dose of metformin?", outcome: null, citations: [], metrics: {} },
    { id: MID, role: "assistant", content: ANSWER, outcome: "answered", citations: [{ number: 1, chunk_id: "k1" }], metrics: { latency_ms: 1800 }, external_check: externalCheck },
  ],
  passages: [PASSAGE],
});

const RESULT = {
  id: "e1",
  message_id: MID,
  status: "done",
  items: [
    {
      claim: "Starting dose of 500 mg twice a day",
      verdict: "agrees",
      note: "Both sources give the same starting doses for adults.",
      sources: [
        { url: "https://dailymed.nlm.nih.gov/dailymed/lookup", title: "DailyMed", domain: "dailymed.nlm.nih.gov" },
        // Never shown: not https, or carrying credentials.
        { url: "javascript:alert(1)", title: "Bad", domain: "evil.test" },
        { url: "http://plain.example.com/page", title: "Plain", domain: "plain.example.com" },
        { url: "https://user:pass@creds.example.com/", title: "Creds", domain: "creds.example.com" },
      ],
    },
    { claim: "Do not use with eGFR below 30", verdict: "adds", note: "The FDA also advises not starting when eGFR is 30 to 45.", sources: [{ url: "https://www.fda.gov/drugs", title: "FDA", domain: "fda.gov" }] },
    { claim: "Up to 2,550 mg a day", verdict: "differs", note: "One source gives 2,000 mg for extended release.", sources: [{ url: "https://medlineplus.gov/druginfo", title: "MedlinePlus", domain: "medlineplus.gov" }] },
    // Dropped: no source survives.
    { claim: "<img src=x onerror=alert(1)>", verdict: "agrees", note: "x", sources: [{ url: "ftp://files.example.com/x", title: "x", domain: "files.example.com" }] },
  ],
  metrics: { latency_ms: 6400, searches: 3, cost_usd: 0.038 },
  used: 1,
  limit: 10,
  created_at: "2026-12-13T10:00:00Z",
};

type Call = { url: string; method: string };
type Route = (url: URL, call: Call) => Response | Promise<Response> | undefined;
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function serve(me: object, conversation: object, route: Route = () => undefined) {
  const calls: Call[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const call = { url: String(input), method: init?.method ?? "GET" };
    calls.push(call);
    const url = new URL(call.url, "http://cradle.test");
    const own = route(url, call);
    if (own) return Promise.resolve(own);
    if (url.pathname === "/api/me") return Promise.resolve(json(me));
    if (url.pathname === "/api/documents") return Promise.resolve(json(DOCS));
    if (url.pathname === `/api/conversations/${CID}`) return Promise.resolve(json(conversation));
    if (url.pathname === "/api/conversations") return Promise.resolve(json({ items: [], next_cursor: null, total_30_days: 0 }));
    return Promise.resolve(json({}, 404));
  });
  return calls;
}

function later() {
  let release: (response: Response) => void = () => undefined;
  const promise = new Promise<Response>((resolve) => (release = resolve));
  return { promise, release };
}

const meWith = (external_check: object | undefined) => ({ ...ME, ...(external_check ? { external_check } : {}) });
const checkPath = `/api/messages/${MID}/external-check`;
const open = async () => {
  render(<App />);
  await screen.findByText("Metformin starting dose", { selector: "h2" });
};

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState(null, "", `/c/${CID}`);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

describe("External check offer", () => {
  it("is hidden when external check is off or missing from /api/me", async () => {
    const calls = serve(meWith({ enabled: false, used: 0, limit: 10 }), saved());
    await open();
    expect(screen.queryByText("Check external sources against your document?")).toBeNull();
    expect(screen.queryByRole("button", { name: "Check sources" })).toBeNull();
    expect(calls.some((c) => c.url.includes("external-check"))).toBe(false);
    cleanup();
    serve(meWith(undefined), saved());
    await open();
    expect(screen.queryByRole("button", { name: "Check sources" })).toBeNull();
  });

  it("is not offered under an answer without sources", async () => {
    const conversation = saved();
    conversation.messages[1] = { ...conversation.messages[1]!, citations: [] };
    conversation.passages = [];
    serve(meWith({ enabled: true, used: 0, limit: 10 }), conversation);
    await open();
    expect(screen.queryByRole("button", { name: "Check sources" })).toBeNull();
  });

  it("goes from the offer to the checking card to the result, which never changes the answer", async () => {
    const pending = later();
    const calls = serve(meWith({ enabled: true, used: 0, limit: 10 }), saved(), (url, call) =>
      url.pathname === checkPath && call.method === "POST" ? pending.promise : undefined,
    );
    await open();
    expect(screen.getByText("Check external sources against your document?")).toBeTruthy();
    const answerBefore = document.querySelector(".card.answer")!.textContent;
    fireEvent.click(screen.getByRole("button", { name: "Check sources" }));

    // Checking: one point per key finding, here 2.
    expect(await screen.findByText("Checking external sources")).toBeTruthy();
    expect(screen.getByText("Searching the web for 2 points. Your answer stays as it is.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Check sources" })).toBeNull();
    const posted = calls.filter((c) => c.url === checkPath && c.method === "POST");
    expect(posted).toHaveLength(1);

    await act(async () => pending.release(json(RESULT)));
    const card = await screen.findByRole("region", { name: "External check" });
    expect(within(card).getByText("From the web, not your documents. The answer above has not changed.")).toBeTruthy();
    expect(within(card).getByText("Agrees").className).toBe("status ok");
    expect(within(card).getByText("Adds").className).toBe("pill olive");
    expect(within(card).getByText("Differs").className).toBe("status warn");
    expect(within(card).getByText("Starting dose of 500 mg twice a day").tagName).toBe("B");
    expect(within(card).getByText("Both sources give the same starting doses for adults.")).toBeTruthy();
    expect(within(card).getByText("6.4 s")).toBeTruthy();
    expect(within(card).getByText("3 searches")).toBeTruthy();
    expect(within(card).getByText("$0.038")).toBeTruthy();
    expect(within(card).getByText("Web pages can be wrong or out of date. Ask a clinician or pharmacist before acting on a difference.")).toBeTruthy();
    // The finding with no https source is gone, and its text never became markup.
    expect(within(card).queryByText("<img src=x onerror=alert(1)>")).toBeNull();
    expect(card.querySelector("img")).toBeNull();
    // The answer card is exactly as it was.
    expect(document.querySelector(".card.answer")!.textContent).toBe(answerBefore);

    // The work panel shows how the check ran.
    const panel = screen.getByRole("complementary", { name: "How the external check ran" });
    expect(within(panel).getByText("You asked for it")).toBeTruthy();
    expect(within(panel).getByText("Searched the web 3 times")).toBeTruthy();
    expect(within(panel).getByText("Read 3 pages")).toBeTruthy();
    expect(within(panel).getByText("dailymed.nlm.nih.gov, fda.gov and medlineplus.gov")).toBeTruthy();
    expect(within(panel).getByText("1 agrees, 1 adds, 1 differs")).toBeTruthy();
    expect(within(panel).getByText("External check 1 of 10 today")).toBeTruthy();

    // Picking a passage gives the panel back to the answer.
    fireEvent.click(screen.getAllByRole("button", { name: "Source 2.1" })[0]!);
    expect(screen.getByRole("complementary", { name: "How Cradle answered" })).toBeTruthy();
  });

  it("links sources over https only, in a new tab with noopener noreferrer", async () => {
    serve(meWith({ enabled: true, used: 1, limit: 10 }), saved(RESULT));
    await open();
    const card = screen.getByRole("region", { name: "External check" });
    const links = within(card).getAllByRole("link");
    expect(links.map((a) => a.textContent)).toEqual(["dailymed.nlm.nih.gov", "fda.gov", "medlineplus.gov"]);
    for (const a of links) {
      expect(a.getAttribute("href")!.startsWith("https://")).toBe(true);
      expect(a.getAttribute("target")).toBe("_blank");
      expect(a.getAttribute("rel")).toBe("noopener noreferrer");
    }
    expect(card.querySelector('a[href^="javascript:"], a[href^="http:"], a[href*="@"]')).toBeNull();
    // A stored result shows after reload, with no offer and no new request.
    expect(screen.queryByRole("button", { name: "Check sources" })).toBeNull();
  });
});

describe("External check limit and errors", () => {
  it("shows the limit line instead of the offer once today's checks are used", async () => {
    const calls = serve(meWith({ enabled: true, used: 10, limit: 10 }), saved());
    await open();
    expect(screen.getByText("You have used today's 10 external checks. They reset at midnight UTC.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Check sources" })).toBeNull();
    expect(calls.some((c) => c.url.includes("external-check"))).toBe(false);
  });

  it("shows the limit line when the API answers 429 for the daily cap", async () => {
    serve(meWith({ enabled: true, used: 3, limit: 10 }), saved(), (url) =>
      url.pathname === checkPath ? json({ error: "You have used today's 10 external checks. They reset at midnight UTC." }, 429) : undefined,
    );
    await open();
    fireEvent.click(screen.getByRole("button", { name: "Check sources" }));
    expect(await screen.findByText("You have used today's 10 external checks. They reset at midnight UTC.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Check sources" })).toBeNull();
  });

  it("says Cradle is busy for a 429 that is not the daily limit", async () => {
    const busy = [
      json({ error: "Wait for your current check to finish, then try again.", code: "busy" }, 429),
      json({ error: "Too many requests in a minute. Wait a moment, then try again.", code: "rate_limited" }, 429),
      json({ error: "Too many requests. Wait a minute, then try again." }, 429),
    ];
    for (const reply of busy) {
      serve(meWith({ enabled: true, used: 0, limit: 10 }), saved(), (url) => (url.pathname === checkPath ? reply : undefined));
      await open();
      fireEvent.click(screen.getByRole("button", { name: "Check sources" }));
      expect(await screen.findByText(CHECK_BUSY)).toBeTruthy();
      expect(CHECK_BUSY).toBe("Cradle is busy. Try the check again in a minute.");
      expect(screen.queryByText(CHECK_ERROR)).toBeNull();
      expect(screen.queryByText(/external checks\. They reset/)).toBeNull();
      cleanup();
      vi.restoreAllMocks();
    }
  });

  it("shows the error sentence, with no retry, for an error result, a refusal or a failed request", async () => {
    for (const reply of [json({ ...RESULT, status: "error", items: [] }), json({ error: "Only answers with sources can be checked." }, 409), json({ error: "Internal error." }, 500)]) {
      const calls = serve(meWith({ enabled: true, used: 0, limit: 10 }), saved(), (url) => (url.pathname === checkPath ? reply : undefined));
      await open();
      fireEvent.click(screen.getByRole("button", { name: "Check sources" }));
      expect(await screen.findByText(CHECK_ERROR)).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Check sources" })).toBeNull();
      expect(screen.queryByRole("button", { name: /try again/i })).toBeNull();
      await waitFor(() => expect(calls.filter((c) => c.url === checkPath)).toHaveLength(1));
      cleanup();
      vi.restoreAllMocks();
    }
  });
});

describe("External check parsing", () => {
  it("keeps only https links without credentials", () => {
    expect(safeHref("https://fda.gov/x")?.href).toBe("https://fda.gov/x");
    for (const bad of ["http://fda.gov", "javascript:alert(1)", "data:text/html,x", "https://u:p@fda.gov", "//fda.gov", "not a url", 7]) expect(safeHref(bad)).toBeNull();
  });

  it("drops unknown verdicts and items with no source, and turns an empty result into an error", () => {
    const parsed = externalCheckOf({ ...RESULT, items: [...RESULT.items, { claim: "x", verdict: "maybe", note: "y", sources: RESULT.items[1]!.sources }] })!;
    expect(parsed.items.map((i) => i.verdict)).toEqual(["agrees", "adds", "differs"]);
    expect(parsed.items[0]!.sources).toHaveLength(1);
    expect(externalCheckOf({ ...RESULT, items: [RESULT.items[3]] })!.status).toBe("error");
    expect(externalCheckOf("nope")).toBeNull();
    expect(checkSteps(parsed)[1]!.title).toBe("Searched the web 3 times");
  });

  it("shows two pages of one site as one source, keeping the first", () => {
    const sources = [
      { url: "https://www.drugs.com/eliquis.html", title: "Eliquis", domain: "drugs.com" },
      { url: "https://www.drugs.com/dosage/eliquis.html", title: "Eliquis dosage", domain: "drugs.com" },
      { url: "https://www.fda.gov/eliquis", title: "FDA", domain: "fda.gov" },
    ];
    const parsed = externalCheckOf({ ...RESULT, items: [{ claim: "Dose", verdict: "agrees", note: "Same.", sources }] })!;
    expect(parsed.items[0]!.sources.map((s) => s.url)).toEqual(["https://www.drugs.com/eliquis.html", "https://www.fda.gov/eliquis"]);
  });

  it("keeps the message id from the done event and from a saved conversation", () => {
    const running: Turn = { id: 1, question: "q", status: "running", stage: "reading", text: "A[1]", passages: [PASSAGE], steps: [], cited: [] };
    const after = applyEvent(running, { event: "done", data: { outcome: "answered", message_id: MID, citations: [{ number: 1 }] } });
    expect(after.messageId).toBe(MID);
    expect(after.status).toBe("answered");
    const [turn] = turnsFrom(saved(RESULT).messages, [PASSAGE]);
    expect(turn!.messageId).toBe(MID);
    expect(turn!.externalCheck?.status).toBe("done");
  });
});
