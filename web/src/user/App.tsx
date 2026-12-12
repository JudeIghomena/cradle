import { useEffect } from "react";
import { useSession } from "../shared/useSession";
import { Login } from "./pages/Login";

export function App() {
  const session = useSession();
  useEffect(() => {
    if (session.status === "signed_out") document.title = "Sign in to Cradle";
  }, [session.status]);
  if (session.status === "signed_out") return <Login />;
  // Signed in shell and the server error page are ported next (Implementation 1.7); nothing unapproved renders meanwhile.
  return <div id="app" data-app="user" data-session={session.status} />;
}
