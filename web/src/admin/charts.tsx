// React ports of design/mockups/charts.js (approved 2026-12-12): the same SVG shapes and markup, so the
// chart rules in netops.css apply unchanged. No chart library. Every chart copes with empty data (a fresh
// database): no series, a single day, all zeros.
import { type CSSProperties, useId, useState } from "react";
import { fmt } from "./format";

type Pt = [number, number];

/** Smooth line through points without overshooting (monotone cubic), as charts.js smooth(). */
export function smooth(pts: Pt[]): string {
  if (pts.length === 0) return "";
  if (pts.length === 1) return `M${pts[0]![0]},${pts[0]![1]}`;
  const n = pts.length;
  const dx: number[] = [];
  const m: number[] = [];
  const t: number[] = [];
  for (let i = 0; i < n - 1; i++) {
    dx[i] = pts[i + 1]![0] - pts[i]![0];
    m[i] = dx[i] ? (pts[i + 1]![1] - pts[i]![1]) / dx[i]! : 0;
  }
  t[0] = m[0]!;
  t[n - 1] = m[n - 2]!;
  for (let i = 1; i < n - 1; i++) t[i] = m[i - 1]! * m[i]! <= 0 ? 0 : (m[i - 1]! + m[i]!) / 2;
  let d = `M${pts[0]![0]},${pts[0]![1]}`;
  for (let i = 0; i < n - 1; i++) {
    const h = dx[i]! / 3;
    d += ` C${pts[i]![0] + h},${pts[i]![1] + t[i]! * h} ${pts[i + 1]![0] - h},${pts[i + 1]![1] - t[i + 1]! * h} ${pts[i + 1]![0]},${pts[i + 1]![1]}`;
  }
  return d;
}

/** x positions across the width; a single point sits in the middle. */
const xAt = (i: number, n: number, w: number) => (n > 1 ? (i / (n - 1)) * w : w / 2);

type AreaProps = {
  /** One value per day; a null day (nothing to measure) breaks the line. */
  series: (number | null)[];
  prev?: (number | null)[];
  labels: string[];
  /** How a value reads in the tip: "241 questions". */
  unit?: (v: number) => string;
  label: string;
};

/** Runs of consecutive points with a value, each drawn on its own so a gap stays a gap. */
function runsOf(values: (number | null)[], at: (v: number, i: number) => Pt): Pt[][] {
  const out: Pt[][] = [];
  let run: Pt[] = [];
  values.forEach((v, i) => {
    if (v === null) {
      if (run.length) out.push(run);
      run = [];
      return;
    }
    run.push(at(v, i));
  });
  if (run.length) out.push(run);
  return out;
}

/** Area chart: this period filled, the previous period dashed, a crosshair that rests on the peak. */
export function AreaChart({ series, prev = [], labels, unit = (v) => `${fmt(v)} questions`, label }: AreaProps) {
  const id = useId();
  const W = 600;
  const H = 200;
  const top = 12;
  const curVals = series.filter((v): v is number => v !== null);
  const prevVals = prev.filter((v): v is number => v !== null);
  const max = Math.max(50, Math.ceil(Math.max(0, ...curVals, ...prevVals) / 50) * 50);
  const n = series.length;
  const x = (i: number) => xAt(i, n, W);
  const y = (v: number) => top + (1 - v / max) * (H - top);
  const peak = curVals.length ? series.indexOf(Math.max(...curVals)) : -1;
  const [at, setAt] = useState<number | null>(null);
  const shown = at ?? peak;
  const pcRuns = runsOf(series, (v, i) => [x(i), y(v)]);
  const hasPrev = prev.length === n && prevVals.length > 0 && n > 0;
  const ppRuns = hasPrev ? runsOf(prev, (v, i) => [x(i), y(v)]) : [];

  const move = (clientX: number, el: HTMLDivElement) => {
    if (n === 0) return;
    const r = el.getBoundingClientRect();
    const i = r.width ? Math.round(((clientX - r.left) / r.width) * (n - 1)) : peak;
    setAt(Math.max(0, Math.min(n - 1, i)));
  };

  let tip = null;
  const value = shown >= 0 ? series[shown] : null;
  if (shown >= 0 && value !== null && value !== undefined) {
    const left = (x(shown) / W) * 100;
    const before = hasPrev ? (prev[shown] ?? null) : null;
    const delta = before ? Math.round(((value - before) / before) * 100) : null;
    tip = (
      <div className="cross" style={{ left: `${left}%` }}>
        <i className="rule"></i>
        <i className="dot" style={{ top: `${(y(value) / H) * 100}%` }}></i>
        <div className={left > 70 ? "tip flip" : "tip"}>
          <b>{unit(value)}</b>
          <span>
            {labels[shown] ?? ""}
            {delta === null ? "" : `, ${delta >= 0 ? "up" : "down"} ${Math.abs(delta)}%`}
          </span>
        </div>
      </div>
    );
  }

  return (
    <div
      className="area"
      data-chart="area"
      role="img"
      aria-label={label}
      onPointerMove={(e) => move(e.clientX, e.currentTarget)}
      onPointerLeave={() => setAt(null)}
    >
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="area-svg" aria-hidden="true">
        <defs>
          <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" className="stop-a" />
            <stop offset="100%" className="stop-b" />
          </linearGradient>
        </defs>
        {[0.25, 0.5, 0.75, 1].map((f) => (
          <line key={f} x1="0" x2={W} y1={y(max * f)} y2={y(max * f)} className="grid" />
        ))}
        {ppRuns.map((r) => (
          <path key={`p${r[0]![0]}`} d={smooth(r)} className="line prev" />
        ))}
        {pcRuns
          .filter((r) => r.length > 1)
          .map((r) => (
            <path key={`f${r[0]![0]}`} d={`${smooth(r)} L${r[r.length - 1]![0]},${H} L${r[0]![0]},${H} Z`} fill={`url(#${id})`} className="fill" />
          ))}
        {pcRuns.map((r) => (
          <path key={`c${r[0]![0]}`} d={smooth(r)} className="line cur" pathLength={1} />
        ))}
      </svg>
      <div className="y-axis">
        {[1, 0.5, 0].map((f) => (
          <span key={f} style={{ top: `${(y(max * f) / H) * 100}%` }}>
            {fmt(max * f)}
          </span>
        ))}
      </div>
      {tip}
    </div>
  );
}

/** The four axis labels under an area chart: first, a third, two thirds and last day. */
export function axisPicks<T>(items: T[]): T[] {
  const n = items.length;
  if (n <= 4) return items;
  return [0, Math.round((n - 1) / 3), Math.round(((n - 1) * 2) / 3), n - 1].map((i) => items[i]!);
}

export type Part = { v: number; c: string };

/** Donut: rounded segments with a small gap, the first part's share in the centre. */
export function Donut({ parts, label, caption = "with sources" }: { parts: Part[]; label: string; caption?: string }) {
  const total = parts.reduce((s, p) => s + p.v, 0);
  const R = 52;
  const C = 2 * Math.PI * R;
  const gap = 3;
  const shown = total ? parts.filter((p) => p.v > 0) : [];
  // Each segment starts where the parts before it end.
  const starts = shown.map((_, i) => shown.slice(0, i).reduce((s, p) => s + (p.v / total) * C, 0));
  const segs = shown.map((p, i) => {
    const len = Math.max((p.v / total) * C - gap, 1.2);
    return (
      <circle
        key={i}
        cx="70"
        cy="70"
        r={R}
        className="seg"
        style={{ stroke: p.c, "--len": len, "--i": i } as CSSProperties}
        strokeDasharray={`${len} ${C}`}
        strokeDashoffset={-starts[i]!}
        transform="rotate(-90 70 70)"
      />
    );
  });
  return (
    <div className="donut" data-chart="donut" role="img" aria-label={label}>
      <svg viewBox="0 0 140 140" className="donut-svg" aria-hidden="true">
        <circle cx="70" cy="70" r={R} className="track" />
        {segs}
      </svg>
      <div className="donut-mid">
        <b>{total ? `${Math.round((parts[0]!.v / total) * 100)}%` : "0%"}</b>
        <span>{caption}</span>
      </div>
    </div>
  );
}

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const hh = (h: number) => String(h).padStart(2, "0");

/** Heatmap: questions by weekday and two hour block, Monday first. */
export function Heat({ grid, label }: { grid: number[][]; label: string }) {
  const max = Math.max(0, ...grid.flat());
  return (
    <div data-chart="heat" role="img" aria-label={label}>
      <div className="heat-grid">
        <span></span>
        {Array.from({ length: 12 }, (_, b) => (
          <span key={`x${b}`} className="hx">
            {b % 3 === 0 ? hh(b * 2) : ""}
          </span>
        ))}
        {DAYS.map((d, di) => [
          <span key={`y${d}`} className="hy">
            {d}
          </span>,
          ...Array.from({ length: 12 }, (_, b) => {
            const value = grid[di]?.[b] ?? 0;
            const v = max ? value / max : 0;
            return (
              <i
                key={`${d}${b}`}
                style={{ "--v": v.toFixed(2) } as CSSProperties}
                title={`${d} ${hh(b * 2)}:00 to ${hh(b * 2 + 2)}:00, ${fmt(value)} ${value === 1 ? "question" : "questions"}`}
              ></i>
            );
          }),
        ])}
      </div>
    </div>
  );
}

/** When most questions arrive, for the heatmap's note: "Busiest on weekday afternoons". */
export function busiest(grid: number[][]): string | null {
  const weekday = grid.slice(0, 5).flat().reduce((s, v) => s + v, 0);
  const weekend = grid.slice(5).flat().reduce((s, v) => s + v, 0);
  if (weekday + weekend === 0) return null;
  const onWeekdays = weekday / 5 >= weekend / 2;
  const rows = onWeekdays ? grid.slice(0, 5) : grid.slice(5);
  const parts = [
    { name: "nights", blocks: [0, 1, 2] },
    { name: "mornings", blocks: [3, 4, 5] },
    { name: "afternoons", blocks: [6, 7, 8] },
    { name: "evenings", blocks: [9, 10, 11] },
  ];
  const sum = (blocks: number[]) => rows.reduce((s, r) => s + blocks.reduce((t, b) => t + (r[b] ?? 0), 0), 0);
  const best = parts.reduce((a, b) => (sum(b.blocks) > sum(a.blocks) ? b : a));
  return `Busiest on ${onWeekdays ? "weekday" : "weekend"} ${best.name}`;
}

type HistProps = { bins: number[]; step: number; marks: { at: number; label: string }[]; label: string };

/** Histogram of answer times with median and 95th percentile markers. */
export function Hist({ bins, step, marks, label }: HistProps) {
  const max = Math.max(0, ...bins);
  const span = bins.length * step;
  const ticks = span > 0 ? Array.from({ length: Math.floor(span) + 1 }, (_, s) => s) : [];
  return (
    <div className="hist" data-chart="hist" role="img" aria-label={label}>
      <div className="hist-bars">
        {bins.map((v, i) => (
          <i
            key={i}
            style={{ height: `${max ? (v / max) * 100 : 0}%`, "--n": i } as CSSProperties}
            title={`${(i * step).toFixed(1)} to ${((i + 1) * step).toFixed(1)} s: ${fmt(v)} answers`}
          ></i>
        ))}
        {span > 0 &&
          marks.map((m) => (
            <div key={m.label} className="hist-mark" style={{ left: `${Math.min(100, (m.at / span) * 100)}%` }}>
              <span>
                {m.label} {m.at} s
              </span>
            </div>
          ))}
      </div>
      <div className="hist-axis">
        {ticks.map((s) => (
          <span key={s} style={{ left: `${(s / span) * 100}%` }}>
            {s} s
          </span>
        ))}
      </div>
    </div>
  );
}

/** Sparkline inside a KPI card, one point per day. A null day breaks the line, and never stretches less than a
 * 20% swing to full height. */
export function Spark({ data, tone }: { data: (number | null)[]; tone: "up" | "down" | "flat" }) {
  const values = data.filter((v): v is number => v !== null);
  if (data.length < 2 || values.length < 2) return <div className={`spark ${tone}`}></div>;
  const W = 120;
  const H = 32;
  const hi = Math.max(...values);
  const lo = Math.min(...values);
  const mid = (hi + lo) / 2;
  const span = Math.max(hi - lo, Math.abs(hi) * 0.2);
  const max = mid + span / 2;
  const min = mid - span / 2;
  // Runs of consecutive days with a value; each is drawn on its own so a gap stays a gap.
  const runs: Pt[][] = [];
  let run: Pt[] = [];
  data.forEach((v, i) => {
    if (v === null) {
      if (run.length) runs.push(run);
      run = [];
      return;
    }
    run.push([(i / (data.length - 1)) * W, 3 + (1 - (v - min) / (max - min || 1)) * (H - 6)]);
  });
  if (run.length) runs.push(run);
  const drawn = runs.filter((r) => r.length > 1);
  return (
    <div className={`spark ${tone}`}>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="spark-svg" aria-hidden="true">
        {drawn.map((r) => {
          const x0 = r[0]![0];
          const x1 = r[r.length - 1]![0];
          return <path key={`f${x0}`} d={`${smooth(r)} L${x1},${H} L${x0},${H} Z`} className="spark-fill" />;
        })}
        {drawn.map((r) => (
          <path key={`l${r[0]![0]}`} d={smooth(r)} className="spark-line" />
        ))}
      </svg>
    </div>
  );
}
