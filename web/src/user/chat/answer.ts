// Turns the model's plain text answer into the parts of the approved answer card (PR 6 contract):
// title, lead paragraphs, Key findings and a trailing paragraph, with [n] citations as chips.
// Everything here returns plain strings; components render them as React text nodes.
import type { Metrics, Passage } from "./types";

export type Inline = { kind: "text"; text: string } | { kind: "cite"; n: number; chip: string };

export type ParsedAnswer = {
  title: Inline[] | null;
  lead: Inline[][];
  findings: Inline[][];
  trailing: Inline[][];
};

// Same grammar as the API sanitizer: a bracket holding at least one digit, commas and spaces.
const CITATION = /\[(\s*\d[\d,\s]*)\]/g;
const BULLET = /^\s*-\s+/;

export function chipOf(passage: Passage): string {
  return passage.chip || String(passage.number);
}

/** Text with [n] markers split out. Unknown passage numbers are dropped; text before a marker loses its trailing space. */
export function inline(text: string, passages: ReadonlyMap<number, Passage>): Inline[] {
  const out: Inline[] = [];
  let last = 0;
  for (const match of text.matchAll(CITATION)) {
    const before = text.slice(last, match.index);
    last = match.index + match[0].length;
    const cites = ((match[1] ?? "").match(/\d+/g) ?? []).map(Number).filter((n) => passages.has(n));
    const kept = before.replace(/\s+$/, "");
    if (kept) out.push({ kind: "text", text: kept });
    for (const n of new Set(cites)) out.push({ kind: "cite", n, chip: chipOf(passages.get(n)!) });
  }
  const rest = text.slice(last);
  if (rest) out.push({ kind: "text", text: rest });
  // Join neighbouring text pieces (a dropped citation leaves two).
  return out.reduce<Inline[]>((acc, part) => {
    const prev = acc[acc.length - 1];
    if (part.kind === "text" && prev?.kind === "text") acc[acc.length - 1] = { kind: "text", text: prev.text + part.text };
    else acc.push(part);
    return acc;
  }, []);
}

function blocks(text: string): string[] {
  return text
    .replace(/\r\n?/g, "\n")
    .split(/\n\s*\n/)
    .map((b) => b.trim())
    .filter(Boolean);
}

/** A heading line the model may write before its points, which the card already shows. */
const FINDINGS_LABEL = /^\s*key findings\s*:?\s*$/i;

export function parseAnswer(text: string, passages: readonly Passage[]): ParsedAnswer {
  const byNumber = new Map(passages.map((p) => [p.number, p]));
  const parts = blocks(text);
  const result: ParsedAnswer = { title: null, lead: [], findings: [], trailing: [] };
  let body = parts;
  // The first line is the title only when there is more than one block (a one sentence refusal has none).
  if (parts.length > 1 && !BULLET.test(parts[0]!)) {
    const [first, ...restLines] = parts[0]!.split("\n");
    result.title = inline(first!.trim(), byNumber);
    body = restLines.length ? [restLines.join("\n"), ...parts.slice(1)] : parts.slice(1);
  }
  for (const block of body) {
    let paragraph: string[] = [];
    const flush = () => {
      if (!paragraph.length) return;
      const line = inline(paragraph.join(" ").trim(), byNumber);
      (result.findings.length ? result.trailing : result.lead).push(line);
      paragraph = [];
    };
    for (const line of block.split("\n")) {
      if (!line.trim()) continue;
      if (FINDINGS_LABEL.test(line)) continue; // the card already labels the points
      if (BULLET.test(line)) {
        flush();
        result.findings.push(inline(line.replace(BULLET, "").trim(), byNumber));
      } else {
        paragraph.push(line.trim());
      }
    }
    flush();
  }
  return result;
}

/** Passage numbers in the order first cited, keeping only passages that exist. */
export function citedNumbers(text: string, passages: readonly Passage[]): number[] {
  const known = new Set(passages.map((p) => p.number));
  const seen: number[] = [];
  for (const match of text.matchAll(CITATION)) {
    for (const n of ((match[1] ?? "").match(/\d+/g) ?? []).map(Number)) if (known.has(n) && !seen.includes(n)) seen.push(n);
  }
  return seen;
}

/** The answer as plain text with citations shown as their chips, for Copy. */
export function plainAnswer(text: string, passages: readonly Passage[]): string {
  const byNumber = new Map(passages.map((p) => [p.number, p]));
  return text
    .replace(/\s*\[(\s*\d[\d,\s]*)\]/g, (_, inner: string) =>
      (inner.match(/\d+/g) ?? [])
        .map(Number)
        .filter((n) => byNumber.has(n))
        .map((n) => ` [${chipOf(byNumber.get(n)!)}]`)
        .join(""),
    )
    .trim();
}

/** The streaming text while the answer is written: markers removed, lines run together. */
export function streamingText(text: string): string {
  return text
    .replace(CITATION, "")
    .replace(/^\s*-\s+/gm, "")
    .replace(/\s*\n+\s*/g, " ")
    .trim();
}

/** The answer blocks (lead, findings, trailing) that cite passage n, as plain text. */
export function sentencesCiting(parsed: ParsedAnswer, n: number): string[] {
  const all = [...parsed.lead, ...parsed.findings, ...parsed.trailing];
  return all
    .filter((parts) => parts.some((p) => p.kind === "cite" && p.n === n))
    .map((parts) => parts.map((p) => (p.kind === "text" ? p.text : "")).join(""));
}

// Highlighting: a passage sentence is marked when most of its words appear in an answer sentence citing it.
const STOP = new Set(
  "the and for with that this are was were has have had not but can may per from its into than then they their there these those which when where who will would should could been being also any all each one our your you his her him she them use used".split(
    " ",
  ),
);

function words(text: string): Set<string> {
  const out = new Set<string>();
  for (const raw of text.toLowerCase().replace(/(\d),(\d)/g, "$1$2").match(/[a-z0-9]+/g) ?? []) {
    if ((raw.length >= 3 || /\d/.test(raw)) && !STOP.has(raw)) out.add(raw);
  }
  return out;
}

/** Splits text into sentences; the pieces join back to the exact original. Decimals such as 2.1 do not split. */
export function splitSentences(text: string): string[] {
  const out: string[] = [];
  const end = /[.!?]["')\]]*\s+/g;
  let last = 0;
  for (const match of text.matchAll(end)) {
    const cut = match.index + match[0].length;
    out.push(text.slice(last, cut));
    last = cut;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export type Marked = { text: string; mark: boolean };

export function highlight(text: string, answer: readonly string[]): Marked[] {
  const answerWords = answer.map(words);
  return splitSentences(text).map((sentence) => {
    const own = words(sentence);
    if (own.size === 0) return { text: sentence, mark: false };
    const best = Math.max(0, ...answerWords.map((a) => [...own].filter((w) => a.has(w)).length));
    return { text: sentence, mark: best >= 3 && best / own.size >= 0.5 };
  });
}

/** Paragraphs of a passage: blank lines split, single line breaks join. */
export function paragraphs(text: string): string[] {
  return text
    .replace(/\r\n?/g, "\n")
    .split(/\n\s*\n/)
    .map((p) => p.replace(/\s*\n\s*/g, " ").trim())
    .filter(Boolean);
}

export function seconds(m: Metrics): string {
  return `${((m.latency_ms ?? 0) / 1000).toFixed(1)} s`;
}

export function tokens(m: Metrics): string {
  return `${((m.input_tokens ?? 0) + (m.output_tokens ?? 0)).toLocaleString("en-US")} tokens`;
}

export function cost(m: Metrics): string {
  return `$${(m.cost_usd ?? 0).toFixed(3)}`;
}

export function plural(n: number, one: string, many: string = `${one}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
}

/** "a", "a and b", "a, b and c". */
export function list(items: readonly string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/**
 * True when the chip is a real section number taken from the section label ("2.1" from "2.1 Adult dosage").
 * The API falls back to the passage number when a heading has no number; that chip is not a section.
 */
export function hasSectionNumber(passage: Passage): boolean {
  const chip = chipOf(passage);
  if (!/^\d+(\.\d+)*$/.test(chip)) return true; // "Boxed warning" and other named chips
  return passage.section === chip || passage.section.startsWith(`${chip} `);
}

/**
 * "Sections 2.1, 4 and 5.1 of Glucophage", grouped by document in the order the passages came. A passage
 * without a section number is named by its section label ("Highlights of prescribing information").
 */
export function sectionsSummary(passages: readonly Passage[]): string {
  const groups = new Map<string, { chips: string[]; labels: string[] }>();
  for (const p of passages) {
    const group = groups.get(p.document_title) ?? { chips: [], labels: [] };
    const [items, item] = hasSectionNumber(p) ? [group.chips, chipOf(p)] : [group.labels, p.section];
    if (!items.includes(item)) items.push(item);
    groups.set(p.document_title, group);
  }
  return [...groups]
    .map(([title, { chips, labels }]) => {
      const numbered = chips.length ? [`${chips.length === 1 ? "Section" : "Sections"} ${list(chips)}`] : [];
      return `${list([...numbered, ...labels])} of ${title}`;
    })
    .join("; ");
}

/** Distinct document titles of the passages, in order. */
export function documentTitles(passages: readonly Passage[]): string[] {
  return [...new Set(passages.map((p) => p.document_title))];
}
