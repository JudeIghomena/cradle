import { useEffect } from "react";
import { useSession } from "../shared/useSession";
import { NotFound, ServerError } from "../shared/ui/States";
import { Login } from "./pages/Login";
import { Shell } from "./Shell";

export function App() {
  const session = useSession();
  useEffect(() => {
    if (session.status === "signed_out") document.title = "Sign in to Cradle";
  }, [session.status]);
  if (session.status === "loading") return null;
  if (session.status === "signed_out") return <Login />;
  if (session.status === "error") return <ServerError title="Cradle could not load" />;
  // Only the new question page exists until Phase 3; every other path is not found.
  if (window.location.pathname === "/") return <Shell me={session.me} title="New question" home />;
  return (
    <Shell me={session.me} title="Page not found">
      <NotFound text="The link may be old. Go back to your questions." action="Back to Cradle" />
    </Shell>
  );
}
