// Library page body: exact port of the .pagebody .wrap of design/mockups/library.html, with its document
// sheet (#doc) and remove dialog (#remove). The empty library and no match states use the approved app state
// cards of design/mockups/design-system.html. Titles and file names render only as React text.
import { useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import "../../shared/styles/states.css";
import { Icon, PageSvg, Panda } from "../../shared/ui/primitives";
import { plural } from "../chat/answer";
import type { Doc } from "../chat/types";
import {
  type Catalogue,
  type CatalogueItem,
  type DocDetail,
  addFromCatalogue,
  addedLabel,
  catalogueTone,
  isReading,
  kindLabel,
  loadCatalogue,
  loadDocument,
  longDate,
  removeDocument,
  shortName,
  timeLeft,
  toneOf,
} from "../library";
import { NavContext } from "../nav";

/** How long the catalogue search waits after the last key before it asks. */
const CATALOGUE_DEBOUNCE_MS = 250;

/** The catalogue as shown: the search it answers, and the labels loaded so far. */
type CatalogueView = Catalogue & { q: string };

type Filter = "all" | "ready" | "reading" | "failed";

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "ready", label: "Ready" },
  { id: "reading", label: "Reading" },
  { id: "failed", label: "Needs attention" },
];

const inFilter = (doc: Doc, filter: Filter) =>
  filter === "all" || (filter === "ready" ? doc.status === "ready" : filter === "reading" ? isReading(doc) : doc.status === "failed");

type Props = {
  docs: readonly Doc[];
  /** False while GET /api/documents is still loading: no counts are shown yet. */
  docsLoaded: boolean;
  /** Ask about this document: a new question limited to it. */
  onAskAbout: (doc: Doc) => void;
};

function readyLine(doc: Doc): string {
  const parts = [kindLabel(doc)];
  if (doc.page_count !== null) parts.push(plural(doc.page_count, "page"));
  if (doc.section_count != null) parts.push(plural(doc.section_count, "section"));
  return parts.join(", ");
}

function citedLine(n: number): string {
  return n === 1 ? "Cited once" : `Cited ${n.toLocaleString("en-US")} times`;
}

function DocCard({ doc, tone, hl, onOpen }: { doc: Doc; tone: string | undefined; hl?: number; onOpen: () => void }) {
  const reading = isReading(doc);
  const failed = doc.status === "failed";
  const p = doc.progress;
  let status;
  let line;
  let foot;
  if (reading) {
    // A text file has no pages (page_count null): "Reading", a bar that only shows work is going on, no time.
    const paged = p !== null && p !== undefined && p.page_count !== null;
    const style = !p ? { width: "0%" } : paged && p.page_count! > 0 ? { width: `${Math.round((p.pages_done / p.page_count!) * 100)}%` } : undefined;
    status = <span className="status warn">Reading</span>;
    line = (
      <>
        <small>{!p ? "Waiting to be read" : paged ? `Reading page ${p.pages_done} of ${p.page_count}` : "Reading"}</small>
        <div className="progress">
          <i style={style}></i>
        </div>
      </>
    );
    foot =
      p && !paged ? null : (
        <>
          <Icon name="clock" size={14} />
          {p?.seconds_left != null ? timeLeft(p.seconds_left) : "Working out the time left"}
        </>
      );
  } else if (failed) {
    status = <span className="status risk">Could not read</span>;
    line = <small>{doc.error || "Cradle could not read this file. Add it again, or try another copy."}</small>;
    foot = (
      <>
        <Icon name="triangle-alert" size={14} />
        {addedLabel(doc.created_at)}
      </>
    );
  } else {
    status = <span className="status ok">Ready</span>;
    line = <small>{readyLine(doc)}</small>;
    foot = (
      <>
        <Icon name="message-square" size={14} />
        {citedLine(doc.times_cited ?? 0)}
      </>
    );
  }
  return (
    <button className={failed ? "card doc lift failed" : "card doc lift"} type="button" onClick={onOpen}>
      <div className="cover">
        {status}
        <span className="thumb">
          <PageSvg hl={hl} tone={tone} />
        </span>
      </div>
      <div className="meta">
        <b>{doc.title}</b>
        {line}
      </div>
      <div className="foot">
        {foot}
        <span className="btn btn-ghost btn-icon btn-sm" aria-hidden="true">
          <Icon name="more-horizontal" size={16} />
        </span>
      </div>
    </button>
  );
}

export function Library({ docs, docsLoaded, onAskAbout }: Props) {
  const { openAdd, refreshDocs } = useContext(NavContext);
  const [text, setText] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [catalogue, setCatalogue] = useState<CatalogueView | null>(null);
  const [catText, setCatText] = useState("");
  const [catQ, setCatQ] = useState("");
  const [loadingMore, setLoadingMore] = useState(false);
  const catRequest = useRef<AbortController | null>(null);
  const [adding, setAdding] = useState<Record<string, boolean>>({});
  const [addError, setAddError] = useState<Record<string, string>>({});
  // The document sheet and the remove dialog.
  const sheet = useRef<HTMLDialogElement>(null);
  const confirm = useRef<HTMLDialogElement>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [detail, setDetail] = useState<DocDetail | null>(null);
  const [removing, setRemoving] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const detailRequest = useRef<AbortController | null>(null);

  // One catalogue request at a time: a newer search or page replaces an older one still on its way.
  const fetchCatalogue = useCallback((q: string, offset: number) => {
    catRequest.current?.abort();
    const abort = new AbortController();
    catRequest.current = abort;
    void loadCatalogue({ q, offset }, abort.signal).then((page) => {
      if (abort.signal.aborted) return;
      setLoadingMore(false);
      if (!page) return;
      setCatalogue((cur) => {
        if (offset === 0 || !cur || cur.q !== q) return { q, rows: page.rows, total: page.total };
        const seen = new Set(cur.rows.map((r) => r.id));
        return { q, rows: [...cur.rows, ...page.rows.filter((r) => !seen.has(r.id))], total: page.total };
      });
    });
  }, []);
  useEffect(() => {
    const timer = setTimeout(() => setCatQ(catText.trim()), CATALOGUE_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [catText]);
  useEffect(() => fetchCatalogue(catQ, 0), [catQ, fetchCatalogue]);
  const refreshCatalogue = () => fetchCatalogue(catQ, 0);
  useEffect(
    () => () => {
      detailRequest.current?.abort();
      catRequest.current?.abort();
    },
    [],
  );

  const counts = useMemo(() => {
    const c: Record<Filter, number> = { all: docs.length, ready: 0, reading: 0, failed: 0 };
    for (const d of docs) {
      if (d.status === "ready") c.ready++;
      else if (isReading(d)) c.reading++;
      else if (d.status === "failed") c.failed++;
    }
    return c;
  }, [docs]);

  const q = text.trim().toLowerCase();
  const shown = docs.filter((d) => inFilter(d, filter) && (!q || d.title.toLowerCase().includes(q)));
  // The header counts what Cradle can answer from now or soon: every document that is not failed.
  const usable = docs.filter((d) => d.status !== "failed");
  const pages = usable.reduce((sum, d) => sum + (d.page_count ?? 0), 0);

  // The open document as the list shows it now (it may finish reading while the sheet is open).
  const open = openId ? (docs.find((d) => d.id === openId) ?? null) : null;
  const shownDetail = detail && detail.id === openId ? detail : null;

  const fetchDetail = useCallback((id: string) => {
    detailRequest.current?.abort();
    const abort = new AbortController();
    detailRequest.current = abort;
    void loadDocument(id, abort.signal).then((d) => {
      if (!abort.signal.aborted && d) setDetail(d);
    });
  }, []);

  const openDoc = (doc: Doc) => {
    setOpenId(doc.id);
    setDetail(null);
    fetchDetail(doc.id);
    sheet.current?.showModal();
  };

  // Sections arrive once a document is ready: fetch again when the open one finishes reading.
  const openStatus = open?.status;
  useEffect(() => {
    if (openId && openStatus === "ready" && detail?.id === openId && detail.sections === null) fetchDetail(openId);
  }, [openId, openStatus, detail, fetchDetail]);

  const add = async (item: CatalogueItem) => {
    setAdding((a) => ({ ...a, [item.id]: true }));
    setAddError((e) => {
      const rest = { ...e };
      delete rest[item.id];
      return rest;
    });
    const result = await addFromCatalogue(item.id);
    if (result.ok) {
      // The added label leaves the catalogue here at once, so the pages already shown stay in place.
      setCatalogue((cur) => (cur ? { ...cur, rows: cur.rows.filter((r) => r.id !== item.id), total: Math.max(0, cur.total - 1) } : cur));
      await refreshDocs();
    } else {
      setAddError((e) => ({ ...e, [item.id]: result.error }));
    }
    setAdding((a) => ({ ...a, [item.id]: false }));
  };

  const confirmRemove = async () => {
    if (!open) return;
    setRemoving(true);
    setRemoveError(null);
    const result = await removeDocument(open.id);
    setRemoving(false);
    if (!result.ok) {
      setRemoveError(result.error);
      return;
    }
    confirm.current?.close();
    sheet.current?.close();
    setOpenId(null);
    await refreshDocs();
    refreshCatalogue();
  };

  const label = open?.kind === "label";
  const sections = shownDetail?.section_count ?? open?.section_count ?? null;
  const cited = shownDetail?.times_cited ?? open?.times_cited ?? 0;

  return (
    <div className="wrap">
      <div className="head">
        <div>
          <h1 className="h2">Library</h1>
          <p>
            {docsLoaded ? `${plural(usable.length, "document")}, ${plural(pages, "page")}. ` : ""}
            Cradle answers only from what is here.
          </p>
        </div>
        <div className="actions">
          <button className="btn btn-primary" type="button" onClick={openAdd}>
            <Icon name="upload" size={16} />
            Add documents
          </button>
        </div>
      </div>

      {docsLoaded && docs.length > 0 && (
        <div className="tools">
          <label className="search">
            <span className="sr-only">Search documents</span>
            <Icon name="search" size={16} />
            <input className="field" type="search" placeholder="Search your documents" value={text} onChange={(e) => setText(e.target.value)} />
          </label>
          {FILTERS.map((f) => (
            <button
              key={f.id}
              className={filter === f.id ? "chip on" : "chip"}
              type="button"
              aria-pressed={filter === f.id}
              onClick={() => setFilter(f.id)}
            >
              {f.label} {counts[f.id]}
            </button>
          ))}
        </div>
      )}

      {docsLoaded && docs.length === 0 && (
        <div className="state-page">
          <div className="card state">
            <Panda mood="idle" size={54} />
            <span className="tag">Empty library, first visit</span>
            <div className="h3">Add your first document</div>
            <p>Drop a drug label or any PDF. Cradle reads it and every answer will cite its pages.</p>
            <div className="row">
              <button className="btn btn-primary btn-sm" type="button" onClick={openAdd}>
                <Icon name="upload" size={14} />
                Add documents
              </button>
            </div>
          </div>
        </div>
      )}

      {docsLoaded && docs.length > 0 && shown.length === 0 && (
        <div className="state-page">
          <div className="card state">
            <span className="ico ink">
              <Icon name="search-x" size={22} />
            </span>
            <span className="tag">No search results</span>
            <div className="h3">{q ? `Nothing matches "${text.trim()}"` : "Nothing matches this filter"}</div>
            <p>Check the spelling, or show all documents.</p>
            <div className="row">
              <button
                className="btn btn-secondary btn-sm"
                type="button"
                onClick={() => {
                  setText("");
                  setFilter("all");
                }}
              >
                Show all documents
              </button>
            </div>
          </div>
        </div>
      )}

      {shown.length > 0 && (
        <div className="lib">
          {shown.map((doc, i) => (
            // As in the mockup, only the first drawing has a highlighted line.
            <DocCard key={doc.id} doc={doc} tone={toneOf(doc.id, docs)} hl={i === 0 ? 1 : undefined} onOpen={() => openDoc(doc)} />
          ))}
        </div>
      )}

      {catalogue && (catalogue.rows.length > 0 || catalogue.q !== "") && (
        <>
          <div className="section-title">
            <h2 className="h3">Public FDA labels</h2>
            <p className="small">From DailyMed. Add one and it is ready in under a minute.</p>
          </div>
          <div className="tools">
            <label className="search">
              <span className="sr-only">Search FDA labels</span>
              <Icon name="search" size={16} />
              <input className="field" type="search" placeholder="Search FDA labels" maxLength={100} value={catText} onChange={(e) => setCatText(e.target.value)} />
            </label>
          </div>
          {catalogue.rows.length === 0 && <p className="small">No FDA labels match.</p>}
          {catalogue.rows.length > 0 && (
            <div className="samples">
              {catalogue.rows.map((item, i) => (
                <div className="card sample" key={item.id}>
                  <span className="thumb">
                    <PageSvg tone={catalogueTone(i)} />
                  </span>
                  <div>
                    <b>{item.title}</b>
                    {addError[item.id] ? (
                      <small role="alert" style={{ color: "var(--risk)" }}>
                        {addError[item.id]}
                      </small>
                    ) : (
                      item.page_count !== null && <small>{plural(item.page_count, "page")}</small>
                    )}
                  </div>
                  <button className="btn btn-secondary btn-sm" type="button" disabled={adding[item.id]} onClick={() => void add(item)}>
                    {adding[item.id] ? (
                      <>
                        <span className="spinner" style={{ width: 14, height: 14 }}></span>
                        Adding
                      </>
                    ) : (
                      <>
                        <Icon name="plus" size={14} />
                        Add
                      </>
                    )}
                  </button>
                </div>
              ))}
            </div>
          )}
          {catalogue.rows.length < catalogue.total && (
            <div style={{ display: "flex", justifyContent: "center", marginTop: 14 }}>
              <button
                className="btn btn-secondary btn-sm"
                type="button"
                disabled={loadingMore}
                onClick={() => {
                  setLoadingMore(true);
                  fetchCatalogue(catalogue.q, catalogue.rows.length);
                }}
              >
                Show more
              </button>
            </div>
          )}
        </>
      )}

      <dialog
        className="modal wide"
        id="doc"
        aria-labelledby="doc-t"
        ref={sheet}
        onClick={(e) => {
          if (e.target === e.currentTarget) sheet.current?.close();
        }}
      >
        {open && (
          <>
            <div className="modal-head">
              <span className="icon-badge">
                <Icon name="file-text" size={20} />
              </span>
              <div>
                <h2 className="h3" id="doc-t">
                  {open.title}
                </h2>
                <p>{open.created_at ? `${kindLabel(open)}, added ${longDate(open.created_at)}` : kindLabel(open)}</p>
              </div>
              <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Close" onClick={() => sheet.current?.close()}>
                <Icon name="x" size={18} />
              </button>
            </div>
            <div className="modal-body">
              <div className="docview">
                <span className="thumb big">
                  <PageSvg hl={2} tone={toneOf(open.id, docs)} />
                </span>
                <div>
                  <div className="stats3">
                    <div className="inset">
                      <b>{open.page_count ?? "-"}</b>
                      <span>Pages</span>
                    </div>
                    <div className="inset">
                      <b>{sections ?? "-"}</b>
                      <span>Sections</span>
                    </div>
                    <div className="inset">
                      <b>{cited}</b>
                      <span>Times cited</span>
                    </div>
                  </div>
                  <p className="small" style={{ margin: "0 0 6px", fontWeight: 600 }}>
                    Sections
                  </p>
                  {open.status === "failed" ? (
                    <p className="small" style={{ margin: 0 }}>
                      {open.error || "Cradle could not read this file. Add it again, or try another copy."}
                    </p>
                  ) : open.status !== "ready" ? (
                    <p className="small" style={{ margin: 0 }}>
                      Sections appear here when Cradle finishes reading.
                    </p>
                  ) : shownDetail?.sections ? (
                    shownDetail.sections.length > 0 ? (
                      <ul className="toc-list">
                        {shownDetail.sections.map((s, i) => (
                          <li key={`${i}-${s.label}`}>
                            {s.label}
                            <span>Page {s.page}</span>
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="small" style={{ margin: 0 }}>
                        No sections were found in this document.
                      </p>
                    )
                  ) : (
                    <span className="spinner" aria-label="Loading sections"></span>
                  )}
                </div>
              </div>
            </div>
            <div className="modal-foot">
              <button
                className="btn btn-ghost"
                type="button"
                onClick={() => {
                  setRemoveError(null);
                  confirm.current?.showModal();
                }}
              >
                <Icon name="trash-2" size={16} />
                Remove
              </button>
              <span style={{ flex: 1 }}></span>
              {open.status === "ready" && (
                <a
                  className="btn btn-primary"
                  href="/"
                  onClick={(event) => {
                    event.preventDefault();
                    sheet.current?.close();
                    onAskAbout(open);
                  }}
                >
                  <Icon name="message-square" size={16} />
                  Ask about this document
                </a>
              )}
            </div>
          </>
        )}
      </dialog>

      <dialog
        className="modal"
        id="remove"
        aria-labelledby="remove-t"
        ref={confirm}
        onClick={(e) => {
          if (e.target === e.currentTarget) confirm.current?.close();
        }}
      >
        {open && (
          <>
            <div className="modal-head">
              <span className="icon-badge risk">
                <Icon name="trash-2" size={20} />
              </span>
              <div>
                <h2 className="h3" id="remove-t">
                  Remove {shortName(open)}?
                </h2>
                <p>{label ? "It leaves your library. The public label stays in Cradle." : "This cannot be undone."}</p>
              </div>
              <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Close" onClick={() => confirm.current?.close()}>
                <Icon name="x" size={18} />
              </button>
            </div>
            <div className="modal-body">
              <ul className="consequences">
                <li>
                  <Icon name="file-text" size={16} />
                  {label
                    ? `The label${sections != null ? ` and its ${plural(sections, "section")}` : ""} leave your library. Cradle keeps the public copy.`
                    : `The file${sections != null ? ` and its ${plural(sections, "section")}` : ""} ${sections != null ? "are" : "is"} deleted from Cradle.`}
                </li>
                <li>
                  <Icon name="message-square" size={16} />
                  {`Past answers keep their text, but their citations to this ${label ? "label" : "document"} will no longer open.`}
                </li>
                <li>
                  <Icon name="upload" size={16} />
                  {label ? "You can add the label again at any time from Public FDA labels." : "You can add the document again at any time."}
                </li>
              </ul>
              {removeError && (
                <p className="small" role="alert" style={{ margin: "12px 0 0", color: "var(--risk)" }}>
                  {removeError}
                </p>
              )}
            </div>
            <div className="modal-foot">
              <button className="btn btn-ghost" type="button" onClick={() => confirm.current?.close()}>
                Cancel
              </button>
              <button className="btn btn-danger" type="button" disabled={removing} onClick={() => void confirmRemove()}>
                {label ? "Remove from library" : "Remove document"}
              </button>
            </div>
          </>
        )}
      </dialog>
    </div>
  );
}
