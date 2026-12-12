"""The ingestion job and the embedding clients (Phase 2.3)."""

import json
import uuid
from contextlib import nullcontext

import httpx
import pytest
from sqlalchemy import func, select, text

from cradle.embeddings.client import (
    EmbeddingError,
    OpenAIEmbedder,
    VoyageEmbedder,
    batches,
    get_embedder,
    passage_text,
)
from cradle.ingest import pipeline
from cradle.ingest.chunk import chunk_document
from cradle.ingest.parse import pdf_lines
from cradle.ingest.pipeline import Ingestor
from cradle.models import EMBED_DIMENSIONS, Chunk, Document
from cradle.storage import MemoryStore, new_key
from tests.fakes import FakeEmbedder, bag_of_words
from tests.test_documents import PDF, account, upload

# The job, end to end through the upload route


def test_an_uploaded_label_becomes_ready_with_embedded_passages(api, db, settings):
    _, ana = account(db, settings)
    response = upload(api, ana, "metformin.pdf", PDF)
    assert response.json()["status"] == "uploaded"  # the response does not wait for processing
    doc_id = response.json()["id"]

    after = api.get(f"/api/documents/{doc_id}", headers=ana).json()
    assert after["status"] == "ready" and after["error"] is None
    chunks = (
        db.execute(select(Chunk).where(Chunk.document_id == uuid.UUID(doc_id)).order_by(Chunk.ordinal))
        .scalars()
        .all()
    )
    assert len(chunks) == len(chunk_document(pdf_lines(PDF)))
    assert all(len(c.embedding) == EMBED_DIMENSIONS for c in chunks)
    assert db.get(Document, uuid.UUID(doc_id)).embed_model == FakeEmbedder.model
    # The keyword index is filled by Postgres from heading and text.
    hits = (
        db.execute(
            select(Chunk.section).where(
                Chunk.document_id == uuid.UUID(doc_id),
                Chunk.tsv.op("@@")(func.websearch_to_tsquery("english", "lactic acidosis")),
            )
        )
        .scalars()
        .all()
    )
    assert "5.1" in hits


def test_section_and_heading_are_embedded_with_the_text():
    assert (
        passage_text("2.3", "Renal Impairment", "Assess eGFR.")
        == "Section 2.3 Renal Impairment\nAssess eGFR."
    )
    assert passage_text(None, None, "Plain.") == "Plain."


# The job, directly


def _doc(db, owner_id, objects: MemoryStore, data: bytes, mime: str = "text/plain") -> Document:
    key = new_key()
    objects.put(key, data, mime)
    doc = Document(
        owner_id=owner_id, title="t", filename="t.txt", r2_key=key, mime_type=mime, size_bytes=len(data)
    )
    db.add(doc)
    db.commit()
    return doc


def _ingestor(db, objects, embedder) -> Ingestor:
    return Ingestor(sessions=lambda: nullcontext(db), store=objects, embedder=embedder)


def _chunks(db, doc) -> int:
    return db.execute(select(func.count()).select_from(Chunk).where(Chunk.document_id == doc.id)).scalar_one()


class BrokenEmbedder(FakeEmbedder):
    def embed_documents(self, texts):
        raise EmbeddingError("VoyageEmbedder: HTTP 401")


class CrashingEmbedder(FakeEmbedder):
    def embed_documents(self, texts):
        raise ValueError("secret-looking internal detail")


@pytest.mark.parametrize(
    ("embedder", "data", "message"),
    [
        (None, b"Take 500 mg daily.", pipeline.NOT_SET_UP),
        (FakeEmbedder(), b"   \n\n  \n", pipeline.NO_TEXT),
        (BrokenEmbedder(), b"Take 500 mg daily.", pipeline.EMBED_FAILED),
        (CrashingEmbedder(), b"Take 500 mg daily.", pipeline.FAILED),
    ],
    ids=["no-key", "no-text", "provider-refused", "crash"],
)
def test_a_failure_leaves_the_document_failed_with_a_safe_message(db, settings, embedder, data, message):
    user, _ = account(db, settings)
    objects = MemoryStore()
    doc = _doc(db, user.id, objects, data)
    _ingestor(db, objects, embedder).run(doc.id)
    db.refresh(doc)
    assert (doc.status, doc.error) == ("failed", message)
    assert "secret" not in doc.error and "401" not in doc.error
    assert _chunks(db, doc) == 0


def test_a_rerun_replaces_the_passages(db, settings):
    user, _ = account(db, settings)
    objects = MemoryStore()
    doc = _doc(
        db, user.id, objects, b"# Dosage\nTake 500 mg.\n\n# Warnings\nWatch the kidneys.\n", "text/markdown"
    )
    ingestor = _ingestor(db, objects, FakeEmbedder())
    ingestor.run(doc.id)
    ingestor.run(doc.id)
    assert _chunks(db, doc) == 2 and db.get(Document, doc.id).status == "ready"


def test_a_document_deleted_before_the_job_runs_is_skipped(db, settings):
    embedder = FakeEmbedder()
    _ingestor(db, MemoryStore(), embedder).run(uuid.uuid4())
    assert embedder.document_calls == []


def test_each_passage_keeps_its_own_vector(db, settings):
    user, _ = account(db, settings)
    objects = MemoryStore()
    doc = _doc(db, user.id, objects, b"# A\nAlpha words here.\n\n# B\nBeta other things.\n", "text/markdown")
    _ingestor(db, objects, FakeEmbedder()).run(doc.id)
    rows = db.execute(
        text("SELECT heading, text, embedding::text FROM chunks WHERE document_id = :d ORDER BY ordinal"),
        {"d": doc.id},
    ).all()
    assert [r.heading for r in rows] == ["A", "B"]
    for heading, body, vector in rows:
        expected = bag_of_words(passage_text(None, heading, body))
        assert max(abs(a - b) for a, b in zip(json.loads(vector), expected, strict=True)) < 1e-5


# The HTTP clients


def _vectors(n: int) -> list[dict]:
    # Each vector starts with its own position, so order mistakes show.
    return [
        {"object": "embedding", "embedding": [float(i)] + [0.1] * (EMBED_DIMENSIONS - 1), "index": i}
        for i in range(n)
    ]


class Provider:
    """A scripted provider: each call takes the next status code; 200 answers with vectors."""

    def __init__(self, *statuses: int):
        self.statuses = list(statuses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status = self.statuses.pop(0)
        if status != 200:
            return httpx.Response(status, json={"detail": "nope"})
        n = len(json.loads(request.content)["input"])
        return httpx.Response(200, json={"data": list(reversed(_vectors(n))), "usage": {"total_tokens": 5}})


def _voyage(provider: Provider, sleeps: list[float] | None = None) -> VoyageEmbedder:
    return VoyageEmbedder(
        "test-key",
        "voyage-4",
        transport=httpx.MockTransport(provider),
        sleep=(sleeps if sleeps is not None else []).append,
    )


def test_voyage_request_shape():
    provider = Provider(200, 200)
    client = _voyage(provider)
    vectors = client.embed_documents(["a", "b"])
    assert [v[0] for v in vectors] == [0.0, 1.0]  # the provider answered in reverse; index restores order
    assert len(client.embed_query("q")) == EMBED_DIMENSIONS
    first, second = (json.loads(r.content) for r in provider.requests)
    assert first == {
        "input": ["a", "b"],
        "model": "voyage-4",
        "input_type": "document",
        "output_dimension": 1024,
    }
    assert second["input_type"] == "query"
    assert provider.requests[0].headers["authorization"] == "Bearer test-key"
    assert str(provider.requests[0].url) == "https://api.voyageai.com/v1/embeddings"


def test_openai_request_shape():
    provider = Provider(200)
    client = OpenAIEmbedder(
        "test-key", "text-embedding-3-large", transport=httpx.MockTransport(provider), sleep=lambda s: None
    )
    client.embed_query("q")
    assert json.loads(provider.requests[0].content) == {
        "input": ["q"],
        "model": "text-embedding-3-large",
        "dimensions": 1024,
    }


def test_rate_limits_and_server_errors_are_retried_with_backoff():
    sleeps: list[float] = []
    provider = Provider(429, 503, 200)
    assert len(_voyage(provider, sleeps).embed_documents(["a"])) == 1
    assert len(provider.requests) == 3 and len(sleeps) == 2 and sleeps[1] > 0


@pytest.mark.parametrize("status", [400, 401, 403])
def test_client_errors_fail_at_once_without_the_key(status):
    provider = Provider(status)
    with pytest.raises(EmbeddingError) as error:
        _voyage(provider).embed_documents(["a"])
    assert len(provider.requests) == 1 and "test-key" not in str(error.value)


def test_retries_give_up_after_the_last_attempt():
    provider = Provider(*[500] * 5)
    with pytest.raises(EmbeddingError):
        _voyage(provider).embed_documents(["a"])
    assert len(provider.requests) == 5


def test_a_vector_of_the_wrong_size_is_refused():
    def handler(request):
        return httpx.Response(200, json={"data": [{"embedding": [0.1] * 512, "index": 0}]})

    client = VoyageEmbedder("k", "voyage-4", transport=httpx.MockTransport(handler), sleep=lambda s: None)
    with pytest.raises(EmbeddingError):
        client.embed_query("q")


def test_large_inputs_are_sent_in_batches_in_order():
    assert batches(["a", "b", "c"], max_items=2, max_chars=100) == [["a", "b"], ["c"]]
    assert batches(["aaaa", "bbbb", "cc"], max_items=10, max_chars=6) == [["aaaa"], ["bbbb", "cc"]]
    provider = Provider(200, 200)
    client = _voyage(provider)
    client.max_items = 2
    assert len(client.embed_documents(["a", "b", "c"])) == 3
    assert [json.loads(r.content)["input"] for r in provider.requests] == [["a", "b"], ["c"]]


def test_no_key_means_no_embedder(monkeypatch, settings):
    get_embedder.cache_clear()
    monkeypatch.setattr(settings, "voyage_api_key", None)
    try:
        assert get_embedder() is None
    finally:
        get_embedder.cache_clear()


# Review fixes: bounded work per upload, NUL bytes


def test_a_document_with_too_many_passages_is_failed_before_embedding(db, settings, monkeypatch):
    monkeypatch.setattr(settings, "chunks_per_document", 1)
    user, _ = account(db, settings)
    objects = MemoryStore()
    doc = _doc(
        db, user.id, objects, b"# Dosage\nTake 500 mg.\n\n# Warnings\nWatch the kidneys.\n", "text/markdown"
    )
    embedder = FakeEmbedder()
    _ingestor(db, objects, embedder).run(doc.id)
    db.refresh(doc)
    assert (doc.status, doc.error) == ("failed", pipeline.TOO_LONG.format(limit=1))
    assert embedder.document_calls == [] and _chunks(db, doc) == 0


def test_nul_characters_in_extracted_text_are_dropped(db, settings):
    user, _ = account(db, settings)
    objects = MemoryStore()
    doc = _doc(db, user.id, objects, b"Take 500\x00 mg daily.")
    _ingestor(db, objects, FakeEmbedder()).run(doc.id)
    db.refresh(doc)
    assert doc.status == "ready"
    assert (
        db.execute(select(Chunk.text).where(Chunk.document_id == doc.id)).scalar_one() == "Take 500 mg daily."
    )
