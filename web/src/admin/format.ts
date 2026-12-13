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
