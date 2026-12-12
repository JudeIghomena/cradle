// Signed in shells, the account card, sign out and the full page error states, for both apps.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App as AdminApp } from "../admin/App";
import { ChunkBoundary } from "../admin/ChunkBoundary";
import { App as UserApp } from "../user/App";
import { navigate } from "./navigate";
import { initials, sessionEnds, signOut } from "./ui/AccountMenu";

vi.mock("./navigate", () => ({ navigate: vi.fn() }));

const ENDS = "2026-12-12T15:42:00Z";
const ADA = { id: "1", name: "Ada Obi", email: "ada.obi@example.com", kind: "user", session_expires_at: ENDS };

function signedIn(me: object = ADA) {
  return vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify(me), { status: 200 }));
}

function at(path: string) {
  window.history.replaceState(null, "", path);
}

beforeEach(() => localStorage.clear());
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.mocked(navigate).mockClear();
  at("/");
  document.body.className = "";
});

describe("account helpers", () => {
  it("makes two letter initials from the name, falling back to the email", () => {
    expect(initials({ name: "Ada Obi", email: "a@x.test" })).toBe("AO");
    expect(initials({ name: "Ada Grace Obi", email: "a@x.test" })).toBe("AO");
    expect(initials({ name: "Ada", email: "a@x.test" })).toBe("AD");
    expect(initials({ name: " ", email: "kim@x.test" })).toBe("KI");
  });

  it("shows the session end as a 24 hour local time", () => {
    const end = new Date(ENDS);
    const pad = (n: number) => String(n).padStart(2, "0");
    expect(sessionEnds({ session_expires_at: ENDS })).toBe(`${pad(end.getHours())}:${pad(end.getMinutes())}`);
  });

  it("signs out on the server, then goes to the sign in page", async () => {
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status: 204 }));
    const go = vi.fn();
    expect(await signOut(go)).toBe(true);
    expect(fetch).toHaveBeenCalledWith("/api/auth/signout", { method: "POST", credentials: "same-origin" });
    expect(go).toHaveBeenCalledWith("/");
  });

  it("reports a refused sign out without throwing", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 500 }));
    const go = vi.fn();
    expect(await signOut(go)).toBe(false);
    expect(go).toHaveBeenCalledWith("/");
  });

  it("reports a network failure without throwing", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("offline"));
    const go = vi.fn();
    expect(await signOut(go)).toBe(false);
    expect(go).toHaveBeenCalledWith("/");
  });
});

describe("user shell", () => {
  it("shows the new question frame with the account in the rail footer", async () => {
    signedIn();
    render(<UserApp />);
    const account = await screen.findByRole("button", { name: /^Account$|Ada Obi/, expanded: false });
    expect(account.getAttribute("popovertarget")).toBe("account");
    expect(document.title).toBe("New question, Cradle");
    expect(document.body.classList.contains("page-shell")).toBe(true);
    expect(screen.getAllByText("ada.obi@example.com").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Signed in with Google until \d{2}:\d{2}/)).toHaveLength(2); // card and phone sheet
    // Closed until opened: the card offers a menu item, the phone sheet a button.
    expect(screen.getByRole("menuitem", { name: "Sign out", hidden: true })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign out", hidden: true })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Ask" }).className).toBe("on");
  });

  it("remembers a collapsed sidebar on this device", async () => {
    signedIn();
    render(<UserApp />);
    fireEvent.click(await screen.findByRole("button", { name: "Collapse sidebar" }));
    expect(document.body.classList.contains("side-collapsed")).toBe(true);
    expect(localStorage.getItem("cradle-panes:user")).toBe('["side-collapsed"]');
    expect(screen.getByRole("button", { name: "Collapse sidebar" }).getAttribute("aria-expanded")).toBe("false");
  });

  it("opens the collapsed rail already collapsed, keeping other saved panes", async () => {
    localStorage.setItem("cradle-panes:user", '["work-collapsed","side-collapsed"]');
    signedIn();
    render(<UserApp />);
    const toggle = await screen.findByRole("button", { name: "Collapse sidebar" });
    expect(document.body.classList.contains("side-collapsed")).toBe(true);
    fireEvent.click(toggle);
    expect(localStorage.getItem("cradle-panes:user")).toBe('["work-collapsed"]');
  });

  it("ignores a tampered pane setting", async () => {
    localStorage.setItem("cradle-panes:user", '"side-collapsed-ish"');
    signedIn();
    render(<UserApp />);
    await screen.findByRole("button", { name: "Collapse sidebar" });
    expect(document.body.classList.contains("side-collapsed")).toBe(false);
  });

  it("marks the account button expanded and focuses Sign out when the card opens", async () => {
    signedIn();
    render(<UserApp />);
    const account = await screen.findByRole("button", { name: /Ada Obi/, expanded: false });
    const card = document.getElementById("account")!;
    card.dispatchEvent(Object.assign(new Event("toggle"), { newState: "open" }));
    expect(account.getAttribute("aria-expanded")).toBe("true");
    expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "Sign out", hidden: true }));
    card.dispatchEvent(Object.assign(new Event("toggle"), { newState: "closed" }));
    expect(account.getAttribute("aria-expanded")).toBe("false");
  });

  it("opens the account sheet from the phone app bar and closes it on the backdrop", async () => {
    signedIn();
    render(<UserApp />);
    fireEvent.click(await screen.findByRole("button", { name: "Account" }));
    const sheet = document.getElementById("account-sheet") as HTMLDialogElement;
    expect(sheet.hasAttribute("open")).toBe(true);
    fireEvent.click(sheet);
    expect(sheet.hasAttribute("open")).toBe(false);
  });

  it("signs out from the account card and from the phone sheet", async () => {
    const fetch = signedIn();
    render(<UserApp />);
    fireEvent.click(await screen.findByRole("menuitem", { name: "Sign out", hidden: true }));
    fireEvent.click(screen.getByRole("button", { name: "Sign out", hidden: true }));
    await waitFor(() => expect(vi.mocked(navigate)).toHaveBeenCalledTimes(2));
    expect(fetch.mock.calls.filter(([url]) => url === "/api/auth/signout")).toHaveLength(2);
  });

  it("goes back to the start from Page not found", async () => {
    at("/nowhere");
    signedIn();
    render(<UserApp />);
    fireEvent.click(await screen.findByRole("button", { name: "Back to Cradle" }));
    expect(vi.mocked(navigate)).toHaveBeenCalledWith("/");
  });

  it("keeps both theme switches in step", async () => {
    signedIn();
    document.documentElement.dataset.theme = "light";
    render(<UserApp />);
    const [first, second] = await screen.findAllByRole("switch", { name: "Dark mode" });
    fireEvent.click(first!);
    await waitFor(() => expect(second!.getAttribute("aria-checked")).toBe("true"));
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("shows page not found inside the shell for unknown paths", async () => {
    at("/nowhere");
    signedIn();
    render(<UserApp />);
    expect(await screen.findByText("This page is not here")).toBeTruthy();
    expect(screen.getByText("The link may be old. Go back to your questions.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Back to Cradle" })).toBeTruthy();
    expect(document.title).toBe("Page not found, Cradle");
    expect(screen.getByRole("link", { name: "Ask" }).className).toBe("");
  });

  it("shows the server error page, without the shell, when the session check fails", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 502 }));
    render(<UserApp />);
    expect(await screen.findByText("Something failed on our side. Try again in a moment.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
    expect(document.body.classList.contains("page-error")).toBe(true);
    expect(screen.queryByRole("navigation")).toBeNull();
  });
});

describe("netops shell", () => {
  const ADMIN = { ...ADA, name: "Ops Ada", email: "ops-ada@cradlenest.app", kind: "admin" };

  it("shows the overview frame with the session end in the footer", async () => {
    signedIn(ADMIN);
    render(<AdminApp />);
    expect(await screen.findByRole("heading", { name: "Overview" })).toBeTruthy();
    expect(document.title).toBe("Overview, Cradle netops");
    expect(screen.getByText(/^Session ends \d{2}:\d{2}$/)).toBeTruthy();
    // Closed until opened: the card offers a menu item, the phone sheet a button.
    expect(screen.getByRole("menuitem", { name: "Sign out", hidden: true })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign out", hidden: true })).toBeTruthy();
    // Rail and phone tab bar both mark Overview as the current page.
    expect(screen.getAllByRole("link", { name: "Overview" }).map((a) => a.className)).toEqual(["on", "on"]);
  });

  it("shows page not found with a way back to the overview", async () => {
    at("/nowhere");
    signedIn(ADMIN);
    render(<AdminApp />);
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeTruthy();
    expect(screen.getByText("The link may be old. Go back to the overview.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Back to overview" })).toBeTruthy();
  });

  it("shows the server error page when the session check fails", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("offline"));
    render(<AdminApp />);
    expect(await screen.findByText("Cradle could not load")).toBeTruthy();
    expect(document.title).toBe("Cradle could not load, netops");
  });
});

describe("netops chunk loading", () => {
  it("shows the server error page when a lazy chunk fails to load", () => {
    vi.spyOn(console, "error").mockImplementation(() => {}); // React logs the caught error
    function FailedChunk(): never {
      throw new TypeError("Failed to fetch dynamically imported module");
    }
    render(
      <ChunkBoundary>
        <FailedChunk />
      </ChunkBoundary>,
    );
    expect(screen.getByText("Cradle could not load")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
  });
});
