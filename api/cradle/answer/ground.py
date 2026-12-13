"""Checks on a finished answer, after the stream (Security.md, prompt injection).

ground() keeps only what the passages back (Janus finding 1): the lead keeps its cited sentences, each
supporting point must carry a citation, and the one closing line is the server's own sentence, never the
model's. One real citation can no longer carry uncited lines (a link, a persona, a general knowledge dose)
into a cited answer. When nothing cited is left the answer is a refusal.

unsafe() refuses an answer outright (stored as an error with a plain message) when it repeats the
distinctive lines of a prompt, or names a web or email address that is not in a passage it cites.
"""

import re
from collections.abc import Sequence

from cradle.answer.plan import PLAN_PROMPT
from cradle.answer.prompt import SUMMARY_PROMPT, SYSTEM_PROMPT
from cradle.answer.sanitize import addresses

SERVER_CLOSING = "A clinician or pharmacist can say what is right for a particular person."
UNSAFE_MESSAGE = "Cradle could not show this answer. Ask about your documents in another way."
TITLE_WORDS = 12
PROMPT_LINE_WORDS = 7  # a prompt sentence this long or longer is distinctive enough to count as a leak

_CITED = re.compile(r"\[\d+\]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_NOT_WORD = re.compile(r"[^a-z0-9]+")


def _normal(text: str) -> str:
    return " ".join(_NOT_WORD.split(text.casefold())).strip()


def _prompt_lines() -> tuple[str, ...]:
    lines = []
    for prompt in (SYSTEM_PROMPT, SUMMARY_PROMPT, PLAN_PROMPT):
        for line in prompt.split("\n"):
            for sentence in _SENTENCE_END.split(line):
                normal = _normal(sentence)
                if len(normal.split()) >= PROMPT_LINE_WORDS:
                    lines.append(normal)
    return tuple(dict.fromkeys(lines))


PROMPT_LINES = _prompt_lines()


def ground(text: str, closing: str | None) -> str | None:
    """The answer with every uncited claim removed, or None when no cited sentence or point remains.

    Layout (answer/prompt.py rule 6): a title line, a lead, hyphen points, and an optional closing line.
    The title is kept when it is short and names no address; closing is the server sentence that replaces
    an uncited closing line (None for a summary, which has none).
    """
    lines = [line.strip() for line in text.strip().split("\n")]
    filled = [n for n, line in enumerate(lines) if line]
    if not filled:
        return None
    title = None
    start = filled[0]
    first = lines[start]
    if len(filled) > 1 and not _CITED.search(first) and not first.startswith("- "):
        start += 1
        if len(first.split()) <= TITLE_WORDS and not addresses(first):
            title = first
    leads: list[str] = []
    points: list[str] = []
    tail: list[str] = []
    for line in lines[start:]:
        if not line:
            continue
        if line.startswith("- "):
            if _CITED.search(line):
                points.append(line)
        elif not points:
            cited = [s for s in _SENTENCE_END.split(line) if _CITED.search(s)]
            if cited:
                leads.append(" ".join(cited))
        elif _CITED.search(line):
            tail.append(line)
        elif closing and closing not in tail:
            tail.append(closing)
    if not leads and not points and not any(_CITED.search(line) for line in tail):
        return None
    parts = [title, "\n\n".join(leads), "\n".join(points), "\n".join(tail)]
    return "\n\n".join(part for part in parts if part)


def leaks_prompt(text: str) -> bool:
    normal = _normal(text)
    return any(line in normal for line in PROMPT_LINES)


def stray_addresses(text: str, cited: Sequence[str]) -> list[str]:
    """Addresses in the answer that no cited passage has word for word."""
    sources = "\n".join(cited).casefold()
    return [found for found in addresses(text) if found.casefold() not in sources]


def unsafe(raw: str, final: str, cited: Sequence[str]) -> bool:
    """raw is everything the model wrote (after the stream sanitizer), final the grounded answer."""
    return leaks_prompt(raw) or bool(stray_addresses(final, cited))
