// Profile photos replace initials when the API gives an avatar_url, in both apps; initials stay when there
// is none, when the image fails to load, or when the address is not our own avatar route.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App as AdminApp } from "../admin/App";
import { App as UserApp } from "../user/App";
import { Avatar } from "./ui/Avatar";

vi.mock("./navigate", () => ({ navigate: vi.fn() }));

const PHOTO = "/api/avatars/1?v=1734000000";
const ADMIN_PHOTO = "/api/admin/avatars/a1?v=1734000000";
const ENDS = "2026-12-12T15:42:00Z";

function serve(me: object) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url === "/api/me") return new Response(JSON.stringify(me), { status: 200 });
    if (url === "/api/documents") return new Response("[]", { status: 200 });
    if (url.startsWith("/api/conversations")) return new Response(JSON.stringify({ items: [], next_cursor: null, total_30_days: 0 }), { status: 200 });
    return new Response("{}", { status: 404 });
  });
}

beforeEach(() => localStorage.clear());
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
  document.body.className = "";
});

describe("Avatar", () => {
  it("shows the photo when there is one", () => {
    const { container } = render(<Avatar url={PHOTO} initials="AO" />);
    const img = container.querySelector("img")!;
    expect(img.getAttribute("src")).toBe(PHOTO);
    expect(img.getAttribute("alt")).toBe("");
    expect(container.textContent).toBe("");
  });

  it("shows the initials without a photo", () => {
    const { container } = render(<Avatar url={null} initials="AO" />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toBe("AO");
  });

  it("falls back to the initials when the photo fails to load", () => {
    const { container } = render(<Avatar url={PHOTO} initials="AO" />);
    fireEvent.error(container.querySelector("img")!);
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toBe("AO");
  });

  it("tries again for a new photo after a failure", () => {
    const { container, rerender } = render(<Avatar url={PHOTO} initials="AO" />);
    fireEvent.error(container.querySelector("img")!);
    rerender(<Avatar url="/api/avatars/2?v=1" initials="TB" />);
    expect(container.querySelector("img")!.getAttribute("src")).toBe("/api/avatars/2?v=1");
  });

  it("never loads an address other than our avatar route", () => {
    for (const url of ["https://evil.test/x.png", "//evil.test/api/avatars/1", "/api/avatarsx/1", "javascript:alert(1)"]) {
      const { container, unmount } = render(<Avatar url={url} initials="AO" />);
      expect(container.querySelector("img")).toBeNull();
      expect(container.textContent).toBe("AO");
      unmount();
    }
  });
});

describe("photos in both apps", () => {
  it("user app: the rail, app bar and account card show the photo", async () => {
    serve({ id: "1", name: "Ada Obi", email: "ada@example.com", kind: "user", session_expires_at: ENDS, avatar_url: PHOTO });
    const { container } = render(<UserApp />);
    await screen.findByRole("button", { name: "Account" });
    await waitFor(() => expect(container.ownerDocument.querySelectorAll(`img[src="${PHOTO}"]`).length).toBeGreaterThanOrEqual(3));
  });

  it("user app: initials without a photo", async () => {
    serve({ id: "1", name: "Ada Obi", email: "ada@example.com", kind: "user", session_expires_at: ENDS, avatar_url: null });
    render(<UserApp />);
    await screen.findByRole("button", { name: "Account" });
    expect(document.querySelectorAll("img").length).toBe(0);
    expect(document.querySelector(".me .avatar")!.textContent).toBe("AO");
  });

  it("netops: the rail and account card show the photo, initials after a load error", async () => {
    serve({ id: "a1", name: "Ops Ada", email: "ops-ada@cradlenest.app", kind: "admin", session_expires_at: ENDS, avatar_url: ADMIN_PHOTO });
    render(<AdminApp />);
    await screen.findByRole("heading", { name: "Overview" });
    const rail = document.querySelector(".who .avatar img")!;
    expect(rail.getAttribute("src")).toBe(ADMIN_PHOTO);
    fireEvent.error(rail);
    expect(document.querySelector(".who .avatar")!.textContent).toBe("OA");
    expect(document.querySelector(".account-head .avatar img")!.getAttribute("src")).toBe(ADMIN_PHOTO);
  });
});
