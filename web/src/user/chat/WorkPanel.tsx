// "How Cradle answered": exact port of aside.card.work in design/mockups/chat.html (its dialog#viewer is Viewer.tsx),
// with the live step mirror of design/mockups/conversational.html when the answer sent steps.
import { useRef } from "react";
import { Icon, PageSvg } from "../../shared/ui/primitives";
import { cost, parseAnswer, plural, sectionsSummary, seconds, sentencesCiting, tokens } from "./answer";
import { panelRows, readPassages } from "./steps";
import { bandOf } from "./Thread";
import { checkSteps } from "./external";
import type { Doc, ExternalCheck, Passage, Turn } from "./types";
import { Excerpt, pageOf, Viewer } from "./Viewer";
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

type Props = {
  turn: Turn | null;
  docs: readonly Doc[];
  /** The selected passage number of this turn, if any. */
  selected: number | null;
  onSelect: (n: number) => void;
  onHide: () => void;
  collapsed: boolean;
  /** A focused External check result: the panel shows how it ran instead of the answer. */
  check?: { result: ExternalCheck; used: number; limit: number } | null;
};

/** "How the external check ran": exact port of aside.card.work in design/mockups/external-check.html. */
function CheckPanel({ check, onHide, collapsed }: { check: NonNullable<Props["check"]>; onHide: () => void; collapsed: boolean }) {
  return (
    <aside className="card work" aria-label="How the external check ran">
      <header>
        <h2 className="h3">How the external check ran</h2>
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
      <ul className="steps">
        {checkSteps(check.result).map((s) => (
          <li key={s.icon}>
            <span className="tick">
              <Icon name={s.icon} size={14} />
            </span>
            <div>
              {s.title}
              {s.small && <small>{s.small}</small>}
            </div>
          </li>
        ))}
      </ul>
      <div className="inset source ext-note">
        <div className="excerpt">
          <p className="sec">What stays the same</p>
          <p>Your answer and its citations come only from your documents. Web text is shown here, never added to the answer, and never used to answer later questions.</p>
        </div>
      </div>
      <footer>
        <span>
          External check {check.used} of {check.limit} today
        </span>
      </footer>
    </aside>
  );
}

export function WorkPanel(props: Props) {
  if (props.check) return <CheckPanel check={props.check} onHide={props.onHide} collapsed={props.collapsed} />;
  return <AnswerPanel {...props} />;
}

function AnswerPanel({ turn, docs, selected, onSelect, onHide, collapsed }: Props) {
  const viewer = useRef<HTMLDialogElement>(null);
  const mirror = !!turn && turn.steps.length > 0 && turn.status !== "declined" && turn.status !== "safety";
  // While an answer is being written the panel follows the section being read; after, the cited passages.
  const live = turn?.status === "running" ? readPassages(turn) : [];
  const sources = live.length
    ? live
    : turn
      ? turn.cited.map((n) => turn.passages.find((p) => p.number === n)).filter((p): p is Passage => !!p)
      : [];
  const index = live.length ? live.length - 1 : sources.findIndex((p) => p.number === selected);
  const passage = index >= 0 ? sources[index]! : null;
  const answer = turn && passage && !live.length ? sentencesCiting(parseAnswer(turn.text, turn.passages), passage.number) : [];
  const prev = index > 0 && !live.length ? sources[index - 1] : undefined;
  const next = index >= 0 && index < sources.length - 1 ? sources[index + 1] : undefined;
  const tone = passage ? toneOf(passage.document_id, docs) : undefined;
  // "Page 3 of 38" when the document's page count is known (PDFs), else "Page 3".
  const page = passage ? pageOf(passage, docs) : null;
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
      {turn && mirror && (
        <ul className="steps">
          {panelRows(turn).map((r) => (
            <li key={r.key} className={r.now ? "now" : "done"}>
              <span className="tick">
                <Icon name={r.icon} size={14} />
                {r.spinner && <span className="spinner"></span>}
              </span>
              <div>
                {r.title}
                {r.small && <small>{r.small}</small>}
              </div>
            </li>
          ))}
          {turn.status === "refusal" && (
            <li className="done">
              <span className="tick">
                <Icon name="search-x" size={14} />
              </span>
              <div>
                {turn.notice?.title}
                {metricsLine(turn) && <small>{metricsLine(turn)}</small>}
              </div>
            </li>
          )}
        </ul>
      )}
      {turn && !mirror && (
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
          <Viewer
            passage={passage}
            docs={docs}
            answer={answer}
            prev={prev}
            next={next}
            onSelect={(p) => onSelect(p.number)}
            dialog={viewer}
            onClose={() => viewer.current?.close()}
          />
        </>
      )}
    </aside>
  );
}
