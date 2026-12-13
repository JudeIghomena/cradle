// Netops overview: exact port of design/mockups/netops.html (approved 2026-12-12) on live data from
// GET /api/admin/overview and GET /api/admin/questions/recent. Names and question text are user supplied
// and render as React text only; a safety response hides both the person and the question.
import { type CSSProperties, useContext, useMemo, useState } from "react";
import type { Me } from "../../shared/session";
import { Avatar } from "../../shared/ui/Avatar";
import { Icon, PageSvg } from "../../shared/ui/primitives";
import { type Card, type Overview as Data, type Period, type RecentQuestion, loadOverview, loadRecentQuestions } from "../api";
import { AreaChart, axisPicks, busiest, Donut, Heat, Hist, Spark } from "../charts";
import { ago, axisLabel, cost, count, dayLabel, firstName, fmt, greeting, initialsOf, money, percent, seconds } from "../format";
import { inApp, NavContext } from "../nav";
import { useLoad } from "../useLoad";
import Shell from "../Shell";
import { LoadError, OutcomePill, Pager, Segmented, toneAt } from "../ui";

const PERIODS: { value: Period; text: string }[] = [
  { value: 7, text: "7 days" },
  { value: 14, text: "14 days" },
  { value: 30, text: "30 days" },
];
const RECENT_SIZE = 5;
const HIGHLIGHT = [1, 3, 5, 2];

type Delta = { text: string; tone: "up" | "down" | "flat" };

/** Questions: "18% on the previous 14 days". */
export function changeDelta(card: Card, days: number): Delta {
  const { value, previous } = card;
  if (value === null || previous === null) return { text: "No earlier period", tone: "flat" };
  if (previous === 0) return value === 0 ? { text: "No change", tone: "flat" } : { text: `None in the previous ${days} days`, tone: "up" };
  const pct = Math.round(((value - previous) / previous) * 100);
  if (pct === 0) return { text: "No change", tone: "flat" };
  return pct > 0
    ? { text: `${pct}% on the previous ${days} days`, tone: "up" }
    : { text: `${-pct}% below the previous ${days} days`, tone: "down" };
}

/** After "2,406 in 14 days": ", 18% more than the 14 days before", or nothing without a comparison. */
export function periodChange(total: number, previous: number, days: number): string {
  if (previous <= 0) return "";
  const pct = Math.round(((total - previous) / previous) * 100);
  if (pct === 0) return `, the same as the ${days} days before`;
  return `, ${Math.abs(pct)}% ${pct > 0 ? "more" : "fewer"} than the ${days} days before`;
}

/** Active users: "9 more". */
function moreDelta({ value, previous }: Card): Delta {
  if (value === null || previous === null) return { text: "No earlier period", tone: "flat" };
  const d = Math.round(value - previous);
  if (d === 0) return { text: "No change", tone: "flat" };
  return d > 0 ? { text: `${fmt(d)} more`, tone: "up" } : { text: `${fmt(-d)} fewer`, tone: "down" };
}

/** Cited answers: "2 points up". */
function pointsDelta({ value, previous }: Card): Delta {
  if (value === null || previous === null) return { text: "No earlier period", tone: "flat" };
  const d = Math.round(value * 100) - Math.round(previous * 100);
  if (d === 0) return { text: "No change", tone: "flat" };
  const points = Math.abs(d) === 1 ? "point" : "points";
  return d > 0 ? { text: `${d} ${points} up`, tone: "up" } : { text: `${-d} ${points} down`, tone: "down" };
}

/** Median answer time: "0.2 s slower" reads as bad, "0.1 s faster" as good. */
function timeDelta({ value, previous }: Card): Delta {
  if (value === null || previous === null) return { text: "No earlier period", tone: "flat" };
  const d = Math.round((value - previous) / 100) / 10;
  if (d === 0) return { text: "No change", tone: "flat" };
  return d > 0 ? { text: `${d.toFixed(1)} s slower`, tone: "down" } : { text: `${(-d).toFixed(1)} s faster`, tone: "up" };
}

function Kpi({ label, icon, value, delta, spark }: { label: string; icon: string; value: string; delta: Delta; spark: (number | null)[] }) {
  return (
    <div className="card kpi lift">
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
      <Spark data={spark} tone={delta.tone} />
    </div>
  );
}

/** The welcome banner's sentence, from yesterday's numbers. */
export function heroText(g: Data["greeting"]): string {
  const first = `Cradle answered ${count(g.yesterdayQuestions, "question")} yesterday${g.busiestDay ? ", its busiest day so far" : ""}.`;
  const limit =
    g.atLimitToday === 0 ? "Nobody reached their daily limit" : `${count(g.atLimitToday, "person", "people")} reached their daily limit`;
  const failed = g.failedYesterday === 0 ? "no answers failed" : `${count(g.failedYesterday, "answer")} failed`;
  return `${first} ${limit} and ${failed}.`;
}

const loadRecent = (k: { offset: number }, signal: AbortSignal): Promise<{ items: RecentQuestion[]; total: number }> =>
  loadRecentQuestions(RECENT_SIZE, k.offset, signal);
const loadPeriod = (k: { days: Period }, signal: AbortSignal) => loadOverview(k.days, signal);

function Recent() {
  const [offset, setOffset] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const key = useMemo(() => ({ offset, attempt }), [offset, attempt]);
  const { data: page, failed } = useLoad(key, loadRecent);
  const push = useContext(NavContext);

  return (
    <section className="card panel">
      <div className="panel-head">
        <h2 className="h3">Recent questions</h2>
        <a className="btn btn-secondary btn-sm" href="/questions" onClick={(e) => inApp(e, push, "/questions")}>
          See all
        </a>
      </div>
      {failed && <LoadError what="Recent questions" onRetry={() => setAttempt((n) => n + 1)} />}
      {!failed && page && (
        <>
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>User</th>
                  <th style={{ width: "100%" }}>Question</th>
                  <th>Result</th>
                  <th className="right">Time</th>
                  <th className="right">Cost</th>
                  <th className="right">When</th>
                </tr>
              </thead>
              <tbody>
                {page.items.map((q) => (
                  <tr key={q.id}>
                    <td>
                      {q.user ? (
                        <div className="user">
                          <Avatar url={q.user.avatarUrl} initials={q.user.initials || initialsOf(q.user.name, "")} />
                          <b>{q.user.name}</b>
                        </div>
                      ) : (
                        <div className="user">
                          <span className="avatar">
                            <Icon name="lock" size={14} />
                          </span>
                          <b>Hidden</b>
                        </div>
                      )}
                    </td>
                    <td className="q-text">{q.user ? q.question : "Hidden for privacy: safety response shown"}</td>
                    <td>
                      <OutcomePill outcome={q.outcome} sources={q.sources} label={q.label} />
                    </td>
                    <td className="right num">{q.latencyMs === null ? "" : seconds(q.latencyMs)}</td>
                    <td className="right num">{q.costUsd === null ? "" : cost(q.costUsd)}</td>
                    <td className="right small">{ago(q.createdAt)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Pager offset={offset} size={RECENT_SIZE} total={page.total} onPage={setOffset} />
        </>
      )}
    </section>
  );
}

function Body({ data, me }: { data: Data; me: Me }) {
  const push = useContext(NavContext);
  const { days, cards, outcomes, perDay, answerTime } = data;
  const series = perDay.map((d) => d.questions);
  const prev = perDay.map((d) => d.previous);
  const labels = perDay.map((d) => dayLabel(d.date));
  const total = series.reduce((s, v) => s + v, 0);
  const prevTotal = prev.reduce<number>((s, v) => s + (v ?? 0), 0);
  const peak = series.length ? Math.max(...series) : 0;
  const ended = outcomes.answered + outcomes.refused + outcomes.safety + outcomes.failed;
  const share = (v: number) => (ended ? `${Math.round((v / ended) * 1000) / 10} percent` : "0 percent");
  const spend = cards.spendUsd;
  const when = busiest(data.heatmap);
  const marks = [
    ...(answerTime.median !== null ? [{ at: Math.round(answerTime.median * 10) / 10, label: "Median" }] : []),
    ...(answerTime.p95 !== null ? [{ at: Math.round(answerTime.p95 * 10) / 10, label: "95th" }] : []),
  ];

  return (
    <>
      <section className="hero card" aria-label="Today">
        <div className="hero-text">
          <h2 className="h2">
            {greeting()}, {firstName(me.name, me.email)}
          </h2>
          <p>{heroText(data.greeting)}</p>
          <div className="hero-actions">
            <a className="btn btn-primary btn-sm" href="/users" onClick={(e) => inApp(e, push, "/users")}>
              <Icon name="users" size={15} />
              Review limits
            </a>
            <a className="btn btn-secondary btn-sm" href="/questions" onClick={(e) => inApp(e, push, "/questions")}>
              <Icon name="gauge" size={15} />
              See failed answers
            </a>
          </div>
        </div>
        <div className="hero-photo" aria-hidden="true"></div>
      </section>

      <section className="kpis" aria-label="Key numbers">
        <Kpi
          label="Questions"
          icon="message-square"
          value={cards.questions.value === null ? "0" : fmt(cards.questions.value)}
          delta={changeDelta(cards.questions, days)}
          spark={cards.questions.spark}
        />
        <Kpi
          label="Active users"
          icon="users"
          value={fmt(cards.activeUsers.value ?? 0)}
          delta={moreDelta(cards.activeUsers)}
          spark={cards.activeUsers.spark}
        />
        <Kpi
          label="Cited answers"
          icon="shield-check"
          value={percent(cards.citedShare.value ?? 0)}
          delta={pointsDelta(cards.citedShare)}
          spark={cards.citedShare.spark}
        />
        <Kpi
          label="Median answer time"
          icon="clock"
          value={seconds(cards.medianAnswerMs.value ?? 0)}
          delta={timeDelta(cards.medianAnswerMs)}
          spark={cards.medianAnswerMs.spark}
        />
        <Kpi
          label="Model spend"
          icon="gauge"
          value={money(spend.value ?? 0)}
          delta={{ text: `${cost(spend.perQuestion ?? 0)} a question`, tone: "flat" }}
          spark={spend.spark}
        />
      </section>

      <div className="grid2">
        <section className="card panel">
          <div className="panel-head">
            <div>
              <h2 className="h3">Questions per day</h2>
              <p className="small">
                {fmt(total)} in {days} days{periodChange(total, prevTotal, days)}
              </p>
            </div>
            <div className="legend-inline">
              <span>
                <i style={{ background: "var(--olive-600)" }}></i>This period
              </span>
              <span>
                <i className="dash"></i>Previous {days} days
              </span>
            </div>
          </div>
          <AreaChart
            series={series}
            prev={prev}
            labels={labels}
            label={
              series.length
                ? `Questions per day over the last ${days} days, peaking at ${fmt(peak)} on ${labels[series.indexOf(peak)]}.`
                : "No questions in this period."
            }
          />
          <div className="axis axis-4">
            {axisPicks(perDay).map((d) => (
              <span key={d.date}>{axisLabel(d.date)}</span>
            ))}
          </div>
        </section>

        <section className="card panel">
          <div className="panel-head">
            <h2 className="h3">How questions ended</h2>
            <span className="small">{fmt(ended)} total</span>
          </div>
          <div className="donut-row">
            <Donut
              label={`${share(outcomes.answered)} answered with sources, ${share(outcomes.refused)} not in documents, ${share(outcomes.safety)} safety response, ${share(outcomes.failed)} failed`}
              parts={[
                { v: outcomes.answered, c: "var(--olive-600)" },
                { v: outcomes.refused, c: "var(--olive-300)" },
                { v: outcomes.safety, c: "var(--ink)" },
                { v: outcomes.failed, c: "var(--risk)" },
              ]}
            />
            <div className="legend">
              <div>
                <span className="sw" style={{ background: "var(--olive-600)" }}></span>Answered with sources<span className="v">{fmt(outcomes.answered)}</span>
              </div>
              <div>
                <span className="sw" style={{ background: "var(--olive-300)" }}></span>Not in documents<span className="v">{fmt(outcomes.refused)}</span>
              </div>
              <div>
                <span className="sw" style={{ background: "var(--ink)" }}></span>Safety response<span className="v">{fmt(outcomes.safety)}</span>
              </div>
              <div>
                <span className="sw" style={{ background: "var(--risk)" }}></span>Failed<span className="v">{fmt(outcomes.failed)}</span>
              </div>
            </div>
          </div>
        </section>
      </div>

      <div className="grid2 even">
        <section className="card panel">
          <div className="panel-head">
            <div>
              <h2 className="h3">When people ask</h2>
              <p className="small">{when ? `${when}, Chicago time` : "No questions yet, Chicago time"}</p>
            </div>
            <div className="heat-key">
              <span>Fewer</span>
              <i style={{ "--v": 0.1 } as CSSProperties}></i>
              <i style={{ "--v": 0.4 } as CSSProperties}></i>
              <i style={{ "--v": 0.7 } as CSSProperties}></i>
              <i style={{ "--v": 1 } as CSSProperties}></i>
              <span>More</span>
            </div>
          </div>
          <Heat grid={data.heatmap} label={`Heatmap of questions by weekday and two hour block, Chicago time. ${when ?? "No questions yet"}.`} />
        </section>
        <section className="card panel">
          <div className="panel-head">
            <div>
              <h2 className="h3">Answer time</h2>
              <p className="small">From pressing send to the last word</p>
            </div>
            <span className="pill">Target under 4 s</span>
          </div>
          <Hist
            bins={answerTime.bins}
            step={answerTime.step}
            marks={marks}
            label={
              marks.length ? `Answer times. ${marks.map((m) => `${m.label === "95th" ? "95th percentile" : m.label} ${m.at} seconds`).join(", ")}.` : "No answer times yet."
            }
          />
        </section>
      </div>

      <section className="card panel" style={{ marginBottom: 12 }}>
        <div className="panel-head">
          <h2 className="h3">Most cited documents</h2>
          <a className="btn btn-secondary btn-sm" href="/library" onClick={(e) => inApp(e, push, "/library")}>
            Open library
          </a>
        </div>
        <div className="doc-cards">
          {data.topDocuments.slice(0, 4).map((d, i) => (
            <div className="doc-card" key={d.id || i}>
              <div className="cover">
                <PageSvg hl={HIGHLIGHT[i]} tone={toneAt(i)} />
              </div>
              <b>{d.title}</b>
              <small>
                {count(d.citations, "citation")}
                {d.pages !== null ? `, ${count(d.pages, "page")}` : ""}
              </small>
            </div>
          ))}
        </div>
      </section>

      <Recent />
    </>
  );
}

export function Overview({ me }: { me: Me }) {
  const [days, setDays] = useState<Period>(14);
  const [attempt, setAttempt] = useState(0);
  const key = useMemo(() => ({ days, attempt }), [days, attempt]);
  const { data, failed } = useLoad(key, loadPeriod);

  const env = data?.environment;
  return (
    <Shell
      me={me}
      title="Overview"
      active="overview"
      sub={`Last ${days} days${env ? `, ${env}` : ""}`}
      actions={<Segmented label="Period" options={PERIODS} value={days} onChange={setDays} />}
    >
      {failed ? <LoadError what="The overview" onRetry={() => setAttempt((n) => n + 1)} /> : data && <Body data={data} me={me} />}
    </Shell>
  );
}
