"""Documents: upload, list, read and delete.

Users add private documents on the app host. Admins add shared documents, visible to every user, on the
admin host. Every query carries the visibility rule in SQL (own documents or shared ones), so another
user's document is indistinguishable from one that does not exist: both are 404.
"""

import uuid
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from cradle import audit
from cradle.admin import router as admin_router
from cradle.auth.deps import current_user, require_admin
from cradle.core.config import Settings, get_settings
from cradle.core.db import get_db
from cradle.core.logging import log
from cradle.documents.files import FileRefused, check_file, clean_filename, title_from
from cradle.ingest.pipeline import Ingestor, get_ingestor
from cradle.models import Document, User
from cradle.storage import ObjectStore, get_store, new_key

router = APIRouter(prefix="/api/documents")

LIST_LIMIT = 200
NOT_FOUND = "Document not found."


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


def _out(doc: Document, user: User) -> DocumentOut:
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
    )


def visible_to(user: User) -> ColumnElement[bool]:
    """The one visibility rule, reused by retrieval: the user's own documents plus shared ones."""
    return or_(Document.owner_id == user.id, Document.visibility == "shared")


async def _read_capped(upload: UploadFile, limit: int) -> bytes:
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"The file is larger than {limit // (1024 * 1024)} MB.")
    return data


def _store_document(
    data: bytes,
    raw_name: str | None,
    owner: User,
    visibility: str,
    db: Session,
    store: ObjectStore,
    settings: Settings,
) -> Document:
    filename = clean_filename(raw_name)
    try:
        checked = check_file(data, filename, max_pages=settings.upload_max_pages)
    except FileRefused as exc:
        raise HTTPException(422, str(exc)) from exc

    key = new_key()
    try:
        store.put(key, data, checked.mime_type)
    except Exception as exc:
        log.exception("document.store_failed")
        raise HTTPException(502, "The file could not be saved. Try again.") from exc

    doc = Document(
        owner_id=owner.id,
        visibility=visibility,
        title=title_from(filename),
        filename=filename,
        r2_key=key,
        mime_type=checked.mime_type,
        size_bytes=len(data),
        page_count=checked.page_count,
        status="uploaded",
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
                details={"filename": filename},
            )
        db.commit()
    except Exception:
        db.rollback()
        store.delete(key)  # no orphaned file when the row could not be written
        raise
    log.info("document.uploaded", document_id=str(doc.id), visibility=visibility, size=len(data))
    return doc


@router.post("", status_code=201)
async def upload_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    store: ObjectStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    ingestor: Ingestor = Depends(get_ingestor),
) -> DocumentOut:
    data = await _read_capped(file, settings.upload_max_bytes)
    doc = _store_document(data, file.filename, user, "private", db, store, settings)
    background.add_task(ingestor.run, doc.id)  # runs after the response is sent
    return _out(doc, user)


@router.get("")
def list_documents(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[DocumentOut]:
    rows = db.execute(
        select(Document).where(visible_to(user)).order_by(Document.created_at.desc()).limit(LIST_LIMIT)
    ).scalars()
    return [_out(doc, user) for doc in rows]


@router.get("/{document_id}")
def get_document(
    document_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> DocumentOut:
    doc = db.execute(
        select(Document).where(Document.id == document_id, visible_to(user))
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(404, NOT_FOUND)
    return _out(doc, user)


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
    # Only the owner's own private documents: shared ones are managed on the admin host.
    doc = db.execute(
        select(Document).where(
            Document.id == document_id, Document.owner_id == user.id, Document.visibility == "private"
        )
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(404, NOT_FOUND)
    _delete(doc, db, store)


# Shared library, admin host only (the admin router already requires an admin account).


@admin_router.post("/documents", status_code=201)
async def upload_shared_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    store: ObjectStore = Depends(get_store),
    settings: Settings = Depends(get_settings),
    ingestor: Ingestor = Depends(get_ingestor),
) -> DocumentOut:
    data = await _read_capped(file, settings.upload_max_bytes)
    doc = _store_document(data, file.filename, admin, "shared", db, store, settings)
    background.add_task(ingestor.run, doc.id)  # runs after the response is sent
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
        details={"filename": doc.filename},
    )
    _delete(doc, db, store)
