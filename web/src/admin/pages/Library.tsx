// Netops library: exact port of design/mockups/netops-library.html: the library numbers, the document
// table with search, filters and pages, the search index panel, and the Add a shared label and Rebuild
// index dialogs. Titles, names and error messages are user supplied and render as React text only.
import { type DragEvent, type RefObject, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { Me } from "../../shared/session";
import { Icon, PageSvg, useBodyClass } from "../../shared/ui/primitives";
import {
  type Library as LibraryData,
  type LibraryFilter,
  type LibraryRow,
  type SearchIndex,
  type SkipReason,
  BULK_MAX,
  addDailyMed,
  addDailyMedBulk,
  deleteDocument,
  loadIndex,
  loadLibrary,
  rebuildIndex,
  renameDocument,
  reprocessDocument,
  setIdLines,
  setIdOf,
  uploadSharedPdf,
} from "../api";
import { ago, clock, duration, embedderName, fmt, longDate, money, shortDate, storage } from "../format";
import { NavContext } from "../nav";
import Shell from "../Shell";
import { useLoad } from "../useLoad";
import { FormError, LoadError, type MenuItem, Modal, Pager, RowMenu, toneAt } from "../ui";

export const PAGE_SIZE = 20;
const DEBOUNCE_MS = 250;
/** How often the index panel asks for progress while a rebuild runs. */
export const POLL_MS = 2000;
/** How often the document list is read again while any document is still being read. */
export const LIST_POLL_MS = 3000;

const FILTERS: { id: LibraryFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "shared", label: "Shared" },
  { id: "people", label: "Added by people" },
  { id: "failed", label: "Could not read" },
];

/** "15:40" today, "Dec 14 at 15:40" on another day. */
const laterTime = (iso: string) => (today(iso) ? clock(iso) : `${shortDate(iso)} at ${clock(iso)}`);

const today = (iso: string | null) => !!iso && new Date(iso).toDateString() === new Date().toDateString();

function StatusOf({ row }: { row: LibraryRow }) {
  if (row.status === "ready") return <span className="status ok">Ready</span>;
  if (row.status === "reading") return <span className="status warn">Reading</span>;
  return (
    <span className="status risk" title={row.error ?? undefined}>
      Could not read
    </span>
  );
}

type Query = { filter: LibraryFilter; q: string; offset: number; attempt: number };

const readLibrary = (q: Query, signal: AbortSignal) => loadLibrary({ filter: q.filter, q: q.q, limit: PAGE_SIZE, offset: q.offset }, signal);
type IndexView = SearchIndex & { coolLeftMs: number };
/** The cooldown left is measured when the answer arrives, never during render. */
const readIndex = async (_: unknown, signal: AbortSignal): Promise<IndexView> => {
  const index = await loadIndex(signal);
  const left = index.cooldownUntil ? new Date(index.cooldownUntil).getTime() - Date.now() : 0;
  return { ...index, coolLeftMs: Number.isFinite(left) ? left : 0 };
};

type AddProps = { dialog: RefObject<HTMLDialogElement | null>; onDone: () => void };

/** A text link inside a dialog. No mockup draws one, so it is plain text in the ink colour, underlined. */
const LINK_STYLE = { background: "none", border: 0, padding: 0, font: "inherit", fontSize: 13, fontWeight: 600, color: "var(--ink)", textDecoration: "underline", cursor: "pointer" } as const;

const SKIPPED: Record<SkipReason, string> = {
  invalid: "is not a valid set ID",
  duplicate: "is listed more than once",
  already_shared: "is already shared",
  other: "was not added",
};

type BulkView = { accepted: number; skipped: { setId: string; reason: SkipReason }[] };

/** "Adding 3 labels. They appear below as each one is read." */
export const addingSentence = (n: number) => `Adding ${n} ${n === 1 ? "label" : "labels"}. They appear below as each one is read.`;

/**
 * Add a shared label: a DailyMed set ID, or a label PDF dropped or chosen. A chosen file wins over the set ID.
 * Add several switches the set ID field to one set ID per line, up to 50, sent in one bulk request.
 */
function AddDialog({ dialog, onDone }: AddProps) {
  const [setId, setSetId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [several, setSeveral] = useState(false);
  const [lines, setLines] = useState("");
  const [result, setResult] = useState<BulkView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const id = setIdOf(setId);
  const ready = several ? setIdLines(lines).length > 0 : !!file || !!id;

  const reset = () => {
    setSetId("");
    setFile(null);
    setSeveral(false);
    setLines("");
    setResult(null);
    setError(null);
  };

  const choose = (f: File | undefined | null) => {
    if (!f) return;
    setError(null);
    setFile(f);
  };

  const switchMode = (next: boolean) => {
    setSeveral(next);
    setError(null);
    setResult(null);
  };

  const submitSeveral = async () => {
    const ids = setIdLines(lines);
    if (ids.length === 0 || ids.length > BULK_MAX) {
      setError("One set ID per line, up to 50.");
      return;
    }
    setBusy(true);
    setError(null);
    setResult(null);
    const done = await addDailyMedBulk(ids);
    setBusy(false);
    if (!done.ok) {
      setError(done.error);
      return;
    }
    setResult({ accepted: done.accepted.length, skipped: done.skipped });
    setLines("");
    onDone();
  };

  const submit = async () => {
    if (busy) return;
    if (several) {
      await submitSeveral();
      return;
    }
    if (!file && !id) {
      setError("Enter a DailyMed set ID, for example 4a0166c7-1234-4abc-8def-0123456789ab, or choose a label PDF.");
      return;
    }
    setBusy(true);
    setError(null);
    const done = file ? await uploadSharedPdf(file) : await addDailyMed(id!);
    setBusy(false);
    if (!done.ok) {
      setError(done.error);
      return;
    }
    dialog.current?.close();
    onDone();
  };

  const onDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    choose(e.dataTransfer?.files?.[0]);
  };

  const fieldLabel = { display: "block", fontWeight: 600, fontSize: 14, marginBottom: 6 } as const;

  return (
    <Modal
      id="add-shared"
      dialog={dialog}
      icon="library"
      title="Add a shared label"
      lead="Everyone in Cradle will be able to ask about it."
      onClose={reset}
      foot={
        <>
          <button className="btn btn-ghost" type="button" onClick={() => dialog.current?.close()}>
            {result ? "Close" : "Cancel"}
          </button>
          <button
            className="btn btn-primary"
            type="button"
            disabled={busy || (several ? !ready : !ready && setId.trim() === "")}
            onClick={() => void submit()}
          >
            {several ? "Add labels" : "Add label"}
          </button>
        </>
      }
    >
      <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: 12 }}>
        <label style={fieldLabel} htmlFor={several ? "setids" : "setid"}>
          {several ? "DailyMed set IDs" : "DailyMed set ID"}
        </label>
        <button type="button" style={LINK_STYLE} onClick={() => switchMode(!several)}>
          {several ? "Add one" : "Add several"}
        </button>
      </div>
      {several ? (
        <div className="reason">
          <textarea
            id="setids"
            placeholder="One set ID per line, up to 50"
            maxLength={4000}
            autoComplete="off"
            spellCheck={false}
            value={lines}
            onChange={(e) => setLines(e.target.value)}
          />
        </div>
      ) : (
        <input
          className="field"
          id="setid"
          placeholder="For example 4a0166c7-..."
          maxLength={64}
          autoComplete="off"
          spellCheck={false}
          value={setId}
          onChange={(e) => setSetId(e.target.value)}
        />
      )}
      <p className="small" style={{ margin: "8px 0 16px" }}>
        Cradle fetches the latest version of the label and checks it is an FDA label.
      </p>
      {!several && (
        <>
          <div
            className="dropzone"
            role="button"
            tabIndex={0}
            aria-label="Choose a label PDF"
            style={{ cursor: "pointer" }}
            onClick={() => picker.current?.click()}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                picker.current?.click();
              }
            }}
            onDragOver={(e) => e.preventDefault()}
            onDrop={onDrop}
          >
            <Icon name="file-text" size={26} />
            <b>{file ? file.name : "Or drop a label PDF here"}</b>
            {file ? "This file is added instead of the set ID" : "Up to 20 MB"}
          </div>
          <input
            ref={picker}
            type="file"
            accept="application/pdf,.pdf"
            hidden
            data-testid="label-file"
            onChange={(e) => {
              choose(e.target.files?.[0]);
              e.target.value = "";
            }}
          />
        </>
      )}
      {result && (
        <div role="status" style={{ fontSize: 13.5 }}>
          {result.accepted > 0 && <p style={{ margin: 0 }}>{addingSentence(result.accepted)}</p>}
          {result.skipped.length > 0 && (
            <ul className="bulk-skipped" style={{ margin: result.accepted > 0 ? "8px 0 0" : 0, paddingLeft: 18, color: "var(--ink-2)" }}>
              {result.skipped.map((s, i) => (
                <li key={`${s.setId}-${i}`}>
                  {`${s.setId || "A blank line"} ${SKIPPED[s.reason]}`}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      <FormError text={error} />
    </Modal>
  );
}

type RenameProps = { dialog: RefObject<HTMLDialogElement | null>; row: LibraryRow | null; onRenamed: () => void };

export const TITLE_MAX = 200;

/** Rename a shared label: the title field starts with the current title. The source line does not change. */
function RenameDialog({ dialog, row, onRenamed }: RenameProps) {
  // Mounted afresh for each ask (see its key), so the field always starts with the current title.
  const [title, setTitle] = useState(row?.title ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const next = title.trim();

  const save = async () => {
    if (!row || busy || !next) return;
    setBusy(true);
    setError(null);
    const done = await renameDocument(row.id, next);
    setBusy(false);
    if (!done.ok) {
      setError(done.error);
      return;
    }
    dialog.current?.close();
    onRenamed();
  };

  return (
    <Modal
      id="rename-shared"
      dialog={dialog}
      icon="file-text"
      title="Rename shared label"
      lead={row?.source || undefined}
      onClose={() => setError(null)}
      foot={
        <>
          <button className="btn btn-ghost" type="button" onClick={() => dialog.current?.close()}>
            Cancel
          </button>
          <button className="btn btn-primary" type="button" disabled={busy || !next || next === row?.title} onClick={() => void save()}>
            Save
          </button>
        </>
      }
    >
      <label style={{ display: "block", fontWeight: 600, fontSize: 14, marginBottom: 6 }} htmlFor="rename-title">
        Title
      </label>
      <input
        className="field"
        id="rename-title"
        maxLength={TITLE_MAX}
        autoComplete="off"
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            void save();
          }
        }}
      />
      <FormError text={error} />
    </Modal>
  );
}

function IndexPanel({ onFinished }: { onFinished: () => void }) {
  const [attempt, setAttempt] = useState(0);
  const key = useMemo(() => ({ attempt }), [attempt]);
  const { data: index, failed } = useLoad<{ attempt: number }, IndexView>(key, readIndex);
  const dialog = useRef<HTMLDialogElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const running = index?.running ?? null;
  const wasRunning = useRef(false);

  // While a rebuild runs, ask again every few seconds; when it ends, the library numbers change too.
  useEffect(() => {
    if (running) {
      wasRunning.current = true;
      const timer = setTimeout(() => setAttempt((n) => n + 1), POLL_MS);
      return () => clearTimeout(timer);
    }
    if (wasRunning.current) {
      wasRunning.current = false;
      onFinished();
    }
    return undefined;
  }, [running, onFinished]);

  const open = () => {
    setError(null);
    // The estimate is read again when the dialog opens, so it reflects the passages there are now.
    setAttempt((n) => n + 1);
    dialog.current?.showModal();
  };

  const start = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    const done = await rebuildIndex();
    setBusy(false);
    if (!done.ok) {
      setError(done.error);
      return;
    }
    dialog.current?.close();
    setAttempt((n) => n + 1);
  };

  const last = index?.lastRebuilt ?? null;
  const lastFailed = index?.lastFailed ?? null;
  const est = index?.estimate;
  const cooldownUntil = index?.cooldownUntil ?? null;
  const cooling = (index?.coolLeftMs ?? 0) > 0;
  // When the cooldown ends, the panel is read again and the button comes back.
  useEffect(() => {
    const left = index?.coolLeftMs ?? 0;
    if (!(left > 0)) return undefined;
    const timer = setTimeout(() => setAttempt((n) => n + 1), Math.min(left + 500, 2 ** 31 - 1));
    return () => clearTimeout(timer);
  }, [index]);
  const share = running && running.total > 0 ? Math.min(100, Math.round((running.done / running.total) * 100)) : 0;

  return (
    <section className="card panel">
      <div className="panel-head">
        <div>
          <h2 className="h3">Search index</h2>
          <p className="small">How documents become searchable passages</p>
        </div>
        <button
          className="btn btn-secondary btn-sm"
          type="button"
          disabled={!index || !!running || cooling}
          title={cooling && cooldownUntil ? `Available again ${laterTime(cooldownUntil)}` : undefined}
          onClick={open}
        >
          <Icon name="refresh-cw" size={14} />
          {running ? "Rebuilding" : "Rebuild index"}
        </button>
      </div>
      {failed && !index && <LoadError what="The search index" onRetry={() => setAttempt((n) => n + 1)} />}
      {index && (
        <dl className="kv" style={{ maxWidth: 640 }}>
          <dt>Embeddings</dt>
          <dd>{[embedderName(index.model), index.dimensions !== null ? `${fmt(index.dimensions)} dimensions` : ""].filter(Boolean).join(", ")}</dd>
          <dt>Passages</dt>
          <dd>{index.splitting}</dd>
          <dt>Search</dt>
          <dd>{index.search}</dd>
          <dt>Last rebuilt</dt>
          <dd>
            {last?.finishedAt
              ? `${longDate(last.finishedAt)}, ${new Date(last.finishedAt).getFullYear()}${last.seconds !== null ? `, took ${duration(last.seconds)}` : ""}`
              : "Never"}
          </dd>
          {lastFailed && (
            <dd style={{ gridColumn: "1 / -1", textAlign: "right", fontSize: 13, color: "var(--risk)" }}>
              {`Last rebuild failed ${ago(lastFailed.finishedAt)}${lastFailed.error ? `: ${lastFailed.error}` : ""}`}
            </dd>
          )}
          {running && (
            <>
              <dt>Rebuilding</dt>
              <dd>
                <div className="usage" style={{ justifyContent: "flex-end" }}>
                  <div className="progress" role="progressbar" aria-label="Rebuild progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={share}>
                    <i style={{ width: `${share}%` }}></i>
                  </div>
                  {`${fmt(running.done)} of ${fmt(running.total)} passages`}
                </div>
              </dd>
            </>
          )}
        </dl>
      )}

      <Modal
        id="reindex"
        dialog={dialog}
        icon="refresh-cw"
        title="Rebuild the search index?"
        lead={
          index
            ? est?.seconds != null
              ? `About ${duration(est.seconds)} for ${fmt(index.passages)} passages.`
              : `${fmt(index.passages)} passages.`
            : undefined
        }
        foot={
          <>
            <button className="btn btn-ghost" type="button" onClick={() => dialog.current?.close()}>
              Cancel
            </button>
            <button className="btn btn-primary" type="button" disabled={busy || !!running} onClick={() => void start()}>
              Rebuild index
            </button>
          </>
        }
      >
        <ul className="consequences">
          <li>
            <Icon name="clock" size={16} />
            Answers keep working on the current index until the new one is ready.
          </li>
          <li>
            <Icon name="gauge" size={16} />
            {est?.costUsd != null ? `Costs about ${money(est.costUsd)} in embedding use.` : "Costs a small amount in embedding use."}
          </li>
          <li>
            <Icon name="history" size={16} />
            Recorded in the activity log.
          </li>
        </ul>
        <FormError text={error} />
      </Modal>
    </section>
  );
}

export function Library({ me }: { me: Me }) {
  useBodyClass("page-netops-library");
  const push = useContext(NavContext);
  const [text, setText] = useState("");
  const [query, setQuery] = useState<Query>({ filter: "all", q: "", offset: 0, attempt: 0 });
  const { data: lib, failed } = useLoad<Query, LibraryData>(query, readLibrary);
  const addDialog = useRef<HTMLDialogElement>(null);
  const deleteDialog = useRef<HTMLDialogElement>(null);
  const renameDialog = useRef<HTMLDialogElement>(null);
  const [renaming, setRenaming] = useState<LibraryRow | null>(null);
  const [askedRename, setAskedRename] = useState(0);
  const [deleting, setDeleting] = useState<LibraryRow | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      const q = text.trim();
      setQuery((cur) => (cur.q === q ? cur : { ...cur, q, offset: 0 }));
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text]);

  const refresh = useCallback(() => setQuery((cur) => ({ ...cur, attempt: cur.attempt + 1 })), []);

  // Documents being read change status on their own: read the list again until none are left.
  useEffect(() => {
    if (!lib?.items.some((d) => d.status === "reading")) return undefined;
    const timer = setTimeout(refresh, LIST_POLL_MS);
    return () => clearTimeout(timer);
  }, [lib, refresh]);

  // After a delete the filtered list can shrink below the page shown: step back to its last page.
  if (lib && query.offset > 0 && query.offset >= lib.total) {
    const last = Math.max(0, Math.floor((lib.total - 1) / PAGE_SIZE) * PAGE_SIZE);
    setQuery((cur) => (cur.offset === query.offset ? { ...cur, offset: last } : cur));
  }

  const reprocess = async (row: LibraryRow) => {
    setNotice(null);
    const done = await reprocessDocument(row.id);
    setNotice(done.ok ? null : done.error);
    refresh();
  };

  const remove = async () => {
    if (!deleting || busy) return;
    setBusy(true);
    setDeleteError(null);
    const done = await deleteDocument(deleting.id);
    setBusy(false);
    if (!done.ok) {
      setDeleteError(done.error);
      return;
    }
    deleteDialog.current?.close();
    refresh();
  };

  // The menu is built during render, so it asks through state and an effect opens the dialog.
  const [asked, setAsked] = useState(0);
  useEffect(() => {
    if (asked > 0) deleteDialog.current?.showModal();
  }, [asked]);
  useEffect(() => {
    if (askedRename > 0) renameDialog.current?.showModal();
  }, [askedRename]);
  const askRename = (row: LibraryRow) => {
    setRenaming(row);
    setAskedRename((n) => n + 1);
  };
  const askDelete = (row: LibraryRow) => {
    setDeleting(row);
    setDeleteError(null);
    setAsked((n) => n + 1);
  };

  const menuFor = (row: LibraryRow): MenuItem[] =>
    row.shared
      ? [
          { label: "Rename", icon: "file-text", onSelect: () => askRename(row) },
          { label: "Reprocess", icon: "refresh-cw", onSelect: () => void reprocess(row) },
          { label: "Delete", icon: "trash-2", risk: true, onSelect: () => askDelete(row) },
        ]
      : row.owner?.id
        ? [{ label: "View person", icon: "users", onSelect: () => push(`/users/${encodeURIComponent(row.owner!.id)}`) }]
        : [];

  const s = lib?.summary;

  return (
    <Shell
      me={me}
      title="Library"
      active="library"
      libraryCount={s ? s.shared : null}
      sub="Shared FDA labels everyone can ask about, and documents people added for themselves."
      actions={
        <button className="btn btn-primary" type="button" onClick={() => addDialog.current?.showModal()}>
          <Icon name="plus" size={16} />
          Add shared label
        </button>
      }
    >
      <section className="kpis four" aria-label="Library numbers">
        <div className="card kpi">
          <div className="top">
            <span className="label">Shared labels</span>
            <span className="ic">
              <Icon name="library" size={16} />
            </span>
          </div>
          <div className="value">{s ? fmt(s.shared) : ""}</div>
          <div className="delta">Everyone can ask about these</div>
        </div>
        <div className="card kpi">
          <div className="top">
            <span className="label">Added by people</span>
            <span className="ic">
              <Icon name="upload" size={16} />
            </span>
          </div>
          <div className="value">{s ? fmt(s.people) : ""}</div>
          <div className={s && s.peopleThisPeriod > 0 ? "delta up" : "delta"}>
            {s && s.peopleThisPeriod > 0 && <Icon name="trending-up" size={13} />}
            {s ? (s.peopleThisPeriod > 0 ? `${fmt(s.peopleThisPeriod)} this period` : "None this period") : ""}
          </div>
        </div>
        <div className="card kpi">
          <div className="top">
            <span className="label">Passages searchable</span>
            <span className="ic">
              <Icon name="layers" size={16} />
            </span>
          </div>
          <div className="value">{s ? fmt(s.passages) : ""}</div>
          <div className="delta">By section, about 800 tokens each</div>
        </div>
        <div className="card kpi">
          <div className="top">
            <span className="label">Storage</span>
            <span className="ic">
              <Icon name="file-text" size={16} />
            </span>
          </div>
          <div className="value">{s ? storage(s.storageBytes) : ""}</div>
          <div className="delta">{s?.storageCapBytes ? `Of ${storage(s.storageCapBytes)}` : ""}</div>
        </div>
      </section>

      <div className="toolbar">
        <label className="search">
          <span className="sr-only">Search documents</span>
          <Icon name="search" size={16} />
          <input className="field" type="search" placeholder="Search by name or owner" maxLength={100} value={text} onChange={(e) => setText(e.target.value)} />
        </label>
        {FILTERS.map((f) => (
          <button
            key={f.id}
            className={query.filter === f.id ? "chip on" : "chip"}
            type="button"
            aria-pressed={query.filter === f.id}
            onClick={() => setQuery((cur) => ({ ...cur, filter: f.id, offset: 0 }))}
          >
            {f.label} {lib ? fmt(lib.counts[f.id]) : ""}
          </button>
        ))}
      </div>

      {notice && (
        <p role="alert" style={{ margin: "0 0 12px", fontSize: 13.5, color: "var(--risk)" }}>
          {notice}
        </p>
      )}

      <section className="card panel" style={{ padding: "6px 8px", marginBottom: 12 }}>
        {failed && <LoadError what="The library" onRetry={refresh} />}
        {!failed && lib && (
          <>
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th style={{ width: "100%" }}>Document</th>
                    <th>Owner</th>
                    <th className="right hide-m">Pages</th>
                    <th className="right hide-m">Passages</th>
                    <th className="right">Cited, 14 days</th>
                    <th>Status</th>
                    <th className="right hide-m">Added</th>
                    <th>
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {lib.items.length === 0 && (
                    <tr>
                      <td colSpan={8} className="small">
                        {query.q ? `No documents match "${query.q}".` : "No documents here yet."}
                      </td>
                    </tr>
                  )}
                  {lib.items.map((d, i) => {
                    const items = menuFor(d);
                    return (
                      <tr key={d.id}>
                        <td>
                          <div className="user">
                            <span className="thumb" style={{ width: 34, height: 44 }}>
                              <PageSvg tone={toneAt(query.offset + i)} />
                            </span>
                            <div>
                              <b>{d.title}</b>
                              <span>{d.source}</span>
                            </div>
                          </div>
                        </td>
                        <td className="small">{d.shared ? "Shared" : d.owner?.name || d.owner?.email || ""}</td>
                        <td className="right num hide-m">{d.pages !== null ? fmt(d.pages) : ""}</td>
                        <td className="right num hide-m">{d.passages !== null ? fmt(d.passages) : ""}</td>
                        <td className="right num">{fmt(d.cited14d)}</td>
                        <td>
                          <StatusOf row={d} />
                        </td>
                        <td className="right small hide-m">{today(d.addedAt) ? "Today" : shortDate(d.addedAt)}</td>
                        <td>{items.length > 0 && <RowMenu label={`More actions for ${d.title}`} items={items} />}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <Pager offset={query.offset} size={PAGE_SIZE} total={lib.total} onPage={(offset) => setQuery((cur) => ({ ...cur, offset }))} />
          </>
        )}
      </section>

      <IndexPanel onFinished={refresh} />

      <AddDialog dialog={addDialog} onDone={refresh} />

      <RenameDialog key={askedRename} dialog={renameDialog} row={renaming} onRenamed={refresh} />

      <Modal
        id="delete-shared"
        dialog={deleteDialog}
        icon="trash-2"
        risk
        title={`Delete ${deleting?.title ?? "this label"}?`}
        lead="Everyone loses access to it right away."
        foot={
          <>
            <button className="btn btn-ghost" type="button" onClick={() => deleteDialog.current?.close()}>
              Cancel
            </button>
            <button className="btn btn-danger" type="button" disabled={busy} onClick={() => void remove()}>
              Delete label
            </button>
          </>
        }
      >
        <ul className="consequences">
          <li>
            <Icon name="trash-2" size={16} />
            The file and its passages are removed and cannot be restored.
          </li>
          <li>
            <Icon name="history" size={16} />
            Recorded in the activity log.
          </li>
        </ul>
        <FormError text={deleteError} />
      </Modal>
    </Shell>
  );
}
