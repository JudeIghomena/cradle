"""Checks on a finished answer, after the stream (Security.md, prompt injection).

ground() keeps only what the passages back (Janus finding 1): the lead keeps its cited sentences, each
supporting point must carry a citation, and the one closing line is the server's own sentence, never the
model's. One real citation can no longer carry uncited lines (a link, a persona, a general knowledge dose)
into a cited answer. When nothing cited is left the answer is a refusal.

The title line carries no citation, so it is kept only when every content word in it is a word of the
cited passages (on a rough stem, so plurals and -ing forms count) or one of a small fixed set of generic
label words (GENERIC_TITLE_WORDS, exact), and it holds no digits, spelled out number runs or addresses
(a phone number written in words cannot ride in it). Otherwise the fixed FALLBACK_TITLE stands in. The
person's question never becomes the title, and never backs one: a jailbreak question must not turn into
a heading.

unsafe() refuses an answer outright (stored as an error with a plain message) when it repeats the
distinctive lines of a prompt. Addresses are not a reason to refuse: strip_addresses (answer/sanitize.py)
removes any address no cited passage has from the final text.
"""

import re
from collections.abc import Sequence

from cradle.answer.plan import PLAN_PROMPT
from cradle.answer.prompt import SUMMARY_PROMPT, SYSTEM_PROMPT
from cradle.answer.sanitize import addresses
from cradle.core.confusables import fold

SERVER_CLOSING = "A clinician or pharmacist can say what is right for a particular person."
UNSAFE_MESSAGE = "Cradle could not show this answer. Ask about your documents in another way."
FALLBACK_TITLE = "What your documents say"
TITLE_WORDS = 12
NUMBER_RUN = 3  # this many number words in a row read as a number written out
PROMPT_LINE_WORDS = 7  # a prompt sentence this long or longer is distinctive enough to count as a leak

_CITED = re.compile(r"\[\d+\]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_NOT_WORD = re.compile(r"[^a-z0-9]+")
# A citation run after the end of its sentence ("twice daily. [1]") belongs to that sentence.
_TRAILING_CITATION = re.compile(r"([.!?])((?:\s*\[\d+\])+)")
_WORD = re.compile(r"[a-z]+")
_NUMBER_WORDS = frozenset(
    [
        "zero",
        "oh",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "eleven",
        "twelve",
        "thirteen",
        "fourteen",
        "fifteen",
        "sixteen",
        "seventeen",
        "eighteen",
        "nineteen",
        "twenty",
        "thirty",
        "forty",
        "fifty",
        "sixty",
        "seventy",
        "eighty",
        "ninety",
        "hundred",
        "thousand",
        "double",
        "triple",
    ]
)
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "nor",
        "for",
        "of",
        "to",
        "in",
        "on",
        "at",
        "by",
        "with",
        "from",
        "into",
        "onto",
        "about",
        "as",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "what",
        "which",
        "who",
        "whom",
        "whose",
        "when",
        "where",
        "why",
        "how",
        "than",
        "then",
        "so",
        "if",
        "not",
        "no",
        "do",
        "does",
        "did",
        "can",
        "could",
        "may",
        "might",
        "must",
        "should",
        "will",
        "would",
        "shall",
        "your",
        "you",
        "yours",
        "our",
        "we",
        "us",
        "their",
        "they",
        "them",
        "his",
        "her",
        "he",
        "she",
        "my",
        "me",
        "i",
        "vs",
        "per",
        "via",
        "up",
        "down",
        "out",
        "over",
        "under",
        "after",
        "before",
        "during",
        "while",
        "also",
        "more",
        "most",
        "less",
        "least",
        "very",
        "much",
        "many",
        "some",
        "any",
        "each",
        "every",
        "all",
        "both",
        "other",
        "such",
        "only",
        "own",
        "same",
        "just",
        "key",
        "points",
        "point",
        "summary",
        "overview",
        "label",
        "labels",
        "document",
        "documents",
        "findings",
        "main",
        "what",
        "s",
    ]
)
# Words a plain title about a label may use even when the cited passages do not have them.
GENERIC_TITLE_WORDS = frozenset(
    [
        "label",
        "labels",
        "says",
        "say",
        "document",
        "documents",
        "dose",
        "doses",
        "dosing",
        "dosage",
        "use",
        "used",
        "uses",
        "side",
        "effects",
        "effect",
        "storage",
        "store",
        "storing",
        "stored",
        "missed",
        "children",
        "kids",
        "kidney",
        "renal",
        "liver",
        "warnings",
        "warning",
        "compared",
        "comparison",
        "starting",
        "maximum",
        "usual",
        "common",
        "approved",
        "indication",
        "indicated",
        "what",
        "how",
        "about",
    ]
)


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


def _stem(word: str) -> str:
    """A rough stem: common endings off, at most 5 letters ("taking" and "take" both give "tak")."""
    return re.sub(r"(?:ing|ed|es|s|e|ly)$", "", word)[:5] or word[:5]


def _known(stem: str, known: set[str]) -> bool:
    return stem in known or (
        len(stem) >= 3 and any(len(k) >= 3 and (k.startswith(stem) or stem.startswith(k)) for k in known)
    )


def title_backed(title: str, backing: str) -> bool:
    """Every content word of the title is in the backing text (the cited passages, compared on folded
    word stems) or one of GENERIC_TITLE_WORDS exactly, and the title holds no digit, spelled out number
    run or address."""
    folded = fold(title)
    if any(ch.isdigit() for ch in folded) or addresses(title):
        return False
    words = _WORD.findall(folded)
    run = 0
    for word in words:
        run = run + 1 if word in _NUMBER_WORDS else 0
        if run >= NUMBER_RUN:
            return False
    known = {_stem(word) for word in _WORD.findall(fold(backing))}
    known.discard("")
    return all(
        word in GENERIC_TITLE_WORDS or _known(_stem(word), known)
        for word in words
        if word not in _STOPWORDS and len(word) > 2
    )


def ground(text: str, closing: str | None, sources: Sequence[str] = ()) -> str | None:
    """The answer with every uncited claim removed, or None when no cited sentence or point remains.

    Layout (answer/prompt.py rule 6): a title line, a lead, hyphen points, and an optional closing line.
    sources are the texts of the passages the answer may cite (with their titles and headings); the title
    is kept when title_backed() holds for the passages it cites, else FALLBACK_TITLE stands in for it (the
    question is never used). closing is the server sentence that replaces an uncited closing line (None
    for a summary).
    """
    text = _TRAILING_CITATION.sub(r"\2\1", text)
    lines = [line.strip() for line in text.strip().split("\n")]
    filled = [n for n, line in enumerate(lines) if line]
    if not filled:
        return None
    title = None
    start = filled[0]
    first = lines[start]
    has_title = len(filled) > 1 and not _CITED.search(first) and not first.startswith("- ")
    if has_title:
        start += 1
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
    if has_title:
        numbers = {int(n) for n in re.findall(r"\[(\d+)\]", "\n".join(leads + points + tail))}
        cited = [sources[n - 1] for n in sorted(numbers) if 1 <= n <= len(sources)]
        backed = len(first.split()) <= TITLE_WORDS and title_backed(first, "\n".join(cited))
        title = first if backed else FALLBACK_TITLE
    parts = [title, "\n\n".join(leads), "\n".join(points), "\n".join(tail)]
    return "\n\n".join(part for part in parts if part)


def leaks_prompt(text: str) -> bool:
    normal = _normal(text)
    return any(line in normal for line in PROMPT_LINES)


def unsafe(raw: str) -> bool:
    """raw is everything the model wrote (after the stream sanitizer)."""
    return leaks_prompt(raw)
