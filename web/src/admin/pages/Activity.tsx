// Netops activity log: exact port of design/mockups/netops-activity.html: Export CSV, the retention note,
// search, filters and the entries grouped by day, one sentence per audit action. Names, emails, labels,
// reasons and places come from people and render as React text only.
import { Fragment, type ReactNode, useEffect, useState } from "react";
import type { Me } from "../../shared/session";
import { Icon, useBodyClass } from "../../shared/ui/primitives";
import { type ActivityFilter, type ActivityRow, activityCsv, loadActivity } from "../api";
import { clock, duration, fmt, handle } from "../format";
import Shell from "../Shell";
import { useLoad } from "../useLoad";
import { LoadError, Pager } from "../ui";

export const PAGE_SIZE = 20;
const DEBOUNCE_MS = 250;

const FILTERS: { id: ActivityFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "signins", label: "Sign ins" },
  { id: "people", label: "People" },
  { id: "limits", label: "Limits" },
  { id: "documents", label: "Documents" },
  { id: "settings", label: "Settings" },
];

type Tone = "" | "risk" | "warn" | "ink";
export type Sentence = { icon: string; tone: Tone; text: ReactNode; quote: string | null; meta: string };

const strOf = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
const numOf = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);

/** "From Chicago, Safari on macOS", from whichever parts were recorded. */
export function placeOf(row: Pick<ActivityRow, "city" | "browser" | "os">): string {
  const agent = row.browser && row.os ? `${row.browser} on ${row.os}` : (row.browser ?? row.os ?? "");
  if (row.city) return agent ? `From ${row.city}, ${agent}` : `From ${row.city}`;
  return agent;
}

/** The limit change in words: "from 50 to 80", "from the default of 50 to 80", "back to the default of 50". */
function limitChange(details: Record<string, unknown>): string {
  const from = numOf(details.from);
  const to = numOf(details.to);
  const def = numOf(details.default);
  const was = from !== null ? fmt(from) : def !== null ? `the default of ${fmt(def)}` : "the default";
  if (to === null) return def !== null ? `from ${was} back to the default of ${fmt(def)}` : `from ${was} back to the default`;
  return `from ${was} to ${fmt(to)}`;
}

/** The sentence for one audit entry. Unknown actions still get a plain sentence, never a blank row. */
export function sentenceOf(row: ActivityRow): Sentence {
  const d = row.details;
  const who = row.actor ? handle(row.actor.email) || row.actor.name : null;
  const actor = who ? <b>{who}</b> : null;
  const label = row.target.label ?? strOf(d.title) ?? strOf(d.email) ?? strOf(d.filename) ?? "";
  const target = <b>{label}</b>;
  const place = placeOf(row);
  const base = { quote: row.reason, meta: place };
  const by = (rest: ReactNode) => (actor ? <>{actor} {rest}</> : <>Someone {rest}</>);

  switch (row.action) {
    case "user.suspend":
      return { ...base, icon: "ban", tone: "risk", text: by(<>suspended {target}</>) };
    case "user.unsuspend":
      return { ...base, icon: "check", tone: "", text: by(<>lifted the suspension of {target}</>) };
    case "user.limit":
      return { ...base, icon: "gauge", tone: "warn", text: by(<>changed {target}'s daily limit {limitChange(d)}</>) };
    case "admin.signin": {
      const email = row.actor?.email ?? "";
      const meta = [email ? `Google account ${email}` : "", row.city ? `from ${row.city}` : ""].filter(Boolean).join(", ");
      return { icon: "lock", tone: "ink", quote: null, meta, text: by(<>signed in to netops</>) };
    }
    case "signin.refused": {
      const email = strOf(d.email) ?? label;
      const where = d.scope === "admin" ? "a netops sign in" : "a sign in";
      return { icon: "shield-check", tone: "risk", quote: null, meta: row.reason ?? place, text: <>Refused {where} from <b>{email}</b></> };
    }
    case "admin.add":
      return { ...base, icon: "user-plus", tone: "", quote: null, text: by(<>added {target} as an admin</>) };
    case "admin.add_refused":
      return { icon: "shield-ban", tone: "risk", quote: null, meta: row.reason ?? place, text: <>Refused adding {target} as an admin</> };
    case "admin.remove":
      return { ...base, icon: "shield-ban", tone: "risk", text: by(<>removed {target} as an admin</>) };
    case "document.shared_upload":
    case "document.dailymed_import":
      return { ...base, icon: "library", tone: "", text: by(<>added the shared label {target}</>) };
    case "document.rename": {
      const from = strOf(d.from) ?? label;
      const to = strOf(d.to) ?? "";
      return { ...base, icon: "file-text", tone: "", text: by(<>renamed the shared label <b>{from}</b> to <b>{to}</b></>) };
    }
    case "document.bulk_import": {
      const count = numOf(d.count) ?? 0;
      const skipped = numOf(d.skipped) ?? 0;
      return {
        ...base,
        meta: skipped > 0 ? `${fmt(skipped)} skipped` : place,
        icon: "library",
        tone: "",
        text: by(<>started adding {fmt(count)} shared {count === 1 ? "label" : "labels"} from DailyMed</>),
      };
    }
    case "document.shared_delete":
      return { ...base, icon: "trash-2", tone: "risk", text: by(<>deleted the shared label {target}</>) };
    case "document.reprocess":
    case "document.shared_reprocess":
      return { ...base, icon: "refresh-cw", tone: "ink", text: by(<>reprocessed the shared label {target}</>) };
    case "index.rebuild_start":
      return { ...base, icon: "refresh-cw", tone: "ink", text: by(<>started rebuilding the search index</>) };
    case "index.rebuild_finish":
    case "index.rebuild": {
      const passages = numOf(d.passages);
      const secs = numOf(d.seconds);
      const meta = [passages !== null ? `${fmt(passages)} passages` : "", secs !== null ? `finished in ${duration(secs)}` : ""].filter(Boolean).join(", ");
      return { ...base, meta: meta || place, icon: "refresh-cw", tone: "ink", text: by(<>rebuilt the search index</>) };
    }
    case "index.rebuild_failed": {
      const done = numOf(d.done);
      const total = numOf(d.total);
      const meta = done !== null && total !== null ? `Stopped at ${fmt(done)} of ${fmt(total)} passages. The current index is unchanged.` : "The current index is unchanged.";
      return { ...base, meta, icon: "refresh-cw", tone: "risk", text: <>Rebuilding the search index failed</> };
    }
    case "settings.external_check":
      return { ...base, icon: "globe", tone: "", text: by(<>turned external check {d.to === true || d.to === "on" ? "on" : "off"} for everyone</>) };
    case "user.external_check": {
      const to = d.to === "on" || d.to === "off" ? d.to : "same as everyone";
      return { ...base, icon: "globe", tone: "", text: by(<>set external check to {to} for {target}</>) };
    }
    case "external_check.run":
      return { ...base, icon: "globe", tone: "ink", text: by(<>ran an external check</>) };
    case "quality.run":
      return { ...base, icon: "gauge", tone: "ink", text: by(<>ran an answer evaluation</>) };
    default: {
      const words = row.action.replace(/[._]+/g, " ").trim() || "an action";
      return { ...base, icon: "history", tone: "ink", text: by(<>recorded {words}{label ? <> for {target}</> : null}</>) };
    }
  }
}

/** "Today", "Yesterday", then "Wednesday, December 9". */
export function dayHeading(iso: string, now = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  if (d.toDateString() === now.toDateString()) return "Today";
  const y = new Date(now);
  y.setDate(now.getDate() - 1);
  if (d.toDateString() === y.toDateString()) return "Yesterday";
  return d.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" });
}

/** Entries in order, split where the calendar day changes. */
export function groupByDay(items: ActivityRow[], now = new Date()): { day: string; items: ActivityRow[] }[] {
  const groups: { day: string; items: ActivityRow[] }[] = [];
  for (const item of items) {
    const day = dayHeading(item.at, now);
    const lastGroup = groups[groups.length - 1];
    if (lastGroup && lastGroup.day === day) lastGroup.items.push(item);
    else groups.push({ day, items: [item] });
  }
  return groups;
}

type Query = { filter: ActivityFilter; q: string; offset: number; attempt: number };

const readActivity = (q: Query, signal: AbortSignal) => loadActivity({ filter: q.filter, q: q.q, limit: PAGE_SIZE, offset: q.offset }, signal);

function Entry({ row }: { row: ActivityRow }) {
  const s = sentenceOf(row);
  return (
    <div className="entry">
      <span className={`badge-i ${s.tone}`}>
        <Icon name={s.icon} size={18} />
      </span>
      <div>
        <p>{s.text}</p>
        {s.quote && <q>{s.quote}</q>}
        {s.meta && <div className="m">{s.meta}</div>}
      </div>
      <time dateTime={row.at}>{clock(row.at)}</time>
    </div>
  );
}

export function Activity({ me }: { me: Me }) {
  useBodyClass("page-netops-activity");
  const [text, setText] = useState("");
  const [query, setQuery] = useState<Query>({ filter: "all", q: "", offset: 0, attempt: 0 });
  const { data: log, failed } = useLoad<Query, { items: ActivityRow[]; total: number }>(query, readActivity);

  useEffect(() => {
    const timer = setTimeout(() => {
      const q = text.trim();
      setQuery((cur) => (cur.q === q ? cur : { ...cur, q, offset: 0 }));
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text]);

  return (
    <Shell
      me={me}
      title="Activity log"
      active="activity"
      sub="Every admin action and refused sign in, who did it, when and why."
      actions={
        <a className="btn btn-secondary" href={activityCsv(query.filter, query.q)} download>
          <Icon name="file-text" size={16} />
          Export CSV
        </a>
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
        <Icon name="lock" size={16} />
        Entries cannot be edited or deleted from Cradle. They are kept for one year.
      </div>
      <div className="toolbar">
        <label className="search">
          <span className="sr-only">Search activity</span>
          <Icon name="search" size={16} />
          <input className="field" type="search" maxLength={100} placeholder="Search by admin, person or action" value={text} onChange={(e) => setText(e.target.value)} />
        </label>
        {FILTERS.map((f) => (
          <button
            key={f.id}
            className={query.filter === f.id ? "chip on" : "chip"}
            type="button"
            aria-pressed={query.filter === f.id}
            onClick={() => setQuery((cur) => ({ ...cur, filter: f.id, offset: 0 }))}
          >
            {f.label}
          </button>
        ))}
      </div>
      {failed && <LoadError what="The activity log" onRetry={() => setQuery((cur) => ({ ...cur, attempt: cur.attempt + 1 }))} />}
      {!failed && log && (
        <>
          {log.items.length === 0 && (
            <section className="card log">
              <div className="entry">
                <span className="badge-i ink">
                  <Icon name="history" size={18} />
                </span>
                <div>
                  <p>{query.q ? `Nothing matches "${query.q}".` : "Nothing recorded yet."}</p>
                </div>
              </div>
            </section>
          )}
          {groupByDay(log.items).map((g, i) => (
            <Fragment key={`${g.day}-${i}`}>
              <div className="day-h">{g.day}</div>
              <section className="card log">
                {g.items.map((row) => (
                  <Entry key={row.id} row={row} />
                ))}
              </section>
            </Fragment>
          ))}
          <div style={{ marginTop: 12 }}>
            <Pager offset={query.offset} size={PAGE_SIZE} total={log.total} onPage={(offset) => setQuery((cur) => ({ ...cur, offset }))} />
          </div>
        </>
      )}
    </Shell>
  );
}
