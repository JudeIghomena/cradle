"""The schema the migrations build: extensions, indexes and the append only audit log."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError


def test_pgvector_extension_is_installed(db):
    assert db.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).scalar() == 1


def test_retrieval_indexes_exist(db):
    names = set(db.execute(text("SELECT indexname FROM pg_indexes WHERE tablename = 'chunks'")).scalars())
    assert {"chunks_embedding_hnsw", "chunks_tsv_gin"} <= names


def test_audit_log_cannot_be_changed_or_deleted(db):
    db.execute(text("INSERT INTO audit_log (action, details) VALUES ('test.entry', '{}')"))
    with pytest.raises(DBAPIError, match="cannot be changed or deleted"):
        db.execute(text("DELETE FROM audit_log"))
