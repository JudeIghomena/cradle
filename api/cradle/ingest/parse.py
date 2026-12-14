"""Turn an uploaded file into numbered lines of text, keeping the page each line came from."""

import io
import re
from dataclasses import dataclass

from pypdf import PdfReader


@dataclass(frozen=True)
class Line:
    page: int
    text: str


_SPACES = re.compile(r"[ \t  -​]+")
# Superscripts (the 2 in m2, the 12 in B12) come out of the PDF as lines of bare numbers.
_DEBRIS = re.compile(r"^[\d\s*]*$")


def _clean(raw: str) -> str:
    # NUL is dropped: some PDFs extract it, and Postgres text cannot store it.
    return _SPACES.sub(" ", raw.replace("\x00", "")).strip()


def pdf_lines(data: bytes) -> list[Line]:
    reader = PdfReader(io.BytesIO(data))
    lines: list[Line] = []
    for number, page in enumerate(reader.pages, start=1):
        for raw in (page.extract_text() or "").splitlines():
            text = _clean(raw)
            if text and not _DEBRIS.match(text):
                lines.append(Line(number, text))
    return lines


def text_lines(data: bytes) -> list[Line]:
    """Text and Markdown have no pages; every line is page 1. Blank lines are kept as paragraph breaks."""
    return [Line(1, _clean(raw)) for raw in data.decode("utf-8-sig").splitlines()]


def lines_for(data: bytes, mime_type: str) -> list[Line]:
    return pdf_lines(data) if mime_type == "application/pdf" else text_lines(data)
