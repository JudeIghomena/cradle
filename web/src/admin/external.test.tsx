// External check in netops (PR 12, 4.6b): the strip on Users (Off / On for everyone), the person sheet's
// setting and the three Activity sentences, against a faked /api.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import type { ActivityRow } from "./api";
import { sentenceOf } from "./pages/Activity";

vi.mock("../shared/navigate", () => ({ navigate: vi.fn() }));

const OWNER = { id: "a1", name: "Ops Ada", email: "ops-ada@cradlenest.app", kind: "admin", session_expires_at: "2026-12-12T15:42:00Z" };
const ROW = { id: "u1", name: "Sam Patel", email: "sam.patel.md@gmail.com", initials: "SP", avatar_url: null, status: "at_limit", today_used: 50, today_limit: 50, questions_7d: 301, joined: "2026-12-01T10:00:00Z", last_seen: null };
const USERS = { counts: { all: 1, active: 0, at_limit: 1, suspended: 0 }, total: 1, limit: 20, offset: 0, signup_mode: "open", rows: [ROW] };
const PERSON = (mode: string) => ({
  user: ROW,
  limit: { value: 50, custom: false, default: 50, set_by: null, set_at: null },
  questions_14d: { value: 0, compare: null, spark: [] },
  cited_share: { value: null, compare: null, spark: [] },
  week: { questions: 301, cited_share: 0.94, documents: 3, spend_usd: 3.12 },
  documents: { added: 0, reading: 0 },
  spend_14d: { total_usd: 0, per_question_usd: null },
  per_day: [],
  outcomes: { answered: 0, not_in_documents: 0, safety: 0, declined: 0, failed: 0 },
  recent_questions: [],
  document_list: [],
  admin_actions: [],
  external_check: { mode, used_today: 2, limit: 10 },
});

type Call = { url: string; method: string; body: unknown };
let calls: Call[] = [];
let enabled = false;
let mode = "default";
let putStatus = 200;

function api() {
  calls = [];
  return vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method, body });
    const ok = (b: unknown, status = 200) => new Response(JSON.stringify(b), { status });
    if (url === "/api/me") return ok(OWNER);
    if (url.startsWith("/api/admin/users?")) return ok(USERS);
    if (url === "/api/admin/admins") return ok({ is_owner: true, count: 1, max: 10, admins: [] });
    if (url === "/api/admin/settings/external-check") {
      if (method === "PUT") {
        if (putStatus !== 200) return ok({ error: "Not allowed." }, putStatus);
        enabled = (body as { enabled: boolean }).enabled;
      }
      return ok({ enabled, updated_at: null, updated_by: null });
    }
    if (url === "/api/admin/users/u1/external-check" && method === "PATCH") {
      mode = (body as { mode: string }).mode;
      return ok({ mode });
    }
    if (url === "/api/admin/users/u1" && method === "GET") return ok(PERSON(mode));
    return ok({}, 404);
  });
}

const at = (path: string) => window.history.replaceState(null, "", path);
const sent = (path: string, method: string) => calls.filter((c) => c.url === path && c.method === method);

beforeEach(() => {
  localStorage.clear();
  enabled = false;
  mode = "default";
  putStatus = 200;
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  at("/");
  document.body.className = "";
});

describe("External check for everyone", () => {
  it("shows Off checked by default and turns it on for everyone with PUT", async () => {
    at("/users");
    api();
    render(<App />);
    const group = await screen.findByRole("radiogroup", { name: "External check for everyone" });
    expect(screen.getByRole("heading", { name: "External check" })).toBeTruthy();
    expect(screen.getByText(/Lets people compare a cited answer with web sources, one click at a time\./)).toBeTruthy();
    const off = within(group).getByRole("radio", { name: "Off" });
    const on = within(group).getByRole("radio", { name: "On for everyone" });
    expect(off.getAttribute("aria-checked")).toBe("true");
    expect(off.className).toBe("chip on");
    expect(on.getAttribute("aria-checked")).toBe("false");

    fireEvent.click(on);
    await waitFor(() => expect(sent("/api/admin/settings/external-check", "PUT").map((c) => c.body)).toEqual([{ enabled: true }]));
    await waitFor(() => expect(within(group).getByRole("radio", { name: "On for everyone" }).getAttribute("aria-checked")).toBe("true"));

    // Choosing the checked chip again sends nothing.
    fireEvent.click(within(group).getByRole("radio", { name: "On for everyone" }));
    fireEvent.click(within(group).getByRole("radio", { name: "Off" }));
    await waitFor(() => expect(sent("/api/admin/settings/external-check", "PUT").map((c) => c.body)).toEqual([{ enabled: true }, { enabled: false }]));
  });

  it("keeps the switch as it was and shows the API's message when the change is refused", async () => {
    putStatus = 403;
    at("/users");
    api();
    render(<App />);
    const group = await screen.findByRole("radiogroup", { name: "External check for everyone" });
    fireEvent.click(within(group).getByRole("radio", { name: "On for everyone" }));
    expect(await screen.findByText("Not allowed.")).toBeTruthy();
    expect(within(group).getByRole("radio", { name: "Off" }).getAttribute("aria-checked")).toBe("true");
  });
});

describe("External check for one person", () => {
  it("shows the person's setting and usage, and PATCHes the chosen mode", async () => {
    at("/users");
    api();
    render(<App />);
    fireEvent.click(await screen.findByRole("row", { name: "Open Sam Patel" }));
    const drawer = document.querySelector(".drawer") as HTMLElement;
    const group = await within(drawer).findByRole("radiogroup", { name: "External check" });
    expect(within(group).getByRole("radio", { name: "Same as everyone (off)" }).getAttribute("aria-checked")).toBe("true");
    expect(within(drawer).getByText("Sam has used 2 of 10 external checks today. Each check is recorded in Activity.")).toBeTruthy();

    fireEvent.click(within(group).getByRole("radio", { name: "On" }));
    await waitFor(() => expect(sent("/api/admin/users/u1/external-check", "PATCH").map((c) => c.body)).toEqual([{ mode: "on" }]));
    await waitFor(() => expect(within(group).getByRole("radio", { name: "On" }).getAttribute("aria-checked")).toBe("true"));

    fireEvent.click(within(group).getByRole("radio", { name: "Off" }));
    await waitFor(() => expect(sent("/api/admin/users/u1/external-check", "PATCH").map((c) => c.body)).toEqual([{ mode: "on" }, { mode: "off" }]));
    fireEvent.click(within(group).getByRole("radio", { name: "Same as everyone (off)" }));
    await waitFor(() => expect(sent("/api/admin/users/u1/external-check", "PATCH").at(-1)!.body).toEqual({ mode: "default" }));
  });

  it("names the app setting in the default chip when it is on for everyone", async () => {
    enabled = true;
    at("/users");
    api();
    render(<App />);
    fireEvent.click(await screen.findByRole("row", { name: "Open Sam Patel" }));
    expect(await screen.findByRole("radio", { name: "Same as everyone (on)" })).toBeTruthy();
  });
});

describe("External check in Activity", () => {
  const row = (action: string, details: Record<string, unknown>, label: string | null = null): ActivityRow => ({
    id: "1",
    at: new Date().toISOString(),
    actor: { name: "Ops Ada", email: "ops-ada@cradlenest.app" },
    action,
    target: { type: label ? "user" : null, id: null, label },
    reason: null,
    details,
    city: null,
    browser: null,
    os: null,
  });
  const text = (r: ActivityRow) => {
    render(<p>{sentenceOf(r).text}</p>);
    const out = document.querySelector("p")!.textContent;
    cleanup();
    return out;
  };

  it("writes one sentence for each new action", () => {
    expect(text(row("settings.external_check", { from: false, to: true }))).toBe("ops-ada turned external check on for everyone");
    expect(text(row("settings.external_check", { from: true, to: false }))).toBe("ops-ada turned external check off for everyone");
    expect(text(row("user.external_check", { from: "default", to: "on" }, "Sam Patel"))).toBe("ops-ada set external check to on for Sam Patel");
    expect(text(row("user.external_check", { from: "on", to: "off" }, "Sam Patel"))).toBe("ops-ada set external check to off for Sam Patel");
    expect(text(row("user.external_check", { from: "off", to: "default" }, "Sam Patel"))).toBe("ops-ada set external check to same as everyone for Sam Patel");
    expect(text(row("user.external_check", { from: "off", to: null }, "Sam Patel"))).toBe("ops-ada set external check to same as everyone for Sam Patel");
    const ran = { ...row("external_check.run", { message_id: "m1", status: "done", searches: 3 }), actor: { name: "Sam Patel", email: "sam.patel.md@gmail.com" } };
    expect(text(ran)).toBe("sam.patel.md ran an external check");
  });
});
