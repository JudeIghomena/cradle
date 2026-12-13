"""Netops library: every document, shared labels and people's uploads, plus adding a shared label from
DailyMed by set id (one, or up to 50 at once), renaming and reprocessing a shared label.

People's documents are read only here: admins see the title, owner and counts, and the write routes
(reprocess, delete) answer 404 for them as for an unknown id.
"""

import unicodedata
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import ColumnElement, distinct, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from cradle import audit
from cradle.admin import router
from cradle.admin.common import PersonRef, initials, reads_allowed
from cradle.auth.avatars import url_for_viewer
from cradle.auth.deps import admin_write_allowed, require_admin
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db
from cradle.core.logging import in_request_context, log
from cradle.documents.dailymed import (
    DailyMedClient,
    DailyMedError,
    LabelInfo,
    get_dailymed,
    normalise_set_id,
)
from cradle.documents.files import CheckedFile, FileRefused, check_file
from cradle.documents.routes import NOT_FOUND, _store_document, _upload_allowed
from cradle.ingest.pipeline import Ingestor, get_ingestor, is_stale
from cradle.models import Chunk, Document, Message, User
from cradle.storage import ObjectStore, get_store, new_key

PERIOD_DAYS = 14
DAILYMED = "dailymed"
ALREADY_SHARED = "This label is already in the shared library."
STILL_READING = "This label is still being read. Wait for it to finish, then try again."
NOT_A_PDF = "DailyMed did not send a PDF for this label, so nothing was added."
TITLE_RULE = "Enter a title of 1 to 200 characters."
TOO_MANY_BULK = "You can add several labels once every 10 minutes. Try again later."
NOT_SAVED = "The file could not be saved. Reprocess to try again."
IMPORT_FAILED = "This label could not be added. Reprocess to try again."
BULK_MAX = 50
TITLE_CHARS = 200
Filter = Literal["all", "shared", "people", "failed"]


class LibrarySummary(BaseModel):
    shared: int
    people: int
    people_this_period: int  # people's documents added in the last 14 days
    passages: int
    storage_bytes: int
    storage_cap_bytes: int


class LibraryCounts(BaseModel):
    all: int
    shared: int
    people: int
    failed: int


class LibraryRow(BaseModel):
    id: uuid.UUID
    title: str
    source: str  # "DailyMed, set 4a0166c7" or "Upload, 3.1 MB"
    owner: PersonRef | None  # null for a shared label
    visibility: Literal["private", "shared"]
    pages: int | None
    passages: int
    cited_14d: int
    status: str  # queued (a bulk import has not reached it yet), uploaded, processing, ready or failed
    error: str | None
    added: datetime


class LibraryPage(BaseModel):
    summary: LibrarySummary
    counts: LibraryCounts  # per filter, after the search
    total: int
    limit: int
    offset: int
    rows: list[LibraryRow]


def size_text(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    return f"{max(1, round(size / 1024))} KB"


def source_text(doc: Document) -> str:
    if doc.source_kind == DAILYMED and doc.source_ref:
        return f"DailyMed, set {doc.source_ref[:8]}"
    return f"Upload, {size_text(doc.size_bytes)}"


def _matches(q: str) -> ColumnElement[bool]:
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    match: ColumnElement[bool] = or_(
        Document.title.ilike(pattern, escape="\\"),
        Document.filename.ilike(pattern, escape="\\"),
        User.name.ilike(pattern, escape="\\"),
        User.email.ilike(pattern, escape="\\"),
    )
    return match


def _filter(name: Filter) -> ColumnElement[bool] | None:
    if name == "shared":
        return Document.visibility == "shared"
    if name == "people":
        return Document.visibility == "private"
    if name == "failed":
        return Document.status == "failed"
    return None


def cited_since(db: Session, document_ids: list[uuid.UUID], since: datetime) -> dict[uuid.UUID, int]:
    """Answers since a time citing each document, across everyone, in one grouped query (counts only)."""
    if not document_ids:
        return {}
    element = func.jsonb_array_elements(Message.citations, type_=JSONB)
    cited = (
        select(Message.id.label("message_id"), element["document_id"].astext.label("document_id"))
        .where(
            Message.role == "assistant",
            Message.created_at >= since,
            func.jsonb_typeof(Message.citations) == "array",
        )
        .subquery()
    )
    wanted = {str(d): d for d in document_ids}
    rows = db.execute(
        select(cited.c.document_id, func.count(distinct(cited.c.message_id)))
        .where(cited.c.document_id.in_(list(wanted)))
        .group_by(cited.c.document_id)
        .limit(len(wanted))
    ).all()
    return {wanted[document_id]: int(count) for document_id, count in rows}


def _passages(db: Session, document_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not document_ids:
        return {}
    rows = db.execute(
        select(Chunk.document_id, func.count(Chunk.id))
        .where(Chunk.document_id.in_(document_ids))
        .group_by(Chunk.document_id)
        .limit(len(document_ids))
    ).all()
    return {document_id: int(n) for document_id, n in rows}


def _owner(doc: Document, owner: User) -> PersonRef | None:
    if doc.visibility == "shared":
        return None
    return PersonRef(
        id=owner.id,
        name=owner.name,
        email=owner.email,
        initials=initials(owner.name, owner.email),
        avatar_url=url_for_viewer(owner.id, owner.avatar_key, owner.avatar_updated_at, "/api/admin/avatars"),
    )


def library_row(db: Session, doc: Document, owner: User | None = None) -> LibraryRow:
    owner = owner or db.get(User, doc.owner_id)
    assert owner is not None
    since = datetime.now(UTC) - timedelta(days=PERIOD_DAYS)
    return _row(doc, owner, _passages(db, [doc.id]), cited_since(db, [doc.id], since))


def _row(
    doc: Document, owner: User, passages: dict[uuid.UUID, int], cited: dict[uuid.UUID, int]
) -> LibraryRow:
    return LibraryRow(
        id=doc.id,
        title=doc.title,
        source=source_text(doc),
        owner=_owner(doc, owner),
        visibility="shared" if doc.visibility == "shared" else "private",
        pages=doc.page_count,
        passages=passages.get(doc.id, 0),
        cited_14d=cited.get(doc.id, 0),
        status=doc.status,
        error=doc.error,
        added=doc.created_at,
    )


@router.get("/library")
def library(
    request: Request,
    filter: Filter = "all",
    q: str = Query("", max_length=100),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, le=100_000),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> LibraryPage:
    reads_allowed(request, admin)
    since = datetime.now(UTC) - timedelta(days=PERIOD_DAYS)
    shared, people, people_recent, storage = db.execute(
        select(
            func.count(Document.id).filter(Document.visibility == "shared"),
            func.count(Document.id).filter(Document.visibility == "private"),
            func.count(Document.id).filter(Document.visibility == "private", Document.created_at >= since),
            func.coalesce(func.sum(Document.size_bytes), 0),
        )
    ).one()
    passages = db.execute(select(func.count(Chunk.id))).scalar_one()

    search: ColumnElement[bool] = _matches(q.strip()) if q.strip() else Document.id.is_not(None)
    base = select(Document.id).join(User, User.id == Document.owner_id).where(search).subquery()
    all_n, shared_n, people_n, failed_n = db.execute(
        select(
            func.count(Document.id),
            func.count(Document.id).filter(Document.visibility == "shared"),
            func.count(Document.id).filter(Document.visibility == "private"),
            func.count(Document.id).filter(Document.status == "failed"),
        ).where(Document.id.in_(select(base.c.id)))
    ).one()
    counts = LibraryCounts(all=all_n, shared=shared_n, people=people_n, failed=failed_n)

    query = select(Document, User).join(User, User.id == Document.owner_id).where(search)
    chosen = _filter(filter)
    if chosen is not None:
        query = query.where(chosen)
    found = db.execute(
        query.order_by(Document.created_at.desc(), Document.id).limit(limit).offset(offset)
    ).all()
    ids = [doc.id for doc, _ in found]
    passage_counts = _passages(db, ids)
    cited = cited_since(db, ids, since)
    return LibraryPage(
        summary=LibrarySummary(
            shared=shared,
            people=people,
            people_this_period=people_recent,
            passages=passages,
            storage_bytes=int(storage),
            storage_cap_bytes=settings.storage_cap_gb * 1024**3,
        ),
        counts=counts,
        total=getattr(counts, filter),
        limit=limit,
        offset=offset,
        rows=[_row(doc, owner, passage_counts, cited) for doc, owner in found],
    )


# DailyMed import


class DailyMedImport(BaseModel):
    set_id: str = Field(min_length=1, max_length=100)


def _already_shared(db: Session, set_id: str) -> bool:
    found = db.execute(
        select(Document.id)
        .where(
            Document.visibility == "shared",
            Document.source_kind == DAILYMED,
            Document.source_ref == set_id,
        )
        .limit(1)
    ).first()
    return found is not None


def _dailymed_error(request: Request, exc: DailyMedError) -> JSONResponse:
    """DailyMed's own failures answer 502 with the plain message (the app's handler would replace any 5xx
    message with "Server error"); the message never carries anything DailyMed sent."""
    return JSONResponse(
        {"error": exc.message, "request_id": request.state.request_id}, status_code=exc.status
    )


class LabelFetchFailed(Exception):
    """A plain message safe to show. upstream: DailyMed itself failed (the single import answers with its
    own status, 404, 413 or 502), otherwise the file was refused (422)."""

    def __init__(self, status: int, message: str, *, upstream: bool):
        super().__init__(message)
        self.status = status
        self.message = message
        self.upstream = upstream


def fetch_label(
    dailymed: DailyMedClient, set_id: str, settings: Settings
) -> tuple[LabelInfo, bytes, CheckedFile]:
    """The one DailyMed import path, for a single label and for each label of a bulk import: the fixed
    host, no redirects, the size cap as the body streams, the metadata check and the PDF check."""
    try:
        info = dailymed.metadata(set_id)
        data = dailymed.label_pdf(set_id, settings.upload_max_bytes)
    except DailyMedError as exc:
        log.warning("dailymed.failed", status=exc.status)
        raise LabelFetchFailed(exc.status, exc.message, upstream=True) from exc
    filename = f"{set_id}.pdf"  # a .pdf name: check_file refuses any bytes that are not a real PDF
    try:
        checked = check_file(data, filename, max_pages=settings.upload_max_pages)
    except FileRefused as exc:
        raise LabelFetchFailed(422, str(exc), upstream=False) from exc
    if checked.mime_type != "application/pdf":
        raise LabelFetchFailed(422, NOT_A_PDF, upstream=False)
    return info, data, checked


def shared_upload_details(filename: str, title: str, set_id: str, version: str) -> dict[str, str]:
    return {"filename": filename, "title": title, "source": DAILYMED, "set_id": set_id, "version": version}


@router.post("/documents/dailymed", status_code=201, response_model=LibraryRow)
def import_dailymed(
    body: DailyMedImport,
    request: Request,
    background: BackgroundTasks,
    admin: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
    store: ObjectStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    ingestor: Ingestor = Depends(get_ingestor),
    dailymed: DailyMedClient = Depends(get_dailymed),
) -> LibraryRow | JSONResponse:
    """Fetch a label's PDF from DailyMed by set id and add it as a shared label, ingested as usual."""
    _upload_allowed(request, admin)
    try:
        set_id = normalise_set_id(body.set_id)
    except DailyMedError as exc:
        raise HTTPException(exc.status, exc.message) from exc
    if _already_shared(db, set_id):
        raise HTTPException(409, ALREADY_SHARED)
    db.commit()  # no transaction or connection held while DailyMed answers
    try:
        info, data, checked = fetch_label(dailymed, set_id, settings)
    except LabelFetchFailed as exc:
        if exc.upstream:
            return _dailymed_error(request, DailyMedError(exc.status, exc.message))
        raise HTTPException(422, exc.message) from exc
    try:
        doc = _store_document(
            data,
            (f"{set_id}.pdf", checked),
            admin,
            "shared",
            db,
            store,
            title=info.title,
            source=(DAILYMED, set_id, info.version),
        )
    except IntegrityError as exc:  # imported by someone else while this one was fetching
        raise HTTPException(409, ALREADY_SHARED) from exc
    background.add_task(in_request_context(ingestor.run), doc.id)  # runs after the response is sent
    return library_row(db, doc, admin)


# Bulk DailyMed import

SetId = Annotated[str, StringConstraints(max_length=100)]
SkipReason = Literal["invalid", "duplicate", "already shared"]


class BulkImport(BaseModel):
    set_ids: list[SetId] = Field(min_length=1, max_length=BULK_MAX)


class Skipped(BaseModel):
    set_id: str
    reason: SkipReason


class BulkAccepted(BaseModel):
    accepted: list[str]
    skipped: list[Skipped]


def placeholder_title(set_id: str) -> str:
    return f"DailyMed set {set_id[:8]}"


@dataclass
class BulkImporter:
    """Imports queued labels one at a time with the single import's code, then ingests each. A failure
    marks that row failed with a plain message and moves on. Runs as one background task per request."""

    ingestor: Ingestor
    dailymed: DailyMedClient
    settings: Settings

    def run(self, document_ids: Sequence[uuid.UUID]) -> None:
        for document_id in document_ids:
            try:
                if self._import(document_id):
                    self.ingestor.run(document_id)
            except Exception:
                log.exception("bulk_import.crashed", document_id=str(document_id))
                self._fail(document_id, IMPORT_FAILED)

    def _import(self, document_id: uuid.UUID) -> bool:
        with self.ingestor.sessions() as db:
            doc = db.get(Document, document_id)
            if doc is None or doc.status != "queued" or not doc.source_ref:  # deleted meanwhile
                return False
            set_id = doc.source_ref
            db.commit()  # no transaction held while DailyMed answers
        try:
            info, data, checked = fetch_label(self.dailymed, set_id, self.settings)
        except LabelFetchFailed as exc:
            self._fail(document_id, exc.message)
            return False
        key = new_key()
        try:
            self.ingestor.store.put(key, data, checked.mime_type)
        except Exception:
            log.exception("bulk_import.store_failed", document_id=str(document_id))
            self._fail(document_id, NOT_SAVED)
            return False
        try:
            with self.ingestor.sessions() as db:
                doc = db.execute(
                    select(Document).where(Document.id == document_id).with_for_update()
                ).scalar_one_or_none()
                if doc is None or doc.status != "queued":
                    db.rollback()
                    self.ingestor.store.delete(key)
                    return False
                filename = f"{set_id}.pdf"
                if doc.title == placeholder_title(set_id):  # an admin may have renamed it while queued
                    doc.title = info.title
                doc.filename, doc.r2_key = filename, key
                doc.mime_type, doc.size_bytes, doc.page_count = (
                    checked.mime_type,
                    len(data),
                    checked.page_count,
                )
                doc.source_version, doc.status, doc.error = info.version, "uploaded", None
                doc.processing_started_at = datetime.now(UTC)
                audit.record(
                    db,
                    "document.shared_upload",
                    actor_id=doc.owner_id,
                    target_type="document",
                    target_id=str(doc.id),
                    details=shared_upload_details(filename, doc.title, set_id, info.version),
                )
                db.commit()
        except Exception:
            self.ingestor.store.delete(key)  # no orphaned file when the row could not be written
            raise
        log.info("bulk_import.fetched", document_id=str(document_id), size=len(data))
        return True

    def _fail(self, document_id: uuid.UUID, message: str) -> None:
        with self.ingestor.sessions() as db:
            db.rollback()
            doc = db.get(Document, document_id)
            if doc is not None and doc.status in ("queued", "uploaded"):
                doc.status, doc.error = "failed", message
                db.commit()
        log.warning("bulk_import.failed", document_id=str(document_id))


def get_bulk_importer(
    ingestor: Ingestor = Depends(get_ingestor),
    dailymed: DailyMedClient = Depends(get_dailymed),
    settings: Settings = Depends(get_settings),
) -> BulkImporter:
    return BulkImporter(ingestor=ingestor, dailymed=dailymed, settings=settings)


@router.post("/documents/dailymed/bulk", status_code=202)
def import_dailymed_bulk(
    body: BulkImport,
    request: Request,
    background: BackgroundTasks,
    admin: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
    importer: BulkImporter = Depends(get_bulk_importer),
) -> BulkAccepted:
    """Queue up to 50 labels by set id. Each accepted id is a library row at once (status queued); one
    background worker then imports them one at a time. Its own allowance: one request per 10 minutes."""
    skipped: list[Skipped] = []
    wanted: list[str] = []
    for raw in body.set_ids:
        try:
            set_id = normalise_set_id(raw)
        except DailyMedError:
            skipped.append(Skipped(set_id=raw.strip()[:100], reason="invalid"))
            continue
        if set_id in wanted:
            skipped.append(Skipped(set_id=set_id, reason="duplicate"))
        else:
            wanted.append(set_id)
    shared = set(
        db.execute(
            select(Document.source_ref)
            .where(
                Document.visibility == "shared",
                Document.source_kind == DAILYMED,
                Document.source_ref.in_(wanted),
            )
            .limit(BULK_MAX)
        ).scalars()
    )
    fresh = [set_id for set_id in wanted if set_id not in shared]
    # The allowance is spent only by a request that queues something.
    if fresh and not request.app.state.bulk_import_throttle.allow(str(admin.id)):
        raise HTTPException(429, TOO_MANY_BULK)
    added: dict[str, uuid.UUID] = {}
    if fresh:
        rows = db.execute(
            insert(Document)
            .values(
                [
                    {
                        "id": uuid.uuid4(),
                        "owner_id": admin.id,
                        "visibility": "shared",
                        "title": placeholder_title(set_id),
                        "filename": f"{set_id}.pdf",
                        "r2_key": new_key(),  # nothing is stored under it until the import reaches the row
                        "mime_type": "application/pdf",
                        "size_bytes": 0,
                        "status": "queued",
                        "source_kind": DAILYMED,
                        "source_ref": set_id,
                    }
                    for set_id in fresh
                ]
            )
            .on_conflict_do_nothing()  # shared by someone else since the check above
            .returning(Document.id, Document.source_ref)
        ).all()
        added = {row.source_ref: row.id for row in rows}
    accepted = [set_id for set_id in fresh if set_id in added]
    skipped += [Skipped(set_id=set_id, reason="already shared") for set_id in wanted if set_id not in added]
    audit.record(
        db,
        "document.bulk_import",
        actor_id=admin.id,
        details={"count": len(accepted), "skipped": len(skipped)},
    )
    db.commit()
    if accepted:
        background.add_task(in_request_context(importer.run), [added[set_id] for set_id in accepted])
    return BulkAccepted(accepted=accepted, skipped=skipped)


# Rename


class Rename(BaseModel):
    title: str = Field(max_length=1000)  # checked by clean_title, so the message can say what is wrong


def clean_title(raw: str) -> str:
    """Trimmed, 1 to 200 characters, no control or format characters (a title shows everywhere)."""
    title = raw.strip()
    if not 1 <= len(title) <= TITLE_CHARS or any(unicodedata.category(ch)[0] == "C" for ch in title):
        raise HTTPException(422, TITLE_RULE)
    return title


@router.patch("/documents/{document_id}")
def rename(
    document_id: uuid.UUID,
    body: Rename,
    admin: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
) -> LibraryRow:
    """Rename a shared label. People's documents answer 404, as an unknown id does. The DailyMed source
    line is unchanged."""
    title = clean_title(body.title)
    doc = _shared(db, document_id)
    before = doc.title
    doc.title = title
    audit.record(
        db,
        "document.rename",
        actor_id=admin.id,
        target_type="document",
        target_id=str(doc.id),
        details={"from": before, "to": title},
    )
    db.commit()
    return library_row(db, doc)


# Reprocess


def _shared(db: Session, document_id: uuid.UUID) -> Document:
    """A shared label, locked for the change. People's documents answer 404, as an unknown id does."""
    doc = db.execute(
        select(Document).where(Document.id == document_id, Document.visibility == "shared").with_for_update()
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(404, NOT_FOUND)
    return doc


@router.post("/documents/{document_id}/reprocess")
def reprocess(
    document_id: uuid.UUID,
    background: BackgroundTasks,
    admin: User = Depends(admin_write_allowed),
    db: Session = Depends(get_db),
    ingestor: Ingestor = Depends(get_ingestor),
    importer: BulkImporter = Depends(get_bulk_importer),
) -> LibraryRow:
    """Read a shared label again from its stored file (new passages replace the old ones). A bulk imported
    label DailyMed never sent (a failure or a restart before its turn) is fetched again by its set id."""
    doc = _shared(db, document_id)
    now = datetime.now(UTC)
    # A label a restart left mid reading is stale (ingest/pipeline.py) and can be read again.
    if doc.status in ("queued", "uploaded", "processing") and not is_stale(doc, now):
        raise HTTPException(409, STILL_READING)
    never_fetched = doc.source_kind == DAILYMED and doc.size_bytes == 0 and bool(doc.source_ref)
    before = doc.status
    # Reading counts as started now, so the label is not stale again until STALE_AFTER passes.
    doc.status, doc.error, doc.processing_started_at = "queued" if never_fetched else "uploaded", None, now
    audit.record(
        db,
        "document.reprocess",
        actor_id=admin.id,
        target_type="document",
        target_id=str(doc.id),
        details={"title": doc.title, "from": before},
    )
    db.commit()
    if never_fetched:
        background.add_task(in_request_context(importer.run), [doc.id])
    else:
        background.add_task(in_request_context(ingestor.run), doc.id)
    return library_row(db, doc)
