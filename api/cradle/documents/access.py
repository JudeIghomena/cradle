"""The one document visibility rule, used by the document routes, retrieval and chat.

A user sees their own documents and the shared labels they have added to their library (one row in
library_entries). Shared labels not yet added are the catalogue. Admin routes keep their own queries.
"""

import uuid
from collections.abc import Sequence

from sqlalchemy import and_, exists, or_
from sqlalchemy.sql.elements import ColumnElement

from cradle.models import Document, LibraryEntry, User


def in_library(user: User) -> ColumnElement[bool]:
    """A shared document the user has added to their library."""
    entry = (
        exists()
        .where(LibraryEntry.user_id == user.id, LibraryEntry.document_id == Document.id)
        .correlate(Document)
    )
    return and_(Document.visibility == "shared", entry)


def visible_to(user: User) -> ColumnElement[bool]:
    """The user's own documents plus the shared ones in their library."""
    return or_(Document.owner_id == user.id, in_library(user))


def addable() -> ColumnElement[bool]:
    """What a user may put in their library: shared labels that are ready. Never a private document,
    not even their own, and never one still being read."""
    return and_(Document.visibility == "shared", Document.status == "ready")


def catalogue_for(user: User) -> ColumnElement[bool]:
    """Shared, ready labels the user has not added yet."""
    entry = (
        exists()
        .where(LibraryEntry.user_id == user.id, LibraryEntry.document_id == Document.id)
        .correlate(Document)
    )
    return and_(addable(), ~entry)


def searchable(user: User, document_ids: Sequence[uuid.UUID] | None = None) -> ColumnElement[bool]:
    """Ready documents the user may see; optionally only the ones they picked."""
    rule = and_(Document.status == "ready", visible_to(user))
    if document_ids is not None:
        rule = and_(rule, Document.id.in_(list(document_ids)))
    return rule


def shared_searchable(document_ids: Sequence[uuid.UUID]) -> ColumnElement[bool]:
    """Ready shared labels among document_ids, with no person: the answer evaluation (4.5) searches the gold
    labels this way. Never a private document, whoever owns it."""
    return and_(
        Document.status == "ready", Document.visibility == "shared", Document.id.in_(list(document_ids))
    )
