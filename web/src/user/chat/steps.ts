// The live steps of an answer as the working card and the work panel show them
// (design/mockups/conversational.html). Step text is server data and always renders as text.
import type { PandaMood } from "../../shared/ui/assets";
import { cost, plural, seconds, tokens } from "./answer";
import type { Doc, Passage, Step, StepKind, Turn } from "./types";

/** The panda face for each step (PR 7b contract section 6). */
export const STEP_MOOD: Record<StepKind, PandaMood> = {
  looking: "thinking",
  searching: "searching",
  reading: "working",
  weighing: "thinking",
  summarizing: "thinking",
  writing: "writing",
};

/** The work panel icon for each step, as in the mockup's panel. */
const STEP_ICON: Record<StepKind, string> = {
  looking: "sparkles",
  searching: "search",
  reading: "book-open",
  weighing: "layers",
  summarizing: "layers",
  writing: "check",
};

export const isSummary = (turn: Pick<Turn, "steps">) => turn.steps.some((s) => s.kind === "summarizing");

const readingSteps = (steps: readonly Step[]) => steps.filter((s) => s.kind === "reading");
/** Sections a summary actually read: one reading step each (the cited ones are often fewer). */
export const sectionsRead = (turn: Pick<Turn, "steps">) => readingSteps(turn.steps).length;

/**
 * The passage a reading step reads: the server sends one reading step per passage it reads, in the order of
 * the passages event (the first three of a search, every section of a summary), so the nth reading step
 * reads passage number n. The server also names that number on the step (passage), which wins when sent:
 * a reopened conversation drops steps of documents no longer visible, so the nth step can shift. A reopened
 * answer keeps only its cited passages, under the same numbers, so a step whose passage was not cited shows
 * its own text. The step text is never parsed.
 */
export function passageOfStep(turn: Pick<Turn, "steps" | "passages">, step: Step): Passage | null {
  if (step.kind !== "reading") return null;
  const index = readingSteps(turn.steps).indexOf(step);
  const number = step.passage ?? (index >= 0 ? index + 1 : 0);
  return turn.passages.find((p) => p.number === number) ?? null;
}

/** The passages read so far, in the order the steps read them, each once. */
export function readPassages(turn: Pick<Turn, "steps" | "passages">): Passage[] {
  const out: Passage[] = [];
  for (const step of readingSteps(turn.steps)) {
    const p = passageOfStep(turn, step);
    if (p && !out.includes(p)) out.push(p);
  }
  return out;
}

function scope(turn: Turn, docs: readonly Doc[]): string {
  const ids = turn.documentIds ?? [];
  if (ids.length === 1) return docs.find((d) => d.id === ids[0])?.title ?? "1 document";
  if (ids.length > 1) return plural(ids.length, "document");
  const ready = docs.filter((d) => d.status === "ready");
  if (ready.length === 1) return ready[0]!.title;
  return ready.length ? `All ${plural(ready.length, "document")}` : "";
}

/** "From 2 sections of Coumadin (warfarin)", or without the title when they come from several documents. */
function fromSections(turn: Turn): string {
  const read = readPassages(turn);
  const n = read.length || readingSteps(turn.steps).length;
  if (!n) return "";
  const titles = new Set(read.map((p) => p.document_title));
  const only = titles.size === 1 && read.length === n ? [...titles][0] : null;
  return `From ${plural(n, "section")}${only ? ` of ${only}` : ""}`;
}

/** The working card's face, heading and line under it for the current step. */
export function headOf(turn: Turn, docs: readonly Doc[]): { mood: PandaMood; head: string; sub: string } {
  const step = turn.steps[turn.steps.length - 1]!;
  const mood = STEP_MOOD[step.kind];
  const summary = isSummary(turn);
  const n = readingSteps(turn.steps).length;
  switch (step.kind) {
    case "looking":
      return { mood, head: "Working out what you need", sub: "Reading your question" };
    case "searching":
      return { mood, head: "Searching your documents", sub: scope(turn, docs) };
    case "reading": {
      const p = passageOfStep(turn, step);
      const sub = p ? `${p.document_title}${p.page_start !== null ? `, page ${p.page_start}` : ""}` : "";
      return { mood, head: summary ? "Reading your document" : "Reading your documents", sub };
    }
    case "weighing":
      return { mood, head: "Thinking it through", sub: n ? `Comparing ${plural(n, "section")}` : "" };
    case "summarizing":
      return { mood, head: "Thinking it through", sub: n ? `${plural(n, "section")} read` : "" };
    case "writing":
      return { mood, head: summary ? "Writing the summary" : "Writing the answer", sub: fromSections(turn) };
  }
}

export type PanelRow = { key: string; icon: string; title: string; small?: string; now: boolean; spinner: boolean };

/** The work panel's mirror of the steps: a safety line, then one line per step. */
export function panelRows(turn: Turn): PanelRow[] {
  const running = turn.status === "running";
  const m = turn.metrics;
  const rows: PanelRow[] = [
    { key: "safety", icon: "shield-check", title: "Safety check passed", small: "No harmful intent found", now: false, spinner: false },
  ];
  turn.steps.forEach((step, i) => {
    const now = running && i === turn.steps.length - 1;
    let title = step.text;
    let small: string | undefined;
    if (step.kind === "searching" && turn.searched) {
      small = `Keyword and meaning search across ${plural(turn.searched.documents, "document")}`;
    } else if (step.kind === "reading") {
      const p = passageOfStep(turn, step);
      if (p) {
        title = `Reading ${p.section}`;
        small = `${p.document_title}${p.page_start !== null ? `, page ${p.page_start}` : ""}`;
      }
    } else if (step.kind === "writing") {
      small = now ? "Streaming now" : m ? `${seconds(m)}, ${tokens(m)}, ${cost(m)}` : undefined;
    }
    rows.push({ key: `${i}`, icon: STEP_ICON[step.kind], title, small, now, spinner: true });
  });
  return rows;
}
