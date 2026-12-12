// "How Cradle answered": exact port of aside.card.work and dialog#viewer in design/mockups/chat.html.
import { useRef } from "react";
import { Icon, PageSvg } from "../../shared/ui/primitives";
import { cost, highlight, paragraphs, parseAnswer, plural, sectionsSummary, seconds, sentencesCiting, tokens } from "./answer";
import { bandOf } from "./Thread";
import type { Doc, Passage, Turn } from "./types";
import { toneOf } from "../library";

type Step = { icon: string; title: string; detail?: string };

function metricsLine(turn: Turn): string | undefined {
  const m = turn.metrics;
  return m ? `${seconds(m)}, ${tokens(m)}, ${cost(m)}` : undefined;
}

/** The steps that happened for this turn, in the mockup's wording. */
export function stepsFor(turn: Turn): Step[] {
  const steps: Step[] = [];
  if (turn.status === "declined" || turn.status === "safety") {
    const title = turn.status === "declined" ? turn.notice?.title : turn.safety?.title;
    steps.push({ icon: turn.status === "declined" ? "shield-ban" : "heart", title: title ?? "", detail: metricsLine(turn) });
    return steps;
  }
  const searchedPast = turn.searched || turn.passages.length > 0 || turn.status === "refusal" || turn.status === "answered";
  if (searchedPast) steps.push({ icon: "shield-check", title: "Safety check passed", detail: "No harmful intent found" });
  if (turn.searched) {
    steps.push({
      icon: "search",
      title: `Searched ${plural(turn.searched.documents, "document")}`,
      detail: `${turn.searched.keyword.toLocaleString("en-US")} keyword and ${turn.searched.meaning.toLocaleString("en-US")} meaning matches`,
    });
  }
  if (turn.status === "refusal") {
    steps.push({ icon: "search-x", title: turn.notice?.title ?? "", detail: metricsLine(turn) });
    return steps;
  }
  if (turn.passages.length) {
    steps.push({ icon: "file-text", title: `Chose ${plural(turn.passages.length, "passage")}`, detail: sectionsSummary(turn.passages) });
  }
  if (turn.status === "answered") steps.push({ icon: "check", title: "Wrote the answer", detail: metricsLine(turn) });
  return steps;
}

function Excerpt({ passage, answer }: { passage: Passage; answer: string[] }) {
  return (
    <div className="excerpt">
      <p className="sec">{passage.section}</p>
      {paragraphs(passage.text || passage.excerpt).map((para, i) => (
        <p key={i}>{highlight(para, answer).map((s, j) => (s.mark ? <mark key={j}>{s.text}</mark> : s.text))}</p>
      ))}
    </div>
  );
}

type Props = {
  turn: Turn | null;
  docs: readonly Doc[];
  /** The selected passage number of this turn, if any. */
  selected: number | null;
  onSelect: (n: number) => void;
  onHide: () => void;
  collapsed: boolean;
};

export function WorkPanel({ turn, docs, selected, onSelect, onHide, collapsed }: Props) {
  const viewer = useRef<HTMLDialogElement>(null);
  const sources = turn ? turn.cited.map((n) => turn.passages.find((p) => p.number === n)).filter((p): p is Passage => !!p) : [];
  const index = sources.findIndex((p) => p.number === selected);
  const passage = index >= 0 ? sources[index]! : null;
  const answer = turn && passage ? sentencesCiting(parseAnswer(turn.text, turn.passages), passage.number) : [];
  const prev = index > 0 ? sources[index - 1] : undefined;
  const next = index >= 0 && index < sources.length - 1 ? sources[index + 1] : undefined;
  const tone = passage ? toneOf(passage.document_id, docs) : undefined;
  // "Page 3 of 38" when the document's page count is known (PDFs), else "Page 3".
  const pages = passage ? (docs.find((d) => d.id === passage.document_id)?.page_count ?? null) : null;
  const page = passage?.page_start != null ? `${passage.page_start}${pages !== null ? ` of ${pages}` : ""}` : null;
  const where = page !== null ? `Page ${page}` : null;

  return (
    <aside className="card work" aria-label="How Cradle answered">
      <header>
        <h2 className="h3">How Cradle answered</h2>
        <button
          className="btn btn-ghost btn-icon btn-sm"
          type="button"
          data-toggle="work-collapsed"
          aria-label="Hide panel"
          aria-expanded={!collapsed}
          onClick={onHide}
        >
          <Icon name="x" />
        </button>
      </header>
      {turn && (
        <ul className="steps">
          {stepsFor(turn).map((s) => (
            <li key={s.icon + s.title}>
              <span className="tick">
                <Icon name={s.icon} size={14} />
              </span>
              <div>
                {s.title}
                {s.detail && <small>{s.detail}</small>}
              </div>
            </li>
          ))}
        </ul>
      )}
      {passage && (
        <>
          <div className="inset source">
            <div className="page-big">
              <PageSvg hl={bandOf(passage)} tone={tone} />
            </div>
            <div>
              <div className="doc">{passage.document_title}</div>
              <div className="where">Section {passage.section}</div>
              {where && <div className="where">{where}</div>}
              <button className="btn btn-secondary btn-sm" type="button" style={{ marginTop: 12 }} onClick={() => viewer.current?.showModal()}>
                <Icon name="external-link" size={14} />
                Open page
              </button>
            </div>
            <Excerpt passage={passage} answer={answer} />
          </div>
          <footer>
            <span>
              Passage {index + 1} of {sources.length}
            </span>
            <button className="btn btn-secondary btn-icon btn-sm" type="button" aria-label="Previous passage" disabled={!prev} onClick={() => prev && onSelect(prev.number)}>
              <Icon name="chevron-left" size={16} />
            </button>
            <button className="btn btn-secondary btn-icon btn-sm" type="button" aria-label="Next passage" disabled={!next} onClick={() => next && onSelect(next.number)}>
              <Icon name="chevron-right" size={16} />
            </button>
          </footer>
          <dialog
            className="modal wide"
            id="viewer"
            aria-labelledby="v-title"
            ref={viewer}
            onClick={(event) => {
              if (event.target === viewer.current) viewer.current.close();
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
              <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Close" onClick={() => viewer.current?.close()}>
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
              <button className="btn btn-secondary" type="button" disabled={!prev} onClick={() => prev && onSelect(prev.number)}>
                <Icon name="chevron-left" size={16} />
                {prev?.page_start != null ? `Page ${prev.page_start}` : "Previous"}
              </button>
              <button className="btn btn-secondary" type="button" disabled={!next} onClick={() => next && onSelect(next.number)}>
                {next?.page_start != null ? `Page ${next.page_start}` : "Next"}
                <Icon name="chevron-right" size={16} />
              </button>
            </div>
          </dialog>
        </>
      )}
    </aside>
  );
}
