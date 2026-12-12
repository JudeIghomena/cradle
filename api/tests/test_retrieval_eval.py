"""2.8 retrieval eval in CI. Print the full report with: uv run pytest tests/test_retrieval_eval.py -s"""

import os

import pytest

from cradle.core.config import get_settings
from evals import retrieval
from evals.retrieval import StaleVectors
from tests.fakes import bag_of_words


def real_vectors_or_skip() -> None:
    try:
        retrieval.vectors()
    except StaleVectors:
        if os.environ.get("CI"):
            raise  # CI must measure real retrieval, never skip it
        pytest.skip("eval vectors not generated yet: uv run python -m evals.embed")


def test_retrieval_quality_meets_the_minimums(db):
    real_vectors_or_skip()
    report = retrieval.run(db, retrieval.seed(db))
    floor = get_settings().retrieval_min_similarity
    text = retrieval.render(report, floor)
    print("\n" + text)
    assert report.hit_rate >= retrieval.MIN_HIT_RATE, text
    assert report.mrr >= retrieval.MIN_MRR, text
    kept, refused = retrieval.run(db, retrieval.seed(db), floors=(floor,)).floors[floor]
    assert kept >= retrieval.MIN_IN_SCOPE_KEPT, text
    assert refused >= retrieval.MIN_OUT_OF_SCOPE_REFUSED, text


def test_the_set_covers_every_label_with_about_25_questions():
    data = retrieval.questions()
    assert 24 <= len(data["questions"]) <= 30 and len(data["out_of_scope"]) >= 5
    assert set(retrieval.labels()) == {"atorvastatin", "lisinopril", "metformin", "sertraline", "warfarin"}
    ids = [q["id"] for q in retrieval.all_queries()]
    assert len(ids) == len(set(ids))


def test_every_expected_section_exists_in_its_label():
    for q in retrieval.questions()["questions"]:
        present = {d.section or d.heading for d in retrieval.drafts(q["document"])}
        assert set(q["sections"]) <= present, (q["id"], set(q["sections"]) - present)


def fake_vectors() -> dict:
    chunks = {
        retrieval.chunk_key(name, d): {
            "sha": retrieval.digest(retrieval.chunk_input(d)),
            "v": bag_of_words(retrieval.chunk_input(d)),
        }
        for name in retrieval.labels()
        for d in retrieval.drafts(name)
    }
    queries = {
        q["id"]: {"sha": retrieval.digest(q["question"]), "v": bag_of_words(q["question"])}
        for q in retrieval.all_queries()
    }
    return {"model": "fake", "chunks": chunks, "queries": queries}


def test_the_harness_scores_a_known_retriever(db, monkeypatch):
    """Runs the whole harness on bag of words vectors, so it is proven before Voyage vectors exist."""
    monkeypatch.setattr(retrieval, "vectors", fake_vectors)
    report = retrieval.run(db, retrieval.seed(db), floors=(0.2, 0.9))
    assert len(report.results) == len(retrieval.questions()["questions"])
    assert 0 < report.mrr <= 1
    assert (
        report.hit_rate > 0.2
    )  # word overlap finds some sections (0.38 when written); Voyage must reach the minimum
    hits = [r for r in report.results if r.rank is not None]
    assert report.mrr == pytest.approx(sum(1 / r.rank for r in hits) / len(report.results))
    # A higher floor can only keep fewer questions and refuse more.
    assert report.floors[0.9][0] <= report.floors[0.2][0]
    assert report.floors[0.9][1] >= report.floors[0.2][1]


def test_changed_text_is_refused_instead_of_measuring_stale_vectors(monkeypatch):
    data = fake_vectors()
    first = next(iter(data["queries"]))
    data["queries"][first]["sha"] = "0" * 16
    monkeypatch.setattr(retrieval, "vectors", lambda: data)
    question = next(q for q in retrieval.all_queries() if q["id"] == first)
    with pytest.raises(StaleVectors):
        retrieval.vector_for("queries", first, question["question"])
