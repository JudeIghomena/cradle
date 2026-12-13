// History page body: exact port of the .pagebody .wrap of design/mockups/history.html, with its two
// dialogs (#del, #del-all). Empty, no match and failed lists use the approved app state cards of
// design/mockups/design-system.html. Every stored text renders as a React text node.
import { Fragment, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import "../../shared/styles/states.css";
import { Icon } from "../../shared/ui/primitives";
import { plural } from "../chat/answer";
import {
  type ConversationItem,
  type Filter,
  deleteAllConversations,
  deleteConversation,
  grouped,
  listConversations,
  whenLabel,
} from "../history";
import { inApp, NavContext } from "../nav";

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "cited", label: "With sources" },
  { id: "refused", label: "Not in documents" },
];

const DEBOUNCE_MS = 250;

type Props = {
  /** Ready documents, for the "All N documents" tag; null while the list is loading. */
  ready: number | null;
  /** After one conversation (its id) or all of them ("all") were deleted. */
  onDeleted: (which: string) => void;
};

type List = { items: ConversationItem[]; next: string | null; total: number };
type Request = { q: string; filter: Filter; attempt: number };

function Badge({ outcome }: { outcome: ConversationItem["outcome"] }) {
  if (outcome === "cited") return <span className="status ok">Cited</span>;
  if (outcome === "refused") return <span className="status off">Not in documents</span>;
  return null;
}

export function History({ ready, onDeleted }: Props) {
  const { push } = useContext(NavContext);
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [list, setList] = useState<List | null>(null);
  // The request whose list failed to load, so a new search or filter clears the error by itself.
  const [failedFor, setFailedFor] = useState<Request | null>(null);
  const [more, setMore] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [target, setTarget] = useState<ConversationItem | null>(null);
  const [busy, setBusy] = useState(false);
  const del = useRef<HTMLDialogElement>(null);
  const delAll = useRef<HTMLDialogElement>(null);
  // The list request being shown; a page of older conversations is kept only if it still belongs to it.
  const shown = useRef<Request | null>(null);
  const paging = useRef<AbortController | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => setQ(text.trim()), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text]);

  const request = useMemo<Request>(() => ({ q, filter, attempt }), [q, filter, attempt]);
  const failed = failedFor === request;
  useEffect(() => {
    const abort = new AbortController();
    shown.current = request;
    // A page of older conversations still loading belongs to the previous list: drop it.
    paging.current?.abort();
    listConversations({ q: request.q, filter: request.filter }, abort.signal).then(
      (page) => setList({ items: page.items, next: page.next_cursor, total: page.total_30_days }),
      () => {
        if (!abort.signal.aborted) setFailedFor(request);
      },
    );
    return () => abort.abort();
  }, [request]);

  useEffect(() => () => paging.current?.abort(), []);

  const older = useCallback(() => {
    if (!list?.next || more) return;
    const owner = request;
    const abort = new AbortController();
    paging.current = abort;
    setMore(true);
    listConversations({ q: owner.q, filter: owner.filter, before: list.next }, abort.signal)
      .then(
        (page) => {
          if (abort.signal.aborted || shown.current !== owner) return;
          setList((cur) => (cur ? { items: [...cur.items, ...page.items], next: page.next_cursor, total: page.total_30_days } : cur));
        },
        () => undefined,
      )
      .finally(() => {
        if (paging.current === abort) {
          paging.current = null;
          setMore(false);
        }
      });
  }, [list, more, request]);

  const askDelete = (c: ConversationItem) => {
    setTarget(c);
    del.current?.showModal();
  };

  const confirmDelete = async () => {
    if (!target || busy) return;
    setBusy(true);
    const ok = await deleteConversation(target.id);
    setBusy(false);
    del.current?.close();
    if (!ok) return;
    setList((cur) => (cur ? { ...cur, items: cur.items.filter((c) => c.id !== target.id), total: Math.max(0, cur.total - 1) } : cur));
    onDeleted(target.id);
  };

  const confirmDeleteAll = async () => {
    if (busy) return;
    setBusy(true);
    const ok = await deleteAllConversations();
    setBusy(false);
    delAll.current?.close();
    if (!ok) return;
    setList({ items: [], next: null, total: 0 });
    onDeleted("all");
  };

  const total = list?.total ?? 0;
  const searching = q !== "" || filter !== "all";

  return (
    <div className="wrap">
      <div className="head">
        <div>
          <h1 className="h2">History</h1>
          {list && <p>{plural(total, "conversation")} in the last 30 days.</p>}
        </div>
        <div className="actions">
          <button className="btn btn-ghost" type="button" style={{ color: "var(--risk)" }} disabled={!list || total === 0} onClick={() => delAll.current?.showModal()}>
            <Icon name="trash-2" size={16} />
            Delete all
          </button>
        </div>
      </div>
      <div className="tools">
        <label className="search">
          <span className="sr-only">Search conversations</span>
          <Icon name="search" size={16} />
          <input className="field" type="search" placeholder="Search your conversations" value={text} onChange={(e) => setText(e.target.value)} />
        </label>
        {FILTERS.map((f) => (
          <button key={f.id} className={filter === f.id ? "chip on" : "chip"} type="button" aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>
            {f.label}
          </button>
        ))}
      </div>
      <div className="card inset keep" style={{ background: "var(--olive-50)", border: 0, boxShadow: "none" }}>
        <Icon name="clock" size={16} />
        Conversations are kept for 30 days, then deleted for good. Only you can see them.
      </div>

      {failed && (
        <div className="state-page">
          <div className="card state">
            <span className="ico ink">
              <Icon name="refresh-cw" size={22} />
            </span>
            <span className="tag">Server error</span>
            <div className="h3">History could not load</div>
            <p>Something failed on our side. Try again in a moment.</p>
            <div className="row">
              <button className="btn btn-secondary btn-sm" type="button" onClick={() => setAttempt((n) => n + 1)}>
                Try again
              </button>
            </div>
          </div>
        </div>
      )}

      {!failed && list && list.items.length === 0 && !searching && (
        <div className="state-page">
          <div className="card state">
            <span className="ico ink">
              <Icon name="history" size={22} />
            </span>
            <span className="tag">Empty history</span>
            <div className="h3">No conversations yet</div>
            <p>Your questions and answers will be kept here for 30 days.</p>
          </div>
        </div>
      )}

      {!failed && list && list.items.length === 0 && searching && (
        <div className="state-page">
          <div className="card state">
            <span className="ico ink">
              <Icon name="search-x" size={22} />
            </span>
            <span className="tag">No search results</span>
            <div className="h3">{q ? `Nothing matches "${q}"` : "Nothing matches this filter"}</div>
            <p>Check the spelling, or show all conversations.</p>
            <div className="row">
              <button
                className="btn btn-secondary btn-sm"
                type="button"
                onClick={() => {
                  setText("");
                  setQ("");
                  setFilter("all");
                }}
              >
                Show all conversations
              </button>
            </div>
          </div>
        </div>
      )}

      {!failed &&
        list &&
        grouped(list.items).map(({ group, items }) => (
          <Fragment key={group}>
            <div className="day">{group}</div>
            <div className="card convs">
              {items.map((c) => (
                <a key={c.id} className="conv" href={`/c/${c.id}`} onClick={(e) => inApp(e, push, `/c/${c.id}`)}>
                  <b>{c.title}</b>
                  <div className="side-meta">
                    <Badge outcome={c.outcome} />
                    <span>{whenLabel(c.last_at)}</span>
                    <span>{plural(c.questions, "question")}</span>
                    <span
                      className="btn btn-ghost btn-icon btn-sm del"
                      role="button"
                      tabIndex={0}
                      aria-label="Delete conversation"
                      onClick={(e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        askDelete(c);
                      }}
                      onKeyDown={(e) => {
                        if (e.key !== "Enter" && e.key !== " ") return;
                        e.preventDefault();
                        e.stopPropagation();
                        askDelete(c);
                      }}
                    >
                      <Icon name="trash-2" size={16} />
                    </span>
                  </div>
                  <p>{c.first_question}</p>
                  <div className="tags">
                    {c.documents.length > 0
                      ? c.documents.map((title) => (
                          <span key={title} className="pill">
                            <Icon name="file-text" size={12} />
                            {title}
                          </span>
                        ))
                      : ready !== null && (
                          <span className="pill">
                            <Icon name="file-text" size={12} />
                            All {plural(ready, "document")}
                          </span>
                        )}
                  </div>
                </a>
              ))}
            </div>
          </Fragment>
        ))}

      {!failed && list?.next && (
        <div className="older">
          <button className="btn btn-secondary" type="button" disabled={more} onClick={older}>
            <Icon name="history" size={16} />
            Show older conversations
          </button>
        </div>
      )}

      <dialog
        className="modal"
        id="del"
        aria-labelledby="del-t"
        ref={del}
        onClick={(e) => {
          if (e.target === e.currentTarget) del.current?.close();
        }}
      >
        <div className="modal-head">
          <span className="icon-badge risk">
            <Icon name="trash-2" size={20} />
          </span>
          <div>
            <h2 className="h3" id="del-t">
              Delete this conversation?
            </h2>
            <p>{target ? `${target.title}, ${plural(target.questions, "question")}` : ""}</p>
          </div>
          <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Close" onClick={() => del.current?.close()}>
            <Icon name="x" size={18} />
          </button>
        </div>
        <div className="modal-body">
          <p className="body" style={{ margin: 0 }}>
            It is removed from your history right away and cannot be brought back.
          </p>
        </div>
        <div className="modal-foot">
          <button className="btn btn-ghost" type="button" onClick={() => del.current?.close()}>
            Cancel
          </button>
          <button className="btn btn-danger" type="button" disabled={busy} onClick={() => void confirmDelete()}>
            Delete conversation
          </button>
        </div>
      </dialog>

      <dialog
        className="modal"
        id="del-all"
        aria-labelledby="del-all-t"
        ref={delAll}
        onClick={(e) => {
          if (e.target === e.currentTarget) delAll.current?.close();
        }}
      >
        <div className="modal-head">
          <span className="icon-badge risk">
            <Icon name="trash-2" size={20} />
          </span>
          <div>
            <h2 className="h3" id="del-all-t">
              Delete all {plural(total, "conversation")}?
            </h2>
            <p>Your documents stay. Only conversations are deleted.</p>
          </div>
          <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Close" onClick={() => delAll.current?.close()}>
            <Icon name="x" size={18} />
          </button>
        </div>
        <div className="modal-body">
          <p className="body" style={{ margin: 0 }}>
            Every question and answer in your history is removed for good. This cannot be undone.
          </p>
        </div>
        <div className="modal-foot">
          <button className="btn btn-ghost" type="button" onClick={() => delAll.current?.close()}>
            Cancel
          </button>
          <button className="btn btn-danger" type="button" disabled={busy} onClick={() => void confirmDeleteAll()}>
            Delete all conversations
          </button>
        </div>
      </dialog>
    </div>
  );
}
