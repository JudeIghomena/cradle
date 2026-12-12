// The netops app wraps its lazy chunks in ChunkBoundary: a chunk that fails to load shows the server error
// page, not a blank screen. Its own file, because the Shell module is mocked to fail for every test here.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";

vi.mock("./Shell", () => ({
  default: () => {
    throw new TypeError("Failed to fetch dynamically imported module");
  },
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("shows the server error page when the netops shell chunk fails to load", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {}); // React logs the caught error
  const admin = { id: "1", name: "Ops Ada", email: "ops-ada@cradlenest.app", kind: "admin", session_expires_at: "2026-12-12T15:42:00Z" };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify(admin), { status: 200 }));
  render(<App />);
  expect(await screen.findByText("Cradle could not load")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
});
