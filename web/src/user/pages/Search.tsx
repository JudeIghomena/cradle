// Search page body: exact port of the .pagebody .sheet of design/mockups/search.html. Open page shows the
// approved page viewer (chat.html dialog#viewer); no results and failures use the approved app state cards
// of design/mockups/design-system.html. Every stored text renders as a React text node.
import { Fragment, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import "../../shared/styles/states.css";
import { Icon, PageSvg } from "../../shared/ui/primitives";
import { plural, splitSentences } from "../chat/answer";
import { bandOf } from "../chat/Thread";
import type { Doc, Passage } from "../chat/types";
import { Viewer } from "../chat/Viewer";
import {
  type ConversationItem,
  type SearchKind,
  type SearchResult,
  dayLabel,
  marked,
  recentSearches,
  rememberSearch,
  search,
} from "../history";
import { toneOf } from "../library";
import { inApp, isMac, NavContext } from "../nav";
import { DocumentsChip } from "./NewQuestion";

const KINDS: { id: SearchKind; label: string }[] = [
  { id: "all", label: "Everything" },
  { id: "passages", label: "Passages" },
  { id: "conversations", label: "Conversations" },
];

const DEBOUNCE_MS = 250;
const MIN = 2;
const MAX = 200;

type Props = {
  docs: readonly Doc[];
  /** False while GET /api/documents is still loading: no count is shown yet. */
  docsLoaded: boolean;
  /** Asks the query as a new question within one document. */
  onAsk: (question: string, documentIds: string[]) => void;
  /** Esc: back to where the person came from. */
  onClose: () => void;
};

type Row = { kind: "passage"; passage: Passage } | { kind: "conversation"; conversation: ConversationItem };

function Marked({ text, q }: { text: string; q: string }) {
  return (
    <>
      {marked(text, q).map((piece, i) => (piece.mark ? <mark key={i}>{piece.text}</mark> : <Fragment key={i}>{piece.text}</Fragment>))}
    </>
  );
}

/** The sentence of the excerpt that matches the query, else its first sentence. */
export function snippet(passage: Passage, q: string): string {
  const text = (passage.excerpt || passage.text || "").replace(/\s+/g, " ").trim();
  const sentences = splitSentences(text).map((s) => s.trim()).filter(Boolean);
  const hit = sentences.find((s) => marked(s, q).some((p) => p.mark));
  return hit ?? sentences[0] ?? "";
}

function Badge({ outcome }: { outcome: ConversationItem["outcome"] }) {
  if (outcome === "cited") return <span className="status ok">Cited</span>;
  if (outcome === "refused") return <span className="status off">Not in documents</span>;
  return null;
}

type Failure = "busy" | "failed" | null;

export function Search({ docs, docsLoaded, onAsk, onClose }: Props) {
  const { push } = useContext(NavContext);
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  const [kind, setKind] = useState<SearchKind>("all");
  const [stored, setResult] = useState<{ q: string; kind: SearchKind; data: SearchResult } | null>(null);
  const [failed, setFailure] = useState<{ q: string; kind: SearchKind; failure: Failure } | null>(null);
  const [sel, setSel] = useState(0);
  const [recent, setRecent] = useState<string[]>(recentSearches);
  const [open, setOpen] = useState<Passage | null>(null);
  const viewer = useRef<HTMLDialogElement>(null);
  const seg = useRef<HTMLDivElement>(null);
  const thumb = useRef<HTMLSpanElement>(null);
  const mod = isMac() ? "Cmd" : "Ctrl";

  useEffect(() => {
    const timer = setTimeout(() => setQ(text.trim().slice(0, MAX)), DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text]);

  // Under two characters nothing is searched; the last results of this tab stay until new ones arrive.
  // A result for another query or another tab is not shown as this one's (no "Nothing matches" flash).
  const result = q.length >= MIN && stored && stored.kind === kind ? stored : null;
  const failure = failed && failed.q === q && failed.kind === kind ? failed.failure : null;
  useEffect(() => {
    if (q.length < MIN) return;
    const abort = new AbortController();
    search(q, kind, abort.signal).then(
      (data) => {
        setResult({ q, kind, data });
        setFailure(null);
        setSel(0);
      },
      (error: unknown) => {
        if (abort.signal.aborted) return;
        setResult(null);
        setFailure({ q, kind, failure: error instanceof Error && error.message === "search 429" ? "busy" : "failed" });
      },
    );
    return () => abort.abort();
  }, [q, kind]);

  // Segmented control: slide the thumb under the pressed button (same maths as the mockup's ui.js).
  useLayoutEffect(() => {
    const place = () => {
      const button = seg.current?.querySelectorAll<HTMLButtonElement>("button")[KINDS.findIndex((k) => k.id === kind)];
      if (!button || !thumb.current) return;
      thumb.current.style.width = `${button.offsetWidth}px`;
      thumb.current.style.transform = `translateX(${button.offsetLeft - 3}px)`;
    };
    place();
    let live = true;
    void document.fonts?.ready.then(() => live && place()); // jsdom has no FontFaceSet
    window.addEventListener("resize", place);
    return () => {
      live = false;
      window.removeEventListener("resize", place);
    };
  }, [kind]);

  const shown = result?.q ?? "";
  const passages = useMemo(() => (kind !== "conversations" ? (result?.data.passages ?? []) : []), [kind, result]);
  const conversations = useMemo(() => (kind !== "passages" ? (result?.data.conversations ?? []) : []), [kind, result]);
  const rows: Row[] = useMemo(
    () => [...passages.map((p): Row => ({ kind: "passage", passage: p })), ...conversations.map((c): Row => ({ kind: "conversation", conversation: c }))],
    [passages, conversations],
  );
  const current = Math.min(sel, Math.max(0, rows.length - 1));
  const documents = new Set(passages.map((p) => p.document_id)).size;

  useEffect(() => {
    const dialog = viewer.current;
    if (!open || !dialog) return;
    if (!dialog.open) dialog.showModal();
    // Esc or a backdrop click closes the dialog itself; the next Open page must open it again.
    const closed = () => setOpen(null);
    dialog.addEventListener("close", closed);
    return () => dialog.removeEventListener("close", closed);
  }, [open]);

  const keep = useCallback(() => setRecent(rememberSearch(shown)), [shown]);

  const openRow = useCallback(
    (row: Row) => {
      keep();
      if (row.kind === "passage") setOpen(row.passage);
      else push(`/c/${row.conversation.id}`);
    },
    [keep, push],
  );

  const askRow = useCallback(
    (row: Row) => {
      if (row.kind !== "passage") return openRow(row);
      keep();
      onAsk(shown, [row.passage.document_id]);
    },
    [keep, onAsk, openRow, shown],
  );

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (viewer.current?.open) return; // the dialog handles its own Esc
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (!rows.length) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        setSel(Math.max(0, Math.min(rows.length - 1, current + (event.key === "ArrowDown" ? 1 : -1))));
      } else if (event.key === "Enter") {
        const target = event.target as HTMLElement | null;
        if (target && target !== document.body && target.tagName !== "INPUT") return; // a focused button keeps its own Enter
        event.preventDefault();
        const row = rows[current]!;
        if (event.metaKey || event.ctrlKey) askRow(row);
        else openRow(row);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [rows, current, onClose, openRow, askRow]);

  useEffect(() => {
    document.querySelectorAll(".page-search .res")[current]?.scrollIntoView?.({ block: "nearest" });
  }, [current]);

  const ready = docs.filter((d) => d.status === "ready").length;
  const total = passages.length + conversations.length;
  const openIndex = open ? passages.findIndex((p) => p === open) : -1;

  return (
    <div className="wrap">
      <div className="sheet">
        <div className="bigsearch">
          <Icon name="search" size={20} />
          <input
            type="search"
            value={text}
            maxLength={MAX}
            onChange={(e) => setText(e.target.value)}
            aria-label="Search documents and conversations"
            autoFocus
          />
          {result && <span className="count">{plural(total, "result")}</span>}
        </div>
        <div className="scope">
          <div className="segmented" role="group" aria-label="Search in" ref={seg}>
            <span className="thumb" ref={thumb}></span>
            {KINDS.map((k) => (
              <button key={k.id} type="button" aria-pressed={kind === k.id} onClick={() => setKind(k.id)}>
                {k.label}
              </button>
            ))}
          </div>
          {docsLoaded && <DocumentsChip count={ready} />}
          <span className="small">Matches by meaning and by exact words</span>
        </div>

        {failure && (
          <div className="state-page">
            <div className="card state">
              <span className="ico ink">
                <Icon name={failure === "busy" ? "clock" : "refresh-cw"} size={22} />
              </span>
              <span className="tag">{failure === "busy" ? "Too many searches" : "Server error"}</span>
              <div className="h3">Search could not finish</div>
              <p>{failure === "busy" ? "Too many searches in a minute. Wait a moment, then search again." : "Something failed on our side. Try again in a moment."}</p>
            </div>
          </div>
        )}

        {result && total === 0 && (
          <div className="state-page">
            <div className="card state">
              <span className="ico ink">
                <Icon name="search-x" size={22} />
              </span>
              <span className="tag">No search results</span>
              <div className="h3">Nothing matches "{shown}"</div>
              <p>Check the spelling, or try other words.</p>
            </div>
          </div>
        )}

        {passages.length > 0 && (
          <>
            <div className="rgroup">
              <h2 className="h3">Passages</h2>
              <span>
                {passages.length} in {plural(documents, "document")}
              </span>
            </div>
            <div className="card results">
              {passages.map((p, i) => {
                const on = i === current;
                const row: Row = { kind: "passage", passage: p };
                return (
                  <div key={`${p.document_id}:${p.number}`} className={on ? "res sel" : "res"} onClick={() => setSel(i)}>
                    <span className="thumb">
                      <PageSvg hl={bandOf(p)} tone={toneOf(p.document_id, docs)} />
                    </span>
                    <div>
                      <div className="where">
                        <b>{p.document_title}</b>, {p.section}
                        {p.page_start !== null ? `, page ${p.page_start}` : ""}
                      </div>
                      <p>
                        <Marked text={snippet(p, shown)} q={shown} />
                      </p>
                    </div>
                    <div className="acts">
                      <button className="btn btn-secondary btn-sm" type="button" onClick={() => openRow(row)}>
                        <Icon name="book-open" size={14} />
                        Open page
                      </button>
                      {on && (
                        <button className="btn btn-primary btn-sm" type="button" onClick={() => askRow(row)}>
                          <Icon name="message-square" size={14} />
                          Ask
                        </button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        )}

        {conversations.length > 0 && (
          <>
            <div className="rgroup">
              <h2 className="h3">Conversations</h2>
              <span>{conversations.length}</span>
            </div>
            <div className="card results">
              {conversations.map((c, i) => {
                const on = passages.length + i === current;
                return (
                  <a
                    key={c.id}
                    className={on ? "res conv-r sel" : "res conv-r"}
                    href={`/c/${c.id}`}
                    style={{ textDecoration: "none", color: "inherit" }}
                    onClick={(e) => {
                      keep();
                      inApp(e, push, `/c/${c.id}`);
                    }}
                  >
                    <span className="ic">
                      <Icon name="message-square" size={18} />
                    </span>
                    <div>
                      <div className="where">
                        {dayLabel(c.last_at)}, {plural(c.questions, "question")}
                      </div>
                      <p>
                        <b style={{ color: "var(--ink)" }}>
                          <Marked text={c.title} q={shown} />
                        </b>
                      </p>
                    </div>
                    <Badge outcome={c.outcome} />
                  </a>
                );
              })}
            </div>
          </>
        )}

        {recent.length > 0 && (
          <>
            <div className="rgroup">
              <h2 className="h3">Recent searches</h2>
            </div>
            <div className="recent-q">
              {recent.map((r) => (
                <button key={r} className="chip" type="button" onClick={() => setText(r)}>
                  <Icon name="history" size={14} />
                  {r}
                </button>
              ))}
            </div>
          </>
        )}
        <div className="keys">
          <span>
            <kbd>↑</kbd>
            <kbd>↓</kbd>Move
          </span>
          <span>
            <kbd>Enter</kbd>Open
          </span>
          <span>
            <kbd>{mod}</kbd>
            <kbd>Enter</kbd>Ask about it
          </span>
          <span>
            <kbd>Esc</kbd>Close
          </span>
        </div>
      </div>

      {open && (
        <Viewer
          passage={open}
          docs={docs}
          answer={[]}
          prev={openIndex > 0 ? passages[openIndex - 1] : undefined}
          next={openIndex >= 0 && openIndex < passages.length - 1 ? passages[openIndex + 1] : undefined}
          onSelect={setOpen}
          dialog={viewer}
          onClose={() => viewer.current?.close()}
        />
      )}
    </div>
  );
}
