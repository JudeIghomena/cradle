// The Add documents sheet: exact port of dialog#upload in design/mockups/library.html (the same sheet as in
// account-signout.html). Rendered once for the signed in app, so uploads carry on while the person moves
// between pages. Each file gets a row: upload progress, then Reading, then Ready or the error. File names
// are user supplied and render only as React text.
import { type DragEvent, useEffect, useRef, useState } from "react";
import { Icon, PageSvg } from "../shared/ui/primitives";
import { plural } from "./chat/answer";
import type { Doc } from "./chat/types";
import { isReading, precheck, sizeLabel, typesLabel, type UploadRules, uploadFile } from "./library";

type Row = {
  key: number;
  name: string;
  /** Upload progress, 0 to 1. */
  sent: number;
  /** Set once the server has stored the file; from then on the row follows the document's status. */
  docId: string | null;
  /** Refused before or during the upload (too large, wrong type, limits). */
  error: string | null;
};

// Header colours of the row drawings, as in the mockup's rows.
const ROW_TONES = ["#8A8F7E", "#3E5A6B", "#7A4E2D", undefined] as const;

type Props = {
  open: boolean;
  onClose: () => void;
  docs: readonly Doc[];
  refreshDocs: () => Promise<void>;
  /** Size limit and accepted types, from /api/me. */
  rules: UploadRules;
};

function Reading({ text }: { text: string }) {
  return (
    <span className="small" style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
      <span className="spinner"></span>
      {text}
    </span>
  );
}

function Bar({ fraction }: { fraction: number | null }) {
  return (
    <div className="progress">
      <i style={fraction === null ? undefined : { width: `${Math.round(Math.min(1, Math.max(0, fraction)) * 100)}%` }}></i>
    </div>
  );
}

function RowView({ row, doc, tone }: { row: Row; doc: Doc | undefined; tone: string | undefined }) {
  let detail;
  let end;
  if (row.error !== null) {
    detail = <small>{row.error}</small>;
    end = <span className="status risk">Not added</span>;
  } else if (row.docId === null) {
    detail = <Bar fraction={row.sent} />;
    end = <Reading text="Uploading" />;
  } else if (!doc || isReading(doc)) {
    const p = doc?.progress;
    // Text files have no pages: the bar then shows that work is going on, not how far it is.
    detail = <Bar fraction={p && p.page_count ? p.pages_done / p.page_count : null} />;
    end = <Reading text="Reading" />;
  } else if (doc.status === "failed") {
    detail = <small>{doc.error || "Cradle could not read this file."}</small>;
    end = <span className="status risk">Could not read</span>;
  } else {
    const parts = [doc.page_count !== null ? plural(doc.page_count, "page") : null, doc.section_count != null ? plural(doc.section_count, "section") : null];
    detail = <small>{parts.filter(Boolean).join(", ")}</small>;
    end = <span className="status ok">Ready</span>;
  }
  return (
    <li>
      <span className="thumb">
        <PageSvg tone={tone} />
      </span>
      <span className="doc-text">
        <div>{row.name}</div>
        {detail}
      </span>
      {end}
    </li>
  );
}

export function AddSheet({ open, onClose, docs, refreshDocs, rules }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const nextKey = useRef(0);

  useEffect(() => {
    const el = dialog.current;
    if (!el) return;
    if (open && !el.open) el.showModal();
    if (!open && el.open) el.close();
  }, [open]);

  const update = (key: number, change: Partial<Row>) => setRows((all) => all.map((r) => (r.key === key ? { ...r, ...change } : r)));

  const add = (files: readonly File[]) => {
    for (const file of files) {
      const key = nextKey.current++;
      const refused = precheck(file, rules);
      if (refused) {
        setRows((all) => [...all, { key, name: file.name, sent: 0, docId: null, error: refused }]);
        continue;
      }
      setRows((all) => [...all, { key, name: file.name, sent: 0, docId: null, error: null }]);
      void uploadFile(file, rules.maxBytes, (sent) => update(key, { sent })).then((result) => {
        if (result.ok) {
          update(key, { sent: 1, docId: result.doc.id });
          void refreshDocs();
        } else {
          update(key, { error: result.error });
        }
      });
    }
  };

  // Rows still uploading or being read stay; finished ones are cleared when the sheet closes.
  const close = () => {
    setRows((all) =>
      all.filter((r) => {
        if (r.error !== null) return false;
        if (r.docId === null) return true;
        const doc = docs.find((d) => d.id === r.docId);
        return !doc || isReading(doc);
      }),
    );
    onClose();
  };

  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    add(Array.from(event.dataTransfer?.files ?? []));
  };

  return (
    <dialog
      className="modal"
      id="upload"
      aria-labelledby="up-title"
      ref={dialog}
      onClose={() => open && close()}
      onClick={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <div className="modal-banner" aria-hidden="true"></div>
      <div className="modal-head" style={{ marginTop: -36, position: "relative" }}>
        <span className="icon-badge">
          <Icon name="upload" size={20} />
        </span>
        <div>
          <h2 className="h3" id="up-title">
            Add documents
          </h2>
          <p>Cradle reads them, splits them by section and makes them searchable.</p>
        </div>
        <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Close" onClick={close}>
          <Icon name="x" />
        </button>
      </div>
      <div className="modal-body">
        <label className="dropzone" onDragOver={(e) => e.preventDefault()} onDrop={onDrop}>
          <Icon name="file-text" size={28} />
          <b>Drop files here or choose from your computer</b>
          {typesLabel(rules.types)}, up to {sizeLabel(rules.maxBytes)} each
          <input
            ref={input}
            className="sr-only"
            type="file"
            accept={rules.types.join(",")}
            multiple
            onChange={(e) => {
              add(Array.from(e.target.files ?? []));
              e.target.value = "";
            }}
          />
        </label>
        {rows.length > 0 && (
          <ul className="upload-list">
            {rows.map((row, i) => (
              <RowView key={row.key} row={row} doc={row.docId ? docs.find((d) => d.id === row.docId) : undefined} tone={ROW_TONES[i % ROW_TONES.length]} />
            ))}
          </ul>
        )}
      </div>
      <div className="modal-foot">
        <button className="btn btn-secondary" type="button" onClick={close}>
          Close
        </button>
        <button className="btn btn-primary" type="button" onClick={close}>
          Done
        </button>
      </div>
    </dialog>
  );
}
