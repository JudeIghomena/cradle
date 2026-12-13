// How netops writes numbers, money, durations and times, in the mockups' wording.

/** "2,406". */
export const fmt = (n: number) => Math.round(n).toLocaleString("en-US");

/** "$26.40" for totals. */
export const money = (n: number) => `$${n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

/** "$0.011" for one question. */
export const cost = (n: number) => `$${n.toFixed(3)}`;

/** "1.9 s". */
export const seconds = (ms: number) => `${(ms / 1000).toFixed(1)} s`;

/** "91%" from a share between 0 and 1. */
export const percent = (share: number) => `${Math.round(share * 100)}%`;

/** "1 person", "4 people" and the like. */
export function count(n: number, one: string, many = `${one}s`): string {
  return `${fmt(n)} ${n === 1 ? one : many}`;
}

const valid = (iso: string | null | undefined): Date | null => {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
};

/** "Dec 2". */
export function shortDate(iso: string | null | undefined): string {
  const d = valid(iso);
  return d ? d.toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "";
}

/** "October 14". */
export function longDate(iso: string | null | undefined): string {
  const d = valid(iso);
  return d ? d.toLocaleDateString("en-US", { month: "long", day: "numeric" }) : "";
}

/** "Fri, Dec 11", for chart tips. Dates without a time are read as that calendar day. */
export function dayLabel(date: string): string {
  const d = valid(/^\d{4}-\d{2}-\d{2}$/.test(date) ? `${date}T12:00:00` : date);
  return d ? d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" }) : date;
}

/** "Nov 28", for chart axes. */
export function axisLabel(date: string): string {
  return shortDate(/^\d{4}-\d{2}-\d{2}$/.test(date) ? `${date}T12:00:00` : date);
}

/** "11:03". */
export function clock(iso: string | null | undefined): string {
  const d = valid(iso);
  return d ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }) : "";
}

const sameDay = (a: Date, b: Date) => a.toDateString() === b.toDateString();

/** "11:03" today, "Dec 9" before. */
export function timeOrDate(iso: string | null | undefined, now = new Date()): string {
  const d = valid(iso);
  if (!d) return "";
  return sameDay(d, now) ? clock(iso) : shortDate(iso);
}

/** "Now", "2 min ago", "1 hour ago", "Yesterday", then "Dec 6". */
export function ago(iso: string | null | undefined, now = new Date()): string {
  const d = valid(iso);
  if (!d) return "";
  const minutes = Math.floor((now.getTime() - d.getTime()) / 60000);
  if (minutes < 1) return "Now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24 && sameDay(d, now)) return hours === 1 ? "1 hour ago" : `${hours} hours ago`;
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (sameDay(d, yesterday)) return "Yesterday";
  if (hours < 24) return hours === 1 ? "1 hour ago" : `${hours} hours ago`;
  return shortDate(iso);
}

/** "Good morning", "Good afternoon" or "Good evening" by the admin's local time. */
export function greeting(now = new Date()): string {
  const h = now.getHours();
  return h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

/** "ops-ada" from "ops-ada@cradlenest.app", as the mockups name admins. */
export const handle = (email: string | null | undefined) => (email ? email.split("@")[0]! : "");

/** First word of a name, else the email handle: "Ada". */
export function firstName(name: string, email: string): string {
  return name.trim().split(/\s+/)[0] || handle(email);
}

/** Two letters for an avatar. */
export function initialsOf(name: string, email: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  const letters = words.length > 1 ? words[0]![0]! + words[words.length - 1]![0]! : (words[0] ?? email).slice(0, 2);
  return letters.toUpperCase();
}

/** "6.2 GB", "340 MB". */
export function storage(bytes: number): string {
  const gb = bytes / 1024 ** 3;
  if (gb >= 1) return `${gb.toFixed(1).replace(/\.0$/, "")} GB`;
  const mb = bytes / 1024 ** 2;
  return mb >= 1 ? `${Math.round(mb)} MB` : `${Math.max(0, Math.round(bytes / 1024))} KB`;
}

/** "4 minutes", "40 seconds", "1 minute". */
export function duration(secs: number): string {
  if (secs < 60) {
    const s = Math.max(1, Math.round(secs));
    return s === 1 ? "1 second" : `${s} seconds`;
  }
  const m = Math.round(secs / 60);
  if (m < 60) return m === 1 ? "1 minute" : `${m} minutes`;
  const h = Math.round(m / 6) / 10;
  return h === 1 ? "1 hour" : `${h} hours`;
}

/** "Claude Sonnet 5.5" from "claude-sonnet-5-5", "Claude Haiku 5" from "claude-haiku-5"; any other id as given. */
export function modelName(id: string): string {
  const m = /^claude-([a-z]+)-(\d+)(?:-(\d+))?$/.exec(id.trim());
  if (!m) return id;
  const family = m[1]!.charAt(0).toUpperCase() + m[1]!.slice(1);
  return `Claude ${family} ${m[3] !== undefined ? `${m[2]}.${m[3]}` : m[2]}`;
}

/** "Voyage" for any voyage-* embedding model, as the mockup names it; any other id as given. */
export const embedderName = (model: string) => (/^voyage-/i.test(model.trim()) ? "Voyage" : model);
