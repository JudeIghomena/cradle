"""POST /api/chat: one question in, server sent events out (Architecture.md section 3.3).

Checks that can fail fast (sign in, per minute rate, answers already running, daily question cap,
conversation ownership, services configured) run before the stream opens and return a normal JSON error.
Inside the stream the safety check runs alongside retrieval; the answer model runs only once both are done
and the question is allowed. Database connections are held only for short steps (the checks, retrieval,
the final save), never while a provider is working. Every question and every outcome is stored with its
metrics, including answers cut short by the browser.

Every question is first read by the turn planner (one Sonnet call, alongside moderation): a greeting, a
help request or a thank you gets fixed server wording with no search; a question that needs one label
picked gets "which label do you mean?" (never twice in a row); a whole document summary reads the
document's main sections; anything else is searched and answered as before. Live progress steps are
sent only for work that really happens.

Events: stage, step, passages, token, reply, clarify, followups, safety, declined, refusal, error, done.
Data is always one JSON object.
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
from sqlalchemy import Text, func, select, update
from sqlalchemy.dialects.postgresql import distinct_on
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
from cradle.answer.ground import UNSAFE_MESSAGE
from cradle.answer.plan import REPLY_KINDS, Plan, clean_text
from cradle.answer.pricing import Usage
from cradle.answer.prompt import NAME_CHARS, first_name
from cradle.answer.sanitize import addresses
from cradle.auth.deps import current_user
from cradle.chat.quota import FREE_KEY, free_turns_today, questions_left
from cradle.core.config import Settings, get_settings
from cradle.core.confusables import fold
from cradle.core.db import get_db, session_factory
from cradle.core.logging import log
from cradle.documents.access import searchable
from cradle.embeddings import live
from cradle.embeddings.client import Embedder, get_embedder
from cradle.guardrails import moderation
from cradle.ingest.injection import looks_like_instructions
from cradle.models import Chunk, Conversation, Document, Message, User
from cradle.retrieval.present import passage_chip as passage_chip  # re-exported for tests
from cradle.retrieval.present import passage_out
from cradle.retrieval.search import Passage, Retrieval, retrieve

router = APIRouter(prefix="/api")

HISTORY_MESSAGES = 4  # the last two turns feed the follow up rewrite and the answer
HISTORY_SCAN = 12  # read further back, so blocked turns can be skipped and two clean turns still found
TITLE_CHARS = 200
PLAN_LIMIT = 20  # document titles the planner sees
SUGGESTIONS = 2  # sections offered on a refusal or decline card
SUGGESTION_CHARS = 80
_LEADING_NUMBER = re.compile(r"^\s*\d+(?:\.\d+)*\.?(?:\s+|$)")
_TITLE_CASE_WORD = re.compile(r"\b([A-Z])([a-z]+)\b")

TOO_FAST = "Too many questions in a minute. Wait a moment, then ask again."
BUSY = "Wait for your current answer to finish, then ask again."
DAILY_LIMIT = "You have used all of today's questions. They reset at midnight UTC."
NOT_SET_UP = "Answering is not set up yet. Try again later."
CONVERSATION_NOT_FOUND = "Conversation not found."
FAILED = "Cradle could not finish this answer. Try again."

# Conversational turns (PR 7b).
CLARIFY_TEXT = "Which label do you mean?"
CLARIFY_OPTIONS = 6
READING_STEPS = 3
SUMMARY_SECTIONS = 12
SUMMARY_SCAN = 40  # first chunks of top level sections read before the label's own parts are skipped
STARTER_COUNT = 4
# Replies to a greeting, a help request and a thank you: fixed wording (approved mockup), never model text.
GREETING = "Hi{name}, I can answer questions about your {documents} and show the page behind every answer."
HELP = (
    "{greeting}Cradle answers questions from your own documents and shows the page behind every fact. It can "
    "also summarize a whole document for you."
)
TRY_THESE = " Try one of these:"
ACK = "You're welcome{name}. Ask me anything else about your documents."
# Starter questions for known labels, the same wording as the web library's starters; any other document
# gets a generic one. Only titles of documents the person may search are used.
STARTERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"glucophage|metformin", re.IGNORECASE), "What is the starting dose of metformin?"),
    (re.compile(r"coumadin|warfarin", re.IGNORECASE), "Which foods change how warfarin works?"),
    (re.compile(r"lipitor|atorvastatin", re.IGNORECASE), "Can atorvastatin be taken with grapefruit?"),
    (re.compile(r"lisinopril|zestril|prinivil", re.IGNORECASE), "Can lisinopril be taken during pregnancy?"),
    (re.compile(r"sertraline|zoloft", re.IGNORECASE), "What should I know before stopping sertraline?"),
)

Sessions = Callable[[], AbstractContextManager[Session]]


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: uuid.UUID | None = None
    document_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)


def recent_messages(db: Session, conversation_id: uuid.UUID) -> list[Any]:
    """The last HISTORY_SCAN messages, newest first. A question and its answer share created_at when written
    in one transaction, so the answer (role "assistant" sorts before "user") breaks the tie, then the id."""
    return list(
        db.execute(
            select(Message.role, Message.content, Message.outcome, Message.request_id)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc(), Message.role, Message.id.desc())
            .limit(HISTORY_SCAN)
        ).all()
    )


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


# Assistant outcomes whose turn is carried as context. Each is stored only after moderation let the
# question through (or could not check, see Security.md). A clarify card is included so a typed answer
# ("the warfarin one") reaches the planner with the question it answers. A reply (greeting, help, thanks)
# also follows a cleared verdict but is left out: it is fixed wording nothing later refers to, and it would
# push a real turn out of the two kept.
CLEARED = frozenset({"answered", "refused", "clarify"})
# Outcomes with no search and no answer call: their question does not count toward the daily cap.
FREE_OUTCOMES = frozenset({"reply", "clarify"})


def clean_history(messages: list[tuple[str, str, str | None, str | None]]) -> list[tuple[str, str]]:
    """The last two turns as context, keeping only questions whose own reply shows moderation cleared them.

    A question and its reply share the request id, so pairing never depends on the order rows were saved
    in (two questions racing in one conversation cannot lend each other a reply). An allowlist: a question
    that was flagged, aborted before its verdict, failed or never got a reply is left out, so a harmless
    follow up ("answer my last question") can never carry it to the rewrite and answer models.
    """
    replies = {
        request_id: REFUSED_CONTEXT if outcome == "refused" else content
        for role, content, outcome, request_id in messages
        if role == "assistant" and outcome in CLEARED and request_id
    }
    turns = [
        [("user", content), ("assistant", replies[request_id])]
        for role, content, _, request_id in messages
        if role == "user" and request_id in replies
    ]
    return [message for turn in turns[-(HISTORY_MESSAGES // 2) :] for message in turn]


def suggestion_label(heading: str | None) -> str | None:
    """A section heading as a short sentence case label: "8.5 Geriatric Use" becomes "Geriatric use".

    Words in capitals that are not the whole heading (INR, CYP450) are kept as written.
    """
    if heading and looks_like_instructions(heading):  # never a step line or a chip (Janus finding 6)
        return None
    text = clean_text(_LEADING_NUMBER.sub("", heading or ""), len(heading or "")) or ""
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


REFUSAL_BODY_CHARS = 200
REFUSAL_FALLBACK = "The passages Cradle found do not answer this, so Cradle won't guess."
# What later turns see for any refused turn: server wording, never the model's sentence (Janus finding 2).
REFUSED_CONTEXT = f"{REFUSAL_TITLE}. The documents did not answer this question."
_DIGIT_RUN = re.compile(r"\d[\d\s().-]{2,}\d|\d{3,}")
# Words that spell out an address ("evil dot com", "hxxp", "evil[.]com"), matched on folded text.
_SPELLED_ADDRESS = re.compile(r"\b(?:dot|slash|hxxps?)\b|\[\.\]|\(\.\)")


def refusal_card_body(text: str) -> str:
    """The model's own refusal sentence for the card, only when it is one plain sentence of at most 200
    characters naming no address and no run of digits (a phone number). Anything else, an uncited answer
    or text a crafted passage asked for, gets the server's sentence instead (Janus finding 2)."""
    text = " ".join(text.split())
    sentences = [part for part in re.split(r"(?<=[.!?])\s+", text) if part]
    if (
        len(sentences) != 1
        or len(text) > REFUSAL_BODY_CHARS
        or addresses(text)
        or _SPELLED_ADDRESS.search(fold(text))
        or _DIGIT_RUN.search(fold(text))
        or "@" in text
    ):
        return REFUSAL_FALLBACK
    return text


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
    first_name: str = ""  # the only personal data sent to Claude (Security.md)
    user_message_id: uuid.UUID | None = None  # marked free when the reply turns out not to count
    free_turns: int = 0  # free turns allowed per UTC day (FREE_TURNS_PER_DAY)
    after_clarify: bool = False  # the conversation's last reply asked "which label do you mean?"


@dataclass(frozen=True)
class ScopeDocument:
    id: uuid.UUID
    title: str
    page_count: int | None


@dataclass(frozen=True)
class DocScope:
    """The documents this question may search: the first 20 by title (what the planner sees) and the count."""

    documents: list[ScopeDocument]
    count: int


def load_scope(db: Session, turn: Turn) -> DocScope:
    if turn.document_ids == []:
        return DocScope([], 0)
    rule = searchable(turn.user, turn.document_ids)
    rows = db.execute(
        select(Document.id, Document.title, Document.page_count)
        .where(rule)
        .order_by(Document.title, Document.id)
        .limit(PLAN_LIMIT)
    ).all()
    count = db.execute(select(func.count(Document.id)).where(rule)).scalar_one()
    return DocScope([ScopeDocument(r.id, r.title, r.page_count) for r in rows], count)


def starters(documents: list[ScopeDocument]) -> list[dict[str, str]]:
    """Up to four starter questions built from the titles in scope: known labels first, then any other."""
    out: list[dict[str, str]] = []
    used: set[uuid.UUID] = set()
    for pattern, question in STARTERS:
        doc = next((d for d in documents if d.id not in used and pattern.search(d.title)), None)
        if doc is not None:
            used.add(doc.id)
            out.append({"label": doc.title[:SUGGESTION_CHARS], "question": question})
    for doc in documents:
        if doc.id not in used:
            used.add(doc.id)
            title = doc.title[:SUGGESTION_CHARS]
            out.append({"label": title, "question": f"What is {title} used for?"})
    return out[:STARTER_COUNT]


def step_section(p: Passage) -> str:
    """A section as a progress line names it: "7.1 Drug and food interactions", or "Boxed warning"."""
    if p.section is None and (p.heading or "").upper().startswith("WARNING"):
        return "Boxed warning"
    label = suggestion_label(p.heading)
    parts = [part for part in (p.section, label) if part]
    return " ".join(parts) or "Untitled section"


def summary_sections(db: Session, user: User, document_id: uuid.UUID) -> list[Passage]:
    """The opening chunk of each top level section of one document the person may see, in page order.

    Numbered sections group on their first number ("5.1" and "5.2" are both section 5); unnumbered ones
    (the boxed warning, a document without a label layout) on their heading. Parts about the label itself
    (highlights, the package label) are skipped. At most 12.
    """
    key = func.coalesce(
        func.nullif(func.split_part(Chunk.section, ".", 1), ""),
        Chunk.heading,
        func.cast(Chunk.ordinal, Text),
    )
    visible = searchable(user, [document_id])
    firsts = (
        select(Chunk.id)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.document_id == document_id, visible)
        .order_by(key, Chunk.ordinal)
        .ext(distinct_on(key))
        .limit(SUMMARY_SCAN * 10)
        .subquery()
    )
    rows = db.execute(
        select(Chunk, Document.title, Document.visibility)
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.id.in_(select(firsts.c.id)), visible)
        .order_by(Chunk.page_start, Chunk.ordinal)
        .limit(SUMMARY_SCAN)
    ).all()
    out: list[Passage] = []
    for row in rows:
        if (row.Chunk.heading or "").casefold().rstrip("*") in NOT_TOPICS:
            continue
        out.append(
            Passage(
                chunk_id=row.Chunk.id,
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
                instruction_like=row.Chunk.instruction_like,
                shared=row.visibility == "shared",
            )
        )
        if len(out) == SUMMARY_SECTIONS:
            break
    return out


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
            recent = recent_messages(db, conversation.id)
            history = clean_history([(r.role, r.content, r.outcome, r.request_id) for r in reversed(recent)])
            last_reply = next((r.outcome for r in recent if r.role == "assistant"), None)
        else:
            conversation = Conversation(user_id=user.id, title=question[:TITLE_CHARS])
            db.add(conversation)
            history = []
            last_reply = None
        db.flush()
        user_message_id = uuid.uuid4()
        db.add(
            Message(
                id=user_message_id,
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
            first_name=first_name(user.name),
            user_message_id=user_message_id,
            free_turns=settings.free_turns_per_day,
            after_clarify=last_reply == "clarify",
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
    turn: Turn, db: Session, embedder: Embedder, query: str, document_ids: list[uuid.UUID] | None
) -> tuple[Retrieval, int]:
    """Passages for the question, and how many documents were searched (shown on passages and refusals)."""
    vector = live.query_embedder(db, embedder).embed_query(query)  # the model the stored passages use
    found = retrieve(
        db,
        turn.user,
        query,
        vector,
        min_similarity=get_settings().retrieval_min_similarity,
        min_keyword_similarity=get_settings().retrieval_keyword_min_similarity,
        document_ids=document_ids,
    )
    count = 0
    if document_ids != []:
        count = db.execute(
            select(func.count(Document.id)).where(searchable(turn.user, document_ids))
        ).scalar_one()
    return found, count


def _matches(n: int) -> str:
    return "1 match" if n == 1 else f"{n} matches"


def searching_text(found: Retrieval, document_count: int, only_title: str | None) -> str:
    """The searching step: the model never writes it, so the title and the counts are always true."""
    matches = _matches(len(found.passages))
    if document_count == 1 and only_title is not None:
        return f"Searching your {only_title} label, {matches}"
    if document_count == 0:
        return f"Searching your documents, {matches}"
    return f"Searching {document_count} documents, {matches}"


def reading_steps(passages: list[Passage], focus: str = "") -> list[tuple[str, uuid.UUID, int]]:
    """One line per passage the answer reads first (at most three): where it is, and its passage number."""
    tail = f", {focus}" if focus else ""
    return [
        (f"Reading {step_section(p)}, page {p.page_start}{tail}", p.document_id, n)
        for n, p in enumerate(passages[:READING_STEPS], start=1)
    ]


def weighs(passages: list[Passage]) -> bool:
    """Weighing is real only when the passages read come from two or more different sections."""
    return len({(p.document_id, step_section(p)) for p in passages[:READING_STEPS]}) >= 2


def followup_passages(passages: list[Passage], cited: set[int]) -> list[Passage]:
    """Passages the answer did not cite, minus other chunks of a section it did cite."""
    cited_labels = {
        label.casefold()
        for n, p in enumerate(passages, start=1)
        if n in cited and (label := suggestion_label(p.heading))
    }
    return [
        p
        for n, p in enumerate(passages, start=1)
        if n not in cited and (suggestion_label(p.heading) or "").casefold() not in cited_labels
    ]


def reply_text(kind: str, name: str, document_count: int, has_starters: bool) -> str:
    """The fixed reply to a greeting, a help request or a thank you. No model text is ever used."""
    shown = clean_text(name, NAME_CHARS) or ""  # an account name is not trusted to follow the writing rules
    if kind == "ack":
        return ACK.format(name=f", {shown}" if shown else "")
    if kind == "help":
        text = HELP.format(greeting=f"Hi {shown}, " if shown else "")
    else:
        documents = "documents" if document_count == 0 else _count(document_count, "document")
        text = GREETING.format(name=f" {shown}" if shown else "", documents=documents)
    return text + TRY_THESE if has_starters else text


def _count(n: int, noun: str) -> str:
    return f"1 {noun}" if n == 1 else f"{n} {noun}s"


def clarify_options(scope: DocScope, ranked: tuple[int, ...]) -> list[ScopeDocument]:
    """Up to six documents for "which label do you mean?": the planner's best fits first, then by title.

    Only documents in scope (the person may search them) are offered; with more than six, not all are.
    """
    picked = [scope.documents[n] for n in ranked if n < len(scope.documents)]
    picked += [d for d in scope.documents if d not in picked]
    return picked[:CLARIFY_OPTIONS]


def _stream(
    turn: Turn,
    sessions: Sessions,
    embedder: Embedder,
    answerer: Answerer,
    moderator: moderation.Moderator | None,
) -> Generator[bytes]:
    record: dict[str, Any] = {"outcome": None, "content": "", "citations": [], "extra": {}}
    first_output: float | None = None
    passages_count = 0
    retrieval_ms = 0
    parts: list[str] = []
    live: AnswerStream | None = None
    answer_usage: list[Usage] = []  # at most one: the answer call, whole or partial
    steps: list[dict[str, Any]] = []

    def step(
        kind: str,
        text: str,
        document_id: uuid.UUID | None = None,
        *,
        document_ids: list[uuid.UUID] | None = None,
        passage: int | None = None,
    ) -> bytes:
        """A live progress line. Each new one means the one before is done; done or error ends the last.

        document_id is the document the line names; document_ids, for a line using a planner phrase, are the
        documents whose titles the planner saw (the phrase could name any of them). On reopen the step is
        dropped once any of them is no longer visible. passage is the reading step's passage number.
        """
        stored: dict[str, Any] = {"kind": kind, "text": text}
        if document_id is not None:
            stored["document_id"] = str(document_id)
        if document_ids:
            stored["document_ids"] = [str(d) for d in document_ids]
        event: dict[str, Any] = {"id": len(steps) + 1, "kind": kind, "text": text}
        if passage is not None:
            stored["passage"] = event["passage"] = passage
        steps.append(stored)
        record["extra"]["steps"] = steps
        return _sse("step", event)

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
            "answer_model": answerer.answer_model,
            **totals,
            **record["extra"],
        }
        # Lock and count before the reply row is added: the user row first, as chat and delete take it.
        free = record["outcome"] in FREE_OUTCOMES and turn.user_message_id is not None and free_left(db)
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
        if free:
            # No search and no answer call: the question does not count toward the daily cap. Written in
            # the same transaction as the reply, on this turn's own question row only.
            db.execute(
                update(Message)
                .where(
                    Message.id == turn.user_message_id,
                    Message.conversation_id == turn.conversation_id,
                    Message.role == "user",
                )
                .values(metrics={FREE_KEY: True})
            )
        db.commit()
        # The browser gets steps as {kind, text, passage?}; the document ids stay in the stored metrics.
        shown_steps = [
            {key: item[key] for key in ("kind", "text", "passage") if key in item} for item in steps
        ]
        record["metrics"] = {**metrics, "steps": shown_steps} if "steps" in metrics else metrics
        return message.id

    def free_left(db: Session) -> bool:
        """Whether today's free turns are not used up. The user row lock (the one chat takes before the cap
        count) keeps two answers streaming at once from both taking the last free turn."""
        db.execute(select(User.id).where(User.id == turn.user.id).with_for_update())
        return free_turns_today(db, turn.user.id) < turn.free_turns

    def search(query: str, document_ids: list[uuid.UUID] | None) -> tuple[Retrieval, int]:
        nonlocal retrieval_ms
        started = time.monotonic()
        with sessions() as db:  # closed before any answer call starts
            found, count = _search(turn, db, embedder, query, document_ids)
        retrieval_ms = int((time.monotonic() - started) * 1000)
        record["extra"]["documents_searched"] = count
        return found, count

    def answer_tokens(
        stream: AnswerStream, passages: list[Passage], searched_data: dict[str, int]
    ) -> Generator[bytes]:
        """Stream an answer or a summary and record how it ended: answered, refused or error."""
        nonlocal live, first_output
        live = stream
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
            return
        result = stream.result
        assert result is not None
        answer_usage.append(result.usage)
        record["extra"].update(
            model=result.usage.model,
            prompt_version=result.prompt_version,
            stop_reason=result.stop_reason,
        )
        cut_off = result.stop_reason == "max_tokens" and not result.grounded
        if result.unsafe:
            # It repeated a prompt: never stored or shown as an answer (addresses are stripped, not refused).
            # The stored content is the plain message, not what the model wrote.
            record.update(outcome="error", content=UNSAFE_MESSAGE)
            record["extra"]["error"] = "unsafe_output"
            yield _sse("error", {"code": "unsafe_output", "message": UNSAFE_MESSAGE})
        elif result.stop_reason == "refusal" or not result.text or cut_off:
            # Declined by a safety classifier even after the fallback, nothing usable came back, or cut
            # off at the token cap before any citation (not a refusal: the documents may well cover it):
            # an error, not an answer, whatever partial text was shown.
            log.warning("chat.no_answer", stop_reason=result.stop_reason)
            record.update(outcome="error", content=result.text)
            record["extra"]["error"] = "no_answer"
            yield _sse("error", {"code": "no_answer", "message": FAILED})
        elif not result.grounded:
            # The model wrote that the passages do not cover the question, or wrote something it could
            # not cite. Either way no claim reaches the person without its page: it is shown and stored
            # as a refusal, with the model's own sentence as the card's body.
            body = refusal_card_body(result.text)
            record.update(outcome="refused", content=f"{REFUSAL_TITLE}\n{body}")
            yield _sse(
                "refusal",
                {
                    "title": REFUSAL_TITLE,
                    "body": body,
                    "searched": searched_data,
                    "suggestions": suggestions(passages),
                },
            )
        else:
            record.update(
                outcome="answered",
                content=result.text,
                citations=[vars(c) for c in result.citations],
            )
            record["extra"]["grounded"] = result.grounded
            nearby = followup_passages(passages, {c.number for c in result.citations})
            yield _sse("followups", {"suggestions": suggestions(nearby)})

    def ask(plan: Plan, scope: DocScope, target: ScopeDocument | None) -> Generator[bytes]:
        """A question: search (narrowed to the document the planner named when none were picked), answer."""
        nonlocal first_output, passages_count
        seen = [d.id for d in scope.documents]  # the titles the planner saw, any of which a phrase may name
        looking = plan.phrases.get("looking")
        if looking:
            yield step("looking", f"Looking for {looking}", document_ids=seen)
        else:
            yield step("looking", "Understanding your question")
        narrowed = target is not None and turn.document_ids is None
        document_ids = [target.id] if narrowed and target is not None else turn.document_ids
        yield _sse("stage", {"stage": "searching"})
        found, document_count = search(plan.query, document_ids)
        only = target if narrowed else (scope.documents[0] if scope.count == 1 and scope.documents else None)
        yield step(
            "searching",
            searching_text(found, document_count, only.title if only else None),
            only.id if only and document_count == 1 else None,
        )
        stream = answerer.answer(turn.question, found, document_count, turn.history, turn.first_name)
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
            return
        passages_count = len(found.passages)
        yield _sse(
            "passages",
            {
                "passages": [passage_out(n, p) for n, p in enumerate(found.passages, start=1)],
                "searched": searched(found, document_count),
            },
        )
        focus = plan.phrases.get("focus", "")
        for text, document_id, number in reading_steps(found.passages, focus):
            yield step("reading", text, document_id, document_ids=seen if focus else None, passage=number)
        if weighs(found.passages):
            weighing = plan.phrases.get("weighing")
            if weighing:
                yield step("weighing", f"Weighing {weighing}", document_ids=seen)
            else:
                yield step("weighing", "Weighing what the sections say")
        yield _sse("stage", {"stage": "reading"})
        yield step("writing", "Writing the answer")
        yield from answer_tokens(stream, found.passages, searched(found, document_count))

    def summarize(plan: Plan, scope: DocScope, doc: ScopeDocument) -> Generator[bytes]:
        """A whole document summary from the opening passage of each main section. Counts as one question."""
        nonlocal passages_count, retrieval_ms
        started = time.monotonic()
        with sessions() as db:
            sections = summary_sections(db, turn.user, doc.id)
        retrieval_ms = int((time.monotonic() - started) * 1000)
        if not sections:  # nothing readable: search the request like any question, with no summary step
            yield from ask(plan, scope, doc)
            return
        pages = f", {doc.page_count} pages" if doc.page_count else ""
        yield step("looking", f"Planning a summary of {doc.title}{pages}", doc.id)
        passages_count = len(sections)
        searched_data = {"documents": 1, "keyword": 0, "meaning": 0}
        yield _sse(
            "passages",
            {
                "passages": [passage_out(n, p) for n, p in enumerate(sections, start=1)],
                "searched": searched_data,
            },
        )
        for n, p in enumerate(sections, start=1):
            yield step("reading", f"Reading {step_section(p)}, page {p.page_start}", p.document_id, passage=n)
        yield step("summarizing", "Pulling the key points together")
        yield _sse("stage", {"stage": "reading"})
        yield step("writing", "Writing the summary")
        stream = answerer.summarize(turn.question, sections, turn.history, turn.first_name)
        yield from answer_tokens(stream, sections, searched_data)

    def clarify(scope: DocScope, plan: Plan) -> bytes:
        nonlocal first_output
        first_output = time.monotonic()
        options = [
            {"document_id": str(d.id), "title": d.title, "page_count": d.page_count}
            for d in clarify_options(scope, plan.ranked_documents)
        ]
        record.update(outcome="clarify", content=CLARIFY_TEXT)
        record["extra"]["options"] = options
        return _sse("clarify", {"text": CLARIFY_TEXT, "options": options})

    def timed_check() -> moderation.Verdict:
        """Moderation, timed inside the worker thread so the planner running alongside is not counted."""
        started = time.monotonic()
        try:
            return moderation.check(moderator, turn.question)
        finally:
            record["extra"]["safety_ms"] = int((time.monotonic() - started) * 1000)

    saved = False
    try:
        # The conversation id comes first, so a new chat is never lost even if the stream fails.
        yield _sse("stage", {"stage": "checking", "conversation_id": str(turn.conversation_id)})
        with ThreadPoolExecutor(max_workers=1) as pool:
            safety = pool.submit(timed_check)
            try:
                with sessions() as db:
                    scope = load_scope(db, turn)
                plan, plan_usage = answerer.plan_turn(
                    turn.history, turn.question, [d.title for d in scope.documents]
                )
            except Exception:
                safety.cancel()
                raise
            # The question, the recent history and the document titles reach the planner (Sonnet) in
            # parallel with moderation, so a question moderation later flags has still been read by the
            # planner. Nothing the planner wrote and no document title reaches the browser before the
            # verdict, and nothing it wrote is used at all on a flagged turn except the search query that
            # finds sections for the decline card.
            verdict = safety.result()
        if plan_usage is not None:
            turn.usages.append(plan_usage)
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
            yield _sse("stage", {"stage": "searching"})
            found, _ = search(plan.query, turn.document_ids)  # only to offer sections on the card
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
            record["extra"]["kind"] = plan.kind
            index = plan.target_document
            target = scope.documents[index] if index is not None and index < len(scope.documents) else None
            # Never two clarify cards in a row: after one, an unclear answer is searched across documents.
            may_clarify = scope.count > 1 and not turn.after_clarify
            if plan.kind in REPLY_KINDS:
                first_output = time.monotonic()
                offered = starters(scope.documents) if plan.kind != "ack" else []
                text = reply_text(plan.kind, turn.first_name, scope.count, bool(offered))
                record.update(outcome="reply", content=text)
                yield _sse("reply", {"kind": plan.kind, "text": text, "suggestions": offered})
            elif plan.kind == "summary":
                doc = target or (scope.documents[0] if scope.count == 1 and scope.documents else None)
                if doc is not None:
                    yield from summarize(plan, scope, doc)
                elif may_clarify:
                    yield clarify(scope, plan)
                else:
                    yield from ask(plan, scope, None)
            elif plan.needs_document and target is None and may_clarify:
                yield clarify(scope, plan)
            else:
                yield from ask(plan, scope, target)
        with sessions() as db:
            message_id = save(db)
        saved = True
        yield _sse(
            "done",
            {
                "conversation_id": str(turn.conversation_id),
                "message_id": str(message_id),
                "outcome": record["outcome"],
                # The answer as stored: uncited lines the stream showed are gone (answer/ground.py), so
                # the browser replaces the streamed text with this one.
                "text": record["content"] if record["outcome"] == "answered" else None,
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
