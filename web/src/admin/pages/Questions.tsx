// Netops questions: exact port of design/mockups/netops-questions.html: the period switch, Export CSV,
// the safety note, search, filters, the question table with pages and the detail sheet with sources and
// timing. Questions, answers, names and titles are user supplied and render as React text only. A safety
// response or declined request never shows a person or a question and never opens a detail.
import { useContext, useEffect, useLayoutEffect, useMemo, useState } from "react";
import type { Me } from "../../shared/session";
import { Avatar } from "../../shared/ui/Avatar";
import { Icon, PageSvg, useBodyClass } from "../../shared/ui/primitives";
import { inline } from "../../user/chat/answer";
import type { Passage } from "../../user/chat/types";
import {
  type Period,
  type QuestionDetail,
  type QuestionFilter,
  type QuestionList,
  type QuestionRow,
  loadQuestion,
  loadQuestions,
  questionsCsv,
} from "../api";
import { clock, cost, count, fmt, initialsOf, modelName, seconds, shortDate, timeOrDate } from "../format";
import { inApp, NavContext } from "../nav";
import Shell from "../Shell";
import { useLoad } from "../useLoad";
import { LoadError, OutcomePill, Pager, Segmented } from "../ui";

export const PAGE_SIZE = 20;
const DEBOUNCE_MS = 250;

const FILTERS: { id: QuestionFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "cited", label: "Cited" },
  { id: "not_in_documents", label: "Not in documents" },
  { id: "safety", label: "Safety" },
  { id: "failed", label: "Failed" },
];

const PERIODS: { value: Period; text: string }[] = [
  { value: 7, text: "7 days" },
  { value: 14, text: "14 days" },
  { value: 30, text: "30 days" },
];

/** "70 ms" under a second, "1.52 s" from one; a dash for a stage that was not measured. */
export function stageTime(ms: number | null): string {
  if (ms === null) return "-";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(2)} s`;
}

/** The leading section number of a source ("2.1" from "2.1 Recommended dosing"), else its number. */
const chipOf = (section: string, n: number) => /^\d+(?:\.\d+)*/.exec(section.trim())?.[0] ?? String(n);

const STAGES = [
  { key: "safetyMs", label: "Safety check", color: "var(--olive-300)" },
  { key: "searchMs", label: "Search", color: "var(--olive-500)" },
  { key: "writeMs", label: "Writing the answer", color: "var(--olive-700)" },
] as const;

function Timing({ detail, latencyMs }: { detail: QuestionDetail; latencyMs: number | null }) {
  const t = detail.timing;
  const total = t.totalMs ?? latencyMs;
  const known = STAGES.reduce((sum, s) => sum + (t[s.key] ?? 0), 0);
  const base = Math.max(total ?? 0, known) || 1;
  return (
    <div>
      <p className="small" style={{ fontWeight: 600, margin: "0 0 4px" }}>
        {total !== null ? `Where the ${seconds(total).replace(" s", " seconds")} went` : "Where the time went"}
      </p>
      <div className="timing">
        {STAGES.map((s) => {
          const ms = t[s.key];
          return ms === null ? null : <i key={s.key} style={{ width: `${(ms / base) * 100}%`, background: s.color }}></i>;
        })}
      </div>
      <div className="legend small-legend">
        {STAGES.map((s) => (
          <div key={s.key}>
            <span className="sw" style={{ background: s.color }}></span>
            {s.label}
            <span className="v">{stageTime(t[s.key])}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function outcomeText(d: QuestionDetail): string {
  if (d.outcome === "answered") return `Answered with ${count(d.sources.length, "source")}`;
  if (d.outcome === "refused") return "Not in documents";
  if (d.outcome === "failed") return "Failed";
  return "Other";
}

function when(iso: string): string {
  const time = clock(iso);
  if (!time) return "";
  return new Date(iso).toDateString() === new Date().toDateString() ? `Today at ${time}` : `${shortDate(iso)} at ${time}`;
}

type SheetProps = { row: QuestionRow; open: boolean; detail: QuestionDetail | null; missing: boolean; onClose: () => void };

/** The question sheet (aside.drawer). */
function Sheet({ row, open, detail, missing, onClose }: SheetProps) {
  const push = useContext(NavContext);
  const [copied, setCopied] = useState(false);
  const user = detail?.user ?? row.user;
  const name = user ? user.name || user.email : "";
  const passages = useMemo(
    () =>
      new Map<number, Passage>(
        (detail?.sources ?? []).map((s) => [
          s.n,
          {
            number: s.n,
            document_id: "",
            document_title: s.documentTitle,
            section: s.section,
            page_start: s.page,
            page_end: s.page,
            excerpt: "",
            chip: chipOf(s.section, s.n),
          },
        ]),
      ),
    [detail],
  );
  const searched = detail?.documentsSearched;
  const path = user?.id ? `/users/${encodeURIComponent(user.id)}` : null;

  const copy = async () => {
    if (!detail?.requestId) return;
    try {
      await navigator.clipboard.writeText(detail.requestId);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  return (
    <aside className="card drawer" aria-labelledby="qd" inert={!open}>
      <div className="top">
        {user ? <Avatar url={user.avatarUrl} initials={user.initials || initialsOf(user.name, user.email)} /> : <span className="avatar"></span>}
        <div>
          <h2 className="h3" id="qd">
            {name ? `Question from ${name}` : "Question"}
          </h2>
          <span className="small">
            {[when(row.at), searched != null ? count(searched, "document") + " searched" : ""].filter(Boolean).join(", ")}
          </span>
        </div>
        <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Close" onClick={onClose}>
          <Icon name="x" />
        </button>
      </div>
      {missing && <p className="small">This question is no longer available.</p>}
      {detail && (
        <>
          <span className={detail.outcome === "answered" ? "status ok" : detail.outcome === "refused" ? "status off" : "status risk"} style={{ alignSelf: "flex-start" }}>
            {outcomeText(detail)}
          </span>
          <div>
            <p className="small" style={{ fontWeight: 600, margin: "0 0 6px" }}>
              Question
            </p>
            <div className="inset" style={{ padding: "12px 14px", fontSize: 14.5 }}>
              {detail.question}
            </div>
          </div>
          {detail.answer && (
            <div>
              <p className="small" style={{ fontWeight: 600, margin: "0 0 6px" }}>
                Answer
              </p>
              <p className="body" style={{ margin: 0, fontSize: 14, whiteSpace: "pre-line" }}>
                {inline(detail.answer, passages).map((part, i) =>
                  part.kind === "text" ? (
                    <span key={i}>{part.text}</span>
                  ) : (
                    <span key={i}>
                      {" "}
                      <span className="cite" title={passages.get(part.n)?.document_title}>
                        {part.chip}
                      </span>
                    </span>
                  ),
                )}
              </p>
            </div>
          )}
          {detail.sources.length > 0 && (
            <div>
              <p className="small" style={{ fontWeight: 600, margin: "0 0 8px" }}>
                Sources
              </p>
              <div className="recent-docs">
                {detail.sources.map((s, i) => (
                  <span key={`${s.n}-${i}`} className="thumb" title={[s.documentTitle, s.section, s.page !== null ? `page ${s.page}` : ""].filter(Boolean).join(", ")}>
                    <PageSvg hl={(i * 2 + 2) % 8} />
                  </span>
                ))}
              </div>
            </div>
          )}
          <Timing detail={detail} latencyMs={row.latencyMs} />
          <dl className="kv">
            <dt>Answer model</dt>
            <dd>{detail.model ? modelName(detail.model) : "-"}</dd>
            <dt>Tokens in, out</dt>
            <dd>{`${detail.tokensIn !== null ? fmt(detail.tokensIn) : "-"}, ${detail.tokensOut !== null ? fmt(detail.tokensOut) : "-"}`}</dd>
            <dt>Cost</dt>
            <dd>{detail.costUsd !== null ? cost(detail.costUsd) : "-"}</dd>
            <dt>Request</dt>
            <dd className="mono">{detail.requestId ?? "-"}</dd>
          </dl>
        </>
      )}
      <div className="actions-row">
        {path ? (
          <a className="btn btn-secondary btn-sm" href={path} onClick={(e) => inApp(e, push, path)}>
            <Icon name="users" size={15} />
            View person
          </a>
        ) : (
          <span></span>
        )}
        <button className="btn btn-secondary btn-sm" type="button" disabled={!detail?.requestId} onClick={() => void copy()}>
          <Icon name="copy" size={15} />
          {copied ? "Request copied" : "Copy request"}
        </button>
      </div>
    </aside>
  );
}

type Query = { days: Period; filter: QuestionFilter; q: string; offset: number; attempt: number };

const readQuestions = (q: Query, signal: AbortSignal) =>
  loadQuestions({ days: q.days, filter: q.filter, q: q.q, limit: PAGE_SIZE, offset: q.offset }, signal);
type Loaded = { id: string | null; detail: QuestionDetail | null };
const readQuestion = async (k: { id: string | null }, signal: AbortSignal): Promise<Loaded> => ({
  id: k.id,
  detail: k.id ? await loadQuestion(k.id, signal) : null,
});

function HiddenRow({ row }: { row: QuestionRow }) {
  return (
    <tr>
      <td className="small">{timeOrDate(row.at)}</td>
      <td>
        <div className="user">
          <span className="avatar" style={{ background: "var(--inset-strong)", color: "var(--muted)" }}>
            <Icon name="lock" size={14} />
          </span>
          <div>
            <b>Hidden</b>
          </div>
        </div>
      </td>
      <td className="q-cell">
        <span className="hidden-q">Hidden for privacy: safety response shown</span>
      </td>
      <td>
        <span className="status risk">Safety response</span>
      </td>
      <td className="right num hide-m">{row.latencyMs !== null ? seconds(row.latencyMs) : ""}</td>
      <td className="right num hide-m">{row.tokens !== null ? fmt(row.tokens) : ""}</td>
      <td className="right num">{row.costUsd !== null ? cost(row.costUsd) : ""}</td>
    </tr>
  );
}

export function Questions({ me }: { me: Me }) {
  useBodyClass("page-netops-questions");
  const [text, setText] = useState("");
  const [query, setQuery] = useState<Query>({ days: 14, filter: "all", q: "", offset: 0, attempt: 0 });
  const { data: list, failed } = useLoad<Query, QuestionList>(query, readQuestions);
  const [selected, setSelected] = useState<string | null>(null);
  const detailKey = useMemo(() => ({ id: selected }), [selected]);
  const { data: loaded } = useLoad<{ id: string | null }, Loaded>(detailKey, readQuestion);

  const row = list?.items.find((q) => q.id === selected && !q.hidden) ?? null;
  const [lastRow, setLastRow] = useState<QuestionRow | null>(null);
  if (row && row !== lastRow) setLastRow(row);
  const open = row !== null;

  useLayoutEffect(() => {
    document.body.classList.toggle("drawer-collapsed", !open);
    return () => document.body.classList.remove("drawer-collapsed");
  }, [open]);

  useEffect(() => {
    const timer = setTimeout(() => {
      const q = text.trim();
      setQuery((cur) => (cur.q === q ? cur : { ...cur, q, offset: 0 }));
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text]);

  // The subtitle counts every question in the period: remembered from an unsearched load.
  const [everyone, setEveryone] = useState<{ days: Period; all: number } | null>(null);
  if (list && list.q === "" && (everyone?.all !== list.counts.all || everyone.days !== query.days)) setEveryone({ days: query.days, all: list.counts.all });

  const forRow = !!lastRow && loaded?.id === lastRow.id;
  const shownDetail = forRow ? loaded!.detail : null;
  // Answered 404: the question is gone (or was never one an admin may read).
  const missing = forRow && loaded!.detail === null;

  return (
    <Shell
      me={me}
      title="Questions"
      active="questions"
      sub={
        everyone && everyone.days === query.days
          ? `${fmt(everyone.all)} in the last ${query.days} days. Click a row for the full answer, sources and timing.`
          : undefined
      }
      actions={
        <>
          <Segmented<Period>
            label="Period"
            options={PERIODS}
            value={query.days}
            onChange={(days) => setQuery((cur) => ({ ...cur, days, offset: 0 }))}
          />
          <a className="btn btn-secondary" href={questionsCsv(query.days, query.filter, query.q)} download>
            <Icon name="file-text" size={16} />
            Export CSV
          </a>
        </>
      }
    >
      <div
        className="card inset"
        style={{
          display: "flex",
          gap: 12,
          alignItems: "center",
          padding: "12px 16px",
          marginBottom: 14,
          background: "var(--olive-50)",
          border: 0,
          boxShadow: "none",
          fontSize: 13.5,
          color: "var(--ink-2)",
        }}
      >
        <Icon name="shield-check" size={16} />
        Questions that led to a safety response are never shown to admins. Only the outcome is counted.
      </div>
      <div className="toolbar">
        <label className="search">
          <span className="sr-only">Search questions</span>
          <Icon name="search" size={16} />
          <input className="field" type="search" maxLength={200} placeholder="Search question text or person" value={text} onChange={(e) => setText(e.target.value)} />
        </label>
        {FILTERS.map((f) => (
          <button
            key={f.id}
            className={query.filter === f.id ? "chip on" : "chip"}
            type="button"
            aria-pressed={query.filter === f.id}
            onClick={() => setQuery((cur) => ({ ...cur, filter: f.id, offset: 0 }))}
          >
            {f.label} {list ? fmt(list.counts[f.id]) : ""}
          </button>
        ))}
      </div>
      <section className="card panel" style={{ padding: "6px 8px" }}>
        {failed && <LoadError what="Questions" onRetry={() => setQuery((cur) => ({ ...cur, attempt: cur.attempt + 1 }))} />}
        {!failed && list && (
          <>
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Person</th>
                    <th style={{ width: "100%" }}>Question</th>
                    <th>Outcome</th>
                    <th className="right hide-m">Time to answer</th>
                    <th className="right hide-m">Tokens</th>
                    <th className="right">Cost</th>
                  </tr>
                </thead>
                <tbody>
                  {list.items.length === 0 && (
                    <tr>
                      <td colSpan={7} className="small">
                        {query.q ? `No questions match "${query.q}".` : "No questions in this period."}
                      </td>
                    </tr>
                  )}
                  {list.items.map((q) =>
                    q.hidden ? (
                      <HiddenRow key={q.id} row={q} />
                    ) : (
                      <tr
                        key={q.id}
                        className={q.id === selected ? "row-link on" : "row-link"}
                        tabIndex={0}
                        aria-label={`Open the question from ${q.user?.name || q.user?.email || "this person"}`}
                        onClick={() => setSelected(q.id)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            setSelected(q.id);
                          }
                        }}
                      >
                        <td className="small">{timeOrDate(q.at)}</td>
                        <td>
                          <div className="user">
                            {q.user ? (
                              <Avatar url={q.user.avatarUrl} initials={q.user.initials || initialsOf(q.user.name, q.user.email)} />
                            ) : (
                              <span className="avatar"></span>
                            )}
                            <div>
                              <b>{q.user ? q.user.name || q.user.email : ""}</b>
                            </div>
                          </div>
                        </td>
                        <td className="q-cell">
                          <b>{q.question ?? ""}</b>
                        </td>
                        <td>
                          <OutcomePill outcome={q.outcome} sources={q.sources} label={null} short />
                        </td>
                        <td className="right num hide-m">{q.latencyMs !== null ? seconds(q.latencyMs) : ""}</td>
                        <td className="right num hide-m">{q.tokens !== null ? fmt(q.tokens) : ""}</td>
                        <td className="right num">{q.costUsd !== null ? cost(q.costUsd) : ""}</td>
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
            </div>
            <Pager offset={query.offset} size={PAGE_SIZE} total={list.total} onPage={(offset) => setQuery((cur) => ({ ...cur, offset }))} />
          </>
        )}
      </section>

      {lastRow && (
        <Sheet
          key={lastRow.id}
          row={lastRow}
          open={open}
          detail={shownDetail}
          missing={missing}
          onClose={() => setSelected(null)}
        />
      )}
    </Shell>
  );
}
