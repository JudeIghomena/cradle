import { useCallback, useEffect, useState } from "react";
import { loadSession, type Me } from "../shared/session";
import { useSession } from "../shared/useSession";
import { NotFound, ServerError } from "../shared/ui/States";
import { ChatPage } from "./chat/ChatPage";
import type { Doc } from "./chat/types";
import { useChat } from "./chat/useChat";
import { loadDocuments } from "./library";
import { Login } from "./pages/Login";
import { NewQuestion } from "./pages/NewQuestion";
import { Shell } from "./Shell";

const CHAT_PATH = /^\/c\/([0-9a-f-]{36})\/?$/i;

function usePath(): [string, (path: string) => void] {
  const [path, setPath] = useState(window.location.pathname);
  useEffect(() => {
    const onPop = () => setPath(window.location.pathname);
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const push = useCallback((next: string) => {
    if (window.location.pathname !== next) window.history.pushState(null, "", next);
    setPath(next);
  }, []);
  return [path, push];
}

function SignedIn({ me: first }: { me: Me }) {
  const [me, setMe] = useState(first);
  const [docs, setDocs] = useState<Doc[]>([]);
  // Until the list arrives no count is shown, so the page never claims "0 documents" for a moment.
  const [docsLoaded, setDocsLoaded] = useState(false);
  const [path, push] = usePath();
  const chat = useChat({
    onConversation: (id) => {
      if (window.location.pathname === "/") push(`/c/${id}`);
    },
    // The server counts every question, whatever its outcome, so the count comes from /api/me.
    onSettled: () => {
      void loadSession().then((s) => s.status === "signed_in" && setMe(s.me));
    },
  });

  useEffect(() => {
    let live = true;
    void loadDocuments().then((rows) => {
      if (!live) return;
      setDocs(rows);
      setDocsLoaded(true);
    });
    return () => {
      live = false;
    };
  }, []);

  const match = CHAT_PATH.exec(path);
  const routeId = match ? match[1]!.toLowerCase() : null;
  const { conversationId, turns, reset } = chat;
  // Back or forward to another page, or to another conversation: the thread starts empty.
  useEffect(() => {
    if (routeId !== null && conversationId !== routeId) reset(routeId);
    else if (path === "/" && conversationId !== null) reset(null);
  }, [path, routeId, conversationId, reset]);

  const left = me.questions_left_today ?? null;
  const limit = me.daily_question_limit ?? null;

  if (routeId !== null || (path === "/" && turns.length > 0)) {
    return <ChatPage me={me} docs={docs} docsLoaded={docsLoaded} left={left} chat={chat} />;
  }
  if (path === "/") {
    return (
      <Shell me={me} docs={docs} left={left} title="New question" page="home">
        <NewQuestion docs={docs} docsLoaded={docsLoaded} left={left} limit={limit} onAsk={chat.ask} busy={chat.running} />
      </Shell>
    );
  }
  return (
    <Shell me={me} docs={docs} left={left} title="Page not found">
      <NotFound text="The link may be old. Go back to your questions." action="Back to Cradle" />
    </Shell>
  );
}

export function App() {
  const session = useSession();
  useEffect(() => {
    if (session.status === "signed_out") document.title = "Sign in to Cradle";
  }, [session.status]);
  if (session.status === "loading") return null;
  if (session.status === "signed_out") return <Login />;
  if (session.status === "error") return <ServerError title="Cradle could not load" />;
  return <SignedIn me={session.me} />;
}
