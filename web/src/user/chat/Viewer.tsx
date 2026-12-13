// The page viewer: exact port of dialog#viewer in design/mockups/chat.html. Used by the work panel's
// Open page and by Open page on the search page.
import type { Ref } from "react";
import { Icon, PageSvg } from "../../shared/ui/primitives";
import { highlight, paragraphs } from "./answer";
import { bandOf } from "./Thread";
import type { Doc, Passage } from "./types";
import { toneOf } from "../library";

/** The passage text; sentences close to the answer that cites it are marked. */
export function Excerpt({ passage, answer }: { passage: Passage; answer: readonly string[] }) {
  return (
    <div className="excerpt">
      <p className="sec">{passage.section}</p>
      {paragraphs(passage.text || passage.excerpt).map((para, i) => (
        <p key={i}>{highlight(para, answer).map((s, j) => (s.mark ? <mark key={j}>{s.text}</mark> : s.text))}</p>
      ))}
    </div>
  );
}

/** "3 of 38" when the document's page count is known (PDFs), "3" when not, null without a page. */
export function pageOf(passage: Passage, docs: readonly Doc[]): string | null {
  const pages = docs.find((d) => d.id === passage.document_id)?.page_count ?? null;
  return passage.page_start != null ? `${passage.page_start}${pages !== null ? ` of ${pages}` : ""}` : null;
}

type Props = {
  passage: Passage;
  docs: readonly Doc[];
  answer: readonly string[];
  prev?: Passage;
  next?: Passage;
  onSelect: (passage: Passage) => void;
  dialog: Ref<HTMLDialogElement>;
  onClose: () => void;
};

export function Viewer({ passage, docs, answer, prev, next, onSelect, dialog, onClose }: Props) {
  const tone = toneOf(passage.document_id, docs);
  const page = pageOf(passage, docs);
  return (
    <dialog
      className="modal wide"
      id="viewer"
      aria-labelledby="v-title"
      ref={dialog}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="modal-head">
        <span className="thumb" style={{ width: 36, height: 48 }}>
          <PageSvg hl={bandOf(passage)} tone={tone} />
        </span>
        <div>
          <h2 className="h3" id="v-title">
            {passage.document_title}
          </h2>
          <p>
            Section {passage.section}
            {page !== null ? `, page ${page}` : ""}
          </p>
        </div>
        <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Close" onClick={onClose}>
          <Icon name="x" />
        </button>
      </div>
      <div className="modal-body viewer">
        <div className="page-big">
          <PageSvg hl={bandOf(passage)} tone={tone} />
        </div>
        <Excerpt passage={passage} answer={answer} />
      </div>
      <div className="modal-foot">
        <button className="btn btn-secondary" type="button" disabled={!prev} onClick={() => prev && onSelect(prev)}>
          <Icon name="chevron-left" size={16} />
          {prev?.page_start != null ? `Page ${prev.page_start}` : "Previous"}
        </button>
        <button className="btn btn-secondary" type="button" disabled={!next} onClick={() => next && onSelect(next)}>
          {next?.page_start != null ? `Page ${next.page_start}` : "Next"}
          <Icon name="chevron-right" size={16} />
        </button>
      </div>
    </dialog>
  );
}
