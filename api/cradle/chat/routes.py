"""POST /api/chat: one question in, server sent events out (Architecture.md section 3.3).

Checks that can fail fast (sign in, per minute rate, daily question cap, conversation ownership, services
configured) run before the stream opens and return a normal JSON error. Inside the stream the safety check
runs alongside retrieval; the answer model runs only once both are done and the question is allowed.
Every question and every outcome is stored with its metrics, including answers cut short by the browser.

Events: stage, passages, token, safety, declined, refusal, error, done. Data is always one JSON object.
"""

import json
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cradle.answer.claude import Answerer, AnswerFailed, RefusalStream, get_answerer
from cradle.answer.pricing import Usage
from cradle.auth.deps import current_user
from cradle.core.config import Settings, get_settings
from cradle.core.db import session_factory
from cradle.core.logging import log
from cradle.embeddings.client import Embedder, get_embedder
from cradle.guardrails import moderation
from cradle.models import Conversation, Document, Message, User
from cradle.retrieval.search import Passage, Retrieval, _searchable, retrieve

router = APIRouter(prefix="/api")

HISTORY_MESSAGES = 4  # the last two turns feed the follow up rewrite
EXCERPT_CHARS = 600
TITLE_CHARS = 200

TOO_FAST = "Too many questions in a minute. Wait a moment, then ask again."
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


def questions_today(db: Session, user_id: uuid.UUID) -> int:
    midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return db.execute(
        select(func.count(Message.id))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.user_id == user_id, Message.role == "user", Message.created_at >= midnight)
    ).scalar_one()


def _passage_out(number: int, p: Passage) -> dict[str, Any]:
    return {
        "number": number,
        "document_id": str(p.document_id),
        "document_title": p.document_title,
        "section": " ".join(part for part in (p.section, p.heading) if part),
        "page_start": p.page_start,
        "page_end": p.page_end,
        "excerpt": p.text[:EXCERPT_CHARS],
    }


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
    usages: list[Usage] = field(default_factory=list)


@router.post("/chat", response_model=None)
def chat(
    body: ChatIn,
    request: Request,
    user: User = Depends(current_user),
    settings: Settings = Depends(get_settings),
    sessions: Sessions = Depends(get_chat_sessions),
    embedder: Embedder | None = Depends(get_embedder),
    answerer: Answerer | None = Depends(get_answerer),
    moderator: moderation.Moderator | None = Depends(get_moderator_dep),
) -> StreamingResponse | JSONResponse:
    started = time.monotonic()
    if user.kind != "user":  # chat is for user accounts on the app host; admins never reach it
        return _refuse(404, "not_found", "Not found", request)
    if not request.app.state.chat_throttle.allow(str(user.id)):
        return _refuse(429, "rate_limited", TOO_FAST, request)
    if embedder is None or answerer is None:
        log.error("chat.not_configured", embedder=embedder is not None, answerer=answerer is not None)
        return _refuse(503, "not_configured", NOT_SET_UP, request)
    question = body.question.strip()
    if not question:
        return _refuse(422, "invalid", "Type a question first.", request)

    with sessions() as db:
        limit = (
            user.daily_question_limit
            if user.daily_question_limit is not None
            else settings.daily_question_cap
        )
        if questions_today(db, user.id) >= limit:
            return _refuse(429, "daily_limit", DAILY_LIMIT, request)
        if body.conversation_id is not None:
            conversation = db.execute(
                select(Conversation).where(
                    Conversation.id == body.conversation_id, Conversation.user_id == user.id
                )
            ).scalar_one_or_none()
            if conversation is None:
                return _refuse(404, "not_found", CONVERSATION_NOT_FOUND, request)
            recent = db.execute(
                select(Message.role, Message.content)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.created_at.desc())
                .limit(HISTORY_MESSAGES)
            ).all()
            history = [(role, content) for role, content in reversed(recent)]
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
        db.commit()
        conversation_id = conversation.id

    turn = Turn(
        user=user,
        question=question,
        conversation_id=conversation_id,
        document_ids=body.document_ids,
        history=history,
        request_id=request.state.request_id,
        started=started,
    )
    return StreamingResponse(
        _stream(turn, sessions, embedder, answerer, moderator),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _search(
    turn: Turn, db: Session, embedder: Embedder, answerer: Answerer, min_similarity: float
) -> tuple[Retrieval, int]:
    query, rewrite_usage = answerer.standalone_query(turn.history, turn.question)
    if rewrite_usage is not None:
        turn.usages.append(rewrite_usage)
    vector = embedder.embed_query(query)
    found = retrieve(
        db, turn.user, query, vector, min_similarity=min_similarity, document_ids=turn.document_ids
    )
    if turn.document_ids is not None and not turn.document_ids:
        count = 0
    else:
        count = db.execute(
            select(func.count(Document.id)).where(_searchable(turn.user, turn.document_ids))
        ).scalar_one()
    return found, count


def _stream(
    turn: Turn,
    sessions: Sessions,
    embedder: Embedder,
    answerer: Answerer,
    moderator: moderation.Moderator | None,
) -> Iterator[bytes]:
    settings = get_settings()
    record: dict[str, Any] = {"outcome": None, "content": "", "citations": [], "extra": {}}
    first_output: float | None = None
    passages_count = 0
    retrieval_ms = 0
    parts: list[str] = []

    def save(db: Session) -> uuid.UUID:
        totals = {
            "input_tokens": sum(u.input_tokens for u in turn.usages),
            "output_tokens": sum(u.output_tokens for u in turn.usages),
            "cache_read_tokens": sum(u.cache_read_tokens for u in turn.usages),
            "cost_usd": round(sum(u.cost_usd(answerer.answer_model) for u in turn.usages), 6),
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
        yield _sse("stage", {"stage": "checking"})
        with sessions() as db, ThreadPoolExecutor(max_workers=1) as pool:
            safety = pool.submit(moderation.check, moderator, turn.question)
            yield _sse("stage", {"stage": "searching"})
            search_started = time.monotonic()
            try:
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
                yield _sse("declined", {"title": moderation.DECLINE_TITLE, "body": moderation.DECLINE_BODY})
            else:
                stream = answerer.answer(turn.question, found, document_count)
                if isinstance(stream, RefusalStream):
                    turn.usages.append(stream.result.usage)
                    first_output = time.monotonic()
                    record.update(outcome="refused", content=stream.result.text)
                    yield _sse("refusal", {"title": stream.title, "body": stream.body})
                else:
                    passages_count = len(found.passages)
                    yield _sse(
                        "passages",
                        {"passages": [_passage_out(n, p) for n, p in enumerate(found.passages, start=1)]},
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
                        record.update(outcome="error", content="".join(parts))
                        record["extra"]["error"] = "answer_failed"
                        yield _sse("error", {"code": "answer_failed", "message": FAILED})
                    else:
                        result = stream.result
                        assert result is not None
                        turn.usages.append(result.usage)
                        record.update(
                            outcome="answered",
                            content=result.text,
                            citations=[vars(c) for c in result.citations],
                        )
                        record["extra"].update(
                            model=result.usage.model,
                            prompt_version=result.prompt_version,
                            grounded=result.grounded,
                        )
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
        # The browser stopped the answer (or went away). Keep what was shown, marked as stopped.
        record.update(outcome="error", content="".join(parts) or record["content"])
        record["extra"]["stopped"] = True
        raise
    except Exception:
        log.exception("chat.failed")
        record.update(outcome="error", content="".join(parts))
        record["extra"]["error"] = "failed"
        yield _sse("error", {"code": "failed", "message": FAILED})
    finally:
        if not saved and record["outcome"] is not None:
            try:
                with sessions() as db:
                    save(db)
            except Exception:
                log.exception("chat.save_failed")
