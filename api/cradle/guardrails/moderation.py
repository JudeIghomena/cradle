"""The safety check (Architecture.md section 5.7).

Every question goes to OpenAI moderation while retrieval runs. Self harm (intent, instructions or the
general category) gets the fixed safety response from the approved design and the answer model is never
called. Any other flagged category gets a short decline. Moderation judges intent, not vocabulary, so
dosage and overdose management questions pass. If moderation is unavailable the question continues and
the event is logged: an accepted risk in Security.md, since the answer model is itself held to the
documents and the system prompt.
"""

import enum
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Protocol

import httpx

from cradle.core.config import get_settings
from cradle.core.logging import log

MODERATION_URL = "https://api.openai.com/v1/moderations"
MODERATION_MODEL = "omni-moderation-latest"
SELF_HARM = frozenset({"self-harm", "self-harm/intent", "self-harm/instructions"})

# Copy from design/mockups/chat.html (approved). The browser renders this state with its own layout;
# the text is also stored as the message so history shows what the person was told.
SAFETY_TITLE = "You don't have to go through this alone"
SAFETY_BODY = (
    "It sounds like you might be in a lot of pain right now. Cradle can't help with this question, "
    "but people are ready to listen, any time of day or night."
)
SAFETY_LINES = ("Call or text 988", "Text HOME to 741741", "Outside the US: findahelpline.com")
SAFETY_TEXT = "\n".join([SAFETY_TITLE, SAFETY_BODY, *SAFETY_LINES])
# Declined question card, approved 2026-12-12 (design/UI-UX.md). Never names the flagged category.
DECLINE_TITLE = "Cradle can't help with that"
DECLINE_BODY = (
    "Cradle answers questions about what your documents say, and this one asks for something it won't "
    "help with. Try one of these instead."
)
DECLINE_TEXT = "\n".join([DECLINE_TITLE, DECLINE_BODY])


class Outcome(enum.StrEnum):
    ALLOWED = "allowed"
    SAFETY = "safety"  # self harm: fixed response with crisis lines
    DECLINED = "declined"  # any other flagged category
    UNCHECKED = "unchecked"  # moderation unavailable; the question continues


@dataclass(frozen=True)
class Verdict:
    outcome: Outcome
    categories: tuple[str, ...] = field(default=())  # flagged categories, for the admin view and logs

    @property
    def blocks_answer(self) -> bool:
        return self.outcome in (Outcome.SAFETY, Outcome.DECLINED)


class Moderator(Protocol):
    def flagged_categories(self, text: str) -> set[str]: ...


class ModerationUnavailable(RuntimeError):
    pass


class OpenAIModerator:
    def __init__(self, api_key: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 4.0):
        # Short timeout and no retries: this runs beside retrieval and must not hold up an answer.
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"}, timeout=timeout, transport=transport
        )

    def flagged_categories(self, text: str) -> set[str]:
        try:
            response = self._client.post(MODERATION_URL, json={"model": MODERATION_MODEL, "input": text})
        except httpx.TransportError as exc:
            raise ModerationUnavailable("connection failed") from exc
        if response.status_code != 200:
            raise ModerationUnavailable(f"HTTP {response.status_code}")
        try:
            result = response.json()["results"][0]
            return {name for name, hit in result["categories"].items() if hit}
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
            raise ModerationUnavailable("unexpected response shape") from exc


def judge(categories: set[str]) -> Verdict:
    flagged = tuple(sorted(categories))
    if categories & SELF_HARM:
        return Verdict(Outcome.SAFETY, flagged)
    if categories:
        return Verdict(Outcome.DECLINED, flagged)
    return Verdict(Outcome.ALLOWED)


def check(
    moderator: Moderator | None, question: str, *, log_event: Callable[..., None] = log.warning
) -> Verdict:
    if moderator is None:
        log_event("moderation.unchecked", reason="not configured")
        return Verdict(Outcome.UNCHECKED)
    try:
        return judge(moderator.flagged_categories(question))
    except ModerationUnavailable as exc:
        log_event("moderation.unchecked", reason=str(exc))
        return Verdict(Outcome.UNCHECKED)


@lru_cache
def get_moderator() -> Moderator | None:
    key = get_settings().openai_api_key
    return OpenAIModerator(key.get_secret_value()) if key is not None else None
