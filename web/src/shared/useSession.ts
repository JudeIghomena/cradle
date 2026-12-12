import { useEffect, useState } from "react";
import { loadSession, type SessionState } from "./session";

export function useSession(): SessionState {
  const [state, setState] = useState<SessionState>({ status: "loading" });
  useEffect(() => {
    let live = true;
    void loadSession().then((s) => live && setState(s));
    return () => {
      live = false;
    };
  }, []);
  return state;
}
