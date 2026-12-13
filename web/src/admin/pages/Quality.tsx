// Answer quality: port of design/mockups/netops-quality.html (approved) on live data from GET /api/admin/quality,
// without the three feedback blocks (Marked helpful, Feedback on answers, Answers marked not helpful): Cradle has
// no voting (PR 13 contract). Run evaluation starts one server side run; the page asks again every 10 s while it runs.
import { useEffect, useMemo, useRef, useState } from "react";
import type { Me } from "../../shared/session";
import { Icon, useBodyClass } from "../../shared/ui/primitives";
import { type EvalRun, type Period, type Quality as Data, loadQuality, startQualityRun } from "../api";
import { AreaChart, axisPicks, Spark } from "../charts";
import { axisLabel, clock, fmt, longDate, money, percent, shortDate } from "../format";
import { useLoad } from "../useLoad";
import Shell from "../Shell";
import { FormError, LoadError, Modal, Segmented } from "../ui";

const PERIODS: { value: Period; text: string }[] = [
  { value: 7, text: "7 days" },
  { value: 14, text: "14 days" },
  { value: 30, text: "30 days" },
];
/** How often the page asks again while a run is going. */
export const POLL_MS = 10_000;
const SPARK_RUNS = 7;

type Tone = "up" | "down" | "flat";
type Delta = { text: string; tone: Tone };

/** Answers with sources: "2 points on the previous period", "1 point lower". */
export function pointsDelta(value: number | null, previous: number | null): Delta {
  if (value === null || previous === null) return { text: "No earlier period", tone: "flat" };
  const d = Math.round(value * 100) - Math.round(previous * 100);
  if (d === 0) return { text: "No change", tone: "flat" };
  const points = Math.abs(d) === 1 ? "point" : "points";
  return d > 0 ? { text: `${d} ${points} on the previous period`, tone: "up" } : { text: `${-d} ${points} lower`, tone: "down" };
}

/** "0.94". */
const score = (v: number | null) => (v === null ? "" : v.toFixed(2));
/** "$1" for a whole amount, else "$1.80". */
const about = (usd: number) => (Number.isInteger(usd) ? `$${usd}` : money(usd));
const trend = (data: number[]): Tone => (data.length < 2 || data[data.length - 1] === data[0] ? "flat" : data[data.length - 1]! > data[0]! ? "up" : "down");

/** sparkTone: the evaluation cards keep a plain delta line and colour only the spark, as the mockup draws them. */
function Kpi({ label, icon, value, delta, spark, sparkTone = delta.tone }: { label: string; icon: string; value: string; delta: Delta; spark: (number | null)[]; sparkTone?: Tone }) {
  return (
    <div className="card kpi">
      <div className="top">
        <span className="label">{label}</span>
        <span className="ic">
          <Icon name={icon} size={16} />
        </span>
      </div>
      <div className="value">{value}</div>
      <div className={delta.tone === "flat" ? "delta" : `delta ${delta.tone}`}>
        {delta.tone !== "flat" && <Icon name={delta.tone === "up" ? "trending-up" : "trending-down"} size={13} />}
        {delta.text}
      </div>
      <Spark data={spark} tone={sparkTone} />
    </div>
  );
}

const NOT_RUN: Delta = { text: "Run an evaluation to see this", tone: "flat" };

function Result({ run }: { run: EvalRun }) {
  if (run.status === "running") return <span className="status off">Running</span>;
  if (run.status === "error")
    return (
      <span className="status risk" title={run.error ?? undefined}>
        Error
      </span>
    );
  if (run.passed === true) return <span className="status ok">Passed</span>;
  if (run.passed === false) return <span className="status warn">Below target</span>;
  return null;
}

function RunRow({ run }: { run: EvalRun }) {
  const scored = run.status === "done";
  const share = (v: number | null) => (scored && v !== null ? percent(v) : "");
  return (
    <tr>
      <td>{run.createdAt ? `${shortDate(run.createdAt)}, ${clock(run.createdAt)}` : ""}</td>
      <td>{run.gold.name}</td>
      <td className="right num">{scored ? score(run.faithful) : ""}</td>
      <td className="right num">{scored ? score(run.relevant) : ""}</td>
      <td className="right num">{share(run.citationsCorrect)}</td>
      <td className="right num">{share(run.refusalsCorrect)}</td>
      <td>
        <Result run={run} />
      </td>
    </tr>
  );
}

function Body({ data }: { data: Data }) {
  const a = data.answersWithSources;
  const series = a.series.map((v) => (v === null ? null : Math.round(v * 100)));
  const prev = a.prevSeries.map((v) => (v === null ? null : Math.round(v * 100)));
  const labels = a.labels.map(axisLabel);
  const values = series.filter((v): v is number => v !== null);
  const latest = data.latest;
  // Spark data: the last seven finished runs, oldest first, as the API sends them, else from the runs listed.
  const done = data.runs.filter((r) => r.status === "done").slice(0, SPARK_RUNS).reverse();
  const faithfulSpark = data.spark.faithful.length ? data.spark.faithful : done.map((r) => r.faithful).filter((v): v is number => v !== null);
  const refusalSpark = (data.spark.refusalsCorrect.length ? data.spark.refusalsCorrect : done.map((r) => r.refusalsCorrect).filter((v): v is number => v !== null)).map((v) =>
    Math.round(v * 100),
  );
  const delta = pointsDelta(a.value, a.previous);
  // The running run first, then the stored runs, each once.
  const rows = [...(data.running ? [data.running] : []), ...data.runs.filter((r) => r.id !== data.running?.id)];
  const count = data.gold.count ?? latest?.gold.count ?? null;

  return (
    <>
      <section className="kpis three" aria-label="Quality numbers">
        <Kpi label="Answers with sources" icon="shield-check" value={a.value === null ? "No answers yet" : percent(a.value)} delta={delta} spark={series} />
        <Kpi
          label="Faithful to sources"
          icon="check"
          value={latest && latest.faithful !== null ? score(latest.faithful) : "Not run"}
          delta={latest && latest.faithful !== null ? { text: `Judged on the gold set, ${longDate(latest.finishedAt ?? latest.createdAt)}`, tone: "flat" } : NOT_RUN}
          spark={latest ? faithfulSpark : []}
        />
        <Kpi
          label="Correct refusals"
          icon="search-x"
          value={latest && latest.refusalsCorrect !== null ? percent(latest.refusalsCorrect) : "Not run"}
          delta={latest && latest.refusalsCorrect !== null ? { text: "Said not in documents when it was not", tone: "flat" } : NOT_RUN}
          spark={latest ? refusalSpark : []}
          sparkTone={trend(refusalSpark)}
        />
      </section>

      <section className="card panel" style={{ marginBottom: 12 }}>
        <div className="panel-head">
          <div>
            <h2 className="h3">Answers with sources, by day</h2>
            <p className="small">Share of answers that cited at least one passage</p>
          </div>
          <div className="legend-inline">
            <span>
              <i style={{ background: "var(--olive-600)" }}></i>This period
            </span>
            <span>
              <i className="dash"></i>Previous
            </span>
          </div>
        </div>
        <AreaChart
          series={series}
          prev={prev}
          labels={labels}
          unit={(v) => `${fmt(v)}%`}
          label={
            values.length
              ? `Share of answers with sources, between ${Math.min(...values)} and ${Math.max(...values)} percent each day`
              : "No answers in this period."
          }
        />
        <div className="axis axis-4">
          {axisPicks(a.labels).map((d, i) => (
            <span key={`${d}-${i}`}>{axisLabel(d)}</span>
          ))}
        </div>
      </section>

      <section className="card panel" style={{ marginBottom: 12 }}>
        <div className="panel-head">
          <div className="runs-head">
            <h2 className="h3">Evaluation runs</h2>
            <p className="small">
              {count !== null ? `${fmt(count)} questions with known answers` : "Questions with known answers"}, scored by an independent judge model
            </p>
            {/* The disabled button's title is unreadable on phones, so the reason is also shown here. */}
            {!data.canRun.ok && data.canRun.reason && (
              <p className="small" data-testid="run-blocked">
                {data.canRun.reason}
              </p>
            )}
          </div>
        </div>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>Run</th>
                <th>Gold set</th>
                <th className="right">Faithful</th>
                <th className="right">Relevant</th>
                <th className="right">Citations correct</th>
                <th className="right">Refusals correct</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 && (
                <tr>
                  <td colSpan={7} className="small">
                    No evaluations yet. Run one to score the current setup.
                  </td>
                </tr>
              )}
              {rows.map((r) => (
                <RunRow key={r.id} run={r} />
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}

const loadPeriod = (k: { days: Period }, signal: AbortSignal) => loadQuality(k.days, signal);

export function Quality({ me }: { me: Me }) {
  useBodyClass("page-netops-quality");
  const [days, setDays] = useState<Period>(14);
  const [attempt, setAttempt] = useState(0);
  const key = useMemo(() => ({ days, attempt }), [days, attempt]);
  const { data, failed } = useLoad(key, loadPeriod);
  const dialog = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const running = data?.running ?? null;
  const runningId = running?.id ?? null;

  // While a run is going, ask again every 10 s, also after a failed ask (the last data stays on screen); the loop
  // ends when an answer shows no run going.
  useEffect(() => {
    if (!runningId) return undefined;
    const timer = setInterval(() => setAttempt((n) => n + 1), POLL_MS);
    return () => clearInterval(timer);
  }, [runningId]);

  const start = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    const done = await startQualityRun();
    setBusy(false);
    if (!done.ok) {
      setError(done.error);
      return;
    }
    dialog.current?.close();
    setAttempt((n) => n + 1);
  };

  const blocked = !data || !data.canRun.ok || !!running;
  const why = data ? (data.canRun.reason ?? (running ? "An evaluation is already running." : undefined)) : undefined;
  const minutes = data?.estimate.minutes ?? 5;
  const costUsd = data?.estimate.costUsd ?? 1;
  const goldName = data?.gold.name || "FDA labels, 32 questions";

  return (
    <Shell
      me={me}
      title="Answer quality"
      active="quality"
      sub="How often Cradle cites, stays faithful to its sources, and refuses when it should."
      actions={
        <>
          <Segmented label="Period" options={PERIODS} value={days} onChange={setDays} />
          <button
            className="btn btn-primary run-eval"
            type="button"
            disabled={blocked}
            title={blocked ? why : undefined}
            onClick={() => {
              setError(null);
              dialog.current?.showModal();
            }}
          >
            <Icon name="refresh-cw" size={16} />
            Run evaluation
          </button>
        </>
      }
    >
      {failed && !running ? <LoadError what="Answer quality" onRetry={() => setAttempt((n) => n + 1)} /> : data && <Body data={data} />}

      <Modal
        id="run-eval"
        dialog={dialog}
        icon="gauge"
        title="Run an evaluation"
        lead="Scores the current setup against questions with known answers."
        foot={
          <>
            <button className="btn btn-ghost" type="button" onClick={() => dialog.current?.close()}>
              Cancel
            </button>
            <button className="btn btn-primary" type="button" disabled={busy} onClick={() => void start()}>
              Start run
            </button>
          </>
        }
      >
        <div className="grid" style={{ display: "grid", gap: 12 }}>
          <label style={{ fontWeight: 600, fontSize: 14 }}>
            Gold set
            <select className="field" style={{ marginTop: 6 }}>
              <option>{goldName}</option>
            </select>
          </label>
          <ul className="consequences">
            <li>
              <Icon name="clock" size={16} />
              Takes about {minutes === 1 ? "1 minute" : `${fmt(minutes)} minutes`}. You can leave this page.
            </li>
            <li>
              <Icon name="gauge" size={16} />
              Costs about {about(costUsd)} in model use.
            </li>
            <li>
              <Icon name="shield-check" size={16} />
              Uses the independent judge model, never the answer model.
            </li>
          </ul>
        </div>
        <FormError text={error} />
      </Modal>
    </Shell>
  );
}
