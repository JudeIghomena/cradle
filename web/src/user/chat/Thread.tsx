// The turns of a conversation: exact ports of the article.turn blocks in design/mockups/chat.html (answer,
// notice, decline, safety, working), of the live steps, replies, clarifying question, follow-ups and
// caring safety face in design/mockups/conversational.html and, for failed, stopped and limited answers,
// the approved answer state cards in design/mockups/design-system.html. All model and document text
// renders as text nodes.
import { useEffect, useRef, useState } from "react";
import { Icon, PageSvg, Panda } from "../../shared/ui/primitives";
import {
  type Inline,
  cost,
  documentTitles,
  list,
  parseAnswer,
  plainAnswer,
  plural,
  seconds,
  streamingText,
  tokens,
} from "./answer";
import { CHECK_BUSY, CHECK_ERROR, VERDICT_VIEW, limitText, safeHref, searchesText } from "./external";
import { headOf, isSummary, sectionsRead } from "./steps";
import type { Doc, ExternalCheck, Passage, Suggestion, Turn } from "./types";
import { toneOf } from "../library";

export type Selected = { turnId: number; n: number } | null;

/** External check for this person: off unless an admin turned it on (GET /api/me external_check). */
export type CheckControls = {
  enabled: boolean;
  used: number;
  limit: number;
  onCheck: (turnId: number) => void;
  /** The person looked at a result: the work panel shows how it ran. */
  onFocus: (turnId: number) => void;
};

type TurnProps = {
  turn: Turn;
  docs: readonly Doc[];
  selected: Selected;
  onSelect: (turnId: number, n: number) => void;
  onAsk: (question: string, documentIds?: string[]) => void;
  /** An answer is streaming: suggestion buttons are disabled until it ends. */
  busy: boolean;
  onRetry: (turnId: number) => void;
  onFollowUp: () => void;
  check?: CheckControls;
};

/** Decorative band for a passage's page drawing. */
export function bandOf(p: Pick<Passage, "page_start" | "number">): number {
  return (p.page_start ?? p.number) % 8;
}

function Parts({ parts, turnId, selected, onSelect }: { parts: Inline[]; turnId: number; selected: Selected; onSelect: TurnProps["onSelect"] }) {
  return (
    <>
      {parts.map((part, i) =>
        part.kind === "text" ? (
          part.text
        ) : (
          <button
            key={i}
            className="cite"
            type="button"
            aria-pressed={selected?.turnId === turnId && selected.n === part.n}
            aria-label={`Source ${part.chip}`}
            onClick={() => onSelect(turnId, part.n)}
          >
            {part.chip}
          </button>
        ),
      )}
    </>
  );
}

function Answer({ turn, docs, selected, onSelect, onFollowUp, onAsk, busy }: TurnProps) {
  const parsed = parseAnswer(turn.text, turn.passages);
  const sources = turn.cited.map((n) => turn.passages.find((p) => p.number === n)).filter((p): p is Passage => !!p);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 2000);
    return () => clearTimeout(timer);
  }, [copied]);
  const parts = (p: Inline[]) => <Parts parts={p} turnId={turn.id} selected={selected} onSelect={onSelect} />;
  const m = turn.metrics;
  const followups = turn.followups ?? [];
  return (
    <>
      <div className="who">
        <Panda mood="pleased" size={26} />
        <b>Cradle</b> {isSummary(turn) ? `summarized ${plural(sectionsRead(turn), "section")}` : `answered from ${plural(sources.length, "passage")}`}
      </div>
      <div className="card answer lift">
        {parsed.title && <h2 className="h2">{parts(parsed.title)}</h2>}
        {parsed.lead.map((p, i) => (
          <p key={i}>{parts(p)}</p>
        ))}
        {parsed.findings.length > 0 && (
          <div className="inset findings">
            <h3>Key findings</h3>
            <ol>
              {parsed.findings.map((f, i) => (
                <li key={i}>
                  <span className="marker">{i + 1}</span>
                  <span>{parts(f)}</span>
                </li>
              ))}
            </ol>
          </div>
        )}
        {parsed.trailing.map((p, i) => (
          <p key={i}>{parts(p)}</p>
        ))}
        {sources.length > 0 && (
          <>
            <p className="label">Sources</p>
            <div className="sources">
              {sources.map((p) => (
                <button
                  key={p.number}
                  className={selected?.turnId === turn.id && selected.n === p.number ? "src on" : "src"}
                  type="button"
                  onClick={() => onSelect(turn.id, p.number)}
                >
                  <span className="thumb">
                    <PageSvg hl={bandOf(p)} tone={toneOf(p.document_id, docs)} />
                  </span>
                  <span>
                    <b>{p.section}</b>
                    <small>
                      {p.document_title}
                      {p.page_start !== null ? `, page ${p.page_start}` : ""}
                    </small>
                  </span>
                </button>
              ))}
            </div>
          </>
        )}
        {followups.length > 0 && (
          <div className="followups">
            <p className="label">You could also ask</p>
            <div className="suggest">
              {followups.map((s, i) => (
                <button key={`${s.document_id}:${s.label}`} type="button" disabled={busy} onClick={() => onAsk(askAbout(s), [s.document_id])}>
                  <span className="thumb">
                    <PageSvg hl={(i * 3 + 6) % 8} tone={toneOf(s.document_id, docs)} />
                  </span>
                  <span className="doc-text">
                    <div>{s.label}</div>
                    <small>{s.document_title}</small>
                  </span>
                </button>
              ))}
            </div>
          </div>
        )}
        <div className="foot" style={followups.length > 0 ? { marginTop: 16 } : undefined}>
          <div className="metrics">
            {m && (
              <>
                <span>
                  <Icon name="clock" size={13} />
                  {seconds(m)}
                </span>
                <span>{tokens(m)}</span>
                <span>{cost(m)}</span>
              </>
            )}
          </div>
          <button
            className="btn btn-ghost btn-sm"
            type="button"
            onClick={() => {
              void navigator.clipboard?.writeText(plainAnswer(turn.text, turn.passages)).then(() => setCopied(true), () => undefined);
            }}
          >
            <Icon name="copy" size={15} />
            {copied ? "Copied" : "Copy"}
          </button>
          <button className="btn btn-secondary btn-sm" type="button" onClick={onFollowUp}>
            Ask follow-up
          </button>
        </div>
      </div>
    </>
  );
}

/** The question a section suggestion asks, within its own document. */
const askAbout = (s: Suggestion) => `What does ${s.document_title} say about ${s.label}?`;

function Suggestions({ items, docs, onAsk, busy }: { items: Suggestion[]; docs: readonly Doc[]; onAsk: TurnProps["onAsk"]; busy: boolean }) {
  if (!items.length) return null;
  return (
    <div className="suggest">
      {items.map((s, i) => (
        <button
          key={`${s.document_id}:${s.label}`}
          type="button"
          disabled={busy}
          onClick={() => onAsk(askAbout(s), [s.document_id])}
        >
          <span className="thumb">
            <PageSvg hl={(i * 2 + 3) % 8} tone={toneOf(s.document_id, docs)} />
          </span>
          {s.label}
        </button>
      ))}
    </div>
  );
}

// The crisis actions have fixed destinations; the event only supplies the wording where a line maps.
const SAFETY_ACTIONS = [
  { match: "988", href: "tel:988", icon: "phone", label: "Call or text 988", className: "btn btn-primary btn-sm" },
  { match: "741741", href: "sms:741741", icon: "message-circle", label: "Text HOME to 741741", className: "btn btn-secondary btn-sm" },
  { match: "findahelpline", href: "https://findahelpline.com", icon: "globe", label: "Outside the US: findahelpline.com", className: "link" },
] as const;

function Safety({ turn }: { turn: Turn }) {
  const s = turn.safety!;
  return (
    <div className="card safety" role="alert">
      <div className="head">
        <Panda mood="caring" size={36} />
        <h3 className="h3">{s.title}</h3>
      </div>
      <p>{s.body}</p>
      <div className="row">
        {SAFETY_ACTIONS.map((a) => {
          const label = s.lines.find((line) => line.toLowerCase().includes(a.match)) ?? a.label;
          const external = a.href.startsWith("https:");
          return (
            <a
              key={a.href}
              className={a.className}
              href={a.href}
              {...(external ? { target: "_blank", rel: "noopener noreferrer" } : {})}
            >
              <Icon name={a.icon} size={15} />
              {label}
            </a>
          );
        })}
      </div>
    </div>
  );
}

function Working({ turn, docs }: { turn: Turn; docs: readonly Doc[] }) {
  if (turn.steps.length) return <Live turn={turn} docs={docs} />;
  const reading = turn.stage === "reading";
  const heading = reading ? "Reading your documents" : turn.stage === "searching" ? "Searching your documents" : "Checking your question";
  const text = streamingText(turn.text);
  return (
    <div className="card working" role="status">
      <div className="work-head">
        <Panda mood="working" size={48} />
        <div>
          <h3 className="h3">{heading}</h3>
          {reading && turn.passages.length > 0 && (
            <p className="small" style={{ margin: "2px 0 0" }}>
              Found {plural(turn.passages.length, "passage")} in {list(documentTitles(turn.passages))}. Writing the answer.
            </p>
          )}
        </div>
        <span className="spinner"></span>
      </div>
      {text && (
        <p className="stream">
          {text}
          <span className="caret"></span>
        </p>
      )}
      <div className="skeleton" aria-hidden="true">
        <i className="w90"></i>
        <i className="w75"></i>
        <i className="w60"></i>
      </div>
    </div>
  );
}

/** The working card with its live step lines: done lines tick, the current line spins and shimmers. */
function Live({ turn, docs }: { turn: Turn; docs: readonly Doc[] }) {
  const { mood, head, sub } = headOf(turn, docs);
  const text = streamingText(turn.text);
  const last = turn.steps.length - 1;
  return (
    <div className="card working" role="status" aria-live="polite">
      <div className="work-head">
        <Panda key={mood} mood={mood} size={48} />
        <div>
          <h3 className="h3">{head}</h3>
          {sub && (
            <p className="small" style={{ margin: "2px 0 0" }}>
              {sub}
            </p>
          )}
        </div>
        <span className="spinner"></span>
      </div>
      <ol className="live">
        {turn.steps.map((step, i) => (
          <li key={i} className={i < last ? "done" : "now"} data-kind={step.kind}>
            <span className="dot">
              <Icon name="check" size={12} stroke={2.6} />
              <span className="spinner"></span>
            </span>
            <span className="txt">{step.text}</span>
          </li>
        ))}
      </ol>
      {text && (
        <p className="stream">
          {text}
          <span className="caret"></span>
        </p>
      )}
      <div className="skeleton" aria-hidden="true">
        <i className="w90"></i>
        <i className="w75"></i>
        <i className="w60"></i>
      </div>
    </div>
  );
}

/** A greeting or help reply with starter questions, or one line for thanks. */
function ReplyCard({ turn, docs, onAsk, busy }: TurnProps) {
  const r = turn.reply!;
  if (r.kind === "ack") {
    return (
      <div className="card notice brief" role="status">
        <Panda mood="pleased" size={40} />
        <p>{r.text}</p>
      </div>
    );
  }
  return (
    <div className="card notice lift" role="status">
      <Panda mood="hello" size={64} />
      <div>
        <p style={{ marginTop: 2 }}>{r.text}</p>
        {r.suggestions.length > 0 && (
          <div className="suggest four">
            {r.suggestions.map((s, i) => {
              const doc = s.label ? docs.find((d) => d.title === s.label || d.title.startsWith(s.label)) : undefined;
              return (
                <button key={s.question} type="button" disabled={busy} onClick={() => onAsk(s.question)}>
                  <span className="thumb">
                    <PageSvg hl={STARTER_BANDS[i % STARTER_BANDS.length]} tone={doc ? toneOf(doc.id, docs) : undefined} />
                  </span>
                  {s.question}
                </button>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

const STARTER_BANDS = [2, 5, 4, 3];

/** Which label do you mean: one button per document, each asking the same question within it. */
function ClarifyCard({ turn, docs, onAsk, busy }: TurnProps) {
  const c = turn.clarify!;
  return (
    <div className="card notice lift" role="status">
      <Panda mood="thinking" size={64} />
      <div>
        <h3 className="h3">{c.text}</h3>
        <p>Pick one and I'll answer from it.</p>
        {c.options.length > 0 && (
          <div className="suggest">
            {c.options.map((o) => (
              <button key={o.document_id} type="button" disabled={busy} onClick={() => onAsk(turn.question, [o.document_id])}>
                <span className="thumb">
                  <PageSvg tone={toneOf(o.document_id, docs)} />
                </span>
                <span className="doc-text">
                  <div>{o.title}</div>
                  {o.page_count !== null && <small>{plural(o.page_count, "page")}</small>}
                </span>
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function Failed({ turn, onRetry }: { turn: Turn; onRetry: TurnProps["onRetry"] }) {
  const e = turn.error!;
  const limit = e.kind === "limit";
  return (
    <div className="ans" role="alert">
      <div className="who">
        <Icon name={limit ? "clock" : "triangle-alert"} size={18} style={{ color: limit ? "var(--warn)" : "var(--risk)" }} />
        <b>{e.title}</b>
      </div>
      {e.title !== e.message && <p>{e.message}</p>}
      {e.retry && (
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn btn-secondary btn-sm" type="button" onClick={() => onRetry(turn.id)}>
            <Icon name="refresh-cw" size={14} />
            Try again
          </button>
        </div>
      )}
    </div>
  );
}

function Stopped({ turn }: { turn: Turn }) {
  const text = streamingText(turn.text);
  return (
    <div className="ans" role="status">
      <div className="who">
        <Icon name="ban" size={18} style={{ color: "var(--muted)" }} />
        <b>Stopped</b>
      </div>
      {text ? <p>{text}</p> : <p>You stopped this answer. Ask again or edit your question.</p>}
    </div>
  );
}

// External check: exact ports of the .ext-offer, .ext.working and .ext blocks in
// design/mockups/external-check.html. Web text renders as text nodes; links are https only.

function ExtNote({ text, alert = false }: { text: string; alert?: boolean }) {
  return (
    <div className="ext-offer done" role={alert ? "alert" : "status"}>
      <Icon name="globe" size={16} />
      <span>{text}</span>
    </div>
  );
}

function ExtResult({ turnId, check, onFocus }: { turnId: number; check: ExternalCheck; onFocus?: (turnId: number) => void }) {
  const id = `ext-${turnId}`;
  const m = check.metrics;
  return (
    <section className="card ext lift" aria-labelledby={id} onClick={() => onFocus?.(turnId)} onFocus={() => onFocus?.(turnId)}>
      <div className="ext-head">
        <span className="icon-badge" aria-hidden="true">
          <Icon name="globe" size={20} />
        </span>
        <div>
          <h3 className="h3" id={id}>
            External check
          </h3>
          <p className="small">From the web, not your documents. The answer above has not changed.</p>
        </div>
      </div>
      <ol className="ext-list">
        {check.items.map((item, i) => {
          const view = VERDICT_VIEW[item.verdict];
          return (
            <li key={i}>
              <span className={view.className}>{view.label}</span>
              <div>
                <b>{item.claim}</b>
                {item.note && <p>{item.note}</p>}
                <div className="links">
                  {item.sources.map((s, j) => {
                    const href = safeHref(s.url);
                    return href ? (
                      <a key={j} className="chip" href={href.href} target="_blank" rel="noopener noreferrer" title={s.title || undefined}>
                        <Icon name="external-link" size={13} />
                        {s.domain}
                      </a>
                    ) : null;
                  })}
                </div>
              </div>
            </li>
          );
        })}
      </ol>
      <div className="foot">
        <div className="metrics">
          <span>
            <Icon name="clock" size={13} />
            {seconds(m)}
          </span>
          <span>{searchesText(m.searches ?? 0)}</span>
          <span>{cost(m)}</span>
        </div>
        <span className="small">Web pages can be wrong or out of date. Ask a clinician or pharmacist before acting on a difference.</span>
      </div>
    </section>
  );
}

/** The offer, the checking card, the result, or one line for an error or the daily limit. */
function External({ turn, check }: { turn: Turn; check?: CheckControls }) {
  const state = turn.externalCheck;
  if (state?.status === "done") return <ExtResult turnId={turn.id} check={state.result} onFocus={check?.onFocus} />;
  if (state?.status === "error") return <ExtNote text={CHECK_ERROR} alert />;
  if (state?.status === "limit") return <ExtNote text={limitText(check?.limit ?? 0)} />;
  if (state?.status === "busy") return <ExtNote text={CHECK_BUSY} />;
  if (state?.status === "checking") {
    const points = Math.max(1, parseAnswer(turn.text, turn.passages).findings.length);
    return (
      <div className="card ext working" role="status">
        <div className="work-head">
          <span className="icon-badge" aria-hidden="true">
            <Icon name="globe" size={20} />
          </span>
          <div>
            <h3 className="h3">Checking external sources</h3>
            <p className="small" style={{ margin: "2px 0 0" }}>
              Searching the web for {plural(points, "point")}. Your answer stays as it is.
            </p>
          </div>
          <span className="spinner"></span>
        </div>
        <div className="skeleton" aria-hidden="true">
          <i className="w90"></i>
          <i className="w60"></i>
        </div>
      </div>
    );
  }
  if (!check?.enabled || !turn.messageId || turn.cited.length === 0) return null;
  if (check.used >= check.limit) return <ExtNote text={limitText(check.limit)} />;
  return (
    <div className="ext-offer">
      <Icon name="globe" size={16} />
      <span>Check external sources against your document?</span>
      <button className="btn btn-secondary btn-sm" type="button" onClick={() => check.onCheck(turn.id)}>
        Check sources
      </button>
    </div>
  );
}

export function TurnView(props: TurnProps) {
  const { turn, docs, onAsk, busy } = props;
  return (
    <article className="turn">
      <div className="q">
        <span>{turn.question}</span>
      </div>
      {turn.status === "running" && <Working turn={turn} docs={docs} />}
      {turn.status === "reply" && turn.reply && <ReplyCard {...props} />}
      {turn.status === "clarify" && turn.clarify && <ClarifyCard {...props} />}
      {turn.status === "answered" && <Answer {...props} />}
      {turn.status === "answered" && <External turn={turn} check={props.check} />}
      {turn.status === "refusal" && turn.notice && (
        <div className="card notice lift" role="status">
          <Panda mood="unsure" size={64} />
          <div>
            <h3 className="h3">{turn.notice.title}</h3>
            <p>{turn.notice.body}</p>
            <Suggestions items={turn.notice.suggestions} docs={docs} onAsk={onAsk} busy={busy} />
          </div>
        </div>
      )}
      {turn.status === "declined" && turn.notice && (
        <div className="card notice decline lift" role="status">
          <span className="icon-badge" aria-hidden="true">
            <Icon name="shield-ban" size={24} stroke={1.75} />
          </span>
          <div>
            <h3 className="h3">{turn.notice.title}</h3>
            <p>{turn.notice.body}</p>
            <Suggestions items={turn.notice.suggestions} docs={docs} onAsk={onAsk} busy={busy} />
          </div>
        </div>
      )}
      {turn.status === "safety" && turn.safety && <Safety turn={turn} />}
      {turn.status === "error" && turn.error && <Failed turn={turn} onRetry={props.onRetry} />}
      {turn.status === "stopped" && <Stopped turn={turn} />}
    </article>
  );
}

/** Keeps the thread scrolled to the newest turn whenever its content grows. */
export function useStickToEnd() {
  const ref = useRef<HTMLDivElement>(null);
  const height = useRef(0);
  useEffect(() => {
    const el = ref.current;
    if (!el || el.scrollHeight === height.current) return;
    height.current = el.scrollHeight;
    if (typeof el.scrollTo === "function") el.scrollTo({ top: el.scrollHeight });
  });
  return ref;
}
