"""How a passage is shown to the browser: one shape for chat, a saved conversation and search."""

import re
from typing import Any

from cradle.answer.prompt import PASSAGE_CHARS, section_label
from cradle.retrieval.search import Passage

EXCERPT_CHARS = 600
BOXED_WARNING = "Boxed warning"
_SECTION_NUMBER = re.compile(r"^(\d+(?:\.\d+)*)(?=\s|$)")


def passage_chip(number: int, p: Passage) -> str:
    """The short label on a citation button: the section number, the boxed warning, or the passage number."""
    match = _SECTION_NUMBER.match(section_label(p))
    if match:
        return match.group(1)
    if p.section is None and (p.heading or "").startswith("WARNING"):
        return BOXED_WARNING
    return str(number)


def passage_out(number: int, p: Passage) -> dict[str, Any]:
    return {
        "number": number,
        "document_id": str(p.document_id),
        "document_title": p.document_title,
        "section": section_label(p),
        "page_start": p.page_start,
        "page_end": p.page_end,
        "excerpt": p.text[:EXCERPT_CHARS],
        "text": p.text[:PASSAGE_CHARS],
        "chip": passage_chip(number, p),
    }
