// In app navigation shared by the shell and the pages: moving between routes without a reload, the
// sidebar's Recent list and which conversation is open.
import { type MouseEvent, createContext } from "react";
import { navigate } from "../shared/navigate";
import type { ConversationItem } from "./history";

export type Nav = {
  push: (path: string, state?: Record<string, unknown>) => void;
  /** The three newest conversations, for the sidebar. */
  recent: readonly ConversationItem[];
  /** The conversation open at /c/<id>, if any. */
  activeId: string | null;
  /** Re-reads the Recent list (after a delete). */
  refreshRecent: () => void;
  /** Opens the Add documents sheet. */
  openAdd: () => void;
  /** Re-reads the documents, for the sidebar, the starters and the Library (after add, upload or remove). */
  refreshDocs: () => Promise<void>;
};

export const NavContext = createContext<Nav>({
  push: (path) => navigate(path),
  recent: [],
  activeId: null,
  refreshRecent: () => undefined,
  openAdd: () => undefined,
  refreshDocs: () => Promise.resolve(),
});

/** True on Apple devices, where the shortcut key is Cmd; elsewhere it is Ctrl. */
export function isMac(): boolean {
  const platform = (navigator as Navigator & { userAgentData?: { platform?: string } }).userAgentData?.platform || navigator.platform || "";
  return /mac|iphone|ipad|ipod/i.test(platform);
}

/** A plain left click on a link moves in app; a click with a modifier key keeps the browser's own behaviour. */
export function inApp(event: MouseEvent, push: Nav["push"], path: string): void {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  push(path);
}
