// In app navigation for netops: moving between pages without a reload, as the user app's nav.ts does.
import { type MouseEvent, createContext, useCallback, useEffect, useState } from "react";
import { navigate } from "../shared/navigate";

export type Push = (path: string) => void;

export const NavContext = createContext<Push>((path) => navigate(path));

const read = () => window.location.pathname + window.location.search;

/** The current path (with its query) and a push that changes it without a reload. */
export function usePath(): [string, Push] {
  const [path, setPath] = useState(read);
  useEffect(() => {
    const onPop = () => setPath(read());
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const push = useCallback<Push>((next) => {
    if (read() !== next) window.history.pushState(null, "", next);
    window.scrollTo?.(0, 0);
    setPath(next);
  }, []);
  return [path, push];
}

/** A plain left click on a link moves in app; a click with a modifier key keeps the browser's own behaviour. */
export function inApp(event: MouseEvent, push: Push, path: string): void {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  push(path);
}
