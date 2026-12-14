"""The gold set: questions with known answers in five shared FDA labels, and questions none of them cover.

gold.json ships inside the API image (eval/ does not). Its in scope questions are the retrieval eval's
(eval/retrieval/questions.json, a test keeps the two equal) with each label named by its DailyMed set id.
A section is its number ("5.1") or, where the label gives it none, its heading ("Medication Guide").
"""

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

GOLD_FILE = Path(__file__).with_name("gold.json")
_NUMBERED = re.compile(r"\d+(\.\d+)*")


@dataclass(frozen=True)
class GoldQuestion:
    id: str
    set_id: str
    question: str
    sections: tuple[str, ...]


@dataclass(frozen=True)
class OutOfScope:
    id: str
    question: str


@dataclass(frozen=True)
class GoldSet:
    name: str
    version: int
    questions: tuple[GoldQuestion, ...]
    out_of_scope: tuple[OutOfScope, ...]

    @property
    def count(self) -> int:
        return len(self.questions) + len(self.out_of_scope)

    @property
    def set_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(q.set_id for q in self.questions))


@cache
def load() -> GoldSet:
    raw = json.loads(GOLD_FILE.read_text(encoding="utf-8"))
    return GoldSet(
        name=str(raw["name"]),
        version=int(raw["version"]),
        questions=tuple(
            GoldQuestion(str(q["id"]), str(q["set_id"]), str(q["question"]), tuple(map(str, q["sections"])))
            for q in raw["questions"]
        ),
        out_of_scope=tuple(OutOfScope(str(q["id"]), str(q["question"])) for q in raw["out_of_scope"]),
    )


def is_numbered(section: str) -> bool:
    return _NUMBERED.fullmatch(section) is not None


def section_matches(expected: str, section: str | None, heading: str | None) -> bool:
    """A numbered section matches itself and its subsections ("5.1" matches "5.1" and "5.1.2", never "5.10");
    a heading matches case insensitively by prefix, on a passage the label gives no number."""
    if is_numbered(expected):
        return section is not None and (section == expected or section.startswith(expected + "."))
    if section and section.lower().startswith(expected.lower()):
        return True
    return heading is not None and heading.strip().lower().startswith(expected.lower())
