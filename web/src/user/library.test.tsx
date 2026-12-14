// The Library page, the Add documents sheet, the document sheet, the remove dialog and the public label
// catalogue, through the whole user app with every /api request answered by URL and uploads through a fake
// XMLHttpRequest.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import type { Doc } from "./chat/types";
import { addedLabel, isReading, mergeCataloguePage, timeLeft } from "./library";

const ME = { id: "1", name: "Ada Obi", email: "ada@example.com", kind: "user", session_expires_at: "2026-12-12T15:42:00Z", questions_left_today: 18, daily_question_limit: 50 };
const TODAY = new Date().toISOString();

const doc = (id: string, title: string, extra: Partial<Doc> = {}): Doc => ({
  id,
  title,
  page_count: 38,
  status: "ready",
  kind: "label",
  mime_type: "application/pdf",
  error: null,
  section_count: 112,
  times_cited: 41,
  progress: null,
  created_at: "2026-12-03T12:00:00Z",
  ...extra,
});

const GLUCOPHAGE = doc("d1", "Glucophage (metformin)");
const NOTES = doc("d2", "Study notes", { kind: "upload", mime_type: "text/plain", page_count: null, section_count: 9, times_cited: 1 });
const PROTOCOL = doc("d3", "My trial protocol.pdf", {
  kind: "upload",
  status: "processing",
  section_count: null,
  times_cited: 0,
  progress: { pages_done: 22, page_count: 38, seconds_left: 18 },
});
const LEAFLET = doc("d4", "Scan of leaflet.pdf", {
  kind: "upload",
  status: "failed",
  page_count: 2,
  section_count: null,
  times_cited: 0,
  error: "No text found. Export a text PDF and add it again.",
  created_at: TODAY,
});
const JANUVIA = { id: "s1", title: "Januvia (sitagliptin)", page_count: 24 };
const SECTIONS = [
  { label: "1 Indications and usage", page: 2 },
  { label: "2.1 Adult dosage", page: 3 },
  { label: "5.1 Lactic acidosis", page: 6 },
];

type Call = { url: string; method: string; body: string | null };
type Route = (url: URL, call: Call) => Response | Promise<Response> | undefined;

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

/** The server: a mutable document list and catalogue, plus a per test route for anything else. */
function serve(start: Doc[], route: Route = () => undefined) {
  const state = { docs: [...start], catalogue: [JANUVIA] as { id: string; title: string; page_count: number }[] };
  const calls: Call[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const call = { url: String(input), method: init?.method ?? "GET", body: typeof init?.body === "string" ? init.body : null };
    calls.push(call);
    const url = new URL(call.url, "http://cradle.test");
    const own = route(url, call);
    if (own) return Promise.resolve(own);
    if (url.pathname === "/api/me") return Promise.resolve(json(ME));
    if (url.pathname === "/api/documents" && call.method === "GET") return Promise.resolve(json(state.docs));
    if (url.pathname === "/api/conversations") return Promise.resolve(json({ items: [], next_cursor: null, total_30_days: 0 }));
    if (url.pathname === "/api/library/catalogue") {
      // As the API: title match on q, ordered by title, paged by limit and offset, with the total that match.
      const q = (url.searchParams.get("q") ?? "").toLowerCase();
      const limit = Number(url.searchParams.get("limit") ?? 24);
      const offset = Number(url.searchParams.get("offset") ?? 0);
      const match = state.catalogue.filter((c) => c.title.toLowerCase().includes(q)).sort((a, b) => a.title.localeCompare(b.title));
      return Promise.resolve(json({ rows: match.slice(offset, offset + limit), total: match.length }));
    }
    const one = /^\/api\/documents\/(.+)$/.exec(url.pathname);
    if (one && call.method === "GET") {
      const found = state.docs.find((d) => d.id === one[1]);
      return Promise.resolve(found ? json({ ...found, sections: found.status === "ready" ? SECTIONS : null }) : json({ error: "Document not found." }, 404));
    }
    if (one && call.method === "DELETE") {
      const found = state.docs.find((d) => d.id === one[1]);
      state.docs = state.docs.filter((d) => d.id !== one[1]);
      if (found?.kind === "label") state.catalogue.push({ id: found.id, title: found.title, page_count: found.page_count ?? 0 });
      return Promise.resolve(new Response(null, { status: found ? 204 : 404 }));
    }
    return Promise.resolve(json({ error: "Not found." }, 404));
  });
  const count = (path: string, method = "GET") => calls.filter((c) => c.url.split("?")[0] === path && c.method === method).length;
  return { state, calls, count };
}

/** A fake XMLHttpRequest: each upload waits until the test answers it. */
class FakeXhr {
  static all: FakeXhr[] = [];
  method = "";
  url = "";
  status = 0;
  responseText = "";
  body: FormData | null = null;
  upload: { onprogress: ((e: { lengthComputable: boolean; loaded: number; total: number }) => void) | null } = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor() {
    FakeXhr.all.push(this);
  }
  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }
  setRequestHeader() {}
  send(body: FormData) {
    this.body = body;
  }
  progress(loaded: number, total: number) {
    act(() => this.upload.onprogress?.({ lengthComputable: true, loaded, total }));
  }
  async respond(status: number, body: unknown) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    await act(async () => this.onload?.());
  }
}

/** Lets pending fetch answers through while timers are faked (setImmediate stays real). */
async function flush() {
  for (let i = 0; i < 6; i++) await act(() => new Promise<void>((resolve) => setImmediate(resolve)));
}

const go = (path: string) => window.history.replaceState(null, "", path);
const fileInput = () => document.querySelector<HTMLInputElement>("#upload input[type=file]")!;
const choose = (...files: File[]) => fireEvent.change(fileInput(), { target: { files } });
const pdf = (name: string) => new File(["%PDF-1.7 test"], name, { type: "application/pdf" });
const cards = () => Array.from(document.querySelectorAll<HTMLElement>(".lib .doc"));

beforeEach(() => {
  localStorage.clear();
  FakeXhr.all = [];
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  go("/library");
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  go("/");
  document.body.className = "";
});

describe("library page", () => {
  it("lists the documents with counts, filters and search", async () => {
    serve([GLUCOPHAGE, NOTES, PROTOCOL, LEAFLET]);
    render(<App />);
    expect(await screen.findByText("3 documents, 76 pages. Cradle answers only from what is here.")).toBeTruthy();
    expect(document.body.classList.contains("page-library")).toBe(true);
    for (const name of ["All 4", "Ready 2", "Reading 1", "Needs attention 1"]) expect(screen.getByRole("button", { name })).toBeTruthy();
    expect(cards()).toHaveLength(4);
    expect(screen.getByText("FDA label, 38 pages, 112 sections")).toBeTruthy();
    expect(screen.getByText("Uploaded text file, 9 sections")).toBeTruthy();
    expect(screen.getByText("Cited 41 times")).toBeTruthy();
    expect(screen.getByText("Cited once")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Ready 2" }));
    expect(cards().map((c) => c.querySelector("b")!.textContent)).toEqual(["Glucophage (metformin)", "Study notes"]);
    fireEvent.click(screen.getByRole("button", { name: "Needs attention 1" }));
    expect(cards().map((c) => c.querySelector("b")!.textContent)).toEqual(["Scan of leaflet.pdf"]);

    fireEvent.click(screen.getByRole("button", { name: "All 4" }));
    fireEvent.change(screen.getByPlaceholderText("Search your documents"), { target: { value: "gluco" } });
    expect(cards().map((c) => c.querySelector("b")!.textContent)).toEqual(["Glucophage (metformin)"]);
    fireEvent.change(screen.getByPlaceholderText("Search your documents"), { target: { value: "insulin" } });
    expect(cards()).toHaveLength(0);
    expect(screen.getByText('Nothing matches "insulin"')).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show all documents" }));
    expect(cards()).toHaveLength(4);
  });

  it("shows a reading card with its page and time left, and a failed card with the stored error", async () => {
    serve([PROTOCOL, LEAFLET]);
    render(<App />);
    await screen.findByText("Reading page 22 of 38");
    const reading = within(document.querySelector(".lib")!).getByText("My trial protocol.pdf").closest("button")!;
    expect(within(reading).getByText("Reading")).toBeTruthy();
    expect(within(reading).getByText("Reading page 22 of 38")).toBeTruthy();
    expect(within(reading).getByText("About 20 seconds left")).toBeTruthy();
    expect(reading.querySelector<HTMLElement>(".progress i")!.style.width).toBe("58%");
    const failed = within(document.querySelector(".lib")!).getByText("Scan of leaflet.pdf").closest("button")!;
    expect(failed.classList.contains("failed")).toBe(true);
    expect(within(failed).getByText("Could not read")).toBeTruthy();
    expect(within(failed).getByText("No text found. Export a text PDF and add it again.")).toBeTruthy();
    expect(within(failed).getByText("Added today")).toBeTruthy();
  });

  it("treats a label queued in a bulk import as being read: card, filter count, sidebar bar and polling", async () => {
    const QUEUED = doc("q1", "DailyMed set 4a0166c7", { status: "queued", page_count: null, section_count: null, times_cited: 0, progress: null });
    const server = serve([QUEUED, NOTES]);
    render(<App />);
    expect(isReading(QUEUED)).toBe(true);
    await waitFor(() => expect(cards()).toHaveLength(2));
    const card = cards().find((c) => c.textContent?.includes("DailyMed set 4a0166c7"))!;
    expect(within(card).getByText("Reading")).toBeTruthy();
    expect(card.classList.contains("failed")).toBe(false);
    expect(screen.getByRole("button", { name: "Reading 1" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Needs attention 0" })).toBeTruthy();
    const side = within(document.querySelector(".side .docs")!).getByText("DailyMed set 4a0166c7").closest("li")!;
    expect(side.querySelector(".progress")).not.toBeNull();
    // A queued label keeps the list polling until it is read.
    const before = server.count("/api/documents");
    await waitFor(() => expect(server.count("/api/documents")).toBeGreaterThan(before), { timeout: 3500 });
  });

  it("shows the first visit card when the library is empty", async () => {
    serve([]);
    render(<App />);
    expect(await screen.findByText("Add your first document")).toBeTruthy();
    fireEvent.click(within(document.querySelector(".state")!).getByRole("button", { name: "Add documents" }));
    expect(document.querySelector<HTMLDialogElement>("#upload")!.open).toBe(true);
  });

  it("words time left and added dates as plain sentences", () => {
    expect(timeLeft(18)).toBe("About 20 seconds left");
    expect(timeLeft(2)).toBe("About 5 seconds left");
    expect(timeLeft(61)).toBe("About 2 minutes left");
    const now = new Date(2026, 11, 12, 10);
    expect(addedLabel(new Date(2026, 11, 11, 9).toISOString(), now)).toBe("Added yesterday");
    expect(addedLabel(new Date(2026, 11, 3, 9).toISOString(), now)).toBe("Added December 3");
  });
});

describe("polling while documents are read", () => {
  it("reads the list every 2 seconds on any page while one is being read, and stops when none is", async () => {
    go("/");
    const server = serve([GLUCOPHAGE]);
    render(<App />);
    await screen.findAllByText("Glucophage (metformin)");
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    await act(() => vi.advanceTimersByTimeAsync(4000));
    expect(server.count("/api/documents")).toBe(1); // nothing is being read: no polling

    // Upload from New question, then close the sheet with Done: the sidebar must still follow the reading.
    fireEvent.click(screen.getAllByRole("button", { name: "Add documents" })[0]!);
    choose(pdf("My trial protocol.pdf"));
    server.state.docs = [PROTOCOL, GLUCOPHAGE];
    await FakeXhr.all[0]!.respond(201, PROTOCOL);
    await flush();
    expect(server.count("/api/documents")).toBe(2);
    fireEvent.click(within(document.querySelector("#upload")!).getByRole("button", { name: "Done" }));
    const sideItem = () => within(document.querySelector(".side .docs")!).getByText("My trial protocol.pdf").closest("li")!;
    expect(sideItem().querySelector(".progress")).not.toBeNull();

    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(server.count("/api/documents")).toBe(3);
    server.state.docs = [{ ...PROTOCOL, status: "ready", progress: null, section_count: 40 }, GLUCOPHAGE];
    await act(() => vi.advanceTimersByTimeAsync(2000));
    await flush();
    expect(server.count("/api/documents")).toBe(4);
    expect(sideItem().textContent).toContain("38 pages");
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(server.count("/api/documents")).toBe(4);
  });

  it("shows a text file's reading progress without pages or time left", async () => {
    const text = doc("t1", "Study notes.md", {
      kind: "upload",
      mime_type: "text/markdown",
      status: "processing",
      page_count: null,
      section_count: null,
      progress: { pages_done: 0, page_count: null, seconds_left: null },
    });
    serve([text]);
    render(<App />);
    await screen.findAllByText("Study notes.md");
    const button = within(document.querySelector(".lib")!).getByText("Study notes.md").closest("button")!;
    expect(within(button).getAllByText("Reading")).toHaveLength(2); // the badge and the line
    expect(button.querySelector<HTMLElement>(".progress i")!.style.width).toBe("");
    expect(button.querySelector(".foot")!.textContent).toBe("");
    expect(button.textContent).not.toContain("Waiting to be read");
  });
});

describe("add documents sheet", () => {
  it("uploads each file with progress, then shows Reading and Ready, and refreshes the sidebar", async () => {
    go("/");
    // Holds the next read of the list until the test lets it through.
    let hold: Promise<Response> | null = null;
    const server = serve([GLUCOPHAGE], (url, call) => (url.pathname === "/api/documents" && call.method === "GET" && hold ? hold : undefined));
    render(<App />);
    await screen.findAllByText("Glucophage (metformin)");
    fireEvent.click(screen.getAllByRole("button", { name: "Add documents" })[0]!);
    const sheet = document.querySelector<HTMLDialogElement>("#upload")!;
    expect(sheet.open).toBe(true);
    expect(within(sheet).getByText("PDF, TXT or Markdown, up to 20 MB each", { exact: false })).toBeTruthy();

    choose(pdf("Januvia label.pdf"), pdf("Second <b>file</b>.pdf"));
    expect(FakeXhr.all).toHaveLength(2);
    const [first, second] = FakeXhr.all as [FakeXhr, FakeXhr];
    expect(first.method).toBe("POST");
    expect(first.url).toBe("/api/documents");
    expect((first.body!.get("file") as File).name).toBe("Januvia label.pdf");
    // The name is text, never markup.
    expect(within(sheet).getByText("Second <b>file</b>.pdf")).toBeTruthy();

    first.progress(40, 100);
    const row = within(sheet).getByText("Januvia label.pdf").closest("li")!;
    expect(within(row).getByText("Uploading")).toBeTruthy();
    expect(row.querySelector<HTMLElement>(".progress i")!.style.width).toBe("40%");

    // Stored: the row reads until the list says the document is ready (here on the very next read).
    const januvia = doc("u1", "Januvia label", { kind: "upload", status: "processing", page_count: 24, section_count: null, progress: null });
    server.state.docs = [{ ...januvia, status: "ready", section_count: 61 }, GLUCOPHAGE];
    let release: () => void = () => undefined;
    hold = new Promise<Response>((resolve) => (release = () => resolve(json(server.state.docs))));
    await first.respond(201, januvia);
    expect(within(row).getByText("Reading")).toBeTruthy();
    hold = null;
    await act(async () => release());
    expect(await within(row).findByText("Ready")).toBeTruthy();
    expect(within(row).getByText("24 pages, 61 sections")).toBeTruthy();
    expect(document.querySelector(".side .docs")!.textContent).toContain("Januvia label");

    await second.respond(500, { error: "Server error" });
    expect(within(sheet).getByText("Server error")).toBeTruthy();

    fireEvent.click(within(sheet).getByRole("button", { name: "Done" }));
    expect(sheet.open).toBe(false);
  });

  it("shows the server's reason when a file is refused", async () => {
    serve([GLUCOPHAGE]);
    render(<App />);
    await screen.findByText("Cited 41 times");
    fireEvent.click(within(document.querySelector(".head")!).getByRole("button", { name: "Add documents" }));
    // No ending: the server decides from the bytes.
    choose(new File(["\u0000\u0001"], "photo", { type: "image/png" }));
    await FakeXhr.all[0]!.respond(422, { error: "Only PDF, plain text and Markdown files can be added.", request_id: "r" });
    const row = screen.getByText("photo").closest("li")!;
    expect(within(row).getByText("Only PDF, plain text and Markdown files can be added.")).toBeTruthy();
    expect(within(row).getByText("Not added")).toBeTruthy();
  });

  it("refuses a file over 20 MB without sending it", async () => {
    go("/");
    serve([GLUCOPHAGE]);
    render(<App />);
    await screen.findAllByText("Glucophage (metformin)");
    // The phone tab bar's Add opens the same sheet.
    fireEvent.click(within(document.querySelector(".tabbar")!).getByText("Add"));
    const big = pdf("Huge scan.pdf");
    Object.defineProperty(big, "size", { value: 21 * 1024 * 1024 });
    choose(big);
    expect(FakeXhr.all).toHaveLength(0);
    const row = screen.getByText("Huge scan.pdf").closest("li")!;
    expect(within(row).getByText("The file is larger than 20 MB.")).toBeTruthy();
  });

  it("takes the size limit and accepted types from the account", async () => {
    go("/");
    serve([GLUCOPHAGE], (url) => (url.pathname === "/api/me" ? json({ ...ME, upload_max_bytes: 5 * 1024 * 1024, accepted_types: [".pdf"] }) : undefined));
    render(<App />);
    await screen.findAllByText("Glucophage (metformin)");
    fireEvent.click(screen.getAllByRole("button", { name: "Add documents" })[0]!);
    const sheet = document.querySelector<HTMLDialogElement>("#upload")!;
    expect(within(sheet).getByText("PDF, up to 5 MB each", { exact: false })).toBeTruthy();
    expect(fileInput().accept).toBe(".pdf");
    const big = pdf("Six megabytes.pdf");
    Object.defineProperty(big, "size", { value: 6 * 1024 * 1024 });
    choose(big, new File(["notes"], "notes.txt", { type: "text/plain" }), pdf("ok.pdf"));
    expect(FakeXhr.all).toHaveLength(1);
    expect(within(screen.getByText("Six megabytes.pdf").closest("li")!).getByText("The file is larger than 5 MB.")).toBeTruthy();
    expect(within(screen.getByText("notes.txt").closest("li")!).getByText("Only PDF files can be added.")).toBeTruthy();
  });

  it("shows a bar without a set width while a text file is read", async () => {
    go("/");
    const server = serve([GLUCOPHAGE]);
    render(<App />);
    await screen.findAllByText("Glucophage (metformin)");
    fireEvent.click(screen.getAllByRole("button", { name: "Add documents" })[0]!);
    choose(new File(["# Notes"], "notes.md", { type: "text/markdown" }));
    const text = doc("t1", "notes", { kind: "upload", mime_type: "text/markdown", status: "processing", page_count: null, section_count: null, progress: { pages_done: 3, page_count: null, seconds_left: null } });
    server.state.docs = [text, GLUCOPHAGE];
    await FakeXhr.all[0]!.respond(201, text);
    await flush();
    const row = screen.getByText("notes.md").closest("li")!;
    expect(within(row).getByText("Reading")).toBeTruthy();
    expect(row.querySelector<HTMLElement>(".progress i")!.style.width).toBe("");
  });
});

describe("document sheet and remove dialog", () => {
  it("shows the title, kind, added date, counts and sections", async () => {
    const server = serve([GLUCOPHAGE]);
    render(<App />);
    fireEvent.click((await screen.findByText("Cited 41 times")).closest("button")!);
    const sheet = document.querySelector<HTMLDialogElement>("#doc")!;
    expect(sheet.open).toBe(true);
    expect(within(sheet).getByRole("heading", { name: "Glucophage (metformin)" })).toBeTruthy();
    expect(within(sheet).getByText("FDA label, added December 3, 2026")).toBeTruthy();
    const stats = Array.from(sheet.querySelectorAll(".stats3 > div")).map((d) => d.textContent);
    expect(stats).toEqual(["38Pages", "112Sections", "41Times cited"]);
    expect(await within(sheet).findByText("1 Indications and usage")).toBeTruthy();
    expect(within(sheet).getByText("5.1 Lactic acidosis").querySelector("span")!.textContent).toBe("Page 6");
    expect(server.count("/api/documents/d1")).toBe(1);
  });

  it("removes an own upload for good and refreshes the list and the sidebar", async () => {
    const server = serve([GLUCOPHAGE, NOTES]);
    render(<App />);
    fireEvent.click((await screen.findByText("Cited once")).closest("button")!);
    fireEvent.click(within(document.querySelector("#doc")!).getByRole("button", { name: "Remove" }));
    const confirm = document.querySelector<HTMLDialogElement>("#remove")!;
    expect(confirm.open).toBe(true);
    expect(within(confirm).getByRole("heading", { name: "Remove Study notes?" })).toBeTruthy();
    expect(within(confirm).getByText("This cannot be undone.")).toBeTruthy();
    expect(within(confirm).getByText("The file and its 9 sections are deleted from Cradle.")).toBeTruthy();
    expect(within(confirm).getByText("Past answers keep their text, but their citations to this document will no longer open.")).toBeTruthy();
    fireEvent.click(within(confirm).getByRole("button", { name: "Remove document" }));
    await waitFor(() => expect(cards()).toHaveLength(1));
    expect(server.calls.some((c) => c.method === "DELETE" && c.url === "/api/documents/d2")).toBe(true);
    expect(confirm.open).toBe(false);
    expect(document.querySelector<HTMLDialogElement>("#doc")!.open).toBe(false);
    expect(document.querySelector(".side .docs")!.textContent).not.toContain("Study notes");
  });

  it("takes a shared label out of the library, and it returns to the catalogue", async () => {
    const server = serve([GLUCOPHAGE, NOTES]);
    render(<App />);
    fireEvent.click((await screen.findByText("Cited 41 times")).closest("button")!);
    fireEvent.click(within(document.querySelector("#doc")!).getByRole("button", { name: "Remove" }));
    const confirm = document.querySelector<HTMLDialogElement>("#remove")!;
    expect(within(confirm).getByRole("heading", { name: "Remove Glucophage?" })).toBeTruthy();
    expect(within(confirm).getByText("It leaves your library. The public label stays in Cradle.")).toBeTruthy();
    expect(within(confirm).getByText("The label and its 112 sections leave your library. Cradle keeps the public copy.")).toBeTruthy();
    expect(within(confirm).queryByText("This cannot be undone.")).toBeNull();
    fireEvent.click(within(confirm).getByRole("button", { name: "Remove from library" }));
    await waitFor(() => expect(cards()).toHaveLength(1));
    expect(server.calls.some((c) => c.method === "DELETE" && c.url === "/api/documents/d1")).toBe(true);
    const samples = document.querySelector(".samples")!;
    await waitFor(() => expect(samples.textContent).toContain("Glucophage (metformin)"));
  });
});

describe("public FDA labels", () => {
  it("adds a label to the library, showing Adding until the server answers", async () => {
    let release: (r: Response) => void = () => undefined;
    const server = serve([NOTES], (url, call) => {
      if (url.pathname === "/api/library/s1" && call.method === "POST") {
        return new Promise<Response>((resolve) => (release = resolve));
      }
      return undefined;
    });
    render(<App />);
    const sample = (await screen.findByText("Januvia (sitagliptin)")).closest<HTMLElement>(".sample")!;
    expect(within(sample).getByText("24 pages")).toBeTruthy();
    fireEvent.click(within(sample).getByRole("button", { name: "Add" }));
    const button = within(sample).getByRole("button", { name: "Adding" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);

    server.state.docs = [doc("s1", "Januvia (sitagliptin)", { page_count: 24, section_count: 61, times_cited: 0 }), NOTES];
    server.state.catalogue = [];
    await act(async () => release(json(server.state.docs[0], 201)));
    await waitFor(() => expect(cards()).toHaveLength(2));
    await waitFor(() => expect(document.querySelector(".samples")).toBeNull());
    expect(document.querySelector(".side .docs")!.textContent).toContain("Januvia (sitagliptin)");
  });

  it("shows why a label could not be added", async () => {
    serve([NOTES], (url, call) =>
      url.pathname === "/api/library/s1" && call.method === "POST" ? json({ error: "You can add up to 50 public labels." }, 409) : undefined,
    );
    render(<App />);
    const sample = (await screen.findByText("Januvia (sitagliptin)")).closest<HTMLElement>(".sample")!;
    fireEvent.click(within(sample).getByRole("button", { name: "Add" }));
    expect(await within(sample).findByText("You can add up to 50 public labels.")).toBeTruthy();
    expect(within(sample).getByRole("button", { name: "Add" })).toBeTruthy();
  });
});

describe("public FDA labels search (PR 11)", () => {
  const label = (n: number) => ({ id: `c${String(n).padStart(2, "0")}`, title: `Label ${String(n).padStart(2, "0")}`, page_count: n });
  const catalogueCalls = (calls: Call[]) => calls.filter((c) => c.url.startsWith("/api/library/catalogue")).map((c) => Object.fromEntries(new URL(c.url, "http://cradle.test").searchParams));

  it("searches by title with q, and says when nothing matches", async () => {
    const server = serve([NOTES]);
    server.state.catalogue = [JANUVIA, { id: "s2", title: "Glucophage (metformin)", page_count: 38 }];
    render(<App />);
    await screen.findByText("Januvia (sitagliptin)");
    expect(catalogueCalls(server.calls)[0]).toEqual({ limit: "24", offset: "0" });
    const box = screen.getByPlaceholderText("Search FDA labels") as HTMLInputElement;
    expect(box.maxLength).toBe(100);
    fireEvent.change(box, { target: { value: " gluco " } });
    await waitFor(() => expect(catalogueCalls(server.calls).some((p) => p.q === "gluco")).toBe(true));
    await waitFor(() => expect(screen.queryByText("Januvia (sitagliptin)")).toBeNull());
    expect(within(document.querySelector(".samples")!).getByText("Glucophage (metformin)")).toBeTruthy();

    fireEvent.change(box, { target: { value: "zzz" } });
    expect(await screen.findByText("No FDA labels match.")).toBeTruthy();
    expect(document.querySelector(".samples")).toBeNull();
    // The section and its field stay while searching, so the search can be changed back.
    expect(screen.getByRole("heading", { name: "Public FDA labels" })).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText("Search FDA labels"), { target: { value: "" } });
    expect(await screen.findByText("Januvia (sitagliptin)")).toBeTruthy();
    expect(screen.queryByText("No FDA labels match.")).toBeNull();
  });

  it("shows more with the next offset while more remain, then hides the button", async () => {
    const server = serve([NOTES]);
    server.state.catalogue = Array.from({ length: 30 }, (_, i) => label(i + 1));
    render(<App />);
    await screen.findByText("Label 01");
    expect(document.querySelectorAll(".samples .sample")).toHaveLength(24);
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    await waitFor(() => expect(document.querySelectorAll(".samples .sample")).toHaveLength(30));
    expect(catalogueCalls(server.calls).at(-1)).toEqual({ limit: "24", offset: "24" });
    expect(screen.getByText("Label 30")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("keeps the section hidden when the catalogue is empty and there is no search", async () => {
    const server = serve([NOTES]);
    server.state.catalogue = [];
    render(<App />);
    await waitFor(() => expect(cards()).toHaveLength(1));
    await waitFor(() => expect(server.count("/api/library/catalogue")).toBeGreaterThan(0));
    await act(async () => undefined);
    expect(screen.queryByRole("heading", { name: "Public FDA labels" })).toBeNull();
    expect(screen.queryByPlaceholderText("Search FDA labels")).toBeNull();
    expect(screen.queryByText("No FDA labels match.")).toBeNull();
  });

  it("renders catalogue titles as text", async () => {
    const server = serve([NOTES]);
    server.state.catalogue = [{ id: "x1", title: "<img src=x onerror=alert(1)>", page_count: 1 }];
    render(<App />);
    expect(await screen.findByText("<img src=x onerror=alert(1)>")).toBeTruthy();
    expect(document.querySelector("img[src='x']")).toBeNull();
  });
});

describe("ask about this document", () => {
  it("opens a new question limited to the document and sends its id", async () => {
    const server = serve([GLUCOPHAGE, NOTES], (url) => (url.pathname === "/api/chat" ? json({ error: "Stopped for the test." }, 503) : undefined));
    render(<App />);
    fireEvent.click((await screen.findByText("Cited 41 times")).closest("button")!);
    fireEvent.click(within(document.querySelector("#doc")!).getByRole("link", { name: "Ask about this document" }));
    expect(window.location.pathname).toBe("/");
    expect(screen.getByText("Cradle answers only from Glucophage (metformin) and shows the page behind every claim.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "What is the starting dose?" } });
    fireEvent.submit(screen.getByLabelText("Your question").closest("form")!);
    await waitFor(() => expect(server.calls.some((c) => c.url === "/api/chat")).toBe(true));
    const body = JSON.parse(server.calls.find((c) => c.url === "/api/chat")!.body!) as { document_ids?: string[] };
    expect(body.document_ids).toEqual(["d1"]);
  });
});


describe("catalogue pages", () => {
  const row = (id: string) => ({ id, title: id, page_count: 1 });
  it("adds a later page only to the search it answers", () => {
    const shown = { q: "war", rows: [row("a"), row("b")], total: 4 };
    expect(mergeCataloguePage(shown, "war", 2, { rows: [row("c")], total: 4 })?.rows.map((r) => r.id)).toEqual(["a", "b", "c"]);
    // A page for an older search keeps what is shown (it used to replace the list and drop earlier pages).
    expect(mergeCataloguePage(shown, "met", 2, { rows: [row("x")], total: 9 })).toBe(shown);
    expect(mergeCataloguePage(null, "met", 2, { rows: [row("x")], total: 9 })).toBeNull();
    expect(mergeCataloguePage(shown, "met", 0, { rows: [row("x")], total: 9 })).toEqual({ q: "met", rows: [row("x")], total: 9 });
  });
});
