// Netops person page: exact port of design/mockups/netops-person.html (approved 2026-12-12) on
// GET /api/admin/users/{id}. Names, questions, document titles and reasons are user supplied and render
// as React text only; a safety response's question is never shown.
import { useContext, useMemo, useRef, useState } from "react";
import type { Me } from "../../shared/session";
import { NotFound } from "../../shared/ui/States";
import { Icon, PageSvg, useBodyClass } from "../../shared/ui/primitives";
import { type PersonDetail, loadPerson } from "../api";
import { AreaChart, axisPicks, Donut, Spark } from "../charts";
import { ago, axisLabel, clock, cost, count, firstName, fmt, handle, longDate, money, percent, timeOrDate } from "../format";
import { inApp, NavContext } from "../nav";
import Shell from "../Shell";
import { useLoad } from "../useLoad";
import { LoadError, OutcomePill, StatusPill, toneAt } from "../ui";
import { LimitDialog, SuspendDialog, UnsuspendDialog } from "./PersonDialogs";

/** "3 times their usual", "20% above their usual", "About their usual". */
export function usualText(questions: number, usual: number | null): { text: string; tone: "up" | "down" | "flat" } {
  if (usual === null || usual <= 0) return { text: questions ? "New this period" : "No questions yet", tone: "flat" };
  const ratio = questions / usual;
  if (ratio >= 2) return { text: `${Math.round(ratio)} times their usual`, tone: "up" };
  const pct = Math.round((ratio - 1) * 100);
  if (Math.abs(pct) < 5) return { text: "About their usual", tone: "flat" };
  return pct > 0 ? { text: `${pct}% above their usual`, tone: "up" } : { text: `${-pct}% below their usual`, tone: "down" };
}

/** "Above the 91% average". */
function citedText(share: number | null, average: number | null): string {
  if (share === null) return "No answers yet";
  if (average === null) return "No average yet";
  const a = Math.round(average * 100);
  const s = Math.round(share * 100);
  return s > a ? `Above the ${a}% average` : s < a ? `Below the ${a}% average` : `Same as the ${a}% average`;
}

function readingText(reading: number, added: number): string {
  if (added === 0) return "None yet";
  if (reading === 0) return "All ready";
  return reading === 1 ? "One still reading" : `${fmt(reading)} still reading`;
}

/** An entry of "Admin actions on this account": icon, colour and title by audit action. */
export function actionView(a: PersonDetail["actions"][number]): { icon: string; color: string; title: string } {
  switch (a.action) {
    case "user.limit": {
      if (a.to === null) return { icon: "gauge", color: "var(--warn)", title: "Limit set to the default" };
      if (a.from === null) return { icon: "gauge", color: "var(--warn)", title: `Limit set to ${fmt(a.to)}` };
      return { icon: "gauge", color: "var(--warn)", title: `Limit ${a.to > a.from ? "raised" : "lowered"} from ${fmt(a.from)} to ${fmt(a.to)}` };
    }
    case "user.suspend":
      return { icon: "ban", color: "var(--risk)", title: "Suspended" };
    case "user.unsuspend":
      return { icon: "shield-check", color: "var(--olive-700)", title: "Suspension lifted" };
    default:
      return { icon: "history", color: "var(--muted)", title: a.action.replace(/^user\./, "").replace(/[._]/g, " ").replace(/^./, (c) => c.toUpperCase()) };
  }
}

/** "ops-ada, today at 11:02. Formulary review this week." */
function actionLine(a: PersonDetail["actions"][number]): string {
  const d = new Date(a.createdAt);
  const today = !Number.isNaN(d.getTime()) && d.toDateString() === new Date().toDateString();
  const when = today ? `today at ${clock(a.createdAt)}` : longDate(a.createdAt);
  const who = [handle(a.actor), when].filter(Boolean).join(", ");
  return a.reason ? `${who}. ${a.reason}` : who;
}

function docStatus(status: string): { text: string; tone: string } {
  if (status === "ready") return { text: "Ready", tone: "ok" };
  if (status === "failed") return { text: "Failed", tone: "risk" };
  return { text: "Reading", tone: "warn" };
}

function Body({ p }: { p: PersonDetail }) {
  const push = useContext(NavContext);
  const first = firstName(p.name, p.email);
  const usual = usualText(p.questions14d, p.usual14d);
  const series = p.perDay.map((d) => d.questions);
  const labels = p.perDay.map((d) => axisLabel(d.date));
  const ended = p.outcomes.answered + p.outcomes.refused + p.outcomes.safety + p.outcomes.failed;
  const peak = series.length ? Math.max(...series) : 0;
  const parts = [
    { key: "answered", label: "With sources", v: p.outcomes.answered, c: "var(--olive-600)" },
    { key: "refused", label: "Not in documents", v: p.outcomes.refused, c: "var(--olive-300)" },
    { key: "safety", label: "Safety response", v: p.outcomes.safety, c: "var(--ink)" },
    { key: "failed", label: "Failed", v: p.outcomes.failed, c: "var(--risk)" },
  ].filter((x) => x.v > 0 || x.key === "answered");

  return (
    <>
      <section className="kpis four" aria-label={`${first}'s numbers`}>
        <div className="card kpi">
          <div className="top">
            <span className="label">Questions, 14 days</span>
            <span className="ic">
              <Icon name="message-square" size={16} />
            </span>
          </div>
          <div className="value">{fmt(p.questions14d)}</div>
          <div className={usual.tone === "flat" ? "delta" : `delta ${usual.tone}`}>
            {usual.tone !== "flat" && <Icon name={usual.tone === "up" ? "trending-up" : "trending-down"} size={13} />}
            {usual.text}
          </div>
          <Spark data={p.questionsSpark.length ? p.questionsSpark : series} tone={usual.tone} />
        </div>
        <div className="card kpi">
          <div className="top">
            <span className="label">Answers with sources</span>
            <span className="ic">
              <Icon name="shield-check" size={16} />
            </span>
          </div>
          <div className="value">{p.citedShare !== null ? percent(p.citedShare) : "None"}</div>
          <div className="delta">{citedText(p.citedShare, p.appCitedShare)}</div>
          <Spark data={p.citedSpark} tone="flat" />
        </div>
        <div className="card kpi">
          <div className="top">
            <span className="label">Documents added</span>
            <span className="ic">
              <Icon name="upload" size={16} />
            </span>
          </div>
          <div className="value">{fmt(p.documentsAdded)}</div>
          <div className="delta">{readingText(p.documentsReading, p.documentsAdded)}</div>
        </div>
        <div className="card kpi">
          <div className="top">
            <span className="label">Model spend, 14 days</span>
            <span className="ic">
              <Icon name="gauge" size={16} />
            </span>
          </div>
          <div className="value">{money(p.spend14dUsd ?? 0)}</div>
          <div className="delta">{cost(p.perQuestionUsd ?? 0)} a question</div>
        </div>
      </section>

      <div className="grid2 wide-left">
        <section className="card panel">
          <div className="panel-head">
            <div>
              <h2 className="h3">{first}'s questions per day</h2>
              <p className="small">
                {count(p.questions14d, "question")} in 14 days{peak ? `, at most ${fmt(peak)} in a day` : ""}
              </p>
            </div>
          </div>
          <AreaChart
            series={series}
            labels={labels}
            label={series.length ? `${first}'s questions per day over 14 days, at most ${fmt(peak)} in a day.` : "No questions in the last 14 days."}
          />
          <div className="axis axis-4">
            {axisPicks(p.perDay).map((d) => (
              <span key={d.date}>{axisLabel(d.date)}</span>
            ))}
          </div>
        </section>
        <section className="card panel">
          <div className="panel-head">
            <h2 className="h3">How {first}'s questions ended</h2>
          </div>
          <div className="donut-row">
            <Donut
              label={ended ? `${Math.round((p.outcomes.answered / ended) * 100)} percent with sources` : "No questions yet"}
              parts={parts.map(({ v, c }) => ({ v, c }))}
            />
            <div className="legend">
              {parts.map((x) => (
                <div key={x.key}>
                  <span className="sw" style={{ background: x.c }}></span>
                  {x.label}
                  <span className="v">{fmt(x.v)}</span>
                </div>
              ))}
            </div>
          </div>
        </section>
      </div>

      <section className="card panel" style={{ marginBottom: 12 }}>
        <div className="panel-head">
          <h2 className="h3">Recent questions</h2>
          <a className="btn btn-secondary btn-sm" href="/questions" onClick={(e) => inApp(e, push, "/questions")}>
            Open in Questions
          </a>
        </div>
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>Time</th>
                <th style={{ width: "100%" }}>Question</th>
                <th>Outcome</th>
                <th className="right">Cost</th>
              </tr>
            </thead>
            <tbody>
              {p.recent.length === 0 && (
                <tr>
                  <td colSpan={4} className="small">
                    No questions yet.
                  </td>
                </tr>
              )}
              {p.recent.map((q) => (
                <tr key={q.id}>
                  <td className="small">{timeOrDate(q.createdAt)}</td>
                  <td className="q-cell">
                    {q.question === null ? <span className="hidden-q">Hidden for privacy: safety response shown</span> : <b>{q.question}</b>}
                  </td>
                  <td>
                    <OutcomePill outcome={q.outcome} sources={q.sources} label={q.label} short />
                  </td>
                  <td className="right num">{q.costUsd === null ? "" : cost(q.costUsd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <div className="grid2 even">
        <section className="card panel">
          <div className="panel-head">
            <h2 className="h3">{first}'s documents</h2>
          </div>
          <div style={{ display: "grid", gap: 10 }}>
            {p.documents.length === 0 && <p className="small">No documents yet.</p>}
            {p.documents.map((d, i) => {
              const s = docStatus(d.status);
              const pages = d.pages !== null ? count(d.pages, "page") : "";
              const sub = s.text === "Reading" ? ["Reading", pages].filter(Boolean).join(", ") : [pages, `cited ${count(d.timesCited, "time")}`].filter(Boolean).join(", ");
              return (
                <div className="user" key={d.id || i}>
                  <span className="thumb" style={{ width: 34, height: 44 }}>
                    <PageSvg tone={toneAt(i + 4)} />
                  </span>
                  <div>
                    <b>{d.title}</b>
                    <span>{sub}</span>
                  </div>
                  <span className={`status ${s.tone}`} style={{ marginLeft: "auto" }}>
                    {s.text}
                  </span>
                </div>
              );
            })}
          </div>
        </section>
        <section className="card panel">
          <div className="panel-head">
            <h2 className="h3">Admin actions on this account</h2>
            <a className="btn btn-ghost btn-sm" href="/activity" onClick={(e) => inApp(e, push, "/activity")}>
              Activity log
            </a>
          </div>
          <div style={{ display: "grid", gap: 14, fontSize: 14 }}>
            {p.actions.length === 0 && <p className="small">No admin actions yet.</p>}
            {p.actions.map((a, i) => {
              const v = actionView(a);
              return (
                <div key={i} style={{ display: "flex", gap: 12 }}>
                  <span style={{ color: v.color }}>
                    <Icon name={v.icon} size={18} />
                  </span>
                  <div>
                    <b style={{ fontWeight: 600 }}>{v.title}</b>
                    <div className="small">{actionLine(a)}</div>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      </div>
    </>
  );
}

/** The status and fact pills under the page head. */
function Facts({ p }: { p: PersonDetail }) {
  const seen = ago(p.lastSeenAt);
  const limit =
    p.limit === null
      ? null
      : p.limitIsDefault
        ? `Limit ${fmt(p.limit)} a day, the default`
        : `Limit ${fmt(p.limit)} a day${p.limitSetBy ? `, set by ${handle(p.limitSetBy)}` : ""}`;
  return (
    <div style={{ display: "flex", gap: 8, flexWrap: "wrap", margin: "-10px 0 18px" }}>
      <StatusPill status={p.status} long />
      {p.joinedAt && <span className="pill">Joined {longDate(p.joinedAt)}</span>}
      {seen && <span className="pill">Last active {seen === "Now" ? "now" : seen.replace(/^Yesterday$/, "yesterday")}</span>}
      {limit && <span className="pill">{limit}</span>}
    </div>
  );
}

const loadOne = async (k: { id: string }, signal: AbortSignal) => ({ person: await loadPerson(k.id, signal) });

export function Person({ me, id }: { me: Me; id: string }) {
  useBodyClass("page-netops-person");
  const push = useContext(NavContext);
  const [attempt, setAttempt] = useState(0);
  const key = useMemo(() => ({ id, attempt }), [id, attempt]);
  const { data, failed } = useLoad(key, loadOne);
  // undefined while loading, null when there is no such person.
  const person = data ? data.person : undefined;
  const limitDialog = useRef<HTMLDialogElement>(null);
  const suspendDialog = useRef<HTMLDialogElement>(null);
  const liftDialog = useRef<HTMLDialogElement>(null);


  const back = (
    <a className="backlink" href="/users" onClick={(e) => inApp(e, push, "/users")}>
      <Icon name="chevron-left" size={16} />
      Users
    </a>
  );

  if (person === null)
    return (
      <Shell me={me} title="Page not found" active="users">
        <NotFound text="The link may be old. Go back to the overview." action="Back to overview" />
      </Shell>
    );

  const reload = () => setAttempt((n) => n + 1);
  const target = person ? { id: person.id, name: person.name, email: person.email } : null;

  return (
    <Shell
      me={me}
      title={person ? person.name || person.email : "Person"}
      active="users"
      before={back}
      sub={person && person.name ? person.email : undefined}
      actions={
        person && (
          <>
            <button className="btn btn-secondary" type="button" onClick={() => limitDialog.current?.showModal()}>
              <Icon name="gauge" size={16} />
              Change limit
            </button>
            {person.status === "suspended" ? (
              <button className="btn btn-secondary" type="button" onClick={() => liftDialog.current?.showModal()}>
                <Icon name="check" size={16} />
                Unsuspend
              </button>
            ) : (
              <button className="btn btn-danger" type="button" onClick={() => suspendDialog.current?.showModal()}>
                <Icon name="ban" size={16} />
                Suspend
              </button>
            )}
          </>
        )
      }
    >
      {failed && <LoadError what="This person" onRetry={reload} />}
      {!failed && person && (
        <>
          <Facts p={person} />
          <Body p={person} />
        </>
      )}
      {target && person && (
        <>
          <LimitDialog
            dialog={limitDialog}
            target={target}
            defaultLimit={person.defaultLimit}
            initial={person.limit === null ? "" : String(person.limit)}
            onDone={reload}
          />
          <SuspendDialog dialog={suspendDialog} target={target} onDone={reload} />
          <UnsuspendDialog dialog={liftDialog} target={target} onDone={reload} />
        </>
      )}
    </Shell>
  );
}
