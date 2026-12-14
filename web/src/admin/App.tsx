import { lazy, Suspense, useEffect } from "react";
import { useSession } from "../shared/useSession";
import { ChunkBoundary } from "./ChunkBoundary";
import { Login } from "./pages/Login";

// A separate chunk (routes, Shell, pages), so netops.css loads only once someone is signed in, never on
// the sign in page.
const Console = lazy(() => import("./Console"));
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
      <ChunkBoundary>
        <Suspense fallback={null}>
          <ServerErrorPage />
        </Suspense>
      </ChunkBoundary>
    );
  return (
    <ChunkBoundary>
      <Suspense fallback={null}>
        <Console me={session.me} />
      </Suspense>
    </ChunkBoundary>
  );
}
