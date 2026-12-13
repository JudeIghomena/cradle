"""Hybrid retrieval (Phase 2.4): both legs, fusion, the relevance floor, and who can see what."""

import uuid
from functools import cache
from pathlib import Path

import pytest

from cradle.embeddings.client import passage_text
from cradle.ingest.chunk import ChunkDraft, chunk_document
from cradle.ingest.parse import pdf_lines
from cradle.models import Chunk, Document, LibraryEntry, User
from cradle.retrieval.search import LEG_LIMIT, RRF_K, TOP_K, retrieve, rrf
from tests.fakes import bag_of_words

LABELS = Path(__file__).resolve().parents[2] / "eval" / "labels"
FLOOR = 0.2  # the fake embedder's similarities are lower than Voyage's


@cache
def drafts(name: str) -> tuple[ChunkDraft, ...]:
    return tuple(chunk_document(pdf_lines((LABELS / f"{name}.pdf").read_bytes())))


def person(db, kind: str = "user") -> User:
    user = User(
        google_sub=f"sub-{uuid.uuid4()}", email=f"{uuid.uuid4().hex[:8]}@example.com", name="T", kind=kind
    )
    db.add(user)
    db.flush()
    return user


def add_document(
    db, owner: User, name: str, *, visibility="private", status="ready", texts=None, readers=()
) -> Document:
    """A processed document, inserted directly: the label's real passages with fake embeddings.

    readers: user accounts that have this shared label in their library.
    """
    doc = Document(
        owner_id=owner.id,
        visibility=visibility,
        title=name.capitalize(),
        filename=f"{name}.pdf",
        r2_key=f"documents/{uuid.uuid4().hex}",
        mime_type="application/pdf",
        size_bytes=1,
        status=status,
    )
    db.add(doc)
    db.flush()
    parts = (
        drafts(name)
        if texts is None
        else [ChunkDraft(i, None, None, 1, 1, body, 10) for i, body in enumerate(texts)]
    )
    db.add_all(
        Chunk(
            document_id=doc.id,
            ordinal=d.ordinal,
            section=d.section,
            heading=d.heading,
            page_start=d.page_start,
            page_end=d.page_end,
            text=d.text,
            token_count=d.token_count,
            embedding=bag_of_words(passage_text(d.section, d.heading, d.text)),
        )
        for d in parts
    )
    db.add_all(LibraryEntry(user_id=reader.id, document_id=doc.id) for reader in readers)
    db.flush()
    return doc


def search(db, user, query, **kwargs):
    kwargs.setdefault("min_similarity", FLOOR)
    return retrieve(db, user, query, bag_of_words(query), **kwargs)


# Finding the right passage


def test_an_exact_drug_term_is_found_by_the_keyword_leg(db):
    admin, reader = person(db, "admin"), person(db)
    warfarin = add_document(db, admin, "warfarin", visibility="shared", readers=[reader])
    add_document(db, admin, "metformin", visibility="shared", readers=[reader])
    result = search(db, reader, "INR target range")
    assert result.relevant and len(result.passages) == TOP_K
    top = result.passages[0]
    assert top.document_id == warfarin.id and top.keyword_rank is not None and "INR" in top.text


def test_a_dosing_question_lands_on_the_dosing_section(db):
    admin, reader = person(db, "admin"), person(db)
    add_document(db, admin, "metformin", visibility="shared", readers=[reader])
    add_document(db, admin, "lisinopril", visibility="shared", readers=[reader])
    result = search(db, reader, "metformin eGFR renal impairment")
    sections = [p.section for p in result.passages[:3]]
    assert "2.3" in sections or "8.6" in sections


def test_passages_carry_what_the_citation_needs(db):
    admin, reader = person(db, "admin"), person(db)
    add_document(db, admin, "metformin", visibility="shared", readers=[reader])
    passage = search(db, reader, "lactic acidosis hemodialysis").passages[0]
    assert (
        passage.document_title == "Metformin"
        and passage.page_start >= 1
        and passage.page_end >= passage.page_start
    )
    assert passage.score > 0


def test_results_are_ordered_by_fused_score_and_capped(db):
    admin, reader = person(db, "admin"), person(db)
    add_document(db, admin, "sertraline", visibility="shared", readers=[reader])
    result = search(db, reader, "serotonin syndrome")
    scores = [p.score for p in result.passages]
    assert scores == sorted(scores, reverse=True) and len(scores) == TOP_K


# The relevance floor


def test_an_unrelated_question_is_not_relevant(db):
    admin, reader = person(db, "admin"), person(db)
    add_document(db, admin, "metformin", visibility="shared", readers=[reader])
    result = search(db, reader, "Who painted the Mona Lisa?")
    assert not result.relevant


def test_a_keyword_match_alone_is_enough(db):
    admin, reader = person(db, "admin"), person(db)
    add_document(db, admin, "warfarin", visibility="shared", readers=[reader])
    result = search(db, reader, "warfarin", min_similarity=1.0)  # vector floor out of reach
    assert result.relevant


def test_a_strong_vector_match_alone_is_enough(db):
    user = person(db)
    add_document(db, user, "notes", texts=["Take it with food."])
    # The keyword leg needs every term, so "elephant" makes it miss; the vector still shares "food".
    assert search(db, user, "food elephant", min_similarity=0.4).relevant
    assert not search(db, user, "food elephant", min_similarity=0.9).relevant


def test_no_documents_means_nothing_to_answer_from(db):
    result = search(db, person(db), "metformin dose")
    assert result.passages == [] and not result.relevant


# Who can see what


def test_another_users_private_document_is_never_retrieved(db):
    ana, ben = person(db), person(db)
    add_document(db, ana, "warfarin")
    result = search(db, ben, "warfarin INR bleeding")
    assert result.passages == [] and not result.relevant


def test_own_and_shared_documents_are_both_searched(db):
    ana, admin = person(db), person(db, "admin")
    own = add_document(db, ana, "warfarin")
    shared = add_document(db, admin, "metformin", visibility="shared", readers=[ana])
    found = {
        p.document_id for p in search(db, ana, "warfarin INR metformin lactic acidosis", top_k=20).passages
    }
    assert {own.id, shared.id} <= found


@pytest.mark.parametrize("status", ["uploaded", "processing", "failed"])
def test_documents_that_are_not_ready_are_skipped(db, status):
    user = person(db)
    add_document(db, user, "warfarin", status=status)
    assert search(db, user, "warfarin INR").passages == []


def test_picking_documents_limits_the_search(db):
    user, admin = person(db), person(db, "admin")
    warfarin = add_document(db, user, "warfarin")
    metformin = add_document(db, admin, "metformin", visibility="shared", readers=[user])
    assert metformin.id in {p.document_id for p in search(db, user, "dose", top_k=20).passages}
    result = search(db, user, "dose", document_ids=[warfarin.id], top_k=20)
    assert result.passages and {p.document_id for p in result.passages} == {warfarin.id}
    assert search(db, user, "dose", document_ids=[]).passages == []


def test_picking_someone_elses_document_id_finds_nothing(db):
    ana, ben = person(db), person(db)
    secret = add_document(db, ana, "warfarin")
    assert search(db, ben, "warfarin INR", document_ids=[secret.id]).passages == []


@pytest.mark.parametrize(
    "query",
    ["metformin' OR 1=1 --", "!!! & | :* <-> ()", '"unterminated', "'); DROP TABLE chunks; --", ""],
)
def test_hostile_or_odd_query_text_is_just_text(db, query):
    admin, reader = person(db, "admin"), person(db)
    add_document(db, admin, "metformin", visibility="shared", readers=[reader])
    result = search(db, reader, query)
    assert isinstance(result.passages, list)
    assert db.query(Chunk).count() > 0


# Fusion


def test_rrf_rewards_agreement_between_legs():
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    scores = rrf([[a, b], [c, b]])
    assert scores[b] == pytest.approx(2 / (RRF_K + 2))
    assert scores[a] == pytest.approx(1 / (RRF_K + 1)) == scores[c]
    assert scores[b] > scores[a]  # second in both legs beats first in one


def test_each_leg_is_limited(db):
    user = person(db)
    add_document(db, user, "notes", texts=[f"Dose note number {i}." for i in range(LEG_LIMIT + 10)])
    result = search(db, user, "dose note", top_k=100)
    assert sum(p.similarity is not None for p in result.passages) == LEG_LIMIT
    assert sum(p.keyword_rank is not None for p in result.passages) == LEG_LIMIT
    assert len(result.passages) <= 2 * LEG_LIMIT


def test_each_leg_reports_how_many_rows_it_found_before_fusion(db):
    user = person(db)
    add_document(db, user, "notes", texts=[f"Dose note number {i}." for i in range(LEG_LIMIT + 10)])
    add_document(db, user, "other", texts=["Storage away from light.", "Keep tablets dry."])
    result = search(db, user, "dose note", top_k=3)
    assert (result.keyword, result.meaning) == (LEG_LIMIT, LEG_LIMIT)  # counted before the top 3 cut
    assert len(result.passages) == 3
    only_other = search(
        db, user, "dose note", document_ids=[add_document(db, user, "x", texts=["Keep dry."]).id]
    )
    assert (only_other.keyword, only_other.meaning) == (0, 0)  # one vector row, below the relevance floor


def test_picking_no_documents_reports_no_rows(db):
    result = search(db, person(db), "dose", document_ids=[])
    assert (result.keyword, result.meaning) == (0, 0)
