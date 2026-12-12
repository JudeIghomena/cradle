"""The one document visibility rule, used by the document routes, retrieval and chat."""

import uuid
from collections.abc import Sequence

from sqlalchemy import and_, or_
from sqlalchemy.sql.elements import ColumnElement

from cradle.models import Document, User


def visible_to(user: User) -> ColumnElement[bool]:
    """The user's own documents plus shared ones."""
    return or_(Document.owner_id == user.id, Document.visibility == "shared")


def searchable(user: User, document_ids: Sequence[uuid.UUID] | None = None) -> ColumnElement[bool]:
    """Ready documents the user may see; optionally only the ones they picked."""
    rule = and_(Document.status == "ready", visible_to(user))
    if document_ids is not None:
        rule = and_(rule, Document.id.in_(list(document_ids)))
    return rule
