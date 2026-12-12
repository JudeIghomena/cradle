import { useEffect } from "react";
import { useSession } from "../shared/useSession";
import { Login } from "./pages/Login";

export function App() {
  const session = useSession();
  useEffect(() => {
    if (session.status === "signed_out") document.title = "Cradle netops sign in";
  }, [session.status]);
  if (session.status === "signed_out") return <Login />;
  // The console shell (which loads netops.css) is ported next; netops.css must never load on the sign in page.
  return <div id="app" data-app="admin" data-session={session.status} />;
}
