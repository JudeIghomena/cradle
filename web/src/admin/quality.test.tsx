// Answer quality page (PR 13): KPIs, chart and runs table, the no run state, starting a run, the disabled
// button's reason, polling while a run goes, and no feedback blocks. Against a faked /api.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { type ActivityRow, qualityOf } from "./api";
import { sentenceOf } from "./pages/Activity";
import { pointsDelta } from "./pages/Quality";

const OWNER = { id: "a1", name: "Ops Ada", email: "ops-ada@cradlenest.app", kind: "admin", session_expires_at: "2026-12-12T15:42:00Z" };

const GOLD = { name: "FDA labels, 32 questions", version: 1, count: 32 };

// The run summary as pinned in the contract's Backend changes: metrics on the run itself.
const run = (id: string, at: string, faithful: number, refusals: number, result: string | null = "passed", extra: object = {}) => ({
  id,
  status: "done",
  started_at: at,
  finished_at: at,
  started_by: null,
  gold: GOLD,
  questions_done: 32,
  questions: 32,
  faithful,
  relevant: 0.91,
  citations_correct: 0.96,
  refusals_correct: refusals,
  answered_in_scope: 0.92,
  result,
  error: null,
  cost_usd: 1.8,
  duration_s: 330,
  answer_model: "claude-sonnet-5-5",
  judge_model: "judge-model",
  ...extra,
});

const RUNS = [
  run("r3", "2026-12-11T09:00:00", 0.94, 0.97),
  run("r2", "2026-12-08T09:00:00", 0.93, 0.96),
  run("r1", "2026-12-05T14:20:00", 0.86, 0.95, "below_target"),
];

const QUALITY = {
  period_days: 14,
  answers_with_sources: {
    value: 0.91,
    previous: 0.89,
    series: [0.88, 0.9, null, 0.91],
    prev_series: [0.86, 0.87, 0.88, null],
    labels: ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"],
  },
  latest: RUNS[0],
  runs: RUNS,
  running: null,
  spark: { faithful: [0.86, 0.93, 0.94], refusals_correct: [0.95, 0.96, 0.97] },
  targets: { faithful: 0.9, relevant: 0.85, citations_correct: 0.9, refusals_correct: 0.95 },
  can_run: { ok: true, reason: null, code: null },
  estimate: { minutes: 7, cost_usd: 2.35 },
  gold: { name: GOLD.name, count: 32 },
};

const EMPTY = {
  ...QUALITY,
  answers_with_sources: { value: null, previous: null, series: [null, null], prev_series: [null, null], labels: ["2026-12-10", "2026-12-11"] },
  latest: null,
  runs: [],
  spark: { faithful: [], refusals_correct: [] },
  estimate: { minutes: 5, cost_usd: 1 },
};

const RUNNING = run("r4", new Date().toISOString(), 0, 0, null, { status: "running", finished_at: null, questions_done: 4, faithful: null, relevant: null, citations_correct: null, refusals_correct: null });

type Call = { url: string; method: string };
let calls: Call[] = [];
let quality: unknown = QUALITY;
let post: { status: number; body: unknown } = { status: 202, body: { run: RUNNING } };

function api() {
  calls = [];
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method });
    const ok = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
    if (url === "/api/me") return ok(OWNER);
    if (url.startsWith("/api/admin/quality?")) return ok(quality);
    if (url === "/api/admin/quality/runs" && method === "POST") return ok(post.body, post.status);
    return ok({}, 404);
  });
}

const at = (path: string) => window.history.replaceState(null, "", path);
const reads = () => calls.filter((c) => c.url.startsWith("/api/admin/quality?")).length;
const runButton = () => screen.getByRole("button", { name: "Run evaluation" }) as HTMLButtonElement;
const dialog = () => document.getElementById("run-eval") as HTMLDialogElement;

beforeEach(() => {
  localStorage.clear();
  quality = QUALITY;
  post = { status: 202, body: { run: RUNNING } };
  at("/quality");
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  at("/");
  document.body.className = "";
});

describe("answer quality", () => {
  it("renders the KPIs, the chart and the runs table", async () => {
    api();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Answer quality" })).toBeTruthy();
    expect(screen.getByText("How often Cradle cites, stays faithful to its sources, and refuses when it should.")).toBeTruthy();
    expect(document.body.classList.contains("page-netops-quality")).toBe(true);
    await screen.findByText("Dec 11, 09:00");
    const kpis = within(screen.getByLabelText("Quality numbers"));
    expect(document.querySelectorAll(".kpis .kpi")).toHaveLength(3);
    expect(kpis.getByText("91%")).toBeTruthy();
    expect(kpis.getByText("2 points on the previous period")).toBeTruthy();
    expect(kpis.getAllByText("0.94")).toHaveLength(1);
    expect(kpis.getByText("Judged on the gold set, December 11")).toBeTruthy();
    expect(kpis.getByText("97%")).toBeTruthy();
    // The evaluation cards keep a plain delta line, no arrow; only the spark carries the trend.
    const refusals = kpis.getByText("Said not in documents when it was not");
    expect(refusals.className).toBe("delta");
    expect(refusals.querySelector("svg")).toBeNull();
    expect(kpis.getByText("Judged on the gold set, December 11").className).toBe("delta");
    expect(document.querySelectorAll(".kpi .spark.up")).toHaveLength(2);
    // Every card draws a sparkline: daily shares, then the last finished runs.
    expect(document.querySelectorAll(".kpi .spark svg")).toHaveLength(3);

    expect(screen.getByRole("heading", { name: "Answers with sources, by day" })).toBeTruthy();
    const chart = screen.getByRole("img", { name: "Share of answers with sources, between 88 and 91 percent each day" });
    // The null day breaks the line in two; the previous period is dashed.
    expect(chart.querySelectorAll("path.line.cur")).toHaveLength(2);
    expect(chart.querySelectorAll("path.line.prev")).toHaveLength(1);
    expect(screen.getByText("Dec 8")).toBeTruthy();
    // Full width: no right column beside the chart.
    expect(document.querySelector(".grid2")).toBeNull();

    expect(screen.getByText("32 questions with known answers, scored by an independent judge model")).toBeTruthy();
    const table = screen.getByRole("table");
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(4);
    expect(within(rows[1]!).getByText("Dec 11, 09:00")).toBeTruthy();
    expect(within(rows[1]!).getByText("FDA labels, 32 questions")).toBeTruthy();
    expect(within(rows[1]!).getByText("0.91")).toBeTruthy();
    expect(within(rows[1]!).getByText("96%")).toBeTruthy();
    expect(within(rows[1]!).getByText("Passed").className).toBe("status ok");
    expect(within(rows[3]!).getByText("Below target").className).toBe("status warn");
    expect(calls.find((c) => c.url.startsWith("/api/admin/quality?"))!.url).toBe("/api/admin/quality?days=14");

    fireEvent.click(screen.getByRole("button", { name: "30 days" }));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/admin/quality?days=30")).toBe(true));
  });

  it("shows the no run state", async () => {
    quality = EMPTY;
    api();
    render(<App />);
    expect(await screen.findByText("No evaluations yet. Run one to score the current setup.")).toBeTruthy();
    expect(screen.getAllByText("Not run")).toHaveLength(2);
    expect(screen.getAllByText("Run an evaluation to see this")).toHaveLength(2);
    expect(screen.getByText("No earlier period")).toBeTruthy();
    // Answers with sources has no data: an empty treatment like the other cards, never 0%.
    const kpis = within(screen.getByLabelText("Quality numbers"));
    expect(kpis.getByText("No answers yet")).toBeTruthy();
    expect(kpis.queryByText("0%")).toBeNull();
    expect(screen.getByRole("img", { name: "No answers in this period." })).toBeTruthy();
    // Before any run the estimate is about $1 and about 5 minutes.
    expect(within(dialog()).getByText(/Takes about 5 minutes\. You can leave this page\./)).toBeTruthy();
    expect(within(dialog()).getByText("Costs about $1 in model use.")).toBeTruthy();
  });

  it("starts a run from the modal and shows it running, polling every 10 s until it ends", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    api();
    render(<App />);
    await screen.findByText("Dec 11, 09:00");
    fireEvent.click(runButton());
    expect(dialog().open).toBe(true);
    const modal = within(dialog());
    expect(modal.getByRole("heading", { name: "Run an evaluation" })).toBeTruthy();
    expect(modal.getByText("Scores the current setup against questions with known answers.")).toBeTruthy();
    expect((modal.getByRole("combobox") as HTMLSelectElement).options).toHaveLength(1);
    expect(modal.getByRole("option", { name: "FDA labels, 32 questions" })).toBeTruthy();
    expect(modal.getByText(/Takes about 7 minutes\. You can leave this page\./)).toBeTruthy();
    expect(modal.getByText("Costs about $2.35 in model use.")).toBeTruthy();
    expect(modal.getByText("Uses the independent judge model, never the answer model.")).toBeTruthy();

    quality = { ...QUALITY, running: RUNNING, runs: [RUNNING, ...RUNS], can_run: { ok: false, reason: "An evaluation is already running. Wait for it to finish.", code: "quality_running" } };
    await act(async () => {
      fireEvent.click(modal.getByRole("button", { name: "Start run" }));
    });
    expect(calls.filter((c) => c.url === "/api/admin/quality/runs" && c.method === "POST")).toHaveLength(1);
    expect(await screen.findByText("Running")).toBeTruthy();
    expect(dialog().open).toBe(false);
    expect(runButton().disabled).toBe(true);
    expect(runButton().title).toBe("An evaluation is already running. Wait for it to finish.");
    // The running row shows once, above the stored runs.
    expect(within(screen.getByRole("table")).getAllByRole("row")).toHaveLength(5);

    const before = reads();
    await vi.advanceTimersByTimeAsync(POLL);
    await waitFor(() => expect(reads()).toBe(before + 1));
    // The run ends: the page stops asking.
    quality = { ...QUALITY, latest: run("r4", "2026-12-12T10:00:00", 0.95, 1), runs: [run("r4", "2026-12-12T10:00:00", 0.95, 1), ...RUNS], spark: { faithful: [0.93, 0.94, 0.95], refusals_correct: [0.96, 0.97, 1] } };
    await vi.advanceTimersByTimeAsync(POLL);
    await waitFor(() => expect(screen.queryByText("Running")).toBeNull());
    const after = reads();
    await vi.advanceTimersByTimeAsync(POLL * 3);
    expect(reads()).toBe(after);
    expect(screen.getByText("Judged on the gold set, December 12")).toBeTruthy();
  });

  it("keeps polling every 10 s when one ask fails while a run is going", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    quality = { ...QUALITY, running: RUNNING, runs: [RUNNING, ...RUNS] };
    let fail = false;
    api().mockImplementation(async (input, init) => {
      const url = String(input);
      calls.push({ url, method: init?.method ?? "GET" });
      if (url === "/api/me") return new Response(JSON.stringify(OWNER));
      if (url.startsWith("/api/admin/quality?")) return fail ? new Response("{}", { status: 502 }) : new Response(JSON.stringify(quality));
      return new Response("{}", { status: 404 });
    });
    render(<App />);
    expect(await screen.findByText("Running")).toBeTruthy();
    const before = reads();
    fail = true;
    await vi.advanceTimersByTimeAsync(POLL);
    await waitFor(() => expect(reads()).toBe(before + 1));
    // The failed ask leaves the page as it was, with no load error.
    expect(screen.queryByText("Answer quality could not load")).toBeNull();
    expect(screen.getByText("Running")).toBeTruthy();
    fail = false;
    quality = { ...QUALITY, latest: run("r4", "2026-12-12T10:00:00", 0.95, 1), runs: [run("r4", "2026-12-12T10:00:00", 0.95, 1), ...RUNS] };
    await vi.advanceTimersByTimeAsync(POLL);
    await waitFor(() => expect(reads()).toBe(before + 2));
    await waitFor(() => expect(screen.queryByText("Running")).toBeNull());
    expect(screen.getByText("Judged on the gold set, December 12")).toBeTruthy();
  });

  it("shows the API's message when a run cannot start", async () => {
    post = { status: 429, body: { error: "An evaluation was started in the last hour. Try again later.", code: "quality_too_soon", request_id: "x" } };
    api();
    render(<App />);
    await screen.findByText("Dec 11, 09:00");
    fireEvent.click(runButton());
    await act(async () => {
      fireEvent.click(within(dialog()).getByRole("button", { name: "Start run" }));
    });
    expect((await within(dialog()).findByRole("alert")).textContent).toBe("An evaluation was started in the last hour. Try again later.");
    expect(dialog().open).toBe(true);
  });

  it("disables Run evaluation with the reason as its title", async () => {
    quality = { ...QUALITY, can_run: { ok: false, reason: "Set EVAL_JUDGE_MODEL on Railway to run evaluations." } };
    api();
    render(<App />);
    await screen.findByText("Dec 11, 09:00");
    expect(runButton().disabled).toBe(true);
    expect(runButton().title).toBe("Set EVAL_JUDGE_MODEL on Railway to run evaluations.");
  });

  it("styles a disabled Run evaluation as disabled, not clickable", async () => {
    // Live check on staging: the disabled button kept full colour and a pointer cursor.
    const css = readFileSync(resolve(__dirname, "pages/quality.css"), "utf8");
    expect(css).toMatch(/\.run-eval:disabled\s*\{[^}]*opacity:\s*0\.35[^}]*cursor:\s*default/);
    quality = { ...QUALITY, can_run: { ok: false, reason: "Set EVAL_JUDGE_MODEL on Railway to run evaluations." } };
    api();
    render(<App />);
    await screen.findByText("Dec 11, 09:00");
    expect(runButton().classList.contains("run-eval")).toBe(true);
  });

  it("aligns the score headers right, over their numbers", async () => {
    // Live check on staging: Faithful, Relevant, Citations and Refusals headers sat left of right-aligned scores.
    // Fixed for every netops table (Overview, Users, Library, Questions, Person, Answer quality).
    const css = readFileSync(resolve(__dirname, "../shared/styles/netops.css"), "utf8");
    expect(css).toMatch(/\.table th\.right\s*\{\s*text-align:\s*right/);
    api();
    render(<App />);
    await screen.findByText("Dec 11, 09:00");
    for (const name of ["Faithful", "Relevant", "Citations correct", "Refusals correct"]) {
      expect(screen.getByRole("columnheader", { name }).classList.contains("right")).toBe(true);
    }
  });

  it("lets the Evaluation runs heading text span the width of its panel", async () => {
    const css = readFileSync(resolve(__dirname, "pages/quality.css"), "utf8");
    expect(css).toMatch(/\.runs-head\s*\{[^}]*flex:\s*1 1 auto/);
    quality = { ...QUALITY, can_run: { ok: false, reason: "Set EVAL_JUDGE_MODEL on Railway to run evaluations." } };
    api();
    render(<App />);
    await screen.findByText("Dec 11, 09:00");
    expect(screen.getByTestId("run-blocked").parentElement?.classList.contains("runs-head")).toBe(true);
  });

  it("shows why Run evaluation is disabled as visible text, readable on phones", async () => {
    const reason = "Set EVAL_JUDGE_MODEL and its prices on Railway to run evaluations.";
    quality = { ...QUALITY, can_run: { ok: false, reason, code: "quality_judge_prices_unset" } };
    api();
    render(<App />);
    await screen.findByText("Dec 11, 09:00");
    const text = screen.getByText(reason);
    expect(text.tagName).toBe("P");
    expect(text.className).toBe("small");
    expect(runButton().title).toBe(reason);
  });

  it("shows no reason text when a run can start", async () => {
    api();
    render(<App />);
    await screen.findByText("Dec 11, 09:00");
    expect(screen.queryByTestId("run-blocked")).toBeNull();
  });

  it("shows an error run with its message", async () => {
    const failed = run("r5", "2026-12-12T08:00:00", 0, 0, null, { status: "error", error: "The gold set does not match the library", faithful: null, relevant: null, citations_correct: 0, refusals_correct: 0 });
    quality = { ...QUALITY, runs: [failed, ...RUNS] };
    api();
    render(<App />);
    const pill = await screen.findByText("Error");
    expect(pill.className).toBe("status risk");
    expect(pill.title).toBe("The gold set does not match the library");
    const row = pill.closest("tr")!;
    expect(within(row).queryByText("0.00")).toBeNull();
    expect(within(row).queryByText("0%")).toBeNull();
  });

  it("renders no feedback blocks and no mock copy", async () => {
    api();
    render(<App />);
    await screen.findByText("Dec 11, 09:00");
    const text = document.body.textContent ?? "";
    for (const gone of ["Marked helpful", "Feedback on answers", "Answers marked not helpful", "votes", "120 questions", "Labels v3", "Labels v2", "$1.80", "6 minutes", "1,938", "468"]) {
      expect(text.includes(gone)).toBe(false);
    }
    expect(document.querySelector(".donut")).toBeNull();
    expect(screen.queryByRole("link", { name: /See all/ })).toBeNull();
  });

  it("marks Answer quality in the rail and More in the tab bar", async () => {
    api();
    render(<App />);
    await screen.findByText("Dec 11, 09:00");
    const rail = document.querySelector("nav.nav") as HTMLElement;
    expect(within(rail).getByRole("link", { name: "Answer quality" }).className).toBe("on");
    expect(document.querySelector(".tabbar a.on")!.textContent).toBe("More");
  });

  it("shows a load error with a way to try again", async () => {
    api().mockImplementation(async (input) => {
      const url = String(input);
      if (url === "/api/me") return new Response(JSON.stringify(OWNER));
      return new Response("{}", { status: 500 });
    });
    render(<App />);
    expect(await screen.findByText("Answer quality could not load")).toBeTruthy();
  });
});

describe("answer quality helpers", () => {
  it("writes the points delta", () => {
    expect(pointsDelta(0.91, 0.89)).toEqual({ text: "2 points on the previous period", tone: "up" });
    expect(pointsDelta(0.88, 0.89)).toEqual({ text: "1 point lower", tone: "down" });
    expect(pointsDelta(0.9, 0.9)).toEqual({ text: "No change", tone: "flat" });
    expect(pointsDelta(null, 0.9).text).toBe("No earlier period");
  });

  it("reads metrics from the run or its metrics and tolerates odd fields", () => {
    const q = qualityOf({ period_days: 99, runs: [{ id: 7, status: "weird", faithful: 0.5, gold: { name: "G", count: 3 } }, "x"], latest: null });
    expect(q.days).toBe(14);
    expect(q.runs).toHaveLength(1);
    expect(q.runs[0]).toMatchObject({ id: "7", status: "done", faithful: 0.5, passed: null, gold: { name: "G", count: 3 } });
    expect(q.canRun.ok).toBe(false);
    expect(qualityOf(null).answersWithSources.series).toEqual([]);
    // Metrics nested as stored in eval_runs.metrics read the same.
    const nested = qualityOf({ latest: { id: "r1", status: "done", created_at: "2026-12-11T09:00:00Z", metrics: { faithful: 0.9, result: "below_target", gold: { name: "G", count: 3 } } } });
    expect(nested.latest).toMatchObject({ faithful: 0.9, passed: false, createdAt: "2026-12-11T09:00:00Z", gold: { name: "G", count: 3 } });
  });

  it("writes the activity sentence for a run", () => {
    const row: ActivityRow = {
      id: "1",
      at: new Date().toISOString(),
      actor: { name: "Ops Ada", email: "ops-ada@cradlenest.app" },
      action: "quality.run",
      target: { type: "eval_run", id: "r4", label: null },
      reason: null,
      details: {},
      city: null,
      browser: null,
      os: null,
    };
    render(<p>{sentenceOf(row).text}</p>);
    expect(document.querySelector("p")!.textContent).toBe("ops-ada ran an answer evaluation");
  });
});

const POLL = 10_100;
