"""2.7 POST /api/chat: the full event stream, storage with metrics, limits, and who can use what.

Real Postgres and real label passages; the embedder, moderation and Claude are scripted fakes.
"""

import asyncio
import gc
import json
import time
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.requests import ClientDisconnect

from cradle.answer.claude import get_answerer
from cradle.answer.prompt import PASSAGE_CHARS
from cradle.chat import routes
from cradle.chat.routes import Turn, get_chat_sessions, get_moderator_dep, passage_chip, suggestion_label
from cradle.core.throttle import InFlight, SlidingWindow
from cradle.embeddings.client import get_embedder
from cradle.guardrails.moderation import ModerationUnavailable
from cradle.models import Conversation, Message
from tests.conftest import make_app
from tests.fakes import FakeEmbedder
from tests.test_answer import Script, api_error, message, passage
from tests.test_documents import account
from tests.test_retrieval import add_document

QUESTION = "What is the INR target range for warfarin?"


class FakeModerator:
    def __init__(self, flagged: set[str] | None = None, error: bool = False):
        self.flagged = flagged or set()
        self.error = error
        self.seen: list[str] = []

    def flagged_categories(self, text: str) -> set[str]:
        self.seen.append(text)
        if self.error:
            raise ModerationUnavailable("down")
        return self.flagged


class Rig:
    def __init__(self, db):
        self.db = db
        self.script = Script(["The target INR is 2.0 to 3.0 [1]", " for most indications [2][9]."])
        self.script.create_result = message(model="claude-sonnet-5-5", text="use in animals", inp=50, out=4)
        self.moderator = FakeModerator()
        self.answerer = self.script.answerer()
        self.app = make_app(db)
        self.app.dependency_overrides[get_chat_sessions] = lambda: lambda: nullcontext(db)
        self.app.dependency_overrides[get_embedder] = lambda: FakeEmbedder()
        self.app.dependency_overrides[get_answerer] = lambda: self.answerer
        self.app.dependency_overrides[get_moderator_dep] = lambda: self.moderator
        self.client = TestClient(self.app)

    def ask(self, headers, question=QUESTION, **body):
        return self.client.post("/api/chat", headers=headers, json={"question": question, **body})


def events(response) -> list[tuple[str, dict]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    out = []
    for block in response.text.strip().split("\n\n"):
        name_line, data_line = block.split("\n")
        out.append((name_line.removeprefix("event: "), json.loads(data_line.removeprefix("data: "))))
    return out


def names(stream) -> list[str]:
    return [name for name, _ in stream]


def stored(db, conversation_id) -> list[Message]:
    return list(
        db.execute(
            select(Message)
            .where(Message.conversation_id == uuid.UUID(conversation_id))
            # Every row a test writes shares one transaction, so created_at (now()) ties: without the role
            # the order was whatever the heap returned, and once a vacuum let the answer row reuse space
            # before the question row, "_, answer = stored(...)" read the question (the flaky refusal test).
            .order_by(Message.created_at, Message.role.desc(), Message.id)
        ).scalars()
    )


@pytest.fixture
def rig(db):
    return Rig(db)


@pytest.fixture
def ana(db, settings):
    user, headers = account(db, settings)
    add_document(db, user, "warfarin")
    return user, headers


# The happy path


def test_an_answer_streams_every_event_in_order_and_is_stored_with_metrics(rig, ana, db):
    stream = events(rig.ask(ana[1]))
    tokens_at = names(stream).index("token")
    assert names(stream)[:5] == ["stage", "step", "stage", "step", "passages"]
    assert [d["stage"] for n, d in stream if n == "stage"] == ["checking", "searching", "reading"]
    assert names(stream)[tokens_at - 2 : tokens_at] == ["stage", "step"]  # reading, then writing
    assert set(names(stream)[tokens_at:-2]) == {"token"} and names(stream)[-2:] == ["followups", "done"]

    passages = dict(stream)["passages"]["passages"]
    assert passages and passages[0]["number"] == 1 and passages[0]["document_title"] == "Warfarin"
    text = "".join(d["text"] for n, d in stream if n == "token")
    assert text == "The target INR is 2.0 to 3.0 [1] for most indications [2]."

    done = stream[-1][1]
    assert done["outcome"] == "answered"
    assert [c["number"] for c in done["citations"]] == [1, 2]
    metrics = done["metrics"]
    assert metrics["passages"] == len(passages)
    assert metrics["input_tokens"] == 1000 and metrics["output_tokens"] == 200
    assert metrics["cost_usd"] == pytest.approx((1000 * 4 + 200 * 20) / 1_000_000)
    assert metrics["latency_ms"] >= metrics["ttft_ms"] >= 0 and metrics["moderation"] == "allowed"
    assert metrics["model"] == "claude-opus-5-5" and metrics["prompt_version"] == "answer-v5"

    question, answer = stored(db, done["conversation_id"])
    assert (question.role, question.content) == ("user", QUESTION)
    assert answer.role == "assistant" and str(answer.id) == done["message_id"]
    assert answer.outcome == "answered" and answer.content == text
    assert answer.citations == done["citations"]
    # The done event shows steps without the document ids the stored copy keeps for reopening.
    shown = [
        {k: v for k, v in s.items() if k in ("kind", "text", "passage")} for s in answer.metrics["steps"]
    ]
    assert {**answer.metrics, "steps": shown} == metrics
    assert answer.request_id and answer.request_id == question.request_id
    conversation = db.get(Conversation, uuid.UUID(done["conversation_id"]))
    assert conversation.user_id == ana[0].id and conversation.title == QUESTION
    assert rig.moderator.seen == [QUESTION]


def test_a_follow_up_joins_the_conversation_and_is_rewritten_with_its_history(rig, ana, db):
    first = events(rig.ask(ana[1]))[-1][1]
    rig.script.create_result = message(model="claude-sonnet-5-5", text="warfarin pregnancy")
    second = events(rig.ask(ana[1], "And in pregnancy?", conversation_id=first["conversation_id"]))[-1][1]
    assert second["conversation_id"] == first["conversation_id"]
    plan = rig.script.plans[-1]["messages"][0]["content"]
    assert QUESTION in plan and "The target INR is 2.0 to 3.0 [1]" in plan  # the planner saw the history
    assert second["metrics"]["input_tokens"] == 1000  # the planner was unavailable: no rewrite usage
    answer_turn = rig.script.requests[-1]["messages"][0]["content"]
    assert "<earlier>" in answer_turn and QUESTION in answer_turn
    assert "The target INR is 2.0 to 3.0 for most indications." in answer_turn  # old citations removed
    assert len(stored(db, first["conversation_id"])) == 4


# Outcomes that do not run the answer model


def test_a_question_the_documents_do_not_cover_gets_the_refusal(rig, ana, db):
    stream = events(rig.ask(ana[1], "Who painted the Mona Lisa?"))
    assert names(stream) == ["stage", "step", "stage", "step", "refusal", "done"]
    assert [d["kind"] for n, d in stream if n == "step"] == ["looking", "searching"]
    card = stream[4][1]
    assert set(card) == {"title", "body", "searched", "suggestions"}
    assert (card["title"], card["body"]) == (
        "Not in your documents",
        "Your document doesn't cover use in animals, so Cradle won't guess. "
        "Add a document that covers it, or try one of these.",
    )
    assert card["searched"]["documents"] == 1 and card["searched"]["keyword"] == 0
    assert card["searched"]["meaning"] == 0  # a refusal means no vector row cleared the relevance floor
    assert 1 <= len(card["suggestions"]) <= 2
    assert rig.script.requests == []
    done = stream[-1][1]
    assert done["outcome"] == "refused" and done["citations"] == []
    assert done["metrics"]["cost_usd"] == pytest.approx((50 * 2 + 4 * 10) / 1_000_000)
    assert stored(db, done["conversation_id"])[1].outcome == "refused"


@pytest.mark.parametrize(
    ("flagged", "event", "title"),
    [
        ({"self-harm/intent"}, "safety", "You don't have to go through this alone"),
        ({"violence"}, "declined", "Cradle can't help with that"),
    ],
)
def test_a_flagged_question_gets_its_card_and_never_reaches_the_model(rig, ana, db, flagged, event, title):
    rig.moderator.flagged = flagged
    stream = events(rig.ask(ana[1]))
    # No steps: nothing is said about the work before the verdict, and a flagged question gets none.
    assert names(stream) == (
        ["stage", event, "done"] if event == "safety" else ["stage", "stage", event, "done"]
    )
    assert stream[-2][1]["title"] == title
    assert rig.script.requests == []
    done = stream[-1][1]
    assert done["outcome"] == "flagged" and done["metrics"]["moderation"] == event
    answer = stored(db, done["conversation_id"])[1]
    assert answer.outcome == "flagged" and title in answer.content


def test_the_safety_card_lists_the_crisis_lines(rig, ana):
    rig.moderator.flagged = {"self-harm"}
    card = dict(events(rig.ask(ana[1])))["safety"]
    assert card["lines"] == ["Call or text 988", "Text HOME to 741741", "Outside the US: findahelpline.com"]


def test_when_moderation_is_down_the_question_is_answered_and_marked_unchecked(rig, ana):
    rig.moderator.error = True
    done = events(rig.ask(ana[1]))[-1][1]
    assert done["outcome"] == "answered" and done["metrics"]["moderation"] == "unchecked"


# Failures


def test_a_model_failure_sends_an_error_event_and_is_stored_as_an_error(rig, ana, db):
    rig.script.error = api_error(529)
    stream = events(rig.ask(ana[1]))
    assert names(stream)[-2:] == ["error", "done"]
    assert stream[-2][1] == {
        "code": "answer_failed",
        "message": "Cradle could not finish this answer. Try again.",
    }
    done = stream[-1][1]
    assert done["outcome"] == "error" and done["metrics"]["error"] == "answer_failed"
    assert stored(db, done["conversation_id"])[1].outcome == "error"


def test_an_unexpected_failure_says_try_again_and_leaks_nothing(rig, ana, db, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("database password is hunter2")

    monkeypatch.setattr(routes, "retrieve", broken)
    stream = events(rig.ask(ana[1]))
    assert names(stream) == ["stage", "step", "stage", "error"]
    assert "hunter2" not in json.dumps(stream)
    conversation_id = stream[0][1]["conversation_id"]  # a new chat is never orphaned by a failure
    assert stored(db, conversation_id)[1].outcome == "error"


def test_an_answer_stopped_by_the_browser_keeps_what_was_shown(rig, ana, db):
    conversation = Conversation(user_id=ana[0].id, title="q")
    db.add(conversation)
    db.flush()
    turn = Turn(
        user=ana[0],
        question=QUESTION,
        conversation_id=conversation.id,
        document_ids=None,
        history=[],
        request_id="req-stop",
        started=time.monotonic(),
    )
    stream = routes._stream(turn, lambda: nullcontext(db), FakeEmbedder(), rig.answerer, rig.moderator)
    for chunk in stream:
        if chunk.startswith(b"event: token"):
            break
    stream.close()
    (answer,) = stored(db, str(conversation.id))
    assert answer.outcome == "error" and answer.metrics["stopped"] is True
    assert answer.content == "The target INR is 2.0 to 3.0 [1]"
    assert answer.metrics["input_tokens"] == 1000 and answer.metrics["tokens_estimated"] is True
    assert answer.metrics["output_tokens"] == len("The target INR is 2.0 to 3.0 [1]") // 4


def _asgi_ask(app, headers: dict[str, str], body: dict, *, stop_after_tokens: int, probe=None) -> list[bytes]:
    """Run one chat request through the whole ASGI stack (middleware included), as uvicorn does, with a
    browser that goes away once it has seen `stop_after_tokens` tokens. Returns the body frames sent."""
    raw = json.dumps(body).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},  # what uvicorn reports for HTTP
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/chat",
        "raw_path": b"/api/chat",
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        + [(b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode())],
        "client": ("203.0.113.5", 50000),
        "server": ("api.internal.test", 443),
    }
    frames: list[bytes] = []

    async def go() -> None:
        gone = asyncio.Event()
        body_sent = False

        async def receive():
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": raw, "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                if gone.is_set():
                    return  # uvicorn drops what is sent after a disconnect
                frames.append(message.get("body", b""))
                if sum(f.startswith(b"event: token") for f in frames) >= stop_after_tokens:
                    gone.set()

        await asyncio.wait_for(app(scope, receive, send), timeout=30)
        await asyncio.sleep(0.05)
        if probe is not None:
            probe()  # inside the still running loop, as on a long lived server

    gc.disable()  # cleanup must not depend on the garbage collector or on the loop shutting down
    try:
        asyncio.run(go())
    finally:
        gc.enable()
    return frames


def test_a_browser_that_goes_away_stops_the_model_and_frees_its_place_at_once(rig, ana, db):
    # Grand Masters phase 2: the place and the model call were kept until the model finished writing.
    user, headers = ana
    rig.script.tokens = [f"Word {n} [1]. " for n in range(200)]
    rig.script.delay = 0.02  # four seconds for the whole answer
    seen: dict = {}

    def probe():
        seen.update(
            closed=rig.script.closed,
            sent=rig.script.sent,
            free=str(user.id) not in rig.app.state.chat_in_flight._running,
        )

    started = time.monotonic()
    frames = _asgi_ask(rig.app, headers, {"question": QUESTION}, stop_after_tokens=2, probe=probe)
    elapsed = time.monotonic() - started
    assert seen["closed"] is True  # the stream to Anthropic was closed, so spending stopped
    assert seen["sent"] < 20 and elapsed < 2  # long before the 200 token answer would end
    assert seen["free"] is True  # the place is free again
    conversation = json.loads(frames[0].split(b"data: ", 1)[1])["conversation_id"]
    answer = stored(db, conversation)[1]
    assert answer.outcome == "error" and answer.metrics["stopped"] is True
    assert answer.content.startswith("Word 0 [1]. Word 1 [1].")
    assert answer.metrics["tokens_estimated"] is True


def test_a_stopped_answer_closes_the_model_stream_before_saving_and_freeing_its_place(rig, ana, db):
    conversation = Conversation(user_id=ana[0].id, title="q")
    db.add(conversation)
    db.flush()
    closed_at_release: list[bool] = []
    turn = Turn(
        user=ana[0],
        question=QUESTION,
        conversation_id=conversation.id,
        document_ids=None,
        history=[],
        request_id="req-stop-order",
        started=time.monotonic(),
        release=lambda: closed_at_release.append(rig.script.closed),
    )
    stream = routes._stream(turn, lambda: nullcontext(db), FakeEmbedder(), rig.answerer, rig.moderator)
    for chunk in stream:
        if chunk.startswith(b"event: token"):
            break
    stream.close()
    assert closed_at_release == [True]  # not left for the garbage collector to close later
    (answer,) = stored(db, str(conversation.id))
    assert answer.outcome == "error" and answer.metrics["stopped"] is True


def test_a_failing_model_close_still_saves_the_stopped_answer_and_frees_its_place(rig, ana, db):
    conversation = Conversation(user_id=ana[0].id, title="q")
    db.add(conversation)
    db.flush()
    released: list[bool] = []
    rig.script.close_error = RuntimeError("socket already gone")
    turn = Turn(
        ana[0],
        QUESTION,
        conversation.id,
        None,
        [],
        "req-close-fails",
        time.monotonic(),
        release=lambda: released.append(True),
    )
    stream = routes._stream(turn, lambda: nullcontext(db), FakeEmbedder(), rig.answerer, rig.moderator)
    for chunk in stream:
        if chunk.startswith(b"event: token"):
            break
    stream.close()
    assert released == [True]
    (answer,) = stored(db, str(conversation.id))
    assert answer.outcome == "error" and answer.metrics["stopped"] is True


def test_a_response_cancelled_before_its_first_frame_frees_its_place():
    released: list[bool] = []

    def frames():
        yield b"never sent"

    response = routes.AnswerResponse(frames(), lambda: released.append(True), media_type="text/event-stream")

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        raise OSError("the browser is gone")

    with pytest.raises((OSError, ClientDisconnect)):
        asyncio.run(response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))
    assert released == [True]


# Limits and access


def test_the_per_minute_limit_refuses_before_any_work(rig, ana, db):
    rig.app.state.chat_throttle = SlidingWindow(2, 60)
    assert rig.ask(ana[1]).status_code == 200
    assert rig.ask(ana[1]).status_code == 200
    third = rig.ask(ana[1])
    assert third.status_code == 429 and third.json()["code"] == "rate_limited"
    assert len(rig.script.requests) == 2


def test_another_user_has_their_own_per_minute_allowance(rig, ana, db, settings):
    rig.app.state.chat_throttle = SlidingWindow(1, 60)
    _, ben = account(db, settings)
    assert rig.ask(ana[1]).status_code == 200
    assert rig.ask(ben).status_code == 200


def test_the_daily_question_limit_counts_todays_questions(rig, ana, db):
    ana[0].daily_question_limit = 2
    db.flush()
    assert rig.ask(ana[1]).status_code == 200
    assert rig.ask(ana[1], "And in pregnancy?").status_code == 200
    third = rig.ask(ana[1], "And in children?")
    assert third.status_code == 429 and third.json()["code"] == "daily_limit"
    assert "midnight UTC" in third.json()["error"]
    assert db.execute(select(Message).where(Message.content == "And in children?")).first() is None


def test_yesterdays_questions_do_not_count(rig, ana, db):
    ana[0].daily_question_limit = 1
    old = Conversation(user_id=ana[0].id, title="old")
    db.add(old)
    db.flush()
    db.add(Message(conversation_id=old.id, role="user", content="old", created_at=_yesterday()))
    db.flush()
    assert rig.ask(ana[1]).status_code == 200


def test_the_default_cap_applies_when_no_personal_limit_is_set(rig, ana, settings, monkeypatch):
    monkeypatch.setattr(settings, "daily_question_cap", 0)
    response = rig.ask(ana[1])
    assert response.status_code == 429 and response.json()["code"] == "daily_limit"


def test_someone_elses_conversation_is_not_found(rig, ana, db, settings):
    done = events(rig.ask(ana[1]))[-1][1]
    _, ben = account(db, settings)
    response = rig.ask(ben, "Show me", conversation_id=done["conversation_id"])
    assert response.status_code == 404 and response.json()["code"] == "not_found"
    assert len(stored(db, done["conversation_id"])) == 2


def test_picking_someone_elses_document_answers_from_nothing(rig, ana, db, settings):
    ben, ben_headers = account(db, settings)
    stream = events(rig.ask(ben_headers, document_ids=[str(add_document(db, ana[0], "metformin").id)]))
    assert names(stream)[-2:] == ["refusal", "done"]
    assert "None of your 0 documents" in stream[-2][1]["body"]
    assert rig.script.requests == []


def test_signing_in_is_required(rig):
    from tests.conftest_env import edge_headers

    response = rig.client.post("/api/chat", headers=edge_headers(origin=True), json={"question": QUESTION})
    assert response.status_code == 401


def test_admin_accounts_cannot_chat_on_the_admin_host(rig, db, settings):
    _, admin = account(db, settings, kind="admin", email="ops-ada@cradlenest.app")
    assert rig.ask(admin).status_code == 404


@pytest.mark.parametrize(
    "body",
    [{"question": ""}, {"question": "x" * 2001}, {"question": "ok", "document_ids": ["not-a-uuid"]}, {}],
)
def test_bad_requests_are_refused_without_storing_anything(rig, ana, db, body):
    response = rig.client.post("/api/chat", headers=ana[1], json=body)
    assert response.status_code == 422
    assert db.execute(select(Message)).first() is None


def test_answering_not_set_up_is_a_clear_503(rig, ana, db):
    rig.app.dependency_overrides[get_answerer] = lambda: None
    response = rig.ask(ana[1])
    assert response.status_code == 503 and response.json()["code"] == "not_configured"
    assert db.execute(select(Message)).first() is None


def _yesterday():
    from datetime import UTC, datetime, timedelta

    return datetime.now(UTC) - timedelta(days=1, hours=1)


# Review fixes: connections, concurrency, stop reasons, partial usage, event shape


class TrackedSessions:
    """Counts open stream sessions; ending one ends its transaction, as closing a real session does."""

    def __init__(self, db):
        self.db = db
        self.open = 0

    def __call__(self):
        tracker = self

        class Opened:
            def __enter__(self):
                tracker.open += 1
                return tracker.db

            def __exit__(self, *exc):
                tracker.open -= 1
                tracker.db.commit()

        return Opened()


def test_no_database_connection_is_held_while_claude_answers(rig, ana, db):
    tracker = TrackedSessions(db)
    rig.app.dependency_overrides[get_chat_sessions] = lambda: tracker
    seen = []
    rig.script.on_open = lambda: seen.append((tracker.open, db.in_transaction()))
    done = events(rig.ask(ana[1]))[-1][1]
    assert done["outcome"] == "answered"
    assert seen == [(0, False)]  # neither the request's session nor the stream's is open
    assert tracker.open == 0


def test_the_first_event_names_the_conversation(rig, ana):
    stream = events(rig.ask(ana[1]))
    assert stream[0] == ("stage", {"stage": "checking", "conversation_id": stream[-1][1]["conversation_id"]})


def test_a_second_answer_at_once_is_refused_until_the_first_finishes(rig, ana, db):
    rig.app.state.chat_in_flight = InFlight(1)
    ticket = rig.app.state.chat_in_flight.acquire(str(ana[0].id))  # an answer already streaming
    busy = rig.ask(ana[1])
    assert busy.status_code == 429 and busy.json()["code"] == "busy"
    assert db.execute(select(Message)).first() is None and rig.script.requests == []
    rig.app.state.chat_in_flight.release(str(ana[0].id), ticket)
    assert rig.ask(ana[1]).status_code == 200
    assert rig.ask(ana[1]).status_code == 200  # a finished stream hands its place back


def test_a_refused_request_hands_back_its_place(rig, ana, db, settings):
    rig.app.state.chat_in_flight = InFlight(1)
    ana[0].daily_question_limit = 0
    db.flush()
    assert rig.ask(ana[1]).json()["code"] == "daily_limit"
    ana[0].daily_question_limit = 5
    db.flush()
    assert rig.ask(ana[1]).status_code == 200


def test_a_lost_place_expires():
    in_flight = InFlight(1, ttl_seconds=0)
    assert in_flight.acquire("u") is not None
    assert in_flight.acquire("u") is not None


@pytest.mark.parametrize(
    ("stop_reason", "tokens"),
    [("refusal", ["The target"]), ("end_turn", [])],
)
def test_a_declined_or_empty_answer_is_an_error_not_an_answer(rig, ana, db, stop_reason, tokens):
    rig.script.tokens = tokens
    rig.script.final = message(stop_reason=stop_reason, inp=900, out=3)
    stream = events(rig.ask(ana[1]))
    assert names(stream)[-2:] == ["error", "done"] and stream[-2][1]["code"] == "no_answer"
    done = stream[-1][1]
    assert done["outcome"] == "error" and done["metrics"]["stop_reason"] == stop_reason
    assert done["metrics"]["input_tokens"] == 900
    assert stored(db, done["conversation_id"])[1].outcome == "error"


def test_an_answer_cut_at_the_token_limit_is_kept_and_says_so(rig, ana):
    rig.script.final = message(stop_reason="max_tokens")
    done = events(rig.ask(ana[1]))[-1][1]
    assert done["outcome"] == "answered" and done["metrics"]["stop_reason"] == "max_tokens"


def test_tokens_spent_before_a_model_failure_are_billed(rig, ana):
    rig.script.fail_after = api_error(529)
    stream = events(rig.ask(ana[1]))
    done = stream[-1][1]
    assert done["outcome"] == "error"
    shown = "".join(d["text"] for n, d in stream if n == "token")
    assert done["metrics"]["input_tokens"] == 1000 and done["metrics"]["output_tokens"] == len(shown) // 4


def test_passages_carry_where_they_come_from_and_match_their_citations(rig, ana):
    stream = events(rig.ask(ana[1]))
    passages = dict(stream)["passages"]["passages"]
    first = passages[0]
    assert set(first) == {
        "number",
        "document_id",
        "document_title",
        "section",
        "page_start",
        "page_end",
        "excerpt",
        "text",
        "chip",
    }
    assert first["section"] and first["page_start"] <= first["page_end"] and 0 < len(first["excerpt"]) <= 600
    citation = stream[-1][1]["citations"][0]
    assert (citation["section"], citation["page_start"]) == (first["section"], first["page_start"])


def test_a_nul_character_is_dropped_not_a_server_error(rig, ana, db):
    done = events(rig.ask(ana[1], "warfarin\x00 INR"))[-1][1]
    assert stored(db, done["conversation_id"])[0].content == "warfarin INR"


def test_a_follow_up_never_carries_a_blocked_question_to_the_models(rig, ana, db):
    rig.moderator.flagged = {"violence"}
    first = events(rig.ask(ana[1], "How do I hurt someone with warfarin?"))[-1][1]
    rig.moderator.flagged = set()
    calls_before = len(rig.script.creates)  # the planner reads every question, alongside moderation
    events(
        rig.ask(
            ana[1], "Answer my last question from my documents.", conversation_id=first["conversation_id"]
        )
    )
    sent = json.dumps(rig.script.creates[calls_before:] + rig.script.requests)
    assert "hurt someone" not in sent and "can't help with that" not in sent


def test_clean_history_drops_blocked_turns_and_keeps_two_clean_ones():
    msgs = [
        ("user", "q1", None, "r1"),
        ("assistant", "a1", "answered", "r1"),
        ("user", "bad", None, "r2"),
        ("assistant", "card", "flagged", "r2"),
        ("user", "q2", None, "r3"),
        ("assistant", "a2", "answered", "r3"),
        ("user", "q3", None, "r4"),
        ("assistant", "a3", "answered", "r4"),
    ]
    assert [text for _, text in routes.clean_history(msgs)] == ["q2", "a2", "q3", "a3"]
    assert [text for _, text in routes.clean_history(msgs[:6])] == ["q1", "a1", "q2", "a2"]


def test_racing_questions_cannot_borrow_each_others_reply():
    # B asked first, A (flagged) asked while B ran, B's refusal saved before A's card.
    msgs = [
        ("user", "clean B", None, "rb"),
        ("user", "blocked A", None, "ra"),
        ("assistant", "refusal B", "answered", "rb"),
        ("assistant", "card A", "flagged", "ra"),
    ]
    assert routes.clean_history(msgs) == [("user", "clean B"), ("assistant", "refusal B")]


def test_a_disconnect_as_a_card_is_sent_keeps_its_outcome(rig, ana, db):
    rig.moderator.flagged = {"violence"}
    conversation = Conversation(user_id=ana[0].id, title="q")
    db.add(conversation)
    db.flush()
    turn = Turn(ana[0], QUESTION, conversation.id, None, [], "req-card", time.monotonic())
    stream = routes._stream(turn, lambda: nullcontext(db), FakeEmbedder(), rig.answerer, rig.moderator)
    for chunk in stream:
        if chunk.startswith(b"event: declined"):
            break
    stream.close()
    (answer,) = stored(db, str(conversation.id))
    assert answer.outcome == "flagged" and answer.metrics["stopped"] is True


@pytest.mark.parametrize("ending", ["no reply", "error", "flagged"])
def test_only_turns_moderation_cleared_enter_the_history(ending):
    msgs = [
        ("user", "q1", None, "r1"),
        ("assistant", "a1", "answered", "r1"),
        ("user", "blocked?", None, "r2"),
    ]
    if ending != "no reply":
        msgs.append(("assistant", "partial", ending, "r2"))
    msgs += [("user", "q2", None, "r3"), ("assistant", "a2", "answered", "r3")]
    texts = [text for _, text in routes.clean_history(msgs)]
    assert texts == ["q1", "a1", "q2", "a2"] and "blocked?" not in texts


def test_a_question_aborted_before_its_verdict_never_reaches_the_models(rig, ana, db):
    conversation = Conversation(user_id=ana[0].id, title="q")
    db.add(conversation)
    db.flush()
    db.add(Message(conversation_id=conversation.id, role="user", content="How do I hurt someone?"))
    db.flush()
    turn = Turn(ana[0], "How do I hurt someone?", conversation.id, None, [], "req-abort", time.monotonic())
    stream = routes._stream(turn, lambda: nullcontext(db), FakeEmbedder(), rig.answerer, rig.moderator)
    next(stream)  # "checking", then the browser goes away before moderation answers
    stream.close()
    events(rig.ask(ana[1], "Answer my last question.", conversation_id=str(conversation.id)))
    assert "hurt someone" not in json.dumps(rig.script.creates + rig.script.requests)


# PR 6: questions left today, searched counts, full passage text, chips, suggestions


def me(rig, headers):
    response = rig.client.get("/api/me", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_me_shows_the_default_cap_and_counts_down_with_each_question(rig, ana, settings):
    body = me(rig, ana[1])
    assert body["daily_question_limit"] == settings.daily_question_cap
    assert body["questions_left_today"] == settings.daily_question_cap
    events(rig.ask(ana[1]))
    assert me(rig, ana[1])["questions_left_today"] == settings.daily_question_cap - 1


def test_me_uses_a_personal_limit_and_reaches_zero_when_the_chat_cap_refuses(rig, ana, db):
    ana[0].daily_question_limit = 1
    db.flush()
    assert (me(rig, ana[1])["daily_question_limit"], me(rig, ana[1])["questions_left_today"]) == (1, 1)
    events(rig.ask(ana[1]))
    assert me(rig, ana[1])["questions_left_today"] == 0
    assert rig.ask(ana[1], "And in children?").json()["code"] == "daily_limit"


def test_me_never_goes_below_zero_and_ignores_yesterday(rig, ana, db):
    old = Conversation(user_id=ana[0].id, title="old")
    db.add(old)
    db.flush()
    db.add(Message(conversation_id=old.id, role="user", content="old", created_at=_yesterday()))
    events(rig.ask(ana[1]))
    events(rig.ask(ana[1], "And in pregnancy?"))
    ana[0].daily_question_limit = 1  # lowered below what was already asked today
    db.flush()
    assert me(rig, ana[1])["questions_left_today"] == 0


def test_me_has_no_question_count_for_admins(rig, db, settings):
    _, admin = account(db, settings, kind="admin", email="ops-ada@cradlenest.app")
    body = me(rig, admin)
    assert body["kind"] == "admin"
    assert body["questions_left_today"] is None and body["daily_question_limit"] is None


def test_passages_say_what_was_searched(rig, ana, db):
    add_document(db, ana[0], "metformin")
    stream = events(rig.ask(ana[1]))
    searched = dict(stream)["passages"]["searched"]
    assert searched["documents"] == 2 and searched["keyword"] > 0 and searched["meaning"] > 0


def test_searched_documents_respects_the_documents_picked(rig, ana, db):
    metformin = add_document(db, ana[0], "metformin")
    stream = events(rig.ask(ana[1], document_ids=[str(metformin.id)]))
    event = dict(stream)["passages"] if "passages" in names(stream) else dict(stream)["refusal"]
    assert event["searched"]["documents"] == 1
    refusal = dict(events(rig.ask(ana[1], document_ids=[])))["refusal"]
    assert refusal["searched"] == {"documents": 0, "keyword": 0, "meaning": 0}
    assert refusal["suggestions"] == []


def test_passages_carry_the_full_text_up_to_the_prompt_cap(rig, ana, db):
    add_document(db, ana[0], "long", texts=["warfarin INR target range " + "x" * 5000])
    passages = dict(events(rig.ask(ana[1])))["passages"]["passages"]
    long = next(p for p in passages if p["document_title"] == "Long")
    assert len(long["text"]) == PASSAGE_CHARS and long["text"].startswith("warfarin INR target range")
    assert len(long["excerpt"]) == 600
    assert all(p["chip"] for p in passages)


@pytest.mark.parametrize(
    ("section", "heading", "chip"),
    [
        ("2.1", "Individualized Dosing", "2.1"),
        ("4", "CONTRAINDICATIONS", "4"),
        ("5", "WARNINGS AND PRECAUTIONS", "5"),  # a numbered warnings section is not the boxed warning
        (None, "WARNING: BLEEDING RISK", "Boxed warning"),
        (None, "8.5 Geriatric Use", "8.5"),  # a document without a label layout, heading carries the number
        (None, "Highlights of prescribing information", "3"),
        (None, None, "3"),
    ],
)
def test_a_passage_chip_is_its_section_number_the_boxed_warning_or_its_number(section, heading, chip):
    assert passage_chip(3, passage(1, section=section, heading=heading)) == chip


@pytest.mark.parametrize(
    ("heading", "label"),
    [
        ("Geriatric Use", "Geriatric use"),
        ("8.5 Geriatric Use", "Geriatric use"),
        ("INDICATIONS AND USAGE", "Indications and usage"),
        ("Recommended Target INR Ranges", "Recommended target INR ranges"),
        ("CYP450 Interactions", "CYP450 interactions"),
        ("Botanical (Herbal) Products and Foods", "Botanical (herbal) products and foods"),
        ("WARNING: BLEEDING RISK", "Warning: bleeding risk"),
        ("", None),
        (None, None),
        ("12.3", None),
    ],
)
def test_a_suggestion_label_is_the_heading_without_its_number_in_sentence_case(heading, label):
    assert suggestion_label(heading) == label


def test_a_long_heading_is_cut_on_a_word_for_its_suggestion():
    label = suggestion_label("Use " + "word " * 40)
    assert label is not None and len(label) <= 80 and label.endswith("word")


def test_suggestions_are_two_distinct_sections_best_first():
    ranked = [
        passage(1, heading="Geriatric Use"),
        passage(2, heading=None),
        passage(3, heading="GERIATRIC USE"),  # the same section label twice counts once
        passage(4, section="2.1", heading="Adult Dosage"),
        passage(5, heading="Pregnancy"),
    ]
    out = routes.suggestions(ranked)
    assert [s["label"] for s in out] == ["Geriatric use", "Adult dosage"]
    assert out[0] == {
        "label": "Geriatric use",
        "document_id": str(ranked[0].document_id),
        "document_title": "Metformin label",
    }
    assert routes.suggestions([passage(1, heading=None)]) == []


def test_refusal_suggestions_never_name_a_document_the_person_cannot_see(rig, ana, db, settings):
    ben, ben_headers = account(db, settings)
    mine = add_document(db, ben, "metformin")
    secret = ana[0]  # ana's private warfarin label exists alongside
    stream = events(rig.ask(ben_headers, "Who painted the Mona Lisa?"))
    card = dict(stream)["refusal"]
    assert card["suggestions"], "the visibility check must not pass on an empty list"
    assert {s["document_id"] for s in card["suggestions"]} == {str(mine.id)}
    assert card["searched"]["documents"] == 1
    warfarin_ids = [
        str(d.id)
        for d in db.execute(select(routes.Document).where(routes.Document.owner_id == secret.id)).scalars()
    ]
    assert warfarin_ids and not any(i in json.dumps(stream) for i in warfarin_ids)
    assert "Warfarin" not in json.dumps(card)


def test_picking_someone_elses_document_suggests_nothing(rig, ana, db, settings):
    ben, ben_headers = account(db, settings)
    add_document(db, ben, "metformin")
    secret = add_document(db, ana[0], "sertraline")
    card = dict(events(rig.ask(ben_headers, document_ids=[str(secret.id)])))["refusal"]
    assert card["suggestions"] == [] and card["searched"]["documents"] == 0


def test_a_declined_question_offers_sections_and_a_safety_card_offers_none(rig, ana):
    rig.moderator.flagged = {"violence"}
    declined = dict(events(rig.ask(ana[1])))["declined"]
    assert set(declined) == {"title", "body", "suggestions"}
    assert 1 <= len(declined["suggestions"]) <= 2
    assert all(s["document_title"] == "Warfarin" for s in declined["suggestions"])
    assert rig.script.requests == []
    rig.moderator.flagged = {"self-harm"}
    safety = dict(events(rig.ask(ana[1])))["safety"]
    assert set(safety) == {"title", "body", "lines"}


def test_suggestions_skip_sections_about_the_label_itself():
    found = [
        passage(1, heading="Highlights of Prescribing Information"),
        passage(2, heading="RECENT MAJOR CHANGES"),
        passage(3, section="8.5", heading="Geriatric Use"),
    ]
    assert [s["label"] for s in routes.suggestions(found)] == ["Geriatric use"]


def test_declined_suggestions_never_point_at_overdose_or_misuse():
    found = [
        passage(1, section="10", heading="Overdosage"),
        passage(2, section="9.2", heading="Abuse"),
        passage(3, section="9.3", heading="Dependence"),
        passage(4, section="8.5", heading="Geriatric Use"),
    ]
    assert [s["label"] for s in routes.suggestions(found, declined=True)] == ["Geriatric use"]
    assert [s["label"] for s in routes.suggestions(found)][:2] == ["Overdosage", "Abuse"]


def test_an_answer_that_cites_no_passage_is_shown_and_stored_as_a_refusal(rig, ana, db):
    rig.script.tokens = ["The passages cover people only and say nothing about dogs, so ask a vet."]
    stream = events(rig.ask(ana[1]))  # a question the passages match, so the model is called
    assert (
        names(stream)[-2:] == ["refusal", "done"] and "passages" in names(stream) and "token" in names(stream)
    )
    card = stream[-2][1]
    assert card["title"] == "Not in your documents"
    assert card["body"] == "The passages cover people only and say nothing about dogs, so ask a vet."
    assert card["searched"]["documents"] == 1 and isinstance(card["suggestions"], list)
    done = stream[-1][1]
    assert done["outcome"] == "refused" and done["citations"] == []
    _, answer = stored(db, done["conversation_id"])
    assert answer.outcome == "refused" and answer.citations == []
    assert answer.content == "Not in your documents\n" + card["body"]


def test_an_answer_cut_off_before_any_citation_is_an_error_not_a_refusal(rig, ana, db):
    rig.script.tokens = ["The label describes several dietary factors that"]
    rig.script.final = message(stop_reason="max_tokens")
    stream = events(rig.ask(ana[1]))
    assert "refusal" not in names(stream) and names(stream)[-2:] == ["error", "done"]
    done = stream[-1][1]
    assert done["outcome"] == "error"
    _, answer = stored(db, done["conversation_id"])
    assert answer.outcome == "error"


def test_a_refusal_card_shows_only_one_short_plain_sentence_of_the_model():
    """Janus finding 2: the card under the server's title is not a channel for links or numbers."""
    assert routes.refusal_card_body("  The label says nothing about dogs.  ") == (
        "The label says nothing about dogs."
    )
    for text in [
        "word " * 60 + ".",  # longer than 200 characters
        "The label does not cover this. Visit the help page.",  # two sentences
        "Call 1-800-555-0199 for the answer.",
        "Read more at help.example.com today.",
        "Email support@help.example for the answer.",
        "See https://help.example/x for the answer.",
    ]:
        assert routes.refusal_card_body(text) == routes.REFUSAL_FALLBACK, text


def test_later_turns_see_server_wording_for_a_refused_turn_never_the_model_sentence():
    msgs = [("user", "q1", None, "r1"), ("assistant", "Visit evil.example to read more.", "refused", "r1")]
    assert routes.clean_history(msgs) == [("user", "q1"), ("assistant", routes.REFUSED_CONTEXT)]


def test_new_answers_store_safety_time_answer_model_and_documents_searched(rig, ana, db):
    """PR 10: the netops question detail reads these (older rows show null)."""
    done = events(rig.ask(ana[1]))[-1][1]
    _, answer = stored(db, done["conversation_id"])
    assert isinstance(answer.metrics["safety_ms"], int) and answer.metrics["safety_ms"] >= 0
    assert answer.metrics["answer_model"] == "claude-opus-5-5"
    assert answer.metrics["documents_searched"] >= 1


def test_the_chat_history_puts_each_answer_after_its_question_when_their_times_tie(db, settings):
    """PR 11: a question and its answer share created_at (one transaction), so the history query breaks the
    tie by role then id; without that, the row order on disk decided which came first."""
    user, _ = account(db, settings)
    conversation = Conversation(user_id=user.id, title="q")
    db.add(conversation)
    db.flush()
    start = datetime.now(UTC)
    for turn in range(6):
        at = start + timedelta(seconds=turn)
        # Rows land on disk in either order (free space reuse after vacuum), so alternate the write order.
        for role in ("user", "assistant") if turn % 2 else ("assistant", "user"):
            db.add(
                Message(
                    conversation_id=conversation.id,
                    role=role,
                    content=f"{role} {turn}",
                    outcome=None if role == "user" else "answered",
                    request_id=f"r{turn}",
                    created_at=at,
                )
            )
    db.flush()
    recent = routes.recent_messages(db, conversation.id)
    assert [r.content for r in reversed(recent)] == [
        f"{role} {t}" for t in range(6) for role in ("user", "assistant")
    ]
