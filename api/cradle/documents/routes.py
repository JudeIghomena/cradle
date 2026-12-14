"""Documents: upload, list, read and delete, and the library of shared labels.

Users add private documents on the app host. Admins add shared labels on the admin host; those form a
catalogue, and a user puts a label into their own library with POST /api/library/{id}. Every query
carries the visibility rule in SQL (documents/access.py: own documents, or shared ones in the caller's
library), so another user's document is indistinguishable from one that does not exist: both are 404.
These routes are for user accounts only; admins get 404, as on POST /api/chat.
"""

import math
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from pydantic import BaseModel
from sqlalchemy import CursorResult, and_, delete, distinct, exists, func, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from cradle import audit
from cradle.admin import router as admin_router
from cradle.auth.deps import current_user, require_admin
from cradle.chat.routes import suggestion_label
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db
from cradle.core.logging import in_request_context, log
from cradle.documents.access import addable, catalogue_for, in_library, visible_to
from cradle.documents.files import CheckedFile, FileRefused, check_file, clean_filename, title_from
from cradle.ingest.pipeline import Ingestor, get_ingestor
from cradle.models import Chunk, Conversation, Document, LibraryEntry, Message, User
from cradle.storage import ObjectStore, get_store, new_key

router = APIRouter(prefix="/api/documents")
library_router = APIRouter(prefix="/api/library")

LIST_LIMIT = 200
SECTIONS_LIMIT = 200
CATALOGUE_LIMIT = 50
CATALOGUE_DEFAULT = 24
NOT_FOUND = "Document not found."
TOO_MANY_UPLOADS = "Too many uploads in an hour. Try again later."
TOO_MANY_ADDS = "Too many documents added in an hour. Try again later."
TOO_MANY_LISTS = "Too many requests. Wait a minute and try again."
TOO_MANY_READS = "Too many requests. Wait a minute and try again."


def reads_allowed(request: Request, user: User) -> None:
    """The shared per person read allowance, checked before any lookup so ids cannot be probed past it."""
    if not request.app.state.reads_throttle.allow(str(user.id)):
        raise HTTPException(429, TOO_MANY_READS)


DOCUMENT_LIMIT = "You can keep up to {limit} documents. Delete one to add another."
LIBRARY_LIMIT = "You can add up to {limit} public labels. Remove one to add another."


class ProgressOut(BaseModel):
    """While a document is uploaded or processing. seconds_left is null until one batch is embedded;
    page_count is null for text and Markdown files."""

    pages_done: int
    page_count: int | None
    seconds_left: int | None


class SectionOut(BaseModel):
    label: str
    page: int


class DocumentOut(BaseModel):
    id: uuid.UUID
    title: str
    filename: str
    mime_type: str
    size_bytes: int
    page_count: int | None
    status: str
    error: str | None
    visibility: str
    mine: bool
    created_at: datetime
    kind: Literal["label", "upload"]
    section_count: int | None
    times_cited: int
    progress: ProgressOut | None


class DocumentDetailOut(DocumentOut):
    sections: list[SectionOut] | None


class CatalogueItem(BaseModel):
    id: uuid.UUID
    title: str
    page_count: int | None


def progress_of(doc: Document, now: datetime | None = None) -> ProgressOut | None:
    """Reading progress: elapsed time over the fraction of pages done gives the time still to go."""
    if doc.status not in ("uploaded", "processing"):
        return None
    done = doc.pages_done or 0
    seconds_left = None
    if doc.status == "processing" and done > 0 and doc.page_count and doc.processing_started_at is not None:
        elapsed = max(((now or datetime.now(UTC)) - doc.processing_started_at).total_seconds(), 0.0)
        seconds_left = math.ceil(elapsed / done * max(doc.page_count - done, 0))
    return ProgressOut(pages_done=done, page_count=doc.page_count, seconds_left=seconds_left)


def times_cited(db: Session, user: User, document_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """How many of the caller's own assistant messages cite each document, in one grouped query.

    Stored citations are JSON, so their document ids are compared as text: a malformed one simply
    matches nothing.
    """
    if not document_ids:
        return {}
    element = func.jsonb_array_elements(Message.citations, type_=JSONB)
    cited = (
        select(Message.id.label("message_id"), element["document_id"].astext.label("document_id"))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            Conversation.user_id == user.id,
            Message.role == "assistant",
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
    return {wanted[document_id]: count for document_id, count in rows}


def _out(doc: Document, user: User, cited: int = 0) -> DocumentOut:
    return DocumentOut(
        id=doc.id,
        title=doc.title,
        filename=doc.filename,
        mime_type=doc.mime_type,
        size_bytes=doc.size_bytes,
        page_count=doc.page_count,
        status=doc.status,
        error=doc.error,
        visibility=doc.visibility,
        mine=doc.owner_id == user.id,
        created_at=doc.created_at,
        kind="label" if doc.visibility == "shared" else "upload",
        section_count=doc.section_count if doc.status == "ready" else None,
        times_cited=cited,
        progress=progress_of(doc),
    )


def _sections(db: Session, doc: Document) -> list[SectionOut] | None:
    """The document's headed sections, subsections included, in page order, each with its first page."""
    if doc.status != "ready":
        return None
    first_page = func.min(Chunk.page_start)
    rows = db.execute(
        select(Chunk.section, Chunk.heading, first_page)
        .where(Chunk.document_id == doc.id, Chunk.heading.is_not(None))
        .group_by(Chunk.section, Chunk.heading)
        .order_by(first_page, func.min(Chunk.ordinal))
        .limit(SECTIONS_LIMIT)
    ).all()
    out: list[SectionOut] = []
    for section, heading, page in rows:
        name = suggestion_label(heading) or heading  # sentence case, as in the mockup: "2.1 Adult dosage"
        out.append(SectionOut(label=f"{section} {name}" if section else name, page=page))
    return out


def _users_only(user: User) -> None:
    if user.kind != "user":  # documents and the library are for user accounts; admins never reach them
        raise HTTPException(404, "Not found")


def _read_capped(upload: UploadFile, limit: int) -> bytes:
    data = upload.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"The file is larger than {limit // (1024 * 1024)} MB.")
    return data


def _check_upload(data: bytes, raw_name: str | None, settings: Settings) -> tuple[str, CheckedFile]:
    """Name and byte checks, including PDF parsing; done before any lock is taken."""
    filename = clean_filename(raw_name)
    try:
        return filename, check_file(data, filename, max_pages=settings.upload_max_pages)
    except FileRefused as exc:
        raise HTTPException(422, str(exc)) from exc


def _store_document(
    data: bytes,
    upload: tuple[str, CheckedFile],
    owner: User,
    visibility: str,
    db: Session,
    store: ObjectStore,
    *,
    title: str | None = None,
    source: tuple[str, str, str] | None = None,
) -> Document:
    """source: (kind, ref, version) of a shared label fetched from elsewhere, such as a DailyMed set id.
    A second shared document with the same source fails the unique index and raises IntegrityError."""
    filename, checked = upload
    key = new_key()
    try:
        store.put(key, data, checked.mime_type)
    except Exception as exc:
        log.exception("document.store_failed")
        raise HTTPException(502, "The file could not be saved. Try again.") from exc

    doc = Document(
        owner_id=owner.id,
        visibility=visibility,
        title=title or title_from(filename),
        filename=filename,
        r2_key=key,
        mime_type=checked.mime_type,
        size_bytes=len(data),
        page_count=checked.page_count,
        status="uploaded",
        source_kind=source[0] if source else None,
        source_ref=source[1] if source else None,
        source_version=source[2] if source else None,
    )
    try:
        db.add(doc)
        db.flush()
        if visibility == "shared":
            audit.record(
                db,
                "document.shared_upload",
                actor_id=owner.id,
                target_type="document",
                target_id=str(doc.id),
                details={"filename": filename, "title": doc.title}
                | ({"source": source[0], "set_id": source[1], "version": source[2]} if source else {}),
            )
        db.commit()
    except Exception:
        db.rollback()
        store.delete(key)  # no orphaned file when the row could not be written
        raise
    log.info("document.uploaded", document_id=str(doc.id), visibility=visibility, size=len(data))
    return doc


def _upload_allowed(request: Request, owner: User) -> None:
    if not request.app.state.upload_throttle.allow(str(owner.id)):
        raise HTTPException(429, TOO_MANY_UPLOADS)


# Upload routes are plain functions, so FastAPI runs them in its thread pool: PDF parsing, the R2 write and
# the database work never block the event loop that every other request shares.
@router.post("", status_code=201)
def upload_document(
    request: Request,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    store: ObjectStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    ingestor: Ingestor = Depends(get_ingestor),
) -> DocumentOut:
    _users_only(user)
    _upload_allowed(request, user)
    # Read and check the file (PDF parsing included) before locking. Only the count, the file write and
    # the row insert run under the lock, so a slow upload barely holds up the same person's chat.
    data = _read_capped(file, settings.upload_max_bytes)
    upload = _check_upload(data, file.filename, settings)
    # The user row lock chat and library adds take, held until the document row commits: parallel uploads
    # count and insert one at a time, so documents_per_user holds.
    db.execute(select(User.id).where(User.id == user.id).with_for_update())
    kept = db.execute(
        select(func.count(Document.id)).where(Document.owner_id == user.id, Document.visibility == "private")
    ).scalar_one()
    if kept >= settings.documents_per_user:
        raise HTTPException(409, DOCUMENT_LIMIT.format(limit=settings.documents_per_user))
    doc = _store_document(data, upload, user, "private", db, store)
    background.add_task(in_request_context(ingestor.run), doc.id)  # runs after the response is sent
    return _out(doc, user)


@router.get("")
def list_documents(
    request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[DocumentOut]:
    _users_only(user)
    if not request.app.state.documents_list_throttle.allow(str(user.id)):
        raise HTTPException(429, TOO_MANY_LISTS)
    docs = list(
        db.execute(
            select(Document).where(visible_to(user)).order_by(Document.created_at.desc()).limit(LIST_LIMIT)
        ).scalars()
    )
    cited = times_cited(db, user, [doc.id for doc in docs])
    return [_out(doc, user, cited.get(doc.id, 0)) for doc in docs]


def _visible(db: Session, user: User, document_id: uuid.UUID) -> Document:
    doc = db.execute(
        select(Document).where(Document.id == document_id, visible_to(user))
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(404, NOT_FOUND)
    return doc


def _detail(db: Session, user: User, doc: Document) -> DocumentDetailOut:
    row = _out(doc, user, times_cited(db, user, [doc.id]).get(doc.id, 0))
    return DocumentDetailOut(**row.model_dump(), sections=_sections(db, doc))


@router.get("/{document_id}")
def get_document(
    document_id: uuid.UUID,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> DocumentDetailOut:
    _users_only(user)
    reads_allowed(request, user)
    return _detail(db, user, _visible(db, user, document_id))


def _delete(doc: Document, db: Session, store: ObjectStore) -> None:
    key = doc.r2_key
    db.delete(doc)  # chunks go with it (ON DELETE CASCADE)
    db.commit()
    try:
        store.delete(key)
    except Exception:
        # The row is gone, so nothing can reach the file; log it for clean up rather than fail the user.
        log.exception("document.file_delete_failed", r2_key=key)


@router.delete("/{document_id}", status_code=204)
def delete_document(
    document_id: uuid.UUID,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    store: ObjectStore = Depends(get_store),
) -> None:
    """The owner's own private document and its file; or, for a shared label in the caller's library,
    only the caller's library entry (the label itself is managed on the admin host)."""
    _users_only(user)
    doc = db.execute(
        select(Document).where(
            Document.id == document_id, Document.owner_id == user.id, Document.visibility == "private"
        )
    ).scalar_one_or_none()
    if doc is not None:
        _delete(doc, db, store)
        return
    listed = db.execute(select(Document.id).where(Document.id == document_id, in_library(user))).scalar()
    if listed is None:
        raise HTTPException(404, NOT_FOUND)
    db.execute(
        delete(LibraryEntry).where(LibraryEntry.user_id == user.id, LibraryEntry.document_id == listed)
    )
    db.commit()


# The catalogue of shared labels and adding one to the caller's library.


class CataloguePage(BaseModel):
    rows: list[CatalogueItem]
    total: int  # labels matching the search, for "Show more"


@library_router.get("/catalogue")
def catalogue(
    request: Request,
    q: str = Query("", max_length=100),
    limit: int = Query(CATALOGUE_DEFAULT, ge=1, le=CATALOGUE_LIMIT),
    offset: int = Query(0, ge=0, le=100_000),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> CataloguePage:
    """Shared, ready labels not yet in the caller's library, by title, optionally matching a search."""
    _users_only(user)
    reads_allowed(request, user)
    where = catalogue_for(user)
    if q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where = and_(where, Document.title.ilike(f"%{escaped}%", escape="\\"))
    total = db.execute(select(func.count(Document.id)).where(where)).scalar_one()
    rows = db.execute(
        select(Document.id, Document.title, Document.page_count)
        .where(where)
        .order_by(Document.title, Document.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return CataloguePage(
        rows=[CatalogueItem(id=row.id, title=row.title, page_count=row.page_count) for row in rows],
        total=total,
    )


@library_router.post("/{document_id}", status_code=201)
def add_to_library(
    document_id: uuid.UUID,
    request: Request,
    response: Response,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DocumentOut:
    """201 when added, 200 when it was already there. A private, unready or missing document is 404."""
    _users_only(user)
    # Its own allowance, checked before the lookup so ids cannot be probed past it.
    if not request.app.state.library_add_throttle.allow(str(user.id)):
        raise HTTPException(429, TOO_MANY_ADDS)
    doc = db.execute(select(Document).where(Document.id == document_id, addable())).scalar_one_or_none()
    if doc is None:
        raise HTTPException(404, NOT_FOUND)
    # The same user row lock chat takes: parallel adds count and insert one at a time, so the limit holds.
    db.execute(select(User.id).where(User.id == user.id).with_for_update())
    already = db.execute(
        select(exists().where(LibraryEntry.user_id == user.id, LibraryEntry.document_id == doc.id))
    ).scalar_one()
    if not already:
        added = db.execute(
            select(func.count()).select_from(LibraryEntry).where(LibraryEntry.user_id == user.id)
        ).scalar_one()
        if added >= settings.library_shared_limit:
            raise HTTPException(409, LIBRARY_LIMIT.format(limit=settings.library_shared_limit))
        try:
            with db.begin_nested():
                result = db.execute(
                    insert(LibraryEntry).values(user_id=user.id, document_id=doc.id).on_conflict_do_nothing()
                )
        except IntegrityError as exc:  # the label was deleted after the lookup
            db.rollback()
            raise HTTPException(404, NOT_FOUND) from exc
        db.commit()
        already = isinstance(result, CursorResult) and result.rowcount == 0  # added by a parallel request
    if already:
        response.status_code = 200
    return _out(doc, user, times_cited(db, user, [doc.id]).get(doc.id, 0))


# Shared library, admin host only (the admin router already requires an admin account).


@admin_router.post("/documents", status_code=201)
def upload_shared_document(
    request: Request,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    store: ObjectStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    ingestor: Ingestor = Depends(get_ingestor),
) -> DocumentOut:
    _upload_allowed(request, admin)
    data = _read_capped(file, settings.upload_max_bytes)
    doc = _store_document(data, _check_upload(data, file.filename, settings), admin, "shared", db, store)
    background.add_task(in_request_context(ingestor.run), doc.id)  # runs after the response is sent
    return _out(doc, admin)


@admin_router.delete("/documents/{document_id}", status_code=204)
def delete_shared_document(
    document_id: uuid.UUID,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    store: ObjectStore = Depends(get_store),
) -> None:
    doc = db.execute(
        select(Document).where(Document.id == document_id, Document.visibility == "shared")
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(404, NOT_FOUND)
    audit.record(
        db,
        "document.shared_delete",
        actor_id=admin.id,
        target_type="document",
        target_id=str(doc.id),
        details={"filename": doc.filename, "title": doc.title},
    )
    _delete(doc, db, store)
