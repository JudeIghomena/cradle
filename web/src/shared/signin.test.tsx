// Smoke tests for both sign in pages: the approved result states, the URL clean up, and the Google link.
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App as AdminApp } from "../admin/App";
import { Login as AdminLogin } from "../admin/pages/Login";
import { App as UserApp } from "../user/App";
import { Login as UserLogin } from "../user/pages/Login";

function at(path: string) {
  window.history.replaceState(null, "", path);
}

function visibleNotices(container: HTMLElement) {
  return [...container.querySelectorAll<HTMLElement>(".signin-notice")].filter((n) => !n.hidden);
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  at("/");
});

describe.each([
  ["user", UserLogin, "This Google account can't sign in"],
  ["admin", AdminLogin, "Account not approved"],
] as const)("%s sign in page", (_name, Page, refusedTitle) => {
  it("shows no notice and the idle panda on a plain visit", () => {
    at("/");
    const { container } = render(<Page />);
    expect(visibleNotices(container)).toHaveLength(0);
    expect(container.querySelector("[data-panda]")?.getAttribute("data-panda")).toBe("idle");
  });

  it("shows only the refused notice, with the unsure panda", () => {
    at("/?signin=refused");
    const { container } = render(<Page />);
    const shown = visibleNotices(container);
    expect(shown).toHaveLength(1);
    expect(shown[0]?.dataset.signin).toBe("refused");
    expect(shown[0]?.className).toContain("risk");
    expect(screen.getByText(refusedTitle)).toBeTruthy();
    expect(container.querySelector("[data-panda]")?.getAttribute("data-panda")).toBe("unsure");
  });

  it("shows only the try again notice", () => {
    at("/?signin=try_again");
    const { container } = render(<Page />);
    const shown = visibleNotices(container);
    expect(shown).toHaveLength(1);
    expect(shown[0]?.dataset.signin).toBe("try_again");
    expect(shown[0]?.className).toContain("warn");
  });

  it("ignores codes it does not know", () => {
    at("/?signin=%3Cscript%3E");
    const { container } = render(<Page />);
    expect(visibleNotices(container)).toHaveLength(0);
  });

  it("removes the code from the address bar and keeps everything else", () => {
    at("/?signin=refused&x=1#top");
    render(<Page />);
    expect(window.location.search).toBe("?x=1");
    expect(window.location.hash).toBe("#top");
  });

  it("sends Continue with Google to the API start route", () => {
    at("/");
    render(<Page />);
    const link = screen.getByRole("link", { name: /Continue with Google/ });
    expect(link.getAttribute("href")).toBe("/api/auth/google/start");
  });

  it("puts its page class on body and removes it on unmount", () => {
    const { unmount } = render(<Page />);
    expect(document.body.className).toMatch(/page-/);
    unmount();
    expect(document.body.className).not.toMatch(/page-/);
  });
});

describe.each([
  ["user", UserApp],
  ["admin", AdminApp],
] as const)("%s app session gate", (_name, App) => {
  beforeEach(() => at("/"));

  it("shows the sign in page when /api/me says 401", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 401 }));
    render(<App />);
    await waitFor(() => expect(screen.getByRole("link", { name: /Continue with Google/ })).toBeTruthy());
  });

  it("does not show the sign in page to a signed in person", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({ id: "1", name: "Ada", email: "a@example.com", kind: "user", session_expires_at: "2026-12-12T15:42:00Z" }),
        { status: 200 },
      ),
    );
    render(<App />);
    expect(await screen.findByRole("button", { name: "Collapse sidebar" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Continue with Google/ })).toBeNull();
  });

  it("does not show the sign in page when the session check fails", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("offline"));
    render(<App />);
    expect(await screen.findByText("Cradle could not load")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Continue with Google/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Collapse sidebar" })).toBeNull();
  });
});
