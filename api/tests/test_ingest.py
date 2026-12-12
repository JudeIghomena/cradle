"""Parsing and chunking (Phase 2.2), on the real demo labels and on small made up documents."""

import re
from functools import cache
from pathlib import Path

import pytest

from cradle.ingest.chunk import OVERLAP_CHARS, TARGET_CHARS, ChunkDraft, chunk_document
from cradle.ingest.parse import Line, lines_for, pdf_lines

LABELS = Path(__file__).resolve().parents[2] / "eval" / "labels"
ALL_LABELS = ["metformin", "lisinopril", "atorvastatin", "sertraline", "warfarin"]
_HEADING = re.compile(r"^(\d{1,2}(?:\.\d{1,2})?) [A-Z]")


@cache
def label(name: str) -> tuple[tuple[Line, ...], tuple[ChunkDraft, ...]]:
    lines = pdf_lines((LABELS / f"{name}.pdf").read_bytes())
    return tuple(lines), tuple(chunk_document(lines))


def sections(name: str, number: str) -> list[ChunkDraft]:
    return [c for c in label(name)[1] if c.section == number]


# Real labels


@pytest.mark.parametrize("name", ALL_LABELS)
def test_every_section_in_the_contents_is_found(name):
    lines, chunks = label(name)
    texts = [line.text for line in lines]
    start = next(i for i, t in enumerate(texts) if t.startswith("FULL PRESCRIBING INFORMATION: CONTENTS"))
    end = texts.index("FULL PRESCRIBING INFORMATION", start)
    listed = [m.group(1) for t in texts[start + 1 : end] if (m := _HEADING.match(t))]
    # Parent sections that only hold subsections (2 before 2.1) have no text of their own.
    leaves = [n for n in listed if not any(other.startswith(n + ".") for other in listed)]
    found = {c.section for c in chunks}
    assert len(leaves) > 25 and [n for n in leaves if n not in found] == []


def test_metformin_sections_carry_their_heading_and_pages():
    [renal] = sections("metformin", "2.3")
    assert renal.heading == "Recommendations for Use in Renal Impairment"
    assert (renal.page_start, renal.page_end) == (4, 4)  # the body copy, not the contents on page 2
    assert "eGFR" in renal.text
    lactic = sections("metformin", "5.1")
    assert lactic[0].heading == "Lactic Acidosis" and lactic[0].page_start == 4 and lactic[-1].page_end == 6


def test_the_boxed_warning_is_its_own_passage_before_section_1():
    _, chunks = label("metformin")
    warning = next(c for c in chunks if c.heading == "WARNING: LACTIC ACIDOSIS")
    first_numbered = next(c for c in chunks if c.section)
    assert warning.ordinal < first_numbered.ordinal and first_numbered.section == "1"
    assert warning.section is None and "lactic acidosis" in warning.text


@pytest.mark.parametrize(
    ("name", "warning"),
    [("lisinopril", "FETAL TOXICITY"), ("sertraline", "SUICIDAL THOUGHTS"), ("warfarin", "BLEEDING RISK")],
)
def test_each_boxed_warning_is_found(name, warning):
    assert any((c.heading or "").startswith(f"WARNING: {warning}") for c in label(name)[1])


def test_a_label_without_a_boxed_warning_gets_none():
    assert not any((c.heading or "").startswith("WARNING") for c in label("atorvastatin")[1])


@pytest.mark.parametrize("name", ALL_LABELS)
def test_passages_stay_near_the_target_size_and_in_order(name):
    _, chunks = label(name)
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    assert all(len(c.text) <= TARGET_CHARS + OVERLAP_CHARS for c in chunks)
    assert all(c.page_start <= c.page_end for c in chunks)
    assert all(c.text.strip().upper() not in ("N/A", "") for c in chunks)


def test_superscript_debris_is_dropped():
    lines, _ = label("metformin")
    assert not any(re.fullmatch(r"[\d ]+", line.text) for line in lines)


def test_long_sections_split_with_a_repeated_sentence():
    lactic = sections("metformin", "5.1")
    assert len(lactic) >= 2
    tail = lactic[0].text.splitlines()[-1]
    assert lactic[1].text.startswith(tail) or tail in lactic[1].text.splitlines()[0:3]


# Made up documents


def _lines(*texts: str, page: int = 1) -> list[Line]:
    return [Line(page, t) for t in texts]


def _label(*body: str) -> list[Line]:
    return _lines(
        "HIGHLIGHTS OF PRESCRIBING INFORMATION",
        "Short summary.",
        "FULL PRESCRIBING INFORMATION: CONTENTS*",
        "1 INDICATIONS AND USAGE",
        "2 DOSAGE AND ADMINISTRATION",
        "FULL PRESCRIBING INFORMATION",
        *body,
    )


def test_a_sentence_starting_with_a_number_does_not_open_a_section():
    chunks = chunk_document(
        _label(
            "1 INDICATIONS AND USAGE",
            "For adults.",
            "12 Patients were enrolled in the trial.",
            "2 DOSAGE AND ADMINISTRATION",
            "500 mg daily.",
        )
    )
    assert [c.section for c in chunks if c.section] == ["1", "2"]
    assert "12 Patients were enrolled" in next(c for c in chunks if c.section == "1").text


def test_a_section_number_is_used_once():
    chunks = chunk_document(
        _label(
            "1 INDICATIONS AND USAGE",
            "For adults.",
            "2 DOSAGE AND ADMINISTRATION",
            "Take daily.",
            "1 INDICATIONS AND USAGE",
            "Repeated in a footer.",
        )
    )
    assert [c.section for c in chunks if c.section] == ["1", "2"]


def test_pages_follow_the_lines():
    lines = _label("1 INDICATIONS AND USAGE")
    lines += [Line(2, "First sentence."), Line(3, "Second sentence.")]
    [indications] = [c for c in chunk_document(lines) if c.section == "1"]
    assert (indications.page_start, indications.page_end) == (2, 3)


def test_markdown_headings_become_sections():
    data = b"# Dosage\nTake 500 mg twice daily.\n\n# Warnings\nWatch kidney function.\n"
    chunks = chunk_document(lines_for(data, "text/markdown"))
    assert [(c.heading, c.text) for c in chunks] == [
        ("Dosage", "Take 500 mg twice daily."),
        ("Warnings", "Watch kidney function."),
    ]


def test_plain_text_without_structure_splits_at_paragraphs():
    paragraph = ("This sentence is about forty characters. " * 20).strip()
    data = "\n\n".join([paragraph] * 12).encode()
    chunks = chunk_document(lines_for(data, "text/plain"))
    assert len(chunks) > 1 and all(c.heading is None and c.page_start == 1 for c in chunks)
    assert all(len(c.text) <= TARGET_CHARS + OVERLAP_CHARS for c in chunks)
    assert all(c.text.endswith(".") for c in chunks)  # never cut mid sentence


def test_a_table_line_longer_than_a_passage_is_still_kept():
    row = "x" * (TARGET_CHARS + 100)
    chunks = chunk_document(_lines("intro.", row, "end."))
    kept = "".join(line for c in chunks for line in c.text.splitlines() if set(line) == {"x"})
    assert kept == row  # every character, in order, cut into passages that fit
    assert all(len(c.text) <= TARGET_CHARS + OVERLAP_CHARS for c in chunks)


def test_a_document_that_is_one_huge_line_becomes_passages_near_the_target_size():
    # Grand Masters phase 2: a 200,000 character single line used to become one passage, and every
    # question that retrieved it sent all of it to the answer model.
    words = ("warfarin dose " * 15_000).strip()
    chunks = chunk_document([Line(4, words)])
    assert len(chunks) > 50
    assert all(len(c.text) <= TARGET_CHARS for c in chunks)
    assert all(c.page_start == c.page_end == 4 for c in chunks)
    assert all(not c.text.startswith(" ") and not c.text.endswith(" ") for c in chunks)  # cut at spaces
    assert " ".join(c.text for c in chunks) == words


def test_a_huge_line_with_no_spaces_is_cut_hard():
    chunks = chunk_document([Line(1, "y" * 10_000)])
    assert [len(c.text) for c in chunks] == [TARGET_CHARS, TARGET_CHARS, TARGET_CHARS, 400]


def test_a_huge_boxed_warning_line_gives_a_capped_heading():
    lines = _label(
        "WARNING: " + "B" * 200_000, "Bleeding can be fatal.", "1 INDICATIONS AND USAGE", "For adults."
    )
    chunks = chunk_document(lines)
    assert all(len(c.heading or "") <= 300 for c in chunks)
    assert "WARNING: BBB" in {(c.heading or "")[:12] for c in chunks}


def test_a_long_boxed_warning_line_keeps_its_text_searchable():
    lines = _label(
        "WARNING: " + "bleeding risk " * 100 + "TAILWORD", "1 INDICATIONS AND USAGE", "For adults."
    )
    assert any("TAILWORD" in c.text for c in chunk_document(lines))
