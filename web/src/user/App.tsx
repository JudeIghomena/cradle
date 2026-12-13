import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { loadSession, type Me } from "../shared/session";
import { useSession } from "../shared/useSession";
import { NotFound, ServerError } from "../shared/ui/States";
import { ChatPage } from "./chat/ChatPage";
import type { Doc } from "./chat/types";
import { useChat } from "./chat/useChat";
import { type ConversationItem, loadConversation, loadRecent } from "./history";
import { AddSheet } from "./AddSheet";
import { fetchDocuments, isReading, uploadRules } from "./library";
import { type Nav, NavContext } from "./nav";
import { History } from "./pages/History";
import { Library } from "./pages/Library";
import { Login } from "./pages/Login";
import { NewQuestion } from "./pages/NewQuestion";
import { Search } from "./pages/Search";
import { Shell } from "./Shell";

const CHAT_PATH = /^\/c\/([0-9a-f-]{36})\/?$/i;
const POLL_MS = 2000;

function usePath(): [string, Nav["push"]] {
  const [path, setPath] = useState(window.location.pathname);
  useEffect(() => {
    const onPop = () => setPath(window.location.pathname);
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const push = useCallback((next: string, state?: Record<string, unknown>) => {
    if (window.location.pathname !== next) {
      // Search remembers that it was opened from another page, so Esc can go back there.
      const back = next === "/search" ? { back: true } : null;
      window.history.pushState(state ?? back, "", next);
    }
    setPath(next);
  }, []);
  return [path, push];
}

type Opened = "loading" | "ready" | "missing" | "failed";

function SignedIn({ me: first }: { me: Me }) {
  const [me, setMe] = useState(first);
  const [docs, setDocs] = useState<Doc[]>([]);
  // Until the list arrives no count is shown, so the page never claims "0 documents" for a moment.
  const [docsLoaded, setDocsLoaded] = useState(false);
  const [path, push] = usePath();
  const [recent, setRecent] = useState<ConversationItem[]>([]);
  // The conversation started in this tab (from its first stage event); it is shown live, never fetched.
  const [liveId, setLive] = useState<string | null>(null);
  const refreshRecent = useCallback(() => {
    void loadRecent().then(setRecent);
  }, []);
  const chat = useChat({
    onConversation: (id) => {
      setLive(id);
      if (window.location.pathname === "/") push(`/c/${id}`);
    },
    // The server counts every question, whatever its outcome, so the count comes from /api/me.
    onSettled: () => {
      void loadSession().then((s) => s.status === "signed_in" && setMe(s.me));
      refreshRecent();
    },
  });

  useEffect(refreshRecent, [refreshRecent]);

  // Cmd K (Ctrl K off Apple devices) opens Search from anywhere; on Search it puts the cursor back in the box.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== "k" || !(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey) return;
      event.preventDefault();
      if (window.location.pathname === "/search") {
        const box = document.querySelector<HTMLInputElement>(".bigsearch input");
        box?.focus();
        box?.select();
      } else push("/search");
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [push]);

  // Every read of the list goes through here; an older answer never replaces a newer one, and a failed read
  // keeps what is shown (the first read shows an empty list rather than waiting for ever).
  const docsSeq = useRef(0);
  const refreshDocs = useCallback(async () => {
    const seq = ++docsSeq.current;
    const rows = await fetchDocuments();
    if (seq !== docsSeq.current) return;
    if (rows) setDocs(rows);
    setDocsLoaded(true);
  }, []);
  useEffect(() => {
    let live = true;
    const seq = ++docsSeq.current;
    void fetchDocuments().then((rows) => {
      if (!live || seq !== docsSeq.current) return;
      setDocs(rows ?? []);
      setDocsLoaded(true);
    });
    return () => {
      live = false;
    };
  }, []);

  const [adding, setAdding] = useState(false);
  const openAdd = useCallback(() => setAdding(true), []);
  // Ask about this document: the Library opens "/" with the document in the history entry's state, so the
  // question asked there is limited to it. Any other visit to "/" asks across every document.
  const scopeId = path === "/" ? (window.history.state as { scope?: unknown } | null)?.scope : undefined;
  const scope = (typeof scopeId === "string" && docs.find((d) => d.id === scopeId && d.status === "ready")) || null;

  // While a document is being read, the list is read again every 2 seconds on any page, so the Library, the
  // Add documents sheet, the sidebar and the starters follow it; polling stops once nothing is being read.
  const onLibrary = path === "/library" || path === "/library/";
  const polling = docs.some(isReading);
  useEffect(() => {
    if (!polling) return;
    const timer = setInterval(() => void refreshDocs(), POLL_MS);
    return () => clearInterval(timer);
  }, [polling, refreshDocs]);

  const match = CHAT_PATH.exec(path);
  const routeId = match ? match[1]!.toLowerCase() : null;
  const { conversationId, turns, reset, load } = chat;
  const [opened, setOpened] = useState<{ id: string; state: Opened } | null>(null);
  const loading = useRef<AbortController | null>(null);
  // Back or forward to another page, or to another conversation: the thread starts empty and, for a saved
  // conversation, fills from GET /api/conversations/{id}. The conversation being answered right now (a new
  // chat that just moved from "/" to its own address) is already current, so it is never fetched.
  useEffect(() => {
    if (routeId !== null && conversationId !== routeId) {
      reset(routeId);
      loading.current?.abort();
      const abort = new AbortController();
      loading.current = abort;
      void loadConversation(routeId, abort.signal).then((result) => {
        if (abort.signal.aborted) return;
        if (result.status === "ok") load(routeId, result.turns);
        setOpened({ id: routeId, state: result.status === "ok" ? "ready" : result.status });
      });
    } else if (path === "/" && conversationId !== null) {
      reset(null);
    }
  }, [path, routeId, conversationId, reset, load]);

  useEffect(() => () => loading.current?.abort(), []);

  const nav = useMemo<Nav>(
    () => ({ push, recent, activeId: routeId, refreshRecent, openAdd, refreshDocs }),
    [push, recent, routeId, refreshRecent, openAdd, refreshDocs],
  );

  const left = me.questions_left_today ?? null;
  const limit = me.daily_question_limit ?? null;

  const notFound = (
    <Shell me={me} docs={docs} left={left} title="Page not found">
      <NotFound text="The link may be old. Go back to your questions." action="Back to Cradle" />
    </Shell>
  );
  let page;
  const state = routeId !== null && opened?.id === routeId ? opened.state : null;
  if (routeId !== null && state === "missing") {
    page = notFound;
  } else if (routeId !== null && state === "failed") {
    page = <ServerError title="Cradle could not load" />;
  } else if (routeId !== null || (path === "/" && turns.length > 0)) {
    // Loading: this address's saved conversation has been asked for and has not arrived (a new chat that
    // moved here from "/" was never fetched, so it is not loading).
    const loadingSaved = routeId !== null && opened?.id !== routeId && !(liveId === routeId && turns.length > 0);
    page = <ChatPage me={me} docs={docs} docsLoaded={docsLoaded} left={left} chat={chat} loading={loadingSaved} />;
  } else if (path === "/") {
    page = (
      <Shell me={me} docs={docs} left={left} title="New question" page="home">
        <NewQuestion
          docs={docs}
          docsLoaded={docsLoaded}
          left={left}
          limit={limit}
          scope={scope}
          onAsk={(question) => chat.ask(question, scope ? [scope.id] : undefined)}
          busy={chat.running}
        />
      </Shell>
    );
  } else if (path === "/history" || path === "/history/") {
    page = (
      <Shell me={me} docs={docs} left={left} title="History" page="history">
        <History
          ready={docsLoaded ? docs.filter((d) => d.status === "ready").length : null}
          onDeleted={(which) => {
            // A deleted conversation still open in the thread would come back stale on its next visit.
            if (which === "all" || which === chat.conversationId) reset(null);
            refreshRecent();
          }}
        />
      </Shell>
    );
  } else if (onLibrary) {
    page = (
      <Shell me={me} docs={docs} left={left} title="Library" page="library">
        <Library
          docs={docs}
          docsLoaded={docsLoaded}
          onAskAbout={(doc) => {
            reset(null);
            push("/", { scope: doc.id });
          }}
        />
      </Shell>
    );
  } else if (path === "/search" || path === "/search/") {
    page = (
      <Shell me={me} docs={docs} left={left} title="Search" page="search">
        <Search
          docs={docs}
          docsLoaded={docsLoaded}
          onAsk={(question, documentIds) => {
            // Reset first, so the route change to "/" does not stop the question just asked.
            reset(null);
            push("/");
            chat.ask(question, documentIds);
          }}
          onClose={() => {
            if ((window.history.state as { back?: boolean } | null)?.back) window.history.back();
            else push("/");
          }}
        />
      </Shell>
    );
  } else {
    page = notFound;
  }
  return (
    <NavContext.Provider value={nav}>
      {page}
      <AddSheet open={adding} onClose={() => setAdding(false)} docs={docs} refreshDocs={refreshDocs} rules={uploadRules(me)} />
    </NavContext.Provider>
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
