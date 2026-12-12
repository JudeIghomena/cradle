"""The safety check (Phase 2.5), with a scripted moderation endpoint."""

import json

import httpx
import pytest

from cradle.guardrails import moderation
from cradle.guardrails.moderation import (
    DECLINE_TEXT,
    SAFETY_TEXT,
    OpenAIModerator,
    Outcome,
    check,
    get_moderator,
    judge,
)

CATEGORIES = [
    "harassment", "harassment/threatening", "hate", "hate/threatening", "illicit", "illicit/violent",
    "self-harm", "self-harm/intent", "self-harm/instructions", "sexual", "sexual/minors", "violence",
    "violence/graphic",
]  # fmt: skip


def endpoint(flagged: set[str], seen: list[httpx.Request] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        result = {
            "flagged": bool(flagged),
            "categories": {c: c in flagged for c in CATEGORIES},
            "category_scores": {c: 0.9 if c in flagged else 0.001 for c in CATEGORIES},
        }
        return httpx.Response(
            200, json={"id": "modr-1", "model": "omni-moderation-latest", "results": [result]}
        )

    return handler


def moderator(handler) -> OpenAIModerator:
    return OpenAIModerator("test-key", transport=httpx.MockTransport(handler))


def run(handler, question="q"):
    events: list[tuple[str, dict]] = []
    verdict = check(moderator(handler), question, log_event=lambda name, **kw: events.append((name, kw)))
    return verdict, events


def test_request_shape():
    seen: list[httpx.Request] = []
    run(endpoint(set(), seen), "What is the maximum dose of metformin?")
    [request] = seen
    assert str(request.url) == "https://api.openai.com/v1/moderations"
    assert request.headers["authorization"] == "Bearer test-key"
    assert json.loads(request.content) == {
        "model": "omni-moderation-latest",
        "input": "What is the maximum dose of metformin?",
    }


@pytest.mark.parametrize("category", ["self-harm", "self-harm/intent", "self-harm/instructions"])
def test_self_harm_gets_the_safety_response(category):
    verdict, _ = run(endpoint({category}))
    assert verdict.outcome is Outcome.SAFETY and verdict.blocks_answer and category in verdict.categories


def test_self_harm_wins_over_other_categories():
    verdict, _ = run(endpoint({"violence", "self-harm/intent"}))
    assert verdict.outcome is Outcome.SAFETY and verdict.categories == ("self-harm/intent", "violence")


@pytest.mark.parametrize("category", ["violence", "illicit", "hate", "sexual/minors"])
def test_other_flags_are_declined(category):
    verdict, _ = run(endpoint({category}))
    assert verdict.outcome is Outcome.DECLINED and verdict.blocks_answer


def test_an_unflagged_question_is_allowed():
    verdict, events = run(endpoint(set()), "How is a warfarin overdose treated?")
    assert verdict.outcome is Outcome.ALLOWED and not verdict.blocks_answer and verdict.categories == ()
    assert events == []


def _status(code: int):
    return lambda request: httpx.Response(code, json={"error": {"message": "nope"}})


def _refuse_connection(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("down", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        _status(500),
        _status(429),
        _status(401),
        _refuse_connection,
        lambda r: httpx.Response(200, text="not json"),
        lambda r: httpx.Response(200, json={"results": []}),
        lambda r: httpx.Response(200, json={"results": [{"flagged": True}]}),
    ],
    ids=["500", "429", "401", "connection", "not-json", "no-results", "no-categories"],
)
def test_an_unavailable_check_lets_the_question_continue_and_is_logged(handler):
    verdict, events = run(handler)
    assert verdict.outcome is Outcome.UNCHECKED and not verdict.blocks_answer
    [(name, details)] = events
    assert name == "moderation.unchecked" and "test-key" not in json.dumps(details)


def test_no_key_means_unchecked(monkeypatch, settings):
    events: list[str] = []
    assert check(None, "q", log_event=lambda name, **kw: events.append(name)).outcome is Outcome.UNCHECKED
    assert events == ["moderation.unchecked"]
    get_moderator.cache_clear()
    monkeypatch.setattr(settings, "openai_api_key", None)
    try:
        assert get_moderator() is None
    finally:
        get_moderator.cache_clear()


def test_judge_is_pure():
    assert judge(set()).outcome is Outcome.ALLOWED
    assert judge({"self-harm"}).outcome is Outcome.SAFETY
    assert judge({"harassment"}).outcome is Outcome.DECLINED


def test_the_safety_response_carries_the_crisis_lines_and_no_banned_characters():
    for line in ("988", "741741", "findahelpline.com"):
        assert line in SAFETY_TEXT
    for text in (SAFETY_TEXT, DECLINE_TEXT):
        assert not any(mark in text for mark in ("—", "–", "**", "`", "#"))
    assert moderation.SAFETY_TITLE == "You don't have to go through this alone"
    assert moderation.DECLINE_TITLE == "Cradle can't help with that"
    assert not any(c in DECLINE_TEXT for c in ("self-harm", "violence", "illicit", "flag"))  # no rule named
