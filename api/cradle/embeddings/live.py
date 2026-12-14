"""Which model the stored embeddings use, and the embedder that matches it.

A search index rebuild re-embeds every passage with EMBED_MODEL into chunks.embedding_next and swaps it in
at the end (admin/index.py). Until the swap the stored vectors are still the old model's, so questions,
searches and new ingests embed with index_state.live_model, never straight with EMBED_MODEL. The row is
read on every use, so the swap takes effect at once without a restart.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from cradle.embeddings import client
from cradle.embeddings.client import Embedder, EmbeddingError
from cradle.models import IndexState


def state(db: Session, *, lock: str | None = None) -> IndexState:
    """The single index_state row (migration 0008 creates it). lock: "share" or "update"."""
    query = select(IndexState).where(IndexState.id == 1)
    if lock == "share":
        query = query.with_for_update(read=True)
    elif lock == "update":
        query = query.with_for_update()
    if lock is not None:  # a locked read must see the committed row, not a copy loaded earlier
        query = query.execution_options(populate_existing=True)
    row = db.execute(query).scalar_one_or_none()
    if row is None:  # a database built before 0008 seeded it; never expected after the migration
        row = IndexState(id=1)
        db.add(row)
        db.flush()
    return row


def live_model(db: Session) -> str | None:
    return db.execute(select(IndexState.live_model).where(IndexState.id == 1)).scalar_one_or_none()


def resolve(model: str | None, configured: Embedder) -> Embedder:
    """The embedder for model. No model recorded yet means nothing is stored: the configured one sets it."""
    if model is None or model == configured.model:
        return configured
    other = client.embedder_for_model(model)
    if other is None:
        raise EmbeddingError("no embedder for the live index model")
    return other


def query_embedder(db: Session, configured: Embedder) -> Embedder:
    """The embedder whose vectors match the stored passages."""
    return resolve(live_model(db), configured)
