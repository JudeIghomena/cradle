// New question page body: exact port of the .hello block of design/mockups/new.html.
import type { Doc } from "../chat/types";
import { Composer } from "../chat/Composer";
import { plural } from "../chat/answer";
import { startersFor, toneOf } from "../library";
import { Icon, PageSvg, Panda } from "../../shared/ui/primitives";

type Props = {
  docs: readonly Doc[];
  /** False while GET /api/documents is still loading: no count is shown yet. */
  docsLoaded?: boolean;
  left: number | null;
  limit: number | null;
  onAsk: (question: string) => void;
  /** An answer is streaming: starters are disabled until it ends. */
  busy?: boolean;
};

/** The "All N documents" chip: a label until the document picker arrives. */
export function DocumentsChip({ count }: { count: number }) {
  return (
    <span className="chip">
      <Icon name="file-text" size={14} />
      All {plural(count, "document")}
    </span>
  );
}

export function NewQuestion({ docs, docsLoaded = true, left, limit, onAsk, busy = false }: Props) {
  const ready = docs.filter((d) => d.status === "ready").length;
  const starters = startersFor(docs);
  return (
    <div className="wrap">
      <div className="hello">
        <span className="panda-wrap">
          <Panda mood="idle" size={80} />
        </span>
        <h1 className="h1">What do you want to check?</h1>
        <p>Cradle answers only from your {docsLoaded ? plural(ready, "document") : "documents"} and shows the page behind every claim.</p>
        <Composer rows={2} onAsk={onAsk} extra={docsLoaded ? <DocumentsChip count={ready} /> : undefined} disableEmpty />
        {left !== null && limit !== null && (
          <div className="scope-row">
            <span className="small">
              <Icon name="gauge" size={14} />
              {left} of {limit} questions left today
            </span>
          </div>
        )}
        {starters.length > 0 && (
          <>
            <p className="starters-label">Try one of these</p>
            <div className="starters">
              {starters.map((s, i) => (
                <a
                  key={s.question}
                  className="card starter lift"
                  href="/"
                  // An <a> (the approved markup) has no disabled attribute; aria-disabled marks it instead.
                  aria-disabled={busy || undefined}
                  onClick={(event) => {
                    event.preventDefault();
                    if (!busy) onAsk(s.question);
                  }}
                >
                  <span className="thumb">
                    <PageSvg hl={i === 0 ? 2 : undefined} tone={toneOf(s.doc.id, docs)} />
                  </span>
                  <div>
                    <b>{s.question}</b>
                    <small>{s.doc.title}</small>
                  </div>
                  <Icon name="arrow-up" size={16} />
                </a>
              ))}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
