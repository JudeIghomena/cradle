// Answer parsing, citations, sentence highlighting and the panel's wording.
import { describe, expect, it } from "vitest";
import { highlight, parseAnswer, plainAnswer, sectionsSummary, sentencesCiting, splitSentences, streamingText } from "./answer";
import type { Passage } from "./types";

const P = (number: number, chip: string, document_title = "Glucophage (metformin)"): Passage => ({
  number,
  chip,
  document_id: `d-${document_title}`,
  document_title,
  section: `${chip} Section`,
  page_start: number + 2,
  page_end: number + 2,
  excerpt: "",
  text: "",
});
const PASSAGES = [P(1, "2.1"), P(2, "4"), P(3, "5.1")];

const ANSWER = [
  "Metformin starting dose and when to avoid it",
  "",
  "Adults usually start on 500 mg twice a day. The dose is raised gradually.[1]",
  "",
  "- Start low and increase by 500 mg weekly.[1]",
  "- Do not use with severe kidney impairment.[2]",
  "- Boxed warning: lactic acidosis.[3, 9]",
  "",
  "A clinician or pharmacist should confirm the dose.",
].join("\n");

const text = (parts: ReturnType<typeof parseAnswer>["lead"][number]) => parts.map((p) => (p.kind === "text" ? p.text : `<${p.chip}>`)).join("");

describe("parseAnswer", () => {
  it("splits title, lead, findings and trailing paragraph", () => {
    const a = parseAnswer(ANSWER, PASSAGES);
    expect(text(a.title!)).toBe("Metformin starting dose and when to avoid it");
    expect(a.lead.map(text)).toEqual(["Adults usually start on 500 mg twice a day. The dose is raised gradually.<2.1>"]);
    expect(a.findings.map(text)).toEqual([
      "Start low and increase by 500 mg weekly.<2.1>",
      "Do not use with severe kidney impairment.<4>",
      "Boxed warning: lactic acidosis.<5.1>",
    ]);
    expect(a.trailing.map(text)).toEqual(["A clinician or pharmacist should confirm the dose."]);
  });

  it("gives a one sentence answer no title", () => {
    const a = parseAnswer("None of your documents cover this.", PASSAGES);
    expect(a.title).toBeNull();
    expect(a.lead.map(text)).toEqual(["None of your documents cover this."]);
  });

  it("drops citations to passages that were not supplied", () => {
    const a = parseAnswer("Title\n\nA claim [7]. Another [2].", PASSAGES);
    expect(a.lead.map(text)).toEqual(["A claim. Another<4>."]);
  });

  it("keeps markup in model text as plain text", () => {
    const a = parseAnswer('Title\n\n<img src=x onerror="alert(1)"> and <b>bold</b>[1]', PASSAGES);
    expect(a.lead.map(text)).toEqual(['<img src=x onerror="alert(1)"> and <b>bold</b><2.1>']);
  });

  it("copies with chips and streams without markers", () => {
    expect(plainAnswer("Dose.[1] Risk [3]", PASSAGES)).toBe("Dose. [2.1] Risk [5.1]");
    expect(streamingText("Title\n\n- One.[1]\n- Two")).toBe("Title One. Two");
  });
});

describe("highlight", () => {
  const passage =
    "The recommended starting dose of GLUCOPHAGE is 500 mg orally twice a day or 850 mg once a day, given with meals. " +
    "Increase the dose in increments of 500 mg weekly. Patients receiving 2,000 mg a day may benefit from dosing three times a day.";

  it("splits sentences without breaking decimals and joins back exactly", () => {
    const parts = splitSentences("See section 2.1 first. Then 5.1 applies. End");
    expect(parts).toEqual(["See section 2.1 first. ", "Then 5.1 applies. ", "End"]);
    expect(splitSentences(passage).join("")).toBe(passage);
  });

  it("marks the passage sentences the citing answer sentence repeats", () => {
    const a = parseAnswer(ANSWER, PASSAGES);
    const citing = sentencesCiting(a, 1);
    expect(citing).toHaveLength(2);
    const marked = highlight(passage, ["Adults usually start on 500 mg twice a day or 850 mg once a day, taken with meals."]);
    expect(marked.map((m) => m.mark)).toEqual([true, false, false]);
    expect(marked.map((m) => m.text).join("")).toBe(passage);
  });
});

describe("panel wording", () => {
  it("names a passage without a section number by its section label, not the passage number", () => {
    const highlights = { ...P(3, "3"), section: "Highlights of prescribing information" };
    const numbered = { ...P(4, "4"), section: "4 Contraindications" };
    expect(sectionsSummary([highlights])).toBe("Highlights of prescribing information of Glucophage (metformin)");
    expect(sectionsSummary([numbered, highlights])).toBe(
      "Section 4 and Highlights of prescribing information of Glucophage (metformin)",
    );
  });

  it("groups sections by document", () => {
    expect(sectionsSummary(PASSAGES)).toBe("Sections 2.1, 4 and 5.1 of Glucophage (metformin)");
    expect(sectionsSummary([P(1, "2.1"), P(2, "7", "Coumadin (warfarin)")])).toBe(
      "Section 2.1 of Glucophage (metformin); Section 7 of Coumadin (warfarin)",
    );
  });
});

describe("summary layout", () => {
  it("drops a Key findings heading the model wrote, since the card already labels the points", () => {
    const parsed = parseAnswer("Warfarin label summary\n\nWhat it covers [1].\n\nKey findings:\n- Bleeding risk [1].", []);
    expect(parsed.lead).toHaveLength(1);
    expect(parsed.findings).toHaveLength(1);
    expect(JSON.stringify(parsed)).not.toMatch(/Key findings/);
  });
});
