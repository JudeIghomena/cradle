"""Split a document into passages along its own structure (Architecture.md section 5.2).

FDA labels have a table of contents that lists every numbered section (1, 2, 2.1, 5.1 ...). The
chunker reads that list and accepts a body line as a heading only when its number and title match an
entry, so a sentence that happens to start with a number never opens a section. Long sections are
split near TARGET_CHARS at sentence ends, with the last sentence repeated at the start of the next
piece so a dose and its condition are not cut apart. Anything without a label's contents list falls
back to Markdown headings, then to paragraphs.
"""

import math
import re
from dataclasses import dataclass, field, replace

from cradle.ingest.parse import Line

TARGET_CHARS = 3200  # about 800 tokens of English
OVERLAP_CHARS = 400
CHARS_PER_TOKEN = 4  # estimate for the stored count; the embedding provider counts exactly
HEADING_CHARS = 300  # the chunks.heading column; also keeps a huge heading line out of the embedding call

_HEADING = re.compile(r"^(\d{1,2}(?:\.\d{1,2})?) ([A-Z].{2,150})$")
_MARKDOWN_HEADING = re.compile(r"^#{1,6} +(.+)$")
_SENTENCE_END = re.compile(r"[.:;)\]]$")
_PLACEHOLDER = re.compile(r"^(?:n/?a|none)?\.?$", re.IGNORECASE)
CONTENTS = "FULL PRESCRIBING INFORMATION: CONTENTS"
BODY = "FULL PRESCRIBING INFORMATION"
# Unnumbered parts at the end of a label, matched only as whole upper case lines.
TRAILING_PARTS = {
    "MEDICATION GUIDE": "Medication Guide",
    "PATIENT INFORMATION": "Patient Information",
    "INSTRUCTIONS FOR USE": "Instructions for Use",
}


@dataclass(frozen=True)
class ChunkDraft:
    ordinal: int
    section: str | None
    heading: str | None
    page_start: int
    page_end: int
    text: str
    token_count: int


@dataclass
class _Section:
    section: str | None
    heading: str | None
    lines: list[Line] = field(default_factory=list)


def chunk_document(lines: list[Line]) -> list[ChunkDraft]:
    sections = _label_sections(lines) or _generic_sections(lines)
    drafts: list[ChunkDraft] = []
    for part in sections:
        for piece in _split(part.lines):
            text = "\n".join(line.text for line in piece).strip()
            if _PLACEHOLDER.match(text):  # empty, or a parent section that only says "N/A"
                continue
            drafts.append(
                ChunkDraft(
                    ordinal=len(drafts),
                    section=part.section,
                    heading=part.heading,
                    page_start=min(line.page for line in piece),
                    page_end=max(line.page for line in piece),
                    text=text,
                    token_count=math.ceil(len(text) / CHARS_PER_TOKEN),
                )
            )
    return drafts


def _key(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", title.lower())[:20]


def _same_title(title: str, listed: str) -> bool:
    """Titles wrap differently in the contents and the body, so either may be a prefix of the other."""
    key = _key(title)
    return bool(key) and (key.startswith(listed) or listed.startswith(key))


def _label_sections(lines: list[Line]) -> list[_Section] | None:
    texts = [line.text for line in lines]
    contents = next((i for i, t in enumerate(texts) if t.startswith(CONTENTS)), None)
    if contents is None:
        return None
    body = next((i for i in range(contents + 1, len(texts)) if texts[i] == BODY), None)
    if body is None:
        return None

    known: dict[str, str] = {}
    for text in texts[contents + 1 : body]:
        match = _HEADING.match(text)
        if match:
            known[match.group(1)] = _key(match.group(2))

    sections = [_Section(None, "Highlights of prescribing information", lines[:contents])]
    current = _Section(None, None)
    sections.append(current)
    seen: set[str] = set()
    for line in lines[body + 1 :]:
        match = _HEADING.match(line.text)
        number = match.group(1) if match else None
        if match and number in known and number not in seen and _same_title(match.group(2), known[number]):
            seen.add(number)
            current = _Section(number, match.group(2).strip())
            sections.append(current)
        elif line.text in TRAILING_PARTS:
            current = _Section(None, TRAILING_PARTS[line.text])
            sections.append(current)
        elif line.text.startswith(("PACKAGE LABEL", "PRINCIPAL DISPLAY PANEL")):
            current = _Section(None, "Package label")
            sections.append(current)
        elif current.heading is None and line.text.startswith("WARNING:"):
            current.heading = line.text[:HEADING_CHARS]  # the boxed warning, which comes before section 1
            if len(line.text) > HEADING_CHARS:  # a warning joined into one long line stays searchable
                current.lines.append(line)
        else:
            current.lines.append(line)
    return sections


def _generic_sections(lines: list[Line]) -> list[_Section]:
    sections = [_Section(None, None)]
    for line in lines:
        match = _MARKDOWN_HEADING.match(line.text)
        if match:
            sections.append(_Section(None, match.group(1).strip()[:HEADING_CHARS]))
        else:
            sections[-1].lines.append(line)
    return sections


def _units(lines: list[Line]) -> list[list[Line]]:
    """Runs of lines that end at a sentence end or a blank line: the places a split may fall."""
    units: list[list[Line]] = []
    current: list[Line] = []
    for line in lines:
        if not line.text:
            if current:
                units.append(current)
                current = []
            continue
        current.append(line)
        if _SENTENCE_END.search(line.text):
            units.append(current)
            current = []
    if current:
        units.append(current)
    return units


def _size(lines: list[Line]) -> int:
    return sum(len(line.text) + 1 for line in lines)


def _cut(line: Line) -> list[Line]:
    """A line longer than a piece (a file with no line breaks) is cut into lines of at most TARGET_CHARS,
    at a space in the back half of the window when there is one, each keeping the line's page.

    Without this a single 200,000 character line would become one passage, and every question that
    retrieved it would send all of it to the answer model.
    """
    text = line.text
    if len(text) <= TARGET_CHARS:
        return [line]
    out: list[Line] = []
    start = 0
    while len(text) - start > TARGET_CHARS:
        end = start + TARGET_CHARS
        space = text.rfind(" ", start + TARGET_CHARS // 2, end + 1)
        if space > start:
            out.append(replace(line, text=text[start:space]))
            start = space + 1
        else:  # no space near the end of the window: cut mid word
            out.append(replace(line, text=text[start:end]))
            start = end
    out.append(replace(line, text=text[start:]))
    return out


def _split(lines: list[Line]) -> list[list[Line]]:
    pieces: list[list[Line]] = []
    current: list[Line] = []
    last_unit: list[Line] = []
    for unit in _units(lines):
        # A unit too big for any piece (a long table) is cut by lines, and any one line longer than a
        # piece is cut too, so no passage grows past about TARGET_CHARS.
        parts = [unit] if _size(unit) <= TARGET_CHARS else [[piece] for line in unit for piece in _cut(line)]
        for part in parts:
            if current and _size(current) + _size(part) > TARGET_CHARS:
                pieces.append(current)
                current = list(last_unit) if _size(last_unit) <= OVERLAP_CHARS else []
            current.extend(part)
            last_unit = part
    if current:
        pieces.append(current)
    return pieces
