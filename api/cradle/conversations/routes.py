"""History and search routes (Architecture.md section 3.4).

Conversations belong to user accounts on the app host. Every query is scoped to the caller, so another
person's conversation is a 404, the same as one that does not exist. Admin accounts never chat, so like
POST /api/chat these routes answer 404 for them.
"""

import uuid
from collections import OrderedDict
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cradle.auth.deps import current_user
from cradle.chat.external import checks_for_messages
from cradle.conversations.history import (
    BadCursor,
    Cursor,
    Filter,
    conversation_detail,
    delete_all,
    delete_one,
    list_conversations,
    own_conversation,
    recent_total,
)
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db
from cradle.core.logging import log
from cradle.documents.access import searchable
from cradle.documents.routes import reads_allowed
from cradle.embeddings import live
from cradle.embeddings.client import Embedder, get_embedder
from cradle.models import Document, User
from cradle.retrieval.present import passage_out
from cradle.retrieval.search import Passage, retrieve

router = APIRouter(prefix="/api")

LIST_MAX = 50
SEARCH_PASSAGES = 10
SEARCH_CONVERSATIONS = 5
NOT_FOUND = "Conversation not found."
BAD_CURSOR = "This page of history could not be loaded. Reload and try again."
TOO_FAST = "Too many searches in a minute. Wait a moment, then search again."
NOT_SET_UP = "Search is not set up yet. Try again later."
SEARCH_FAILED = "Search could not finish. Try again."
TOO_SHORT = "Type at least two characters to search."


class DeleteAllIn(BaseModel):
    confirm: Literal["delete all"]


def _user_only(user: User) -> None:
    if user.kind != "user":  # admins never chat, so they have no history (same rule as POST /api/chat)
        raise HTTPException(404, "Not found")


def _clean(q: str | None) -> str | None:
    """Postgres text cannot hold NUL, so it is dropped rather than failing the query."""
    if q is None:
        return None
    return q.replace("\x00", "").strip() or None


@router.get("/conversations")
def list_history(
    request: Request,
    q: str | None = Query(default=None, max_length=200),
    filter: Filter = "all",
    before: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=20, ge=1, le=LIST_MAX),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    _user_only(user)
    reads_allowed(request, user)
    try:
        cursor = Cursor.decode(before) if before else None
    except BadCursor as exc:
        raise HTTPException(422, BAD_CURSOR) from exc
    items, next_cursor = list_conversations(db, user, q=_clean(q), filter=filter, before=cursor, limit=limit)
    return {
        "items": items,
        "next_cursor": next_cursor,
        "total_30_days": recent_total(db, user, settings.conversation_retention_days),
    }


@router.get("/conversations/{conversation_id}")
def read_conversation(
    conversation_id: uuid.UUID,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _user_only(user)
    reads_allowed(request, user)
    conversation = own_conversation(db, user, conversation_id)
    if conversation is None:
        raise HTTPException(404, NOT_FOUND)
    detail = conversation_detail(db, user, conversation)
    # The stored External check of each answer, shown in its own card after a reload; never in the message.
    answers = [uuid.UUID(m["id"]) for m in detail["messages"] if m["role"] == "assistant"]
    checks = checks_for_messages(db, user, answers)
    for m in detail["messages"]:
        if m["role"] == "assistant":
            m["external_check"] = checks.get(m["id"])
    return detail


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(
    conversation_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> Response:
    _user_only(user)
    if not delete_one(db, user, conversation_id):
        raise HTTPException(404, NOT_FOUND)
    log.info("conversation.deleted", user_id=str(user.id), conversation_id=str(conversation_id))
    return Response(status_code=204)


@router.delete("/conversations", status_code=204)
def delete_every_conversation(
    body: DeleteAllIn, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> Response:
    """Needs {"confirm": "delete all"} in the body, so a stray or forged request cannot wipe history."""
    _user_only(user)
    deleted = delete_all(db, user)
    log.info("conversation.deleted_all", user_id=str(user.id), count=deleted)
    return Response(status_code=204)


def _refuse(status: int, code: str, message: str, request: Request) -> JSONResponse:
    return JSONResponse(
        {"error": message, "code": code, "request_id": request.state.request_id}, status_code=status
    )


def _grouped(passages: list[Passage]) -> list[dict[str, Any]]:
    groups: OrderedDict[uuid.UUID, dict[str, Any]] = OrderedDict()
    for number, p in enumerate(passages, start=1):
        group = groups.setdefault(
            p.document_id,
            {"document_id": str(p.document_id), "document_title": p.document_title, "passages": []},
        )
        group["passages"].append(passage_out(number, p))
    return list(groups.values())


@router.get("/search", response_model=None)
def search(
    request: Request,
    q: str = Query(min_length=2, max_length=200),
    kind: Literal["all", "passages", "conversations"] = "all",
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    embedder: Embedder | None = Depends(get_embedder),
) -> dict[str, Any] | JSONResponse:
    """Passages (keyword plus meaning, the visibility rule) and conversations (the history match).

    One embedding call at most and no answer model, so a search never counts against daily questions.
    """
    if user.kind != "user":
        return _refuse(404, "not_found", "Not found", request)
    query = _clean(q)
    if query is None or len(query) < 2:
        return _refuse(422, "invalid", TOO_SHORT, request)
    if not request.app.state.search_throttle.allow(str(user.id)):
        return _refuse(429, "rate_limited", TOO_FAST, request)

    groups: list[dict[str, Any]] = []
    found: list[Passage] = []
    if kind in ("all", "passages"):
        if embedder is None:
            log.error("search.not_configured")
            return _refuse(503, "not_configured", NOT_SET_UP, request)
        try:
            matching = live.query_embedder(db, embedder)  # the model the stored passages use
        except Exception:
            log.exception("search.embed_failed")
            return _refuse(502, "search_failed", SEARCH_FAILED, request)
        db.commit()  # ends the sign in check's transaction: no connection is held while the provider works
        try:
            vector = matching.embed_query(query)
        except Exception:
            log.exception("search.embed_failed")
            return _refuse(502, "search_failed", SEARCH_FAILED, request)
        retrieval = retrieve(
            db, user, query, vector, min_similarity=settings.retrieval_min_similarity, top_k=SEARCH_PASSAGES
        )
        # Nearest neighbours always exist; only passages that matched a word or cleared the relevance floor
        # are results, so an unrelated search shows none rather than the least bad passages.
        found = [
            p
            for p in retrieval.passages
            if p.keyword_rank is not None
            or (p.similarity is not None and p.similarity >= settings.retrieval_min_similarity)
        ]
        groups = _grouped(found)

    conversations: list[dict[str, Any]] = []
    if kind in ("all", "conversations"):
        conversations, _ = list_conversations(db, user, q=query, limit=SEARCH_CONVERSATIONS)

    documents = db.execute(select(func.count(Document.id)).where(searchable(user))).scalar_one()
    return {
        "q": query,
        "kind": kind,
        "documents": documents,
        "passage_count": len(found),
        "passages": groups,
        "conversations": conversations,
    }
