import { lazy, Suspense, useEffect } from "react";
import { useSession } from "../shared/useSession";
import { NotFound } from "../shared/ui/States";
import { Login } from "./pages/Login";

// A separate chunk, so netops.css loads only once someone is signed in, never on the sign in page.
const Shell = lazy(() => import("./Shell"));
const ServerErrorPage = lazy(() => import("./ServerErrorPage"));

export function App() {
  const session = useSession();
  useEffect(() => {
    if (session.status === "signed_out") document.title = "Cradle netops sign in";
  }, [session.status]);
  if (session.status === "loading") return null;
  if (session.status === "signed_out") return <Login />;
  if (session.status === "error")
    return (
      <Suspense fallback={null}>
        <ServerErrorPage />
      </Suspense>
    );
  const overview = window.location.pathname === "/";
  return (
    <Suspense fallback={null}>
      {overview ? (
        <Shell me={session.me} title="Overview" overview />
      ) : (
        <Shell me={session.me} title="Page not found">
          <NotFound text="The link may be old. Go back to the overview." action="Back to overview" />
        </Shell>
      )}
    </Suspense>
  );
}
