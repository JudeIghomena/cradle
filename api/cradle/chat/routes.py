"""POST /api/chat: one question in, server sent events out (Architecture.md section 3.3).

Checks that can fail fast (sign in, per minute rate, answers already running, daily question cap,
conversation ownership, services configured) run before the stream opens and return a normal JSON error.
Inside the stream the safety check runs alongside retrieval; the answer model runs only once both are done
and the question is allowed. Database connections are held only for short steps (the checks, retrieval,
the final save), never while a provider is working. Every question and every outcome is stored with its
metrics, including answers cut short by the browser.

Events: stage, passages, token, safety, declined, refusal, error, done. Data is always one JSON object.
"""

import inspect
import json
import re
import time
import uuid
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.types import Receive, Scope, Send

from cradle.answer.claude import (
    REFUSAL_TITLE,
    Answerer,
    AnswerFailed,
    AnswerStream,
    RefusalStream,
    get_answerer,
)
from cradle.answer.pricing import Usage
from cradle.answer.prompt import PASSAGE_CHARS, section_label
from cradle.auth.deps import current_user
from cradle.chat.quota import questions_left
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db, session_factory
from cradle.core.logging import log
from cradle.documents.access import searchable
from cradle.embeddings.client import Embedder, get_embedder
from cradle.guardrails import moderation
from cradle.models import Conversation, Document, Message, User
from cradle.retrieval.search import Passage, Retrieval, retrieve

router = APIRouter(prefix="/api")

HISTORY_MESSAGES = 4  # the last two turns feed the follow up rewrite and the answer
HISTORY_SCAN = 12  # read further back, so blocked turns can be skipped and two clean turns still found
EXCERPT_CHARS = 600
TITLE_CHARS = 200
SUGGESTIONS = 2  # sections offered on a refusal or decline card
SUGGESTION_CHARS = 80
BOXED_WARNING = "Boxed warning"
_SECTION_NUMBER = re.compile(r"^(\d+(?:\.\d+)*)(?=\s|$)")
_LEADING_NUMBER = re.compile(r"^\s*\d+(?:\.\d+)*\.?(?:\s+|$)")
_TITLE_CASE_WORD = re.compile(r"\b([A-Z])([a-z]+)\b")

TOO_FAST = "Too many questions in a minute. Wait a moment, then ask again."
BUSY = "Wait for your current answer to finish, then ask again."
DAILY_LIMIT = "You have used all of today's questions. They reset at midnight UTC."
NOT_SET_UP = "Answering is not set up yet. Try again later."
CONVERSATION_NOT_FOUND = "Conversation not found."
FAILED = "Cradle could not finish this answer. Try again."

Sessions = Callable[[], AbstractContextManager[Session]]


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: uuid.UUID | None = None
    document_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)


def get_chat_sessions() -> Sessions:
    """The stream outlives the request's own session, so it opens its own (tests swap this)."""
    return session_factory()


def get_moderator_dep() -> moderation.Moderator | None:
    return moderation.get_moderator()


def _refuse(status: int, code: str, message: str, request: Request) -> JSONResponse:
    return JSONResponse(
        {"error": message, "code": code, "request_id": request.state.request_id}, status_code=status
    )


def _sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


# Outcomes that only follow a question moderation let through (or could not check, see Security.md).
CLEARED = frozenset({"answered", "refused"})


def clean_history(messages: list[tuple[str, str, str | None, str | None]]) -> list[tuple[str, str]]:
    """The last two turns as context, keeping only questions whose own reply shows moderation cleared them.

    A question and its reply share the request id, so pairing never depends on the order rows were saved
    in (two questions racing in one conversation cannot lend each other a reply). An allowlist: a question
    that was flagged, aborted before its verdict, failed or never got a reply is left out, so a harmless
    follow up ("answer my last question") can never carry it to the rewrite and answer models.
    """
    replies = {
        request_id: content
        for role, content, outcome, request_id in messages
        if role == "assistant" and outcome in CLEARED and request_id
    }
    turns = [
        [("user", content), ("assistant", replies[request_id])]
        for role, content, _, request_id in messages
        if role == "user" and request_id in replies
    ]
    return [message for turn in turns[-(HISTORY_MESSAGES // 2) :] for message in turn]


def passage_chip(number: int, p: Passage) -> str:
    """The short label on a citation button: the section number, the boxed warning, or the passage number."""
    match = _SECTION_NUMBER.match(section_label(p))
    if match:
        return match.group(1)
    if p.section is None and (p.heading or "").startswith("WARNING"):
        return BOXED_WARNING
    return str(number)


def _passage_out(number: int, p: Passage) -> dict[str, Any]:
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


def suggestion_label(heading: str | None) -> str | None:
    """A section heading as a short sentence case label: "8.5 Geriatric Use" becomes "Geriatric use".

    Words in capitals that are not the whole heading (INR, CYP450) are kept as written.
    """
    text = _LEADING_NUMBER.sub("", heading or "").strip()
    if not text:
        return None
    if text.isupper():
        text = text.capitalize()
    else:
        text = text[0].upper() + _TITLE_CASE_WORD.sub(lambda m: m.group(1).lower() + m.group(2), text[1:])
    if len(text) > SUGGESTION_CHARS:
        text = text[:SUGGESTION_CHARS].rsplit(" ", 1)[0]
    return text


# Parts of a label that are about the label itself, not a topic a person would ask about.
NOT_TOPICS = frozenset(
    {
        "highlights of prescribing information",
        "full prescribing information: contents",
        "full prescribing information contents",
        "recent major changes",
        "package label",
        "principal display panel",
    }
)


# Sections never offered after a declined question: the question asked for harm, so a one click chip
# toward overdose or misuse would point back at what was just declined.
_DECLINE_UNSAFE = re.compile(r"overdos|abuse|dependence|misuse|poison|toxicity|lethal", re.IGNORECASE)


def suggestions(passages: list[Passage], *, declined: bool = False) -> list[dict[str, str]]:
    """Up to two distinct sections from the passages this question's search already returned, best first.

    Only the retrieval's own passages are read, and retrieval only returns passages the person may see,
    so a suggestion can never name a document they cannot open. No model or embedding call is made.
    """
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for p in passages:
        label = suggestion_label(p.heading)
        if label is None or label.casefold().rstrip("*") in NOT_TOPICS:
            continue
        if declined and _DECLINE_UNSAFE.search(label):
            continue
        if label.casefold() in seen:  # one chip per topic, so the list never shows the same label twice
            continue
        seen.add(label.casefold())
        out.append({"label": label, "document_id": str(p.document_id), "document_title": p.document_title})
        if len(out) == SUGGESTIONS:
            break
    return out


REFUSAL_BODY_CHARS = 600


def refusal_card_body(text: str) -> str:
    """The model's own refusal sentence for the card, cut on a word to a few sentences at most.

    A refusal is one sentence by the prompt's rule. The cap keeps anything longer (an uncited answer, or
    text a crafted passage asked for) from filling a card that sits under the server's own title.
    """
    text = text.strip()
    if len(text) <= REFUSAL_BODY_CHARS:
        return text
    return text[:REFUSAL_BODY_CHARS].rsplit(" ", 1)[0].rstrip(",;:") + "..."


def searched(found: Retrieval, document_count: int) -> dict[str, int]:
    return {"documents": document_count, "keyword": found.keyword, "meaning": found.meaning}


@dataclass
class Turn:
    """Everything the stream needs, gathered before it opens."""

    user: User
    question: str
    conversation_id: uuid.UUID
    document_ids: list[uuid.UUID] | None
    history: list[tuple[str, str]]
    request_id: str
    started: float
    release: Callable[[], None] = lambda: None
    usages: list[Usage] = field(default_factory=list)


class AnswerResponse(StreamingResponse):
    """The event stream, closed the moment the response ends, however it ends.

    When the browser goes away Starlette cancels the task sending the body and abandons the generator.
    Left alone it would be closed only when the garbage collector found it, and until then the model
    keeps writing (and billing) and the person's answer slot stays taken. Closing it here runs the
    generator's stopped branch at once: the model stream is closed, what was shown is saved, and the
    slot is released. No worker thread is inside the generator by then (Starlette waits for the one
    running next() before the cancel takes effect), and after a normal finish closing does nothing.
    """

    def __init__(self, frames: Generator[bytes], release: Callable[[], None], **kwargs: Any) -> None:
        super().__init__(frames, **kwargs)
        self._frames = frames
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):  # finish the cleanup even though the task is cancelled
                if inspect.getgeneratorstate(self._frames) == inspect.GEN_CREATED:
                    # Cancelled before the first frame: closing runs none of its code, so free the slot here.
                    self._frames.close()
                    self._release()
                else:
                    await run_in_threadpool(self._frames.close)  # the save is blocking work


@router.post("/chat", response_model=None)
def chat(
    body: ChatIn,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    sessions: Sessions = Depends(get_chat_sessions),
    embedder: Embedder | None = Depends(get_embedder),
    answerer: Answerer | None = Depends(get_answerer),
    moderator: moderation.Moderator | None = Depends(get_moderator_dep),
) -> AnswerResponse | JSONResponse:
    started = time.monotonic()
    if user.kind != "user":  # chat is for user accounts on the app host; admins never reach it
        return _refuse(404, "not_found", "Not found", request)
    if not request.app.state.chat_throttle.allow(str(user.id)):
        return _refuse(429, "rate_limited", TOO_FAST, request)
    if embedder is None or answerer is None:
        log.error("chat.not_configured", embedder=embedder is not None, answerer=answerer is not None)
        return _refuse(503, "not_configured", NOT_SET_UP, request)
    # Postgres text cannot hold NUL, so it is dropped here rather than failing the insert.
    question = body.question.replace("\x00", "").strip()
    if not question:
        return _refuse(422, "invalid", "Type a question first.", request)

    in_flight = request.app.state.chat_in_flight
    key = str(user.id)
    ticket = in_flight.acquire(key)
    if ticket is None:
        return _refuse(429, "busy", BUSY, request)
    handed_off = False
    try:
        # The request's own session (the one that loaded the user). Locking the user row makes the daily
        # cap count and the new question one step, so parallel requests cannot all slip under the cap.
        db.execute(select(User.id).where(User.id == user.id).with_for_update())
        if questions_left(db, user, settings) == 0:
            db.commit()  # nothing written; ends the transaction, its lock and its connection
            return _refuse(429, "daily_limit", DAILY_LIMIT, request)
        if body.conversation_id is not None:
            conversation = db.execute(
                select(Conversation).where(
                    Conversation.id == body.conversation_id, Conversation.user_id == user.id
                )
            ).scalar_one_or_none()
            if conversation is None:
                db.commit()  # nothing written; ends the transaction, its lock and its connection
                return _refuse(404, "not_found", CONVERSATION_NOT_FOUND, request)
            recent = db.execute(
                select(Message.role, Message.content, Message.outcome, Message.request_id)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.created_at.desc())
                .limit(HISTORY_SCAN)
            ).all()
            history = clean_history([(r.role, r.content, r.outcome, r.request_id) for r in reversed(recent)])
        else:
            conversation = Conversation(user_id=user.id, title=question[:TITLE_CHARS])
            db.add(conversation)
            history = []
        db.flush()
        db.add(
            Message(
                conversation_id=conversation.id,
                role="user",
                content=question,
                request_id=request.state.request_id,
            )
        )
        # Ends the transaction, which hands the connection back to the pool before the stream starts.
        db.commit()

        turn = Turn(
            user=user,
            question=question,
            conversation_id=conversation.id,
            document_ids=body.document_ids,
            history=history,
            request_id=request.state.request_id,
            started=started,
            release=lambda: in_flight.release(key, ticket),
        )
        response = AnswerResponse(
            _stream(turn, sessions, embedder, answerer, moderator),
            turn.release,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        handed_off = True
        return response
    finally:
        if not handed_off:
            in_flight.release(key, ticket)


def _search(
    turn: Turn, db: Session, embedder: Embedder, answerer: Answerer, min_similarity: float
) -> tuple[Retrieval, int]:
    """Passages for the question, and how many documents were searched (shown on passages and refusals)."""
    query, rewrite_usage = answerer.standalone_query(turn.history, turn.question)
    if rewrite_usage is not None:
        turn.usages.append(rewrite_usage)
    vector = embedder.embed_query(query)
    found = retrieve(
        db, turn.user, query, vector, min_similarity=min_similarity, document_ids=turn.document_ids
    )
    count = 0
    if turn.document_ids != []:
        count = db.execute(
            select(func.count(Document.id)).where(searchable(turn.user, turn.document_ids))
        ).scalar_one()
    return found, count


def _stream(
    turn: Turn,
    sessions: Sessions,
    embedder: Embedder,
    answerer: Answerer,
    moderator: moderation.Moderator | None,
) -> Generator[bytes]:
    settings = get_settings()
    record: dict[str, Any] = {"outcome": None, "content": "", "citations": [], "extra": {}}
    first_output: float | None = None
    passages_count = 0
    retrieval_ms = 0
    parts: list[str] = []
    live: AnswerStream | None = None
    answer_usage: list[Usage] = []  # at most one: the answer call, whole or partial

    def count_answer_usage() -> None:
        """Bill the tokens of an answer that failed or was stopped (the final message never came)."""
        if live is not None and not answer_usage:
            usage = live.usage_so_far()
            if usage is not None:
                answer_usage.append(usage)
                record["extra"]["tokens_estimated"] = True

    def save(db: Session) -> uuid.UUID:
        usages = turn.usages + answer_usage
        totals = {
            "input_tokens": sum(u.input_tokens for u in usages),
            "output_tokens": sum(u.output_tokens for u in usages),
            "cache_read_tokens": sum(u.cache_read_tokens for u in usages),
            "cost_usd": round(sum(u.cost_usd(answerer.answer_model) for u in usages), 6),
        }
        now = time.monotonic()
        metrics = {
            "latency_ms": int((now - turn.started) * 1000),
            "ttft_ms": int((first_output - turn.started) * 1000) if first_output else None,
            "retrieval_ms": retrieval_ms,
            "passages": passages_count,
            **totals,
            **record["extra"],
        }
        message = Message(
            conversation_id=turn.conversation_id,
            role="assistant",
            content=record["content"],
            citations=record["citations"],
            outcome=record["outcome"],
            metrics=metrics,
            request_id=turn.request_id,
        )
        db.add(message)
        db.commit()
        record["metrics"] = metrics
        return message.id

    saved = False
    try:
        # The conversation id comes first, so a new chat is never lost even if the stream fails.
        yield _sse("stage", {"stage": "checking", "conversation_id": str(turn.conversation_id)})
        with ThreadPoolExecutor(max_workers=1) as pool:
            safety = pool.submit(moderation.check, moderator, turn.question)
            yield _sse("stage", {"stage": "searching"})
            search_started = time.monotonic()
            try:
                with sessions() as db:  # closed before any answer call starts
                    found, document_count = _search(
                        turn, db, embedder, answerer, settings.retrieval_min_similarity
                    )
            except Exception:
                safety.cancel()
                raise
            retrieval_ms = int((time.monotonic() - search_started) * 1000)
            verdict = safety.result()
        record["extra"]["moderation"] = verdict.outcome.value

        if verdict.outcome is moderation.Outcome.SAFETY:
            first_output = time.monotonic()
            record.update(outcome="flagged", content=moderation.SAFETY_TEXT)
            yield _sse(
                "safety",
                {
                    "title": moderation.SAFETY_TITLE,
                    "body": moderation.SAFETY_BODY,
                    "lines": list(moderation.SAFETY_LINES),
                },
            )
        elif verdict.outcome is moderation.Outcome.DECLINED:
            first_output = time.monotonic()
            record.update(outcome="flagged", content=moderation.DECLINE_TEXT)
            yield _sse(
                "declined",
                {
                    "title": moderation.DECLINE_TITLE,
                    "body": moderation.DECLINE_BODY,
                    "suggestions": suggestions(found.passages, declined=True),
                },
            )
        else:
            stream = answerer.answer(turn.question, found, document_count, turn.history)
            if isinstance(stream, RefusalStream):
                turn.usages.append(stream.result.usage)
                first_output = time.monotonic()
                record.update(outcome="refused", content=stream.result.text)
                yield _sse(
                    "refusal",
                    {
                        "title": stream.title,
                        "body": stream.body,
                        "searched": searched(found, document_count),
                        "suggestions": suggestions(found.passages),
                    },
                )
            else:
                live = stream
                passages_count = len(found.passages)
                yield _sse(
                    "passages",
                    {
                        "passages": [_passage_out(n, p) for n, p in enumerate(found.passages, start=1)],
                        "searched": searched(found, document_count),
                    },
                )
                yield _sse("stage", {"stage": "reading"})
                try:
                    for piece in stream:
                        if first_output is None:
                            first_output = time.monotonic()
                        parts.append(piece)
                        yield _sse("token", {"text": piece})
                except AnswerFailed as exc:
                    log.error("chat.answer_failed", reason=str(exc))
                    count_answer_usage()
                    record.update(outcome="error", content="".join(parts))
                    record["extra"]["error"] = "answer_failed"
                    yield _sse("error", {"code": "answer_failed", "message": FAILED})
                else:
                    result = stream.result
                    assert result is not None
                    answer_usage.append(result.usage)
                    record["extra"].update(
                        model=result.usage.model,
                        prompt_version=result.prompt_version,
                        stop_reason=result.stop_reason,
                    )
                    cut_off = result.stop_reason == "max_tokens" and not result.grounded
                    if result.stop_reason == "refusal" or not result.text or cut_off:
                        # Declined by a safety classifier even after the fallback, nothing usable came back,
                        # or cut off at the token cap before any citation (not a refusal: the documents may
                        # well cover it): an error, not an answer, whatever partial text was shown.
                        log.warning("chat.no_answer", stop_reason=result.stop_reason)
                        record.update(outcome="error", content=result.text)
                        record["extra"]["error"] = "no_answer"
                        yield _sse("error", {"code": "no_answer", "message": FAILED})
                    elif not result.grounded:
                        # The model wrote that the passages do not cover the question, or wrote something it
                        # could not cite. Either way no claim reaches the person without its page: it is
                        # shown and stored as a refusal, with the model's own sentence as the card's body.
                        body = refusal_card_body(result.text)
                        record.update(outcome="refused", content=f"{REFUSAL_TITLE}\n{body}")
                        yield _sse(
                            "refusal",
                            {
                                "title": REFUSAL_TITLE,
                                "body": body,
                                "searched": searched(found, document_count),
                                "suggestions": suggestions(found.passages),
                            },
                        )
                    else:
                        record.update(
                            outcome="answered",
                            content=result.text,
                            citations=[vars(c) for c in result.citations],
                        )
                        record["extra"]["grounded"] = result.grounded
        with sessions() as db:
            message_id = save(db)
        saved = True
        yield _sse(
            "done",
            {
                "conversation_id": str(turn.conversation_id),
                "message_id": str(message_id),
                "outcome": record["outcome"],
                "citations": record["citations"],
                "metrics": record["metrics"],
            },
        )
    except GeneratorExit:
        # The browser stopped the answer (or went away). Stop the model first, so it bills no further,
        # then keep what was shown, marked as stopped.
        count_answer_usage()
        record["extra"]["stopped"] = True
        if record["outcome"] is None:  # cut off mid answer; a card already sent keeps its outcome
            record.update(outcome="error", content="".join(parts))
        if live is not None:
            try:
                live.close()
            except Exception:  # the save and the release below must still run
                log.exception("chat.close_failed")
        raise
    except Exception:
        log.exception("chat.failed")
        count_answer_usage()
        record.update(outcome="error", content="".join(parts))
        record["extra"]["error"] = "failed"
        yield _sse("error", {"code": "failed", "message": FAILED})
    finally:
        try:
            if not saved and record["outcome"] is not None:
                try:
                    with sessions() as db:
                        save(db)
                except Exception:
                    log.exception("chat.save_failed")
        finally:
            turn.release()
