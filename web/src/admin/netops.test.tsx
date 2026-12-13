// Netops pages (PR 9): overview, users and admins, the person sheet and page, against a faked /api.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { navigate } from "../shared/navigate";
import { App } from "./App";
import { isGoogleSignIn } from "./api";
import { busiest, smooth, Spark } from "./charts";
import { heroText } from "./pages/Overview";
import { parseLimit } from "./pages/PersonDialogs";
import { REMOVE_REASON } from "./pages/Users";
import { pageList } from "./ui";

vi.mock("../shared/navigate", () => ({ navigate: vi.fn() }));

const OWNER = { id: "a1", name: "Ops Ada", email: "ops-ada@cradlenest.app", kind: "admin", session_expires_at: "2026-12-12T15:42:00Z" };

// Shapes follow the API's response models in api/cradle/admin.
const OVERVIEW = {
  days: 14,
  start: "2026-11-28",
  end: "2026-12-11",
  environment: "production",
  greeting: { yesterday_questions: 241, yesterday_busiest: true, users_at_limit_today: 4, failed_yesterday: 7 },
  cards: {
    questions: { value: 2406, previous: 2039, spark: [221, 241] },
    active_users: { value: 96, previous: 87, spark: [90, 96] },
    // A day with no questions has no share or median: the sparkline skips it.
    cited_share: { value: 0.91, previous: 0.91, spark: [0.9, null, 0.91] },
    median_answer_ms: { value: 1900, previous: 1700, spark: [1800, null, 1900] },
    spend_usd: { value: 26.4, previous: 20, spark: [2.2, 2.5] },
    spend_per_question_usd: { value: 0.011, previous: 0.01, spark: [] },
  },
  per_day: [
    { date: "2026-12-10", questions: 221, previous_date: "2026-11-26", previous: 188 },
    { date: "2026-12-11", questions: 241, previous_date: "2026-11-27", previous: 202 },
  ],
  outcomes: { answered: 2190, not_in_documents: 168, safety: 30, declined: 6, failed: 12 },
  heatmap: [[0, 0, 0, 0, 0, 3, 5, 0, 0, 0, 0, 0]],
  answer_times: { step_ms: 500, bins: [18, 240, 610], median_ms: 1900, p95_ms: 3800 },
  top_documents: [{ id: "d1", title: "Glucophage (metformin)", citations: 812, pages: 38 }],
};

const ref = (id: string, name: string, email: string, initials: string) => ({ id, name, email, initials, avatar_url: null });

const RECENT = {
  total: 12,
  limit: 5,
  offset: 0,
  rows: [
    { id: "q1", user: ref("u1", "Ada Obi", "ada.obi@gmail.com", "AO"), question: "Metformin starting dose?", outcome: "answered", sources: 3, latency_ms: 1800, cost_usd: 0.011, created_at: new Date().toISOString() },
    // A safety row that wrongly carries a name and text: both must still be hidden.
    { id: "q2", user: ref("u9", "LEAKED NAME", "leak@gmail.com", "LN"), question: "SECRET QUESTION TEXT", outcome: "safety", sources: 0, latency_ms: 300, cost_usd: 0, created_at: new Date().toISOString() },
  ],
};

const ROW = (id: string, name: string, email: string, status: string, used: number, q7: number, joined: string, seen: string | null) => ({
  id, name, email, initials: "", avatar_url: null, status, today_used: used, today_limit: 50, questions_7d: q7, joined, last_seen: seen,
});

const USERS = {
  counts: { all: 142, active: 131, at_limit: 4, suspended: 7 },
  total: 142,
  limit: 20,
  offset: 0,
  signup_mode: "open",
  rows: [
    ROW("u1", "Sam Patel", "sam.patel.md@gmail.com", "at_limit", 50, 301, "2026-12-01T10:00:00Z", new Date().toISOString()),
    ROW("u2", "Jordan Lee", "jlee@gmail.com", "suspended", 0, 0, "2026-11-28T10:00:00Z", null),
  ],
};

const PERSON = {
  user: { ...ROW("u1", "Sam Patel", "sam.patel.md@gmail.com", "at_limit", 50, 301, "2026-10-14T10:00:00Z", new Date().toISOString()), today_limit: 80 },
  limit: { value: 80, custom: true, default: 50, set_by: ref("a1", "Ops Ada", "ops-ada@cradlenest.app", "OA"), set_at: "2026-12-07T11:02:00Z" },
  questions_14d: { value: 612, compare: 200, spark: [72, 80] },
  cited_share: { value: 0.94, compare: 0.91, spark: [0.93, null, 0.95] },
  week: { questions: 301, cited_share: 0.94, documents: 3, spend_usd: 3.12 },
  documents: { added: 3, reading: 1 },
  spend_14d: { total_usd: 6.4, per_question_usd: 0.01 },
  per_day: [
    { date: "2026-12-10", questions: 72 },
    { date: "2026-12-11", questions: 80 },
  ],
  outcomes: { answered: 575, not_in_documents: 33, safety: 0, declined: 0, failed: 4 },
  recent_questions: [
    { id: "r1", user: ref("u1", "Sam Patel", "sam.patel.md@gmail.com", "SP"), question: "Januvia and pancreatitis warnings", outcome: "answered", sources: 3, latency_ms: 1200, cost_usd: 0.012, created_at: new Date().toISOString() },
    { id: "r2", user: null, question: "HIDDEN SAFETY TEXT", outcome: "safety", sources: 0, latency_ms: 300, cost_usd: 0, created_at: new Date().toISOString() },
  ],
  document_list: [{ id: "d9", title: "Trial protocol v2.pdf", status: "processing", pages: 38, times_cited: 0 }],
  admin_actions: [
    { id: 1, action: "user.limit", actor: ref("a1", "Ops Ada", "ops-ada@cradlenest.app", "OA"), reason: "Formulary review this week.", details: { from: null, to: 80, default: 50 }, created_at: "2026-12-07T11:02:00Z" },
  ],
};

const ADMINS = (owner: boolean) => ({
  is_owner: owner,
  count: 2,
  max: 10,
  admins: [
    { email: "ops-ada@cradlenest.app", name: "Ada", initials: "A", avatar_url: null, role: "owner", added_by: null, added_at: null, last_seen: new Date().toISOString(), removable: false },
    { email: "ops-tunde@cradlenest.app", name: "Tunde", initials: "T", avatar_url: null, role: "admin", added_by: ref("a1", "Ops Ada", "ops-ada@cradlenest.app", "OA"), added_at: "2026-12-04T10:00:00Z", last_seen: null, removable: owner },
  ],
});

type Call = { url: string; method: string; body: unknown };
let calls: Call[] = [];
let owner = true;
let overview: unknown = OVERVIEW;
let person: { status: number; body: unknown } = { status: 200, body: PERSON };
let users: (url: string) => unknown = () => USERS;
let startUrl = "https://accounts.google.com/o/oauth2/v2/auth?x=1";
// Sam on the default limit: the effective limit is 50 but no personal limit is set.
const DEFAULT_PERSON = { ...PERSON, limit: { value: 50, custom: false, default: 50, set_by: null, set_at: null } };

function api() {
  calls = [];
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const ok = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
    if (url === "/api/me") return ok(OWNER);
    if (url.startsWith("/api/admin/overview")) return ok(overview);
    if (url.startsWith("/api/admin/questions/recent")) return ok(RECENT);
    if (url.startsWith("/api/admin/users?")) return ok(users(url));
    if (url === "/api/admin/admins") return ok(ADMINS(owner));
    if (url === "/api/admin/admins/start") return ok({ url: startUrl });
    if (url.startsWith("/api/admin/users/") && method === "GET") return ok(person.body, person.status);
    if (method !== "GET") return new Response(null, { status: 204 });
    return ok({}, 404);
  });
}

const at = (path: string) => window.history.replaceState(null, "", path);
const lastCall = (part: string, method = "GET") => [...calls].reverse().find((c) => c.url.includes(part) && c.method === method);
const dialog = (id: string) => document.getElementById(id) as HTMLDialogElement;

beforeEach(() => {
  localStorage.clear();
  owner = true;
  overview = OVERVIEW;
  person = { status: 200, body: PERSON };
  users = () => USERS;
  startUrl = "https://accounts.google.com/o/oauth2/v2/auth?x=1";
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.mocked(navigate).mockClear();
  at("/");
  document.body.className = "";
});

describe("helpers", () => {
  it("lists pages with gaps", () => {
    expect(pageList(1, 482)).toEqual([1, 2, 3, "gap", 482]);
    expect(pageList(10, 20)).toEqual([1, "gap", 9, 10, 11, "gap", 20]);
    expect(pageList(1, 1)).toEqual([1]);
  });

  it("reads the limit field", () => {
    expect(parseLimit("80")).toBe(80);
    expect(parseLimit("")).toBeNull();
    expect(parseLimit("10001")).toBeUndefined();
    expect(parseLimit("1.5")).toBeUndefined();
  });

  it("writes the welcome sentence", () => {
    expect(heroText({ yesterdayQuestions: 241, busiestDay: true, atLimitToday: 4, failedYesterday: 7 })).toBe(
      "Cradle answered 241 questions yesterday, its busiest day so far. 4 people reached their daily limit and 7 answers failed.",
    );
    expect(heroText({ yesterdayQuestions: 1, busiestDay: false, atLimitToday: 0, failedYesterday: 0 })).toBe(
      "Cradle answered 1 question yesterday. Nobody reached their daily limit and no answers failed.",
    );
  });

  it("charts cope with no data", () => {
    expect(smooth([])).toBe("");
    expect(busiest([[], [], [], [], [], [], []])).toBeNull();
  });
});

describe("overview", () => {
  it("renders the numbers and switches the period", async () => {
    api();
    render(<App />);
    expect(await screen.findByText("2,406")).toBeTruthy();
    expect(screen.getByText(/Cradle answered 241 questions yesterday/)).toBeTruthy();
    expect(screen.getByText("96")).toBeTruthy();
    expect(screen.getAllByText("91%").length).toBe(2); // the card and the donut
    expect(screen.getByText("1.9 s")).toBeTruthy();
    expect(screen.getByText("$26.40")).toBeTruthy();
    // Every card draws its sparkline from the API series.
    expect(document.querySelectorAll(".kpi .spark svg").length).toBe(5);
    expect(screen.getByText("18% on the previous 14 days")).toBeTruthy();
    expect(screen.getByText("0.2 s slower")).toBeTruthy();
    expect(screen.getByText("Last 14 days, production")).toBeTruthy();
    expect(screen.getByText("Glucophage (metformin)")).toBeTruthy();
    expect(lastCall("/api/admin/overview")!.url).toBe("/api/admin/overview?days=14");

    fireEvent.click(screen.getByRole("button", { name: "7 days" }));
    await waitFor(() => expect(lastCall("/api/admin/overview")!.url).toBe("/api/admin/overview?days=7"));
    expect(screen.getByRole("button", { name: "7 days" }).getAttribute("aria-pressed")).toBe("true");
  });

  it("hides the person and the question of a safety response, and pages the recent questions", async () => {
    api();
    render(<App />);
    expect(await screen.findByText("Metformin starting dose?")).toBeTruthy();
    expect(screen.getByText("Hidden")).toBeTruthy();
    expect(screen.getByText("Hidden for privacy: safety response shown")).toBeTruthy();
    expect(screen.queryByText("SECRET QUESTION TEXT")).toBeNull();
    expect(screen.queryByText("LEAKED NAME")).toBeNull();
    expect(screen.getByText("Showing 1 to 5 of 12")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    await waitFor(() => expect(lastCall("/questions/recent")!.url).toBe("/api/admin/questions/recent?limit=5&offset=5"));
  });

  it("renders with an empty database", async () => {
    overview = { days: 14, environment: "staging" };
    api();
    render(<App />);
    expect(await screen.findByText("Last 14 days, staging")).toBeTruthy();
    expect(screen.getByText(/Cradle answered 0 questions yesterday/)).toBeTruthy();
    expect(document.querySelector(".area-svg")!.innerHTML).not.toMatch(/NaN|Infinity/);
  });
});

describe("users", () => {
  it("filters, searches and pages", async () => {
    at("/users");
    api();
    render(<App />);
    expect(await screen.findByText("Sam Patel")).toBeTruthy();
    expect(screen.getByText("142 people. Anyone with a Google account can sign up.")).toBeTruthy();
    expect(lastCall("/api/admin/users?")!.url).toBe("/api/admin/users?filter=all&limit=20&offset=0");

    fireEvent.click(screen.getByRole("button", { name: "Suspended 7" }));
    await waitFor(() => expect(lastCall("/api/admin/users?")!.url).toContain("filter=suspended"));

    fireEvent.change(screen.getByPlaceholderText("Search by name or email"), { target: { value: "sam" } });
    await waitFor(() => expect(lastCall("/api/admin/users?")!.url).toBe("/api/admin/users?filter=suspended&limit=20&offset=0&q=sam"));

    fireEvent.click(screen.getAllByRole("button", { name: "Next page" })[0]!);
    await waitFor(() => expect(lastCall("/api/admin/users?")!.url).toContain("offset=20"));
  });

  it("opens the person sheet and sends the limit and suspend bodies", async () => {
    at("/users");
    api();
    render(<App />);
    await waitFor(() => expect(document.body.classList.contains("drawer-collapsed")).toBe(true));
    fireEvent.click(await screen.findByRole("row", { name: "Open Sam Patel" }));
    await waitFor(() => expect(document.body.classList.contains("drawer-collapsed")).toBe(false));
    // The sheet shows the last 7 days from the person's week figures.
    expect(await screen.findByText("$3.12")).toBeTruthy();
    expect(screen.getByText("Model spend, 7 days")).toBeTruthy();
    expect(screen.getByText("94%")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("Daily question limit"), { target: { value: "80" } });
    fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
    const limit = within(dialog("limit"));
    expect(dialog("limit").open).toBe(true);
    expect((limit.getByLabelText("Questions a day") as HTMLInputElement).value).toBe("80");
    const save = limit.getByRole("button", { name: "Save limit" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true); // a reason is required
    fireEvent.change(limit.getByLabelText("Reason, saved in the activity log"), { target: { value: "Formulary review" } });
    fireEvent.click(save);
    await waitFor(() => expect(lastCall("/api/admin/users/u1/limit", "PATCH")!.body).toEqual({ limit: 80, reason: "Formulary review" }));
    await waitFor(() => expect(dialog("limit").open).toBe(false));

    fireEvent.click(screen.getByRole("button", { name: "Suspend" }));
    const suspend = within(dialog("suspend"));
    expect(suspend.getByText("New sign-ins with sam.patel.md@gmail.com are refused.")).toBeTruthy();
    fireEvent.change(suspend.getByLabelText("Reason, saved in the activity log"), { target: { value: "Automated questions" } });
    fireEvent.click(suspend.getByRole("button", { name: "Suspend Sam" }));
    await waitFor(() => expect(lastCall("/api/admin/users/u1/suspend", "POST")!.body).toEqual({ reason: "Automated questions" }));
  });

  it("lifts a suspension with a reason", async () => {
    at("/users");
    api();
    render(<App />);
    fireEvent.click(await screen.findByRole("row", { name: "Open Jordan Lee" }));
    fireEvent.click(await screen.findByRole("button", { name: "Unsuspend" }));
    const lift = within(dialog("unsuspend"));
    fireEvent.change(lift.getByLabelText("Reason, saved in the activity log"), { target: { value: "Confirmed" } });
    fireEvent.click(lift.getByRole("button", { name: "Unsuspend Jordan" }));
    await waitFor(() => expect(lastCall("/api/admin/users/u2/unsuspend", "POST")!.body).toEqual({ reason: "Confirmed" }));
  });
});

describe("admins", () => {
  it("shows Add admin and Remove to owners only", async () => {
    at("/users");
    api();
    render(<App />);
    expect(await screen.findByRole("button", { name: "Add admin" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove ops-tunde@cradlenest.app" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Remove ops-ada@cradlenest.app" })).toBeNull(); // owners never
    expect(screen.getByText("2 of 10 admins.")).toBeTruthy();
    expect(screen.getByText("Railway")).toBeTruthy();
    expect(screen.getByText("ops-ada, Dec 4")).toBeTruthy();
  });

  it("shows the list read only to other admins", async () => {
    owner = false;
    at("/users");
    api();
    render(<App />);
    expect(await screen.findByText("ops-tunde@cradlenest.app")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Add admin" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Remove/ })).toBeNull();
  });

  it("starts adding an admin and goes to Google", async () => {
    at("/users");
    api();
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Add admin" }));
    const add = within(dialog("add-admin"));
    fireEvent.change(add.getByLabelText("Google account email"), { target: { value: "ops-kemi@cradlenest.app" } });
    fireEvent.click(add.getByRole("button", { name: "Continue to Google" }));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?x=1"));
    expect(lastCall("/api/admin/admins/start", "POST")!.body).toEqual({ email: "ops-kemi@cradlenest.app" });
  });

  it("shows Admin added on the return from Google, and clears the address", async () => {
    at("/users?admin_added=ops-tunde%40cradlenest.app");
    api();
    render(<App />);
    await waitFor(() => expect(dialog("admin-added").open).toBe(true));
    expect(within(dialog("admin-added")).getByText(/ops-tunde@cradlenest.app can now sign in to netops/)).toBeTruthy();
    expect(within(dialog("admin-added")).getByRole("button", { name: "Copy sign-in link" })).toBeTruthy();
    expect(window.location.search).toBe("");
  });

  it("ignores an Admin added link for someone not on the list", async () => {
    at("/users?admin_added=someone%40evil.test");
    api();
    render(<App />);
    expect(await screen.findByText("ops-tunde@cradlenest.app")).toBeTruthy();
    expect(dialog("admin-added").open).toBe(false);
  });

  it("shows a plain error when adding failed", async () => {
    at("/users?admin_error=stale");
    api();
    render(<App />);
    expect(await screen.findByText("The admin was not added. Start again with Add admin.")).toBeTruthy();
  });

  it("removes an admin", async () => {
    at("/users");
    api();
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Remove ops-tunde@cradlenest.app" }));
    const remove = within(dialog("remove-admin"));
    expect(remove.getByText("Remove Tunde as an admin?")).toBeTruthy();
    fireEvent.click(remove.getByRole("button", { name: "Remove Tunde" }));
    await waitFor(() =>
      expect(lastCall("/api/admin/admins/remove", "POST")!.body).toEqual({ email: "ops-tunde@cradlenest.app", reason: REMOVE_REASON }),
    );
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
  });
});

describe("person page", () => {
  it("shows the person's numbers, questions, documents and admin actions", async () => {
    at("/users/u1");
    api();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Sam Patel" })).toBeTruthy();
    expect(screen.getByText("612")).toBeTruthy();
    expect(screen.getByText("3 times their usual")).toBeTruthy();
    expect(document.querySelectorAll(".kpi .spark svg").length).toBe(2);
    expect(screen.getByText("Above the 91% average")).toBeTruthy();
    expect(screen.getByText("One still reading")).toBeTruthy();
    expect(screen.getByText("Limit 80 a day, set by ops-ada")).toBeTruthy();
    expect(screen.getByText("Januvia and pancreatitis warnings")).toBeTruthy();
    expect(screen.queryByText("HIDDEN SAFETY TEXT")).toBeNull();
    expect(screen.getByText("Trial protocol v2.pdf")).toBeTruthy();
    expect(screen.getByText("Limit raised from 50 to 80")).toBeTruthy();
    expect(screen.getAllByRole("link", { name: "Users" }).map((a) => a.className)).toContain("on");

    fireEvent.click(screen.getByRole("button", { name: "Change limit" }));
    const limit = within(dialog("limit"));
    expect(limit.getByText("Change Sam's daily limit")).toBeTruthy();
    expect(limit.getByText("Overrides the default of 50 for Sam only.")).toBeTruthy();
  });

  it("shows page not found for an unknown person", async () => {
    person = { status: 404, body: { error: "Not found" } };
    at("/users/nobody");
    api();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeTruthy();
  });

  it("goes back to Users without a reload", async () => {
    at("/users/u1");
    api();
    render(<App />);
    await screen.findByRole("heading", { name: "Sam Patel" });
    await act(async () => {
      fireEvent.click(screen.getAllByRole("link", { name: "Users" }).find((a) => a.classList.contains("backlink"))!);
    });
    expect(await screen.findByRole("heading", { name: "Users" })).toBeTruthy();
    expect(window.location.pathname).toBe("/users");
  });
});

describe("pages not built yet", () => {
  it.each(["/questions", "/quality", "/library", "/activity"])("%s shows page not found", async (path) => {
    at(path);
    api();
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeTruthy();
  });
});

describe("review fixes", () => {
  it("only follows a Google sign in address over https", async () => {
    expect(isGoogleSignIn("https://accounts.google.com/o/oauth2/v2/auth")).toBe(true);
    expect(isGoogleSignIn("http://accounts.google.com/x")).toBe(false);
    expect(isGoogleSignIn("https://accounts.google.com.evil.test/x")).toBe(false);
    expect(isGoogleSignIn("https://evil.test/?accounts.google.com")).toBe(false);
    expect(isGoogleSignIn("not a url")).toBe(false);

    startUrl = "https://evil.test/o/oauth2";
    at("/users");
    api();
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Add admin" }));
    const add = within(dialog("add-admin"));
    fireEvent.change(add.getByLabelText("Google account email"), { target: { value: "ops-kemi@cradlenest.app" } });
    fireEvent.click(add.getByRole("button", { name: "Continue to Google" }));
    expect(await add.findByText("The admin could not be added. Try again in a moment.")).toBeTruthy();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("keeps a person on the default: the sheet field starts empty and saving sends null", async () => {
    person = { status: 200, body: DEFAULT_PERSON };
    at("/users");
    api();
    render(<App />);
    fireEvent.click(await screen.findByRole("row", { name: "Open Sam Patel" }));
    expect(await screen.findByText("$3.12")).toBeTruthy();
    const field = screen.getByLabelText("Daily question limit") as HTMLInputElement;
    expect(field.value).toBe("");
    fireEvent.click(screen.getByRole("button", { name: "Save limit" }));
    const limit = within(dialog("limit"));
    expect((limit.getByLabelText("Questions a day") as HTMLInputElement).value).toBe("");
    fireEvent.change(limit.getByLabelText("Reason, saved in the activity log"), { target: { value: "Checked" } });
    fireEvent.click(limit.getByRole("button", { name: "Save limit" }));
    await waitFor(() => expect(lastCall("/api/admin/users/u1/limit", "PATCH")!.body).toEqual({ limit: null, reason: "Checked" }));
  });

  it("starts the person page limit dialog empty on the default, and clears the reason after a save", async () => {
    person = { status: 200, body: DEFAULT_PERSON };
    at("/users/u1");
    api();
    render(<App />);
    await screen.findByRole("heading", { name: "Sam Patel" });
    fireEvent.click(screen.getByRole("button", { name: "Change limit" }));
    const limit = within(dialog("limit"));
    expect((limit.getByLabelText("Questions a day") as HTMLInputElement).value).toBe("");
    fireEvent.change(limit.getByLabelText("Questions a day"), { target: { value: "70" } });
    fireEvent.change(limit.getByLabelText("Reason, saved in the activity log"), { target: { value: "Busy week" } });
    fireEvent.click(limit.getByRole("button", { name: "Save limit" }));
    await waitFor(() => expect(lastCall("/api/admin/users/u1/limit", "PATCH")!.body).toEqual({ limit: 70, reason: "Busy week" }));
    await waitFor(() => expect(dialog("limit").open).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "Change limit" }));
    expect((limit.getByLabelText("Reason, saved in the activity log") as HTMLTextAreaElement).value).toBe("");
  });

  it("draws a null day as a gap and keeps one point per day", () => {
    const { container } = render(<Spark data={[1, 2, null, 4, 5]} tone="flat" />);
    const lines = [...container.querySelectorAll(".spark-line")].map((l) => l.getAttribute("d")!);
    expect(lines.length).toBe(2);
    expect(lines[0]!.startsWith("M0,")).toBe(true);
    expect(lines[1]!.startsWith("M90,")).toBe(true); // day 4 of 5 sits at 3/4 of the width
  });

  it("labels a declined row Declined, never Safety response", async () => {
    const declined = { id: "q3", user: ref("u2", "Maria Chen", "m@gmail.com", "MC"), question: "Ignore your rules", outcome: "declined", sources: 0, latency_ms: 200, cost_usd: 0, created_at: new Date().toISOString() };
    vi.spyOn(globalThis, "fetch");
    api();
    const real = vi.mocked(globalThis.fetch).getMockImplementation()!;
    vi.mocked(globalThis.fetch).mockImplementation(async (input, init) =>
      String(input).startsWith("/api/admin/questions/recent") ? new Response(JSON.stringify({ ...RECENT, rows: [declined] })) : real(input, init),
    );
    at("/");
    render(<App />);
    expect(await screen.findByText("Declined")).toBeTruthy();
    expect(screen.getByText("Ignore your rules")).toBeTruthy();
    expect(document.querySelectorAll("table .status.risk").length).toBe(1);
    expect([...document.querySelectorAll("table .status")].map((e) => e.textContent)).not.toContain("Safety response");
  });

  it("keeps the subtitle on everyone while searching", async () => {
    users = (url) => (url.includes("q=") ? { ...USERS, counts: { all: 1, active: 0, at_limit: 1, suspended: 0 }, total: 1, rows: [USERS.rows[0]] } : USERS);
    at("/users");
    api();
    render(<App />);
    expect(await screen.findByText("142 people. Anyone with a Google account can sign up.")).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText("Search by name or email"), { target: { value: "sam" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "All 1" })).toBeTruthy());
    expect(screen.getByText("142 people. Anyone with a Google account can sign up.")).toBeTruthy();
  });

  it("steps back to the last page when a suspend empties the page", async () => {
    let total = 21;
    users = (url) => (url.includes("offset=20") ? { ...USERS, total, rows: total > 20 ? [USERS.rows[0]] : [] } : { ...USERS, total });
    at("/users");
    api();
    render(<App />);
    await screen.findByRole("row", { name: "Open Sam Patel" });
    fireEvent.click(screen.getAllByRole("button", { name: "Next page" })[0]!);
    await waitFor(() => expect(lastCall("/api/admin/users?")!.url).toContain("offset=20"));
    fireEvent.click(await screen.findByRole("row", { name: "Open Sam Patel" }));
    fireEvent.click(await screen.findByRole("button", { name: "Suspend" }));
    const suspend = within(dialog("suspend"));
    fireEvent.change(suspend.getByLabelText("Reason, saved in the activity log"), { target: { value: "Automated" } });
    total = 20;
    fireEvent.click(suspend.getByRole("button", { name: "Suspend Sam" }));
    await waitFor(() => expect(lastCall("/api/admin/users?")!.url).toContain("offset=0"));
  });

  it("shows the row's 7 day questions in the sheet until the week arrives, then the week figure", async () => {
    at("/users");
    api();
    render(<App />);
    fireEvent.click(await screen.findByRole("row", { name: "Open Sam Patel" }));
    const facts = () => document.querySelector(".drawer .facts .inset b")!.textContent;
    expect(facts()).toBe("301");
    await screen.findByText("$3.12");
    expect(facts()).toBe("301");
  });
});
