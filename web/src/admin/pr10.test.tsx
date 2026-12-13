// Netops pages (PR 10): Library, Questions and Activity log, against a faked /api.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { type ActivityRow, bulkResultOf, questionDetailOf, questionsOf, setIdLines, setIdOf } from "./api";
import { duration, embedderName, modelName, storage } from "./format";
import { dayHeading, groupByDay, placeOf, sentenceOf } from "./pages/Activity";
import { stageTime } from "./pages/Questions";

vi.mock("../shared/navigate", () => ({ navigate: vi.fn() }));

const OWNER = { id: "a1", name: "Ops Ada", email: "ops-ada@cradlenest.app", kind: "admin", session_expires_at: "2026-12-12T15:42:00Z" };
const ref = (id: string, name: string, email: string, initials: string) => ({ id, name, email, initials, avatar_url: null });
const now = new Date();
const iso = (daysAgo: number, h = 11, m = 14) => {
  const d = new Date(now);
  d.setDate(d.getDate() - daysAgo);
  d.setHours(h, m, 0, 0);
  return d.toISOString();
};

const LIBRARY = {
  summary: { shared: 12, people: 384, people_this_period: 46, passages: 41206, storage_bytes: 6.2 * 1024 ** 3, storage_cap_bytes: 50 * 1024 ** 3 },
  counts: { all: 396, shared: 12, people: 384, failed: 3 },
  total: 396,
  limit: 20,
  offset: 0,
  rows: [
    { id: "d1", title: "Glucophage (metformin)", source: "DailyMed, set 4a0166c7", owner: null, visibility: "shared", pages: 38, passages: 112, cited_14d: 812, status: "ready", error: null, added: "2026-11-20T10:00:00Z" },
    { id: "d2", title: "Trial protocol v2.pdf", source: "Upload, 3.1 MB", owner: ref("u1", "Sam Patel", "sam@gmail.com", "SP"), visibility: "private", pages: 38, passages: 0, cited_14d: 0, status: "processing", error: null, added: iso(0) },
    { id: "d3", title: "Scan of leaflet.pdf", source: "Upload, 8.4 MB", owner: ref("u2", "Tunde Bello", "tunde@gmail.com", "TB"), visibility: "private", pages: 2, passages: 0, cited_14d: 0, status: "failed", error: "No text found", added: iso(0) },
  ],
};

const INDEX = {
  model: "voyage-3.5",
  dimensions: 1024,
  passages: 41206,
  splitting: "One per label section, split at about 800 tokens",
  search: "Meaning and exact words together, results merged",
  last_rebuilt: { finished_at: "2026-11-20T15:12:00Z", seconds: 240, passages: 41206, actor: ref("a2", "Tunde", "ops-tunde@cradlenest.app", "OT") },
  running: null,
  estimate: { seconds: 240, cost_usd: 0.6 },
};

const QUESTIONS = {
  counts: { all: 2406, cited: 2190, not_in_documents: 168, safety: 36, failed: 12 },
  total: 2406,
  limit: 20,
  offset: 0,
  rows: [
    { id: "q1", at: iso(0, 10, 42), user: ref("u3", "Ada Obi", "ada.obi@gmail.com", "AO"), question: "What is the starting dose of metformin for adults?", outcome: "answered", sources: 3, latency_ms: 1800, tokens: 2310, cost_usd: 0.011 },
    // Safety and declined rows that wrongly carry a name and text: both must stay hidden.
    { id: "q2", at: iso(0, 10, 58), user: ref("u9", "LEAKED NAME", "leak@gmail.com", "LN"), question: "SECRET QUESTION TEXT", outcome: "safety", sources: 0, latency_ms: 300, tokens: 0, cost_usd: 0 },
    { id: "q3", at: iso(0, 11, 0), user: ref("u8", "OTHER LEAK", "leak2@gmail.com", "OL"), question: "DECLINED SECRET", outcome: "declined", sources: 0, latency_ms: 200, tokens: 0, cost_usd: 0 },
    { id: "q4", at: iso(0, 10, 44), user: ref("u4", "Tunde Bello", "tunde@gmail.com", "TB"), question: "Is metformin safe to give to dogs?", outcome: "not_in_documents", sources: 0, latency_ms: 400, tokens: 380, cost_usd: 0.002 },
  ],
};

const DETAIL = {
  id: "q1",
  at: iso(0, 10, 42),
  user: ref("u3", "Ada Obi", "ada.obi@gmail.com", "AO"),
  question: "What is the starting dose of metformin for adults?",
  answer: "Adults usually start on 500 mg twice a day [1]. Do not use with severe kidney impairment [2].",
  outcome: "answered",
  sources: [
    { n: 1, document_title: "Glucophage (metformin)", section: "2.1 Recommended dosing", page: 3 },
    { n: 2, document_title: "Glucophage (metformin)", section: "4 Contraindications", page: 5 },
  ],
  // An old row: the safety check was not timed then.
  timing: { safety_ms: null, search_ms: 210, write_ms: null, total_ms: 1800 },
  model: "claude-sonnet-5-5",
  tokens_in: 1940,
  tokens_out: 370,
  cost_usd: 0.011,
  request_id: "req_7f3a91c2",
  documents_searched: 4,
};

const ACTIVITY = {
  total: 7,
  limit: 20,
  offset: 0,
  rows: [
    { id: 7, at: iso(0, 11, 14), actor: { name: "Ops Ada", email: "ops-ada@cradlenest.app" }, action: "user.suspend", target: { type: "user", id: "u5", label: "Jordan Lee" }, reason: "Repeated automated questions", details: {}, city: "Chicago", browser: "Safari", os: "macOS" },
    { id: 6, at: iso(0, 11, 2), actor: { name: "Ops Ada", email: "ops-ada@cradlenest.app" }, action: "user.limit", target: { type: "user", id: "u1", label: "Sam Patel" }, reason: "Formulary review", details: { from: 50, to: 80, default: 50 }, city: "Chicago", browser: "Safari", os: "macOS" },
    { id: 5, at: iso(0, 10, 31), actor: { name: "Ops Ada", email: "ops-ada@cradlenest.app" }, action: "admin.signin", target: { type: null, id: null, label: null }, reason: null, details: { scope: "admin" }, city: "Chicago", browser: "Safari", os: "macOS" },
    { id: 4, at: iso(1, 18, 22), actor: null, action: "signin.refused", target: { type: "google_account", id: "g1", label: "ada.obi@gmail.com" }, reason: "Personal account, not on the admin list", details: { scope: "admin", email: "ada.obi@gmail.com" }, city: null, browser: null, os: null },
    { id: 3, at: iso(1, 15, 12), actor: { name: "Tunde", email: "ops-tunde@cradlenest.app" }, action: "index.rebuild_finish", target: { type: "index", id: null, label: null }, reason: null, details: { passages: 41206, seconds: 240 }, city: "Lagos", browser: "Chrome", os: "Windows" },
    { id: 2, at: iso(1, 15, 10), actor: { name: "Tunde", email: "ops-tunde@cradlenest.app" }, action: "document.shared_upload", target: { type: "document", id: "d4", label: "<img src=x onerror=alert(1)>" }, reason: null, details: {}, city: "Lagos", browser: "Chrome", os: "Windows" },
    { id: 1, at: iso(5, 9, 5), actor: { name: "Tunde", email: "ops-tunde@cradlenest.app" }, action: "settings.something_new", target: { type: null, id: null, label: null }, reason: null, details: {}, city: null, browser: null, os: null },
  ],
};

type Call = { url: string; method: string; body: unknown };
let calls: Call[] = [];
let index: unknown = INDEX;
let library: unknown = LIBRARY;
let replies: Record<string, { status: number; body: unknown }> = {};

function api() {
  calls = [];
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const raw = init?.body;
    const body = raw instanceof FormData ? raw : raw ? JSON.parse(String(raw)) : undefined;
    calls.push({ url, method, body });
    const ok = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status });
    const fixed = replies[`${method} ${url.split("?")[0]}`];
    if (fixed) return ok(fixed.body, fixed.status);
    if (url === "/api/me") return ok(OWNER);
    if (url.startsWith("/api/admin/library?")) return ok(library);
    if (url === "/api/admin/index") return ok(index);
    if (url.startsWith("/api/admin/questions?")) return ok(QUESTIONS);
    if (url === "/api/admin/questions/q1") return ok(DETAIL);
    if (url.startsWith("/api/admin/questions/")) return ok({ error: "Not found" }, 404);
    if (url.startsWith("/api/admin/activity?")) return ok(ACTIVITY);
    if (method === "DELETE") return new Response(null, { status: 204 });
    if (method === "POST") return ok({}, url.endsWith("/rebuild") ? 202 : 201);
    return ok({}, 404);
  });
}

const at = (path: string) => window.history.replaceState(null, "", path);
const lastCall = (part: string, method = "GET") => [...calls].reverse().find((c) => c.url.includes(part) && c.method === method);
const dialog = (id: string) => document.getElementById(id) as HTMLDialogElement;
const params = (url: string) => Object.fromEntries(new URL(url, "https://netops.test").searchParams);
const rowOf = (text: string) => screen.getByText(text).closest("tr") as HTMLElement;

beforeEach(() => {
  localStorage.clear();
  index = INDEX;
  library = LIBRARY;
  replies = {};
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
  at("/");
  document.body.className = "";
});

describe("helpers", () => {
  it("formats storage, durations and stage times", () => {
    expect(storage(6.2 * 1024 ** 3)).toBe("6.2 GB");
    expect(storage(50 * 1024 ** 3)).toBe("50 GB");
    expect(storage(340 * 1024 ** 2)).toBe("340 MB");
    expect(duration(240)).toBe("4 minutes");
    expect(duration(40)).toBe("40 seconds");
    expect(stageTime(70)).toBe("70 ms");
    expect(stageTime(1520)).toBe("1.52 s");
    expect(stageTime(null)).toBe("-");
  });

  it("names answer models as the mockup does", () => {
    expect(modelName("claude-sonnet-5-5")).toBe("Claude Sonnet 5.5");
    expect(modelName("claude-haiku-5")).toBe("Claude Haiku 5");
    expect(modelName("claude-sonnet-5-5-20261201")).toBe("claude-sonnet-5-5-20261201");
    expect(modelName("gpt-x")).toBe("gpt-x");
    expect(embedderName("voyage-3.5")).toBe("Voyage");
    expect(embedderName("text-embed-x")).toBe("text-embed-x");
  });

  it("checks DailyMed set IDs", () => {
    expect(setIdOf(" 4A0166C7-1234-4ABC-8DEF-0123456789AB ")).toBe("4a0166c7-1234-4abc-8def-0123456789ab");
    expect(setIdOf("4a0166c7")).toBeNull();
    expect(setIdOf("4a0166c7-1234-4abc-8def-0123456789ab/../x")).toBeNull();
  });

  it("never keeps a person or question on a safety or declined row, and has no detail for one", () => {
    const list = questionsOf(QUESTIONS);
    for (const row of list.items.filter((q) => q.hidden)) {
      expect(row.user).toBeNull();
      expect(row.question).toBeNull();
      expect(row.outcome).toBe("safety");
    }
    expect(list.items.filter((q) => q.hidden).length).toBe(2);
    expect(questionDetailOf({ ...DETAIL, outcome: "safety" })).toBeNull();
    expect(questionDetailOf({ ...DETAIL, outcome: "declined" })).toBeNull();
  });

  it("writes places and day headings", () => {
    expect(placeOf({ city: "Chicago", browser: "Safari", os: "macOS" })).toBe("From Chicago, Safari on macOS");
    expect(placeOf({ city: null, browser: "Chrome", os: "Windows" })).toBe("Chrome on Windows");
    expect(placeOf({ city: "Lagos", browser: null, os: null })).toBe("From Lagos");
    expect(placeOf({ city: null, browser: null, os: null })).toBe("");
    const ref0 = new Date("2026-12-10T12:00:00");
    expect(dayHeading("2026-12-10T08:00:00", ref0)).toBe("Today");
    expect(dayHeading("2026-12-09T23:00:00", ref0)).toBe("Yesterday");
    expect(dayHeading("2026-12-07T09:00:00", ref0)).toBe("Monday, December 7");
    const rows = ["2026-12-10T09:00:00", "2026-12-10T08:00:00", "2026-12-09T08:00:00"].map((a, i) => ({
      id: String(i), at: a, actor: null, action: "x", target: { type: null, id: null, label: null }, reason: null, details: {}, city: null, browser: null, os: null,
    }));
    expect(groupByDay(rows, ref0).map((g) => [g.day, g.items.length])).toEqual([["Today", 2], ["Yesterday", 1]]);
  });
});

describe("library", () => {
  it("renders the numbers, rows, statuses, index panel and rail count", async () => {
    api();
    at("/library");
    render(<App />);
    expect(await screen.findByText("Glucophage (metformin)")).toBeTruthy();
    expect(document.title).toBe("Library, Cradle netops");
    expect(document.body.classList.contains("page-netops-library")).toBe(true);
    expect(screen.getByText("384")).toBeTruthy();
    expect(screen.getByText("46 this period")).toBeTruthy();
    expect(screen.getByText("41,206")).toBeTruthy();
    expect(screen.getByText("6.2 GB")).toBeTruthy();
    expect(screen.getByText("Of 50 GB")).toBeTruthy();
    expect(screen.getByRole("button", { name: "All 396" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Could not read 3" })).toBeTruthy();
    expect(screen.getByText("DailyMed, set 4a0166c7")).toBeTruthy();
    expect(within(rowOf("Glucophage (metformin)")).getByText("Shared")).toBeTruthy();
    expect(within(rowOf("Trial protocol v2.pdf")).getByText("Sam Patel")).toBeTruthy();
    expect(within(rowOf("Trial protocol v2.pdf")).getByText("Reading")).toBeTruthy();
    expect(within(rowOf("Trial protocol v2.pdf")).getByText("Today")).toBeTruthy();
    expect(within(rowOf("Scan of leaflet.pdf")).getByText("Could not read").getAttribute("title")).toBe("No text found");
    expect(screen.getByText("Showing 1 to 20 of 396")).toBeTruthy();
    // The rail shows the shared label count beside Library, which is the current page.
    const rail = screen.getAllByRole("link", { name: /Library/ })[0]!;
    expect(rail.className).toBe("on");
    expect(within(rail).getByText("12")).toBeTruthy();
    expect(await screen.findByText("Voyage, 1,024 dimensions")).toBeTruthy();
    expect(screen.getByText("One per label section, split at about 800 tokens")).toBeTruthy();
    expect(screen.getByText(/November 20, 2026, took 4 minutes/)).toBeTruthy();
    expect(lastCall("/api/admin/library")!.url).toBe("/api/admin/library?filter=all&limit=20&offset=0");
  });

  it("filters, searches and pages with the right query", async () => {
    api();
    at("/library");
    render(<App />);
    await screen.findByText("Glucophage (metformin)");
    fireEvent.click(screen.getByRole("button", { name: "Added by people 384" }));
    await waitFor(() => expect(params(lastCall("/api/admin/library")!.url).filter).toBe("people"));
    fireEvent.change(screen.getByPlaceholderText("Search by name or owner"), { target: { value: " sam " } });
    await waitFor(() => expect(params(lastCall("/api/admin/library")!.url)).toEqual({ filter: "people", q: "sam", limit: "20", offset: "0" }));
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    await waitFor(() => expect(params(lastCall("/api/admin/library")!.url).offset).toBe("20"));
  });

  it("gives shared labels Rename, Reprocess and Delete, and people's documents only View person", async () => {
    api();
    at("/library");
    render(<App />);
    await screen.findByText("Glucophage (metformin)");

    fireEvent.click(screen.getByRole("button", { name: "More actions for Glucophage (metformin)" }));
    let menu = screen.getByRole("menu");
    expect(within(menu).getAllByRole("menuitem").map((b) => b.textContent)).toEqual(["Rename", "Reprocess", "Delete"]);
    fireEvent.click(within(menu).getByRole("menuitem", { name: "Reprocess" }));
    await waitFor(() => expect(lastCall("/api/admin/documents/d1/reprocess", "POST")).toBeTruthy());
    expect(screen.queryByRole("menu")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "More actions for Glucophage (metformin)" }));
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "Delete" }));
    await waitFor(() => expect(dialog("delete-shared").open).toBe(true));
    expect(within(dialog("delete-shared")).getByText("Delete Glucophage (metformin)?")).toBeTruthy();
    fireEvent.click(within(dialog("delete-shared")).getByRole("button", { name: "Delete label" }));
    await waitFor(() => expect(lastCall("/api/admin/documents/d1", "DELETE")).toBeTruthy());
    await waitFor(() => expect(dialog("delete-shared").open).toBe(false));

    fireEvent.click(screen.getByRole("button", { name: "More actions for Trial protocol v2.pdf" }));
    menu = screen.getByRole("menu");
    expect(within(menu).getAllByRole("menuitem").map((b) => b.textContent)).toEqual(["View person"]);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "More actions for Trial protocol v2.pdf" }));
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "View person" }));
    expect(window.location.pathname).toBe("/users/u1");
    // Nothing was ever sent to change someone's own upload.
    expect(calls.some((c) => c.method !== "GET" && (c.url.includes("/d2") || c.url.includes("/d3")))).toBe(false);
  });

  it("shows a refused delete's message", async () => {
    api();
    replies["DELETE /api/admin/documents/d1"] = { status: 409, body: { error: "This label is still being read." } };
    at("/library");
    render(<App />);
    await screen.findByText("Glucophage (metformin)");
    fireEvent.click(screen.getByRole("button", { name: "More actions for Glucophage (metformin)" }));
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "Delete" }));
    await waitFor(() => expect(dialog("delete-shared").open).toBe(true));
    fireEvent.click(within(dialog("delete-shared")).getByRole("button", { name: "Delete label" }));
    expect(await within(dialog("delete-shared")).findByText("This label is still being read.")).toBeTruthy();
  });

  it("adds a shared label by set ID, refusing a malformed one", async () => {
    api();
    at("/library");
    render(<App />);
    await screen.findByText("Glucophage (metformin)");
    fireEvent.click(screen.getByRole("button", { name: "Add shared label" }));
    const add = dialog("add-shared");
    expect(add.open).toBe(true);
    fireEvent.change(within(add).getByLabelText("DailyMed set ID"), { target: { value: "4a0166c7" } });
    fireEvent.click(within(add).getByRole("button", { name: "Add label" }));
    expect(await within(add).findByRole("alert")).toBeTruthy();
    expect(lastCall("/api/admin/documents", "POST")).toBeUndefined();
    fireEvent.change(within(add).getByLabelText("DailyMed set ID"), { target: { value: "4A0166C7-1234-4ABC-8DEF-0123456789AB" } });
    fireEvent.click(within(add).getByRole("button", { name: "Add label" }));
    await waitFor(() => expect(lastCall("/api/admin/documents/dailymed", "POST")!.body).toEqual({ set_id: "4a0166c7-1234-4abc-8def-0123456789ab" }));
    await waitFor(() => expect(add.open).toBe(false));
  });

  it("adds a shared label from a PDF, and shows the API's refusal", async () => {
    api();
    replies["POST /api/admin/documents"] = { status: 400, body: { error: "This file is not a PDF." } };
    at("/library");
    render(<App />);
    await screen.findByText("Glucophage (metformin)");
    fireEvent.click(screen.getByRole("button", { name: "Add shared label" }));
    const add = dialog("add-shared");
    const pdf = new File(["%PDF-1.7"], "januvia.pdf", { type: "application/pdf" });
    fireEvent.drop(within(add).getByRole("button", { name: "Choose a label PDF" }), { dataTransfer: { files: [pdf] } });
    expect(within(add).getByText("januvia.pdf")).toBeTruthy();
    fireEvent.click(within(add).getByRole("button", { name: "Add label" }));
    expect(await within(add).findByText("This file is not a PDF.")).toBeTruthy();
    const sent = lastCall("/api/admin/documents", "POST")!;
    expect(sent.url).toBe("/api/admin/documents");
    expect((sent.body as FormData).get("file")).toBeInstanceOf(File);
    expect(((sent.body as FormData).get("file") as File).name).toBe("januvia.pdf");
    expect(lastCall("/dailymed", "POST")).toBeUndefined();
  });

  it("rebuilds the index with the live estimate", async () => {
    api();
    at("/library");
    render(<App />);
    await screen.findByText("Voyage, 1,024 dimensions");
    fireEvent.click(screen.getByRole("button", { name: "Rebuild index" }));
    const re = dialog("reindex");
    expect(re.open).toBe(true);
    expect(within(re).getByText("About 4 minutes for 41,206 passages.")).toBeTruthy();
    expect(within(re).getByText("Costs about $0.60 in embedding use.")).toBeTruthy();
    const before = calls.filter((c) => c.url === "/api/admin/index").length;
    expect(before).toBeGreaterThanOrEqual(2); // read again when the dialog opened
    index = { ...INDEX, running: { started_at: iso(0), done: 12000, total: 41206 } };
    fireEvent.click(within(re).getByRole("button", { name: "Rebuild index" }));
    await waitFor(() => expect(lastCall("/api/admin/index/rebuild", "POST")!.body).toEqual({}));
    expect(await screen.findByText("12,000 of 41,206 passages")).toBeTruthy();
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("29");
    expect((screen.getByRole("button", { name: "Rebuilding" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("shows a refused rebuild's message", async () => {
    api();
    replies["POST /api/admin/index/rebuild"] = { status: 409, body: { error: "A rebuild is already running." } };
    at("/library");
    render(<App />);
    await screen.findByText("Voyage, 1,024 dimensions");
    fireEvent.click(screen.getByRole("button", { name: "Rebuild index" }));
    fireEvent.click(within(dialog("reindex")).getByRole("button", { name: "Rebuild index" }));
    expect(await within(dialog("reindex")).findByText("A rebuild is already running.")).toBeTruthy();
  });
});

describe("library additions (PR 11)", () => {
  type Lib = typeof LIBRARY;

  it("renames a shared label: the dialog starts with the title, sends the trimmed title and the row shows it", async () => {
    api();
    replies["PATCH /api/admin/documents/d1"] = { status: 200, body: { id: "d1", title: "Glucophage XR (metformin)" } };
    at("/library");
    render(<App />);
    await screen.findByText("Glucophage (metformin)");
    fireEvent.click(screen.getByRole("button", { name: "More actions for Glucophage (metformin)" }));
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "Rename" }));
    const rename = dialog("rename-shared");
    await waitFor(() => expect(rename.open).toBe(true));
    expect(within(rename).getByText("Rename shared label")).toBeTruthy();
    const field = within(rename).getByLabelText("Title") as HTMLInputElement;
    expect(field.value).toBe("Glucophage (metformin)");
    expect(field.maxLength).toBe(200);
    const save = within(rename).getByRole("button", { name: "Save" }) as HTMLButtonElement;
    // Unchanged or blank titles cannot be saved.
    expect(save.disabled).toBe(true);
    fireEvent.change(field, { target: { value: "   " } });
    expect(save.disabled).toBe(true);

    // The next read of the library carries the new title; the source line is unchanged.
    const lib = library as Lib;
    library = { ...lib, rows: lib.rows.map((r) => (r.id === "d1" ? { ...r, title: "Glucophage XR (metformin)" } : r)) };
    fireEvent.change(field, { target: { value: "  Glucophage XR (metformin)  " } });
    fireEvent.click(save);
    await waitFor(() => expect(lastCall("/api/admin/documents/d1", "PATCH")!.body).toEqual({ title: "Glucophage XR (metformin)" }));
    await waitFor(() => expect(rename.open).toBe(false));
    const row = await waitFor(() => rowOf("Glucophage XR (metformin)"));
    expect(within(row).getByText("DailyMed, set 4a0166c7")).toBeTruthy();
    expect(screen.queryByText("Glucophage (metformin)")).toBeNull();
  });

  it("keeps the rename dialog open with the API's message when a rename is refused", async () => {
    api();
    replies["PATCH /api/admin/documents/d1"] = { status: 400, body: { error: "Use 1 to 200 characters." } };
    at("/library");
    render(<App />);
    await screen.findByText("Glucophage (metformin)");
    fireEvent.click(screen.getByRole("button", { name: "More actions for Glucophage (metformin)" }));
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "Rename" }));
    const rename = dialog("rename-shared");
    await waitFor(() => expect(rename.open).toBe(true));
    fireEvent.change(within(rename).getByLabelText("Title"), { target: { value: "New name" } });
    fireEvent.click(within(rename).getByRole("button", { name: "Save" }));
    expect(await within(rename).findByText("Use 1 to 200 characters.")).toBeTruthy();
    expect(rename.open).toBe(true);
  });

  it("adds several labels: sends the normalised list, shows the accepted count and every skipped reason", async () => {
    api();
    replies["POST /api/admin/documents/dailymed/bulk"] = {
      status: 202,
      body: {
        accepted: ["4a0166c7-1234-4abc-8def-0123456789ab", "5b0166c7-1234-4abc-8def-0123456789ab"],
        skipped: [
          { set_id: "not-a-set-id", reason: "invalid" },
          { set_id: "4a0166c7-1234-4abc-8def-0123456789ab", reason: "duplicate" },
          { set_id: "59743092-1234-4abc-8def-0123456789ab", reason: "already shared" },
        ],
      },
    };
    at("/library");
    render(<App />);
    await screen.findByText("Glucophage (metformin)");
    fireEvent.click(screen.getByRole("button", { name: "Add shared label" }));
    const add = dialog("add-shared");
    fireEvent.click(within(add).getByRole("button", { name: "Add several" }));
    const box = within(add).getByLabelText("DailyMed set IDs") as HTMLTextAreaElement;
    expect(box.tagName).toBe("TEXTAREA");
    expect(box.placeholder).toBe("One set ID per line, up to 50");
    // One ID mode's PDF drop is not offered for several.
    expect(within(add).queryByRole("button", { name: "Choose a label PDF" })).toBeNull();
    fireEvent.change(box, {
      target: {
        value: "  4A0166C7-1234-4ABC-8DEF-0123456789AB \n\n5b0166c7-1234-4abc-8def-0123456789ab\r\nnot-a-set-id\n4a0166c7-1234-4abc-8def-0123456789ab\n59743092-1234-4abc-8def-0123456789AB\n",
      },
    });
    fireEvent.click(within(add).getByRole("button", { name: "Add labels" }));
    await waitFor(() =>
      expect(lastCall("/api/admin/documents/dailymed/bulk", "POST")!.body).toEqual({
        set_ids: [
          "4a0166c7-1234-4abc-8def-0123456789ab",
          "5b0166c7-1234-4abc-8def-0123456789ab",
          "not-a-set-id",
          "4a0166c7-1234-4abc-8def-0123456789ab",
          "59743092-1234-4abc-8def-0123456789ab",
        ],
      }),
    );
    expect(await within(add).findByText("Adding 2 labels. They appear below as each one is read.")).toBeTruthy();
    const skipped = [...add.querySelectorAll(".bulk-skipped li")].map((li) => li.textContent);
    expect(skipped).toEqual([
      "not-a-set-id is not a valid set ID",
      "4a0166c7-1234-4abc-8def-0123456789ab is listed more than once",
      "59743092-1234-4abc-8def-0123456789ab is already shared",
    ]);
    // The dialog stays open to show the result, and the single import route was never used.
    expect(add.open).toBe(true);
    expect(calls.some((c) => c.url === "/api/admin/documents/dailymed")).toBe(false);
    // Closing clears the mode: the next open shows the single set ID field.
    fireEvent.click(within(add.querySelector(".modal-foot") as HTMLElement).getByRole("button", { name: "Close" }));
    expect(add.open).toBe(false);
    // jsdom's dialog stand in does not fire close on its own, as browsers do.
    fireEvent(add, new Event("close"));
    fireEvent.click(screen.getByRole("button", { name: "Add shared label" }));
    expect(within(add).getByLabelText("DailyMed set ID").tagName).toBe("INPUT");
    expect(add.querySelector(".bulk-skipped")).toBeNull();
  });

  it("refuses more than 50 set IDs before sending, and shows a refused bulk request's message", async () => {
    api();
    replies["POST /api/admin/documents/dailymed/bulk"] = { status: 429, body: { error: "One bulk import every 10 minutes. Try again later." } };
    at("/library");
    render(<App />);
    await screen.findByText("Glucophage (metformin)");
    fireEvent.click(screen.getByRole("button", { name: "Add shared label" }));
    const add = dialog("add-shared");
    fireEvent.click(within(add).getByRole("button", { name: "Add several" }));
    const box = within(add).getByLabelText("DailyMed set IDs");
    const many = Array.from({ length: 51 }, (_, i) => `4a0166c7-1234-4abc-8def-${String(i).padStart(12, "0")}`).join("\n");
    fireEvent.change(box, { target: { value: many } });
    fireEvent.click(within(add).getByRole("button", { name: "Add labels" }));
    expect(await within(add).findByText("One set ID per line, up to 50.")).toBeTruthy();
    expect(lastCall("/bulk", "POST")).toBeUndefined();
    fireEvent.change(box, { target: { value: "4a0166c7-1234-4abc-8def-0123456789ab" } });
    fireEvent.click(within(add).getByRole("button", { name: "Add labels" }));
    expect(await within(add).findByText("One bulk import every 10 minutes. Try again later.")).toBeTruthy();
    expect(within(add).queryByText(/^Adding/)).toBeNull();
  });

  it("reads the bulk answer tolerantly and splits the lines", () => {
    expect(bulkResultOf({ accepted: ["a", 3], skipped: [{ set_id: "b", reason: "already_shared" }, { set_id: "c", reason: "odd" }, "x"] })).toEqual({
      accepted: ["a"],
      skipped: [
        { setId: "b", reason: "already_shared" },
        { setId: "c", reason: "other" },
      ],
    });
    expect(bulkResultOf(null)).toEqual({ accepted: [], skipped: [] });
    expect(setIdLines(" A \r\n\n b\n")).toEqual(["a", "b"]);
  });

  it("writes the bulk import sentence, with the skipped count as a second line only when above 0", () => {
    const row = (details: Record<string, unknown>): ActivityRow => ({
      id: "10",
      at: iso(0),
      actor: { name: "Ops Ada", email: "ops-ada@cradlenest.app" },
      action: "document.bulk_import",
      target: { type: null, id: null, label: null },
      reason: null,
      details,
      city: "Chicago",
      browser: "Safari",
      os: "macOS",
    });
    const some = sentenceOf(row({ count: 12, skipped: 3 }));
    render(<p>{some.text}</p>);
    expect(document.querySelector("p")!.textContent).toBe("ops-ada started adding 12 shared labels from DailyMed");
    expect(some.meta).toBe("3 skipped");
    const none = sentenceOf(row({ count: 1, skipped: 0 }));
    expect(none.meta).toBe("From Chicago, Safari on macOS");
    cleanup();
    render(<p>{none.text}</p>);
    expect(document.querySelector("p")!.textContent).toBe("ops-ada started adding 1 shared label from DailyMed");
  });

  it("writes the rename sentence with both titles as text", () => {
    const row: ActivityRow = {
      id: "9",
      at: iso(0),
      actor: { name: "Ops Ada", email: "ops-ada@cradlenest.app" },
      action: "document.rename",
      target: { type: "document", id: "d1", label: "Glucophage XR" },
      reason: null,
      details: { from: "Glucophage", to: "<b>Glucophage XR</b>" },
      city: null,
      browser: null,
      os: null,
    };
    render(<p>{sentenceOf(row).text}</p>);
    expect(document.querySelector("p")!.textContent).toBe("ops-ada renamed the shared label Glucophage to <b>Glucophage XR</b>");
    expect(document.querySelectorAll("p b")).toHaveLength(3);
  });
});

describe("review fixes", () => {
  it("reads the library again every 3 s while a document is being read, and stops when none are", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    api();
    at("/library");
    render(<App />);
    await screen.findByText("Trial protocol v2.pdf");
    const reads = () => calls.filter((c) => c.url.startsWith("/api/admin/library?")).length;
    const first = reads();
    // Everything is ready on the next read.
    library = { ...LIBRARY, rows: LIBRARY.rows.map((r) => ({ ...r, status: "ready" })) };
    await vi.advanceTimersByTimeAsync(3100);
    await waitFor(() => expect(reads()).toBe(first + 1));
    await waitFor(() => expect(screen.queryByText("Reading")).toBeNull());
    await vi.advanceTimersByTimeAsync(7000);
    expect(reads()).toBe(first + 1);
  });

  it("never polls when nothing is being read", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    library = { ...LIBRARY, rows: [LIBRARY.rows[0]] };
    api();
    at("/library");
    render(<App />);
    await screen.findByText("Glucophage (metformin)");
    const reads = calls.filter((c) => c.url.startsWith("/api/admin/library?")).length;
    await vi.advanceTimersByTimeAsync(7000);
    expect(calls.filter((c) => c.url.startsWith("/api/admin/library?")).length).toBe(reads);
  });

  it("shows the last failed rebuild and holds the button during the cooldown", async () => {
    const until = new Date(Date.now() + 10 * 60000).toISOString();
    index = { ...INDEX, last_failed: { finished_at: new Date(Date.now() - 5 * 60000).toISOString(), error: "Voyage refused the request.", actor: null }, cooldown_until: until };
    api();
    at("/library");
    render(<App />);
    expect(await screen.findByText("Last rebuild failed 5 min ago: Voyage refused the request.")).toBeTruthy();
    const button = screen.getByRole("button", { name: "Rebuild index" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.title).toMatch(/^Available again \d{2}:\d{2}$/);
  });

  it("keeps the button when the cooldown has passed and nothing failed", async () => {
    index = { ...INDEX, last_failed: null, cooldown_until: new Date(Date.now() - 60000).toISOString() };
    api();
    at("/library");
    render(<App />);
    await screen.findByText("Voyage, 1,024 dimensions");
    const button = screen.getByRole("button", { name: "Rebuild index" }) as HTMLButtonElement;
    expect(button.disabled).toBe(false);
    expect(button.title).toBe("");
    expect(screen.queryByText(/Last rebuild failed/)).toBeNull();
  });

  it("caps the search fields at the API's lengths", async () => {
    api();
    for (const [path, placeholder, max] of [
      ["/library", "Search by name or owner", "100"],
      ["/questions", "Search question text or person", "200"],
      ["/activity", "Search by admin, person or action", "100"],
    ] as const) {
      at(path);
      render(<App />);
      expect((await screen.findByPlaceholderText(placeholder)).getAttribute("maxlength")).toBe(max);
      cleanup();
    }
  });
});

describe("questions", () => {
  it("renders rows and hides every safety and declined row's person and question", async () => {
    api();
    at("/questions");
    render(<App />);
    expect(await screen.findByText("What is the starting dose of metformin for adults?")).toBeTruthy();
    expect(screen.getByText("2,406 in the last 14 days. Click a row for the full answer, sources and timing.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Safety 36" })).toBeTruthy();
    expect(screen.getByText("Cited, 3")).toBeTruthy();
    expect(screen.getByText("Not in documents")).toBeTruthy();
    expect(screen.getAllByText("Hidden").length).toBe(2);
    expect(screen.getAllByText("Hidden for privacy: safety response shown").length).toBe(2);
    expect(screen.getAllByText("Safety response").length).toBe(2);
    for (const leak of ["LEAKED NAME", "SECRET QUESTION TEXT", "OTHER LEAK", "DECLINED SECRET"]) expect(document.body.textContent).not.toContain(leak);
    // A hidden row opens nothing and asks for no detail.
    fireEvent.click(screen.getAllByText("Hidden")[0]!);
    expect(calls.some((c) => c.url.startsWith("/api/admin/questions/q2") || c.url.startsWith("/api/admin/questions/q3"))).toBe(false);
    expect(document.body.classList.contains("drawer-collapsed")).toBe(true);
  });

  it("sends the period, filter and search, and the CSV link carries them", async () => {
    api();
    at("/questions");
    render(<App />);
    await screen.findByText("What is the starting dose of metformin for adults?");
    expect(params(lastCall("/api/admin/questions?")!.url)).toEqual({ days: "14", filter: "all", limit: "20", offset: "0" });
    expect(screen.getByRole("link", { name: "Export CSV" }).getAttribute("href")).toBe("/api/admin/questions/export.csv?days=14&filter=all");
    fireEvent.click(screen.getByRole("button", { name: "30 days" }));
    fireEvent.click(screen.getByRole("button", { name: "Not in documents 168" }));
    fireEvent.change(screen.getByPlaceholderText("Search question text or person"), { target: { value: "dose & dogs" } });
    await waitFor(() =>
      expect(params(lastCall("/api/admin/questions?")!.url)).toEqual({ days: "30", filter: "not_in_documents", q: "dose & dogs", limit: "20", offset: "0" }),
    );
    const href = screen.getByRole("link", { name: "Export CSV" }).getAttribute("href")!;
    expect(href.startsWith("/api/admin/questions/export.csv?")).toBe(true);
    expect(params(href)).toEqual({ days: "30", filter: "not_in_documents", q: "dose & dogs" });
    expect(screen.getByRole("link", { name: "Export CSV" }).hasAttribute("download")).toBe(true);
  });

  it("opens the detail with sources, timing (a dash for a stage not stored) and request", async () => {
    api();
    at("/questions");
    render(<App />);
    await screen.findByText("What is the starting dose of metformin for adults?");
    expect(document.body.classList.contains("drawer-collapsed")).toBe(true);
    fireEvent.click(rowOf("What is the starting dose of metformin for adults?"));
    const sheet = (await screen.findByRole("heading", { name: "Question from Ada Obi" })).closest("aside")!;
    expect(document.body.classList.contains("drawer-collapsed")).toBe(false);
    expect(lastCall("/api/admin/questions/q1")).toBeTruthy();
    expect(await within(sheet).findByText("Answered with 2 sources")).toBeTruthy();
    expect(within(sheet).getByText(/4 documents searched/)).toBeTruthy();
    expect(within(sheet).getByText("2.1")).toBeTruthy();
    expect(within(sheet).getByText("4")).toBeTruthy();
    expect(within(sheet).getByText("Where the 1.8 seconds went")).toBeTruthy();
    expect(within(sheet).getByText("210 ms")).toBeTruthy();
    expect(within(sheet).getAllByText("-").length).toBe(2); // safety check and writing were not stored
    expect(sheet.querySelectorAll(".timing i").length).toBe(1);
    expect(within(sheet).getByText("1,940, 370")).toBeTruthy();
    expect(within(sheet).getByText("req_7f3a91c2")).toBeTruthy();
    expect(within(sheet).getByText("Claude Sonnet 5.5")).toBeTruthy();
    expect(within(sheet).getByRole("link", { name: "View person" }).getAttribute("href")).toBe("/users/u3");
    fireEvent.click(within(sheet).getByRole("button", { name: "Close" }));
    expect(document.body.classList.contains("drawer-collapsed")).toBe(true);
  });
});

describe("activity log", () => {
  it("groups by day and writes one sentence per action", async () => {
    api();
    at("/activity");
    render(<App />);
    expect(await screen.findByText("Repeated automated questions")).toBeTruthy();
    const days = [...document.querySelectorAll(".day-h")].map((d) => d.textContent);
    expect(days.slice(0, 2)).toEqual(["Today", "Yesterday"]);
    expect(days.length).toBe(3);
    const text = [...document.querySelectorAll(".entry p")].map((p) => p.textContent);
    expect(text).toEqual([
      "ops-ada suspended Jordan Lee",
      "ops-ada changed Sam Patel's daily limit from 50 to 80",
      "ops-ada signed in to netops",
      "Refused a netops sign in from ada.obi@gmail.com",
      "ops-tunde rebuilt the search index",
      "ops-tunde added the shared label <img src=x onerror=alert(1)>",
      "ops-tunde recorded settings something new",
    ]);
    expect(document.querySelector("img[src='x']")).toBeNull();
    expect(screen.getAllByText("From Chicago, Safari on macOS").length).toBe(2);
    expect(screen.getByText("Google account ops-ada@cradlenest.app, from Chicago")).toBeTruthy();
    expect(screen.getByText("Personal account, not on the admin list")).toBeTruthy();
    expect(screen.getByText("41,206 passages, finished in 4 minutes")).toBeTruthy();
    expect(screen.getByText("Entries cannot be edited or deleted from Cradle. They are kept for one year.")).toBeTruthy();
    expect(screen.getByText("Showing 1 to 7 of 7")).toBeTruthy();
  });

  it("sends the filter and search, and the CSV link carries them", async () => {
    api();
    at("/activity");
    render(<App />);
    await screen.findByText("Repeated automated questions");
    expect(params(lastCall("/api/admin/activity?")!.url)).toEqual({ filter: "all", limit: "20", offset: "0" });
    expect(screen.getByRole("link", { name: "Export CSV" }).getAttribute("href")).toBe("/api/admin/activity/export.csv?filter=all");
    fireEvent.click(screen.getByRole("button", { name: "Sign ins" }));
    fireEvent.change(screen.getByPlaceholderText("Search by admin, person or action"), { target: { value: "ada" } });
    await waitFor(() => expect(params(lastCall("/api/admin/activity?")!.url)).toEqual({ filter: "signins", q: "ada", limit: "20", offset: "0" }));
    expect(screen.getByRole("link", { name: "Export CSV" }).getAttribute("href")).toBe("/api/admin/activity/export.csv?filter=signins&q=ada");
  });
});
