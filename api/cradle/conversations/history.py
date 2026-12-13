"""Reading and deleting a person's own conversations (Architecture.md section 3.4).

Every query here starts from Conversation.user_id = the caller, so another person's conversation is
indistinguishable from one that does not exist. Citations, cited passages, step lines and clarify option
titles are read again through the visibility rule, so those parts of a document that was deleted or
stopped being shared drop out of history the same way it drops out of search. Stored answer text and
conversation titles are returned as written and may still name such a document (Security.md, accepted
risks).
"""

import base64
import binascii
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from sqlalchemy import CursorResult, and_, delete, exists, func, not_, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB, distinct_on, insert
from sqlalchemy.orm import Session, aliased

from cradle.chat.external import empty_results
from cradle.chat.quota import counted_question, free_question, midnight_utc
from cradle.documents.access import searchable
from cradle.models import Chunk, Conversation, DeletedQuestions, Document, Message, User
from cradle.retrieval.present import passage_out
from cradle.retrieval.search import Passage

Filter = Literal["all", "cited", "refused"]

FIRST_QUESTION_CHARS = 300
ITEM_DOCUMENTS = 3
CITATION_SCAN = 5000  # citation rows read for one page of the list
MESSAGES_LIMIT = 1000  # messages returned for one conversation


class BadCursor(ValueError):
    pass


@dataclass(frozen=True)
class Cursor:
    last_at: datetime
    id: uuid.UUID

    def encode(self) -> str:
        raw = f"{self.last_at.isoformat()}|{self.id}".encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    @classmethod
    def decode(cls, value: str) -> "Cursor":
        try:
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
            at, _, ident = raw.partition("|")
            last_at = datetime.fromisoformat(at)
            if last_at.tzinfo is None:
                raise ValueError("naive time")
            return cls(last_at, uuid.UUID(ident))
        except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
            raise BadCursor(str(exc)) from exc


def like_pattern(q: str) -> str:
    """q as a literal substring for ILIKE ... ESCAPE '\\': the escape character first, then the wildcards."""
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _uuid(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _matches(q: str) -> Any:
    pattern = like_pattern(q)
    inner = aliased(Message)
    return or_(
        Conversation.title.ilike(pattern, escape="\\"),
        exists().where(inner.conversation_id == Conversation.id, inner.content.ilike(pattern, escape="\\")),
    )


def list_conversations(
    db: Session,
    user: User,
    *,
    q: str | None = None,
    filter: Filter = "all",
    before: Cursor | None = None,
    limit: int = 20,
) -> tuple[list[dict[str, Any]], str | None]:
    """The caller's conversations, newest last message first, and the cursor for the next page."""
    last_at = func.coalesce(func.max(Message.created_at), Conversation.created_at)
    answered = func.coalesce(func.bool_or(Message.outcome == "answered"), False)
    refused = func.coalesce(func.bool_or(Message.outcome == "refused"), False)
    stmt = (
        select(
            Conversation.id,
            Conversation.title,
            last_at.label("last_at"),
            func.count(Message.id).filter(Message.role == "user").label("questions"),
            answered.label("answered"),
            refused.label("refused"),
        )
        .outerjoin(Message, Message.conversation_id == Conversation.id)
        .where(Conversation.user_id == user.id)
        .group_by(Conversation.id)
    )
    if q:
        stmt = stmt.where(_matches(q))
    if filter == "cited":
        stmt = stmt.having(answered)
    elif filter == "refused":
        stmt = stmt.having(and_(not_(answered), refused))
    if before is not None:
        stmt = stmt.having(tuple_(last_at, Conversation.id) < tuple_(before.last_at, before.id))
    rows = db.execute(stmt.order_by(last_at.desc(), Conversation.id.desc()).limit(limit + 1)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    ids = [row.id for row in rows]
    first = _first_questions(db, ids)
    titles = _cited_documents(db, user, ids)
    items = [
        {
            "id": str(row.id),
            "title": row.title,
            "last_at": row.last_at.isoformat(),
            "questions": row.questions,
            "outcome": "cited" if row.answered else "refused" if row.refused else None,
            "first_question": first.get(row.id),
            "documents": titles.get(row.id, []),
        }
        for row in rows
    ]
    next_cursor = Cursor(rows[-1].last_at, rows[-1].id).encode() if more else None
    return items, next_cursor


def _first_questions(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = db.execute(
        select(Message.conversation_id, Message.content)
        .where(Message.conversation_id.in_(ids), Message.role == "user")
        .order_by(Message.conversation_id, Message.created_at, Message.id)
        .ext(distinct_on(Message.conversation_id))
        .limit(len(ids))
    ).all()
    return {row.conversation_id: row.content[:FIRST_QUESTION_CHARS] for row in rows}


def _cited_documents(db: Session, user: User, ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
    """Up to three distinct titles of documents the answers cited, read again through the visibility rule."""
    if not ids:
        return {}
    element = func.jsonb_array_elements(Message.citations, type_=JSONB)
    rows = db.execute(
        select(Message.conversation_id, element["document_id"].astext.label("document_id"))
        .where(
            Message.conversation_id.in_(ids),
            Message.role == "assistant",
            func.jsonb_typeof(Message.citations) == "array",
        )
        .order_by(Message.conversation_id, Message.created_at)
        .limit(CITATION_SCAN)
    ).all()
    cited: dict[uuid.UUID, list[uuid.UUID]] = {}
    for row in rows:
        document_id = _uuid(row.document_id)
        if document_id is not None and document_id not in cited.setdefault(row.conversation_id, []):
            cited[row.conversation_id].append(document_id)
    wanted = {d for docs in cited.values() for d in docs}
    if not wanted:
        return {}
    titles = {
        row.id: row.title
        for row in db.execute(
            select(Document.id, Document.title)
            .where(Document.id.in_(wanted), searchable(user))
            .limit(len(wanted))
        )
    }
    return {
        conversation_id: [titles[d] for d in docs if d in titles][:ITEM_DOCUMENTS]
        for conversation_id, docs in cited.items()
    }


def recent_total(db: Session, user: User, days: int, now: datetime | None = None) -> int:
    """How many of the caller's conversations had a message in the last `days` days."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    recent_message = exists().where(Message.conversation_id == Conversation.id, Message.created_at >= cutoff)
    total: int = db.execute(
        select(func.count(Conversation.id)).where(
            Conversation.user_id == user.id, or_(Conversation.created_at >= cutoff, recent_message)
        )
    ).scalar_one()
    return total


def own_conversation(db: Session, user: User, conversation_id: uuid.UUID) -> Conversation | None:
    return db.execute(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user.id)
    ).scalar_one_or_none()


def paired(messages: list[Message]) -> list[Message]:
    """Each reply straight after its own question, matched by the request id both rows carry.

    Two questions can run at once in one conversation, so by time alone their replies can interleave
    (question, question, reply, reply). A reply with no matching question keeps its place.
    """
    replies = {m.request_id: m for m in messages if m.role == "assistant" and m.request_id}
    out: list[Message] = []
    used: set[uuid.UUID] = set()
    for m in messages:
        if m.id in used:
            continue
        out.append(m)
        used.add(m.id)
        reply = replies.get(m.request_id) if m.role == "user" and m.request_id else None
        if reply is not None and reply.id not in used:
            out.append(reply)
            used.add(reply.id)
    return out


def visible_citations(citations: Any, visible: dict[uuid.UUID, Any]) -> list[Any]:
    """Stored citations minus those whose passage the caller can no longer see.

    A citation carries the document title and section, so a document since deleted or unshared must
    not come back through history even by name.
    """
    if not isinstance(citations, list):
        return []
    return [c for c in citations if isinstance(c, dict) and _uuid(c.get("chunk_id")) in visible]


def _has_named_items(metrics: Any) -> bool:
    return isinstance(metrics, dict) and ("steps" in metrics or "options" in metrics)


def _named(item: dict[str, Any]) -> list[uuid.UUID | None]:
    """The documents a step or option names: document_id, and the planner's document_ids for a step."""
    many = item.get("document_ids")
    found = [_uuid(value) for value in many] if isinstance(many, list) else []
    if item.get("document_id") is not None:
        found.append(_uuid(item.get("document_id")))
    return found


def _items(metrics: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return [item for item in metrics.get(key) or [] if isinstance(item, dict)]


def metrics_document_ids(metrics: Any) -> set[uuid.UUID]:
    """Every readable document id the stored steps and options of one message name."""
    if not _has_named_items(metrics):
        return set()
    items = _items(metrics, "steps") + _items(metrics, "options")
    return {doc for item in items for doc in _named(item) if doc is not None}


def visible_documents(db: Session, user: User, ids: set[uuid.UUID]) -> dict[uuid.UUID, Any]:
    """One query: the given documents the caller may still see, by id (title and page count)."""
    if not ids:
        return {}
    return {
        row.id: row
        for row in db.execute(
            select(Document.id, Document.title, Document.page_count)
            .where(Document.id.in_(ids), searchable(user))
            .limit(len(ids))
        )
    }


def visible_metrics(metrics: Any, visible: dict[uuid.UUID, Any]) -> Any:
    """Stored metrics for a reopened conversation, minus what names a document the caller can no longer see.

    A step carries the document it names (document_id) or, when its wording came from the planner, the
    documents the planner saw (document_ids); it is dropped when any of them is not in `visible`. Clarify
    options are rebuilt from `visible`, so their titles are current. A reading step keeps its passage
    number; the ids themselves are not returned. Only steps and options are filtered here: free text such
    as the answer itself is stored as written (Security.md, accepted risks).
    """
    if not _has_named_items(metrics):
        return metrics
    out = dict(metrics)
    if isinstance(metrics.get("steps"), list):
        shown = []
        for item in _items(metrics, "steps"):
            if not all(doc in visible for doc in _named(item)):  # an unreadable id counts as not visible
                continue
            step: dict[str, Any] = {"kind": item.get("kind"), "text": item.get("text")}
            passage = item.get("passage")
            if isinstance(passage, int) and not isinstance(passage, bool):
                step["passage"] = passage
            shown.append(step)
        out["steps"] = shown
    if isinstance(metrics.get("options"), list):
        kept = []
        for item in _items(metrics, "options"):
            document_id = _uuid(item.get("document_id"))
            row = visible.get(document_id) if document_id is not None else None
            if row is not None:
                kept.append({"document_id": str(row.id), "title": row.title, "page_count": row.page_count})
        out["options"] = kept
    return out


def conversation_detail(db: Session, user: User, conversation: Conversation) -> dict[str, Any]:
    """The conversation's messages in order, and the passages its answers cited that the caller may still see.

    Citation numbers restart with every answer, so each passage carries the id of the message that cited it
    and the chunk id its stored citation names (the browser already holds both in the citations).
    """
    messages = list(
        db.execute(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.created_at, Message.role.desc(), Message.id)  # a question before its answer
            .limit(MESSAGES_LIMIT)
        ).scalars()
    )
    messages = paired(messages)
    cited: list[tuple[uuid.UUID, int, uuid.UUID]] = []  # message id, citation number, chunk id
    for message in messages:
        if message.role != "assistant" or not isinstance(message.citations, list):
            continue
        for citation in message.citations:
            if not isinstance(citation, dict):
                continue
            chunk_id = _uuid(citation.get("chunk_id"))
            number = citation.get("number")
            if chunk_id is not None and isinstance(number, int):
                cited.append((message.id, number, chunk_id))
    chunk_ids = {chunk_id for _, _, chunk_id in cited}
    rows = (
        {
            row.Chunk.id: row
            for row in db.execute(
                select(Chunk, Document.title)
                .join(Document, Document.id == Chunk.document_id)
                .where(Chunk.id.in_(chunk_ids), searchable(user))  # deleted or unshared documents drop out
                .limit(len(chunk_ids))
            )
        }
        if chunk_ids
        else {}
    )
    # Every document the messages' steps and options name, checked in one query for the whole conversation.
    named = visible_documents(db, user, {d for m in messages for d in metrics_document_ids(m.metrics)})
    passages = []
    for message_id, number, chunk_id in cited:
        row = rows.get(chunk_id)
        if row is None:
            continue
        p = Passage(
            chunk_id=chunk_id,
            document_id=row.Chunk.document_id,
            document_title=row.title,
            section=row.Chunk.section,
            heading=row.Chunk.heading,
            page_start=row.Chunk.page_start,
            page_end=row.Chunk.page_end,
            text=row.Chunk.text,
            score=0.0,
            similarity=None,
            keyword_rank=None,
        )
        passages.append({"message_id": str(message_id), "chunk_id": str(chunk_id), **passage_out(number, p)})
    return {
        "id": str(conversation.id),
        "title": conversation.title,
        "created_at": conversation.created_at.isoformat(),
        "messages": [
            {
                "id": str(m.id),
                "role": m.role,
                "content": m.content,
                "outcome": m.outcome,
                "created_at": m.created_at.isoformat(),
                "metrics": visible_metrics(m.metrics, named),
                "citations": visible_citations(m.citations, rows),
            }
            for m in messages
        ],
        "passages": passages,
    }


def lock_user(db: Session, user: User) -> None:
    """The same row lock chat takes before counting the daily cap, so a delete and a question never race."""
    db.execute(select(User.id).where(User.id == user.id).with_for_update())


def _keep_todays_questions(db: Session, user: User, where: Any) -> None:
    """Carry today's questions and free turns from the conversations about to be deleted into the tally."""
    midnight = midnight_utc()
    row = db.execute(
        select(
            func.count(Message.id).filter(counted_question()),
            func.count(Message.id).filter(free_question()),
        )
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(where, Conversation.user_id == user.id, Message.created_at >= midnight)
    ).one()
    count, free = int(row[0]), int(row[1])
    if count == 0 and free == 0:
        return
    upsert = insert(DeletedQuestions).values(user_id=user.id, day=midnight.date(), count=count, free=free)
    db.execute(
        upsert.on_conflict_do_update(
            index_elements=[DeletedQuestions.user_id, DeletedQuestions.day],
            set_={
                "count": DeletedQuestions.count + upsert.excluded.count,
                "free": DeletedQuestions.free + upsert.excluded.free,
            },
        )
    )


def delete_one(db: Session, user: User, conversation_id: uuid.UUID) -> bool:
    """Delete one of the caller's conversations; False when there is none of theirs with that id."""
    lock_user(db, user)
    where = and_(Conversation.id == conversation_id, Conversation.user_id == user.id)
    if db.execute(select(Conversation.id).where(where)).scalar_one_or_none() is None:
        db.commit()  # ends the transaction and its lock
        return False
    _keep_todays_questions(db, user, where)
    empty_results(db, where)  # External check rows stay for the daily cap, without their web result
    db.execute(delete(Conversation).where(where))  # messages go with it (ON DELETE CASCADE)
    db.commit()
    return True


def delete_all(db: Session, user: User) -> int:
    """Delete every conversation of the caller's, and only theirs."""
    lock_user(db, user)
    where = Conversation.user_id == user.id
    _keep_todays_questions(db, user, where)
    empty_results(db, where)
    deleted = cast(CursorResult[Any], db.execute(delete(Conversation).where(where))).rowcount
    db.commit()
    return int(deleted or 0)
