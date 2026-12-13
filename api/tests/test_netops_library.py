"""Netops PR 10: the library list, adding a shared label from DailyMed by set id, reprocessing, and the
admin only rule on every new route. DailyMed is an httpx mock transport; no request leaves the machine."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from cradle.documents import dailymed
from cradle.documents.dailymed import DailyMedClient, get_dailymed
from cradle.ingest.pipeline import RESTARTED, fail_stale, get_ingestor
from cradle.models import AuditLog, Chunk, Document
from tests.conftest_env import edge_headers
from tests.test_documents import ADMIN_EMAIL, PDF, account, upload

SET_ID = "4a0166c7-8e2b-4c1d-9f3a-2b7d5e6f8a90"


class FakeDailyMed:
    """Answers like DailyMed's v2 services; records every request it sees."""

    def __init__(self, *, title="GLUCOPHAGE- metformin hydrochloride tablet", setid=None, pdf=PDF):
        self.requests: list[httpx.Request] = []
        self.title = title
        self.setid = setid
        self.pdf = pdf
        self.metadata_status = 200
        self.pdf_response: httpx.Response | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("/media.json"):
            set_id = request.url.path.split("/")[-2]
            body = {"data": {"setid": self.setid or set_id, "title": self.title, "spl_version": "12"}}
            return httpx.Response(self.metadata_status, content=json.dumps(body).encode())
        if request.url.path == "/dailymed/downloadpdffile.cfm":
            return self.pdf_response or httpx.Response(200, content=self.pdf)
        return httpx.Response(404)


@pytest.fixture
def fake_dailymed(api):
    fake = FakeDailyMed()
    client = DailyMedClient(transport=httpx.MockTransport(fake.handler))
    api.app.dependency_overrides[get_dailymed] = lambda: client
    return fake


@pytest.fixture
def admin(db, settings):
    return account(db, settings, kind="admin", email=ADMIN_EMAIL)


def add(api, headers, set_id=SET_ID):
    return api.post("/api/admin/documents/dailymed", json={"set_id": set_id}, headers=headers)


# Admin only, on every new route


NEW_ROUTES = [
    ("GET", "/api/admin/library"),
    ("POST", "/api/admin/documents/dailymed"),
    ("POST", "/api/admin/documents/{id}/reprocess"),
    ("GET", "/api/admin/index"),
    ("POST", "/api/admin/index/rebuild"),
    ("GET", "/api/admin/questions"),
    ("GET", "/api/admin/questions/export.csv"),
    ("GET", "/api/admin/questions/{id}"),
    ("GET", "/api/admin/activity"),
    ("GET", "/api/admin/activity/export.csv"),
]


@pytest.mark.parametrize(("method", "path"), NEW_ROUTES)
def test_every_new_route_is_admin_only(api, db, settings, method, path):
    _, user_headers = account(db, settings)
    url = path.format(id=uuid.uuid4())
    body = {"set_id": SET_ID, "reason": "x"}
    assert api.request(method, url, json=body, headers=user_headers).status_code == 403
    assert (
        api.request(method, url, json=body, headers=edge_headers("netops.test", origin=True)).status_code
        == 401
    )


# DailyMed import


def test_a_label_is_added_from_dailymed_by_set_id(api, db, admin, fake_dailymed, store):
    _, headers = admin
    response = add(api, headers, SET_ID.upper())  # pasted in capitals: compared in lower case
    assert response.status_code == 201, response.text
    row = response.json()
    assert (
        row["source"] == "DailyMed, set 4a0166c7" and row["owner"] is None and row["visibility"] == "shared"
    )
    assert row["title"] == "GLUCOPHAGE- metformin hydrochloride tablet"
    doc = db.get(Document, uuid.UUID(row["id"]))
    assert doc is not None
    assert (doc.source_kind, doc.source_ref, doc.source_version) == ("dailymed", SET_ID, "12")
    assert store.objects[doc.r2_key] == (PDF, "application/pdf")
    db.refresh(doc)
    assert doc.status == "ready"  # ingested as usual
    entry = db.execute(select(AuditLog).where(AuditLog.action == "document.shared_upload")).scalar_one()
    assert entry.details["set_id"] == SET_ID and entry.details["source"] == "dailymed"


def test_only_the_fixed_dailymed_host_is_called_over_https(api, admin, fake_dailymed):
    _, headers = admin
    assert add(api, headers).status_code == 201
    assert [str(r.url) for r in fake_dailymed.requests] == [
        f"https://dailymed.nlm.nih.gov/dailymed/services/v2/spls/{SET_ID}/media.json",
        f"https://dailymed.nlm.nih.gov/dailymed/downloadpdffile.cfm?setId={SET_ID}",
    ]


@pytest.mark.parametrize(
    "bad",
    [
        "not-a-set-id",
        SET_ID + "/../../evil",
        SET_ID[:-1],
        "4a0166c7-8e2b-4c1d-9f3a-2b7d5e6f8a9g",
        "https://evil.test/" + SET_ID,
        SET_ID.replace("-", ""),
    ],
)
def test_a_set_id_must_be_a_uuid_before_any_request(api, admin, fake_dailymed, bad):
    _, headers = admin
    response = add(api, headers, bad)
    assert response.status_code == 422
    assert "set ID" in response.json()["error"]
    assert fake_dailymed.requests == []


def test_the_host_is_a_constant_never_built_from_input(monkeypatch):
    seen: list[httpx.Request] = []
    client = DailyMedClient(transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(200)))
    monkeypatch.setattr(dailymed, "PDF_URL", "https://evil.test/file.pdf")
    with pytest.raises(dailymed.DailyMedError):
        client.label_pdf(SET_ID, 1000)
    assert seen == []


def test_a_redirect_is_refused_and_never_followed(api, db, admin, fake_dailymed):
    _, headers = admin
    fake_dailymed.pdf_response = httpx.Response(302, headers={"Location": "https://evil.test/label.pdf"})
    response = add(api, headers)
    assert response.status_code == 502
    assert all(r.url.host == "dailymed.nlm.nih.gov" for r in fake_dailymed.requests)
    assert len(fake_dailymed.requests) == 2
    assert db.execute(select(Document).where(Document.source_ref == SET_ID)).first() is None


def test_a_pdf_over_the_size_cap_is_refused_while_streaming(
    api, db, admin, fake_dailymed, monkeypatch, settings
):
    _, headers = admin
    monkeypatch.setattr(settings, "upload_max_bytes", len(PDF) - 1)

    def stream():
        yield PDF[:1000]
        yield PDF[1000:]

    # No Content-Length: the cap is enforced on the bytes as they arrive.
    fake_dailymed.pdf_response = httpx.Response(200, content=stream())
    response = add(api, headers)
    assert response.status_code == 413
    assert db.execute(select(Document).where(Document.source_ref == SET_ID)).first() is None


def test_metadata_for_a_different_set_id_is_refused(api, db, admin, fake_dailymed):
    _, headers = admin
    fake_dailymed.setid = "11111111-2222-3333-4444-555555555555"
    response = add(api, headers)
    assert response.status_code == 502
    assert "different label" in response.json()["error"]
    assert len(fake_dailymed.requests) == 1  # the PDF is never fetched
    assert db.execute(select(Document).where(Document.source_ref == SET_ID)).first() is None


def test_an_unknown_set_id_is_a_plain_404(api, admin, fake_dailymed):
    _, headers = admin
    fake_dailymed.metadata_status = 404
    response = add(api, headers)
    assert response.status_code == 404 and "no label" in response.json()["error"]


def test_a_set_id_already_shared_is_409_before_any_request(api, db, admin, fake_dailymed):
    _, headers = admin
    assert add(api, headers).status_code == 201
    fake_dailymed.requests.clear()
    second = add(api, headers)
    assert (
        second.status_code == 409 and second.json()["error"] == "This label is already in the shared library."
    )
    assert fake_dailymed.requests == []


def test_two_imports_racing_are_stopped_by_the_unique_index(api, db, admin, fake_dailymed, monkeypatch):
    """The select passes for both; the database refuses the second row."""
    _, headers = admin
    assert add(api, headers).status_code == 201
    monkeypatch.setattr("cradle.admin.library._already_shared", lambda *_: False)
    assert add(api, headers).status_code == 409
    assert len(db.execute(select(Document).where(Document.source_ref == SET_ID)).all()) == 1


@pytest.mark.parametrize(
    "body",
    [b"<html><body>Service unavailable</body></html>", b"%PDF-1.7 not really a pdf", b""],
)
def test_bytes_that_are_not_a_readable_pdf_are_refused_by_check_file(
    api, db, admin, fake_dailymed, store, body
):
    _, headers = admin
    fake_dailymed.pdf = body
    response = add(api, headers)
    assert response.status_code == 422
    assert db.execute(select(Document).where(Document.source_ref == SET_ID)).first() is None
    assert store.objects == {}


def test_dailymed_unreachable_is_a_plain_502(api, admin):
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    _, headers = admin
    api.app.dependency_overrides[get_dailymed] = lambda: DailyMedClient(transport=httpx.MockTransport(down))
    response = add(api, headers)
    assert response.status_code == 502
    assert response.json()["error"] == "DailyMed could not be reached. Try again in a minute."


# Library list


def test_the_library_lists_shared_labels_and_peoples_documents_with_counts(api, db, admin, settings):
    _, headers = admin
    person, person_headers = account(db, settings)
    person.name = "Sam Patel"
    assert upload(api, headers, "metformin.pdf", PDF, "/api/admin/documents").status_code == 201
    assert upload(api, person_headers, "notes.txt", b"Take with food.").status_code == 201
    bad = upload(api, person_headers, "scan.txt", b"x" * 10)
    db.get(Document, uuid.UUID(bad.json()["id"])).status = "failed"  # type: ignore[union-attr]
    db.flush()

    page = api.get("/api/admin/library", headers=headers).json()
    assert page["summary"]["shared"] == 1 and page["summary"]["people"] == 2
    assert page["summary"]["people_this_period"] == 2
    assert page["summary"]["passages"] == db.query(Chunk).count() > 0
    assert page["summary"]["storage_cap_bytes"] == 50 * 1024**3
    assert page["summary"]["storage_bytes"] == len(PDF) + len(b"Take with food.") + 10
    assert page["counts"] == {"all": 3, "shared": 1, "people": 2, "failed": 1}
    rows = {r["title"]: r for r in page["rows"]}
    assert rows["metformin"]["owner"] is None and rows["metformin"]["source"].startswith("Upload, ")
    assert rows["metformin"]["passages"] > 0
    assert rows["notes"]["owner"]["name"] == "Sam Patel" and rows["notes"]["visibility"] == "private"
    assert rows["notes"]["source"] == "Upload, 1 KB"

    shared = api.get("/api/admin/library", params={"filter": "shared"}, headers=headers).json()
    assert [r["title"] for r in shared["rows"]] == ["metformin"] and shared["total"] == 1
    searched = api.get("/api/admin/library", params={"q": "sam"}, headers=headers).json()
    assert searched["counts"]["all"] == 2 and {r["title"] for r in searched["rows"]} == {"notes", "scan"}
    assert api.get("/api/admin/library", params={"filter": "nope"}, headers=headers).status_code == 422


def test_the_library_spends_the_reads_allowance(api, db, admin, monkeypatch):
    from cradle.core.throttle import SlidingWindow

    _, headers = admin
    api.app.state.reads_throttle = SlidingWindow(1, 60)
    assert api.get("/api/admin/library", headers=headers).status_code == 200
    assert api.get("/api/admin/library", headers=headers).status_code == 429


# Reprocess and people's documents


def test_a_shared_label_is_reprocessed_from_its_stored_file(api, db, admin):
    _, headers = admin
    doc_id = upload(api, headers, "metformin.pdf", PDF, "/api/admin/documents").json()["id"]
    response = api.post(f"/api/admin/documents/{doc_id}/reprocess", headers=headers)
    assert response.status_code == 200, response.text
    doc = db.get(Document, uuid.UUID(doc_id))
    db.refresh(doc)
    assert doc is not None and doc.status == "ready"
    assert db.execute(select(AuditLog).where(AuditLog.action == "document.reprocess")).scalar_one()


def test_reprocess_is_409_while_the_label_is_being_read(api, db, admin):
    _, headers = admin
    doc_id = upload(api, headers, "metformin.pdf", PDF, "/api/admin/documents").json()["id"]
    doc = db.get(Document, uuid.UUID(doc_id))
    assert doc is not None
    doc.status = "processing"
    db.flush()
    assert api.post(f"/api/admin/documents/{doc_id}/reprocess", headers=headers).status_code == 409


def test_admins_cannot_reprocess_or_delete_someones_upload(api, db, admin, settings, store):
    _, headers = admin
    _, person_headers = account(db, settings)
    doc_id = upload(api, person_headers, "notes.txt", b"Take with food.").json()["id"]
    assert api.post(f"/api/admin/documents/{doc_id}/reprocess", headers=headers).status_code == 404
    assert api.delete(f"/api/admin/documents/{doc_id}", headers=headers).status_code == 404
    doc = db.get(Document, uuid.UUID(doc_id))
    assert doc is not None and doc.status == "ready" and doc.r2_key in store.objects


def _left_mid_reading(db, doc_id, status, *, started=None, added=None):
    doc = db.get(Document, uuid.UUID(doc_id))
    assert doc is not None
    doc.status, doc.processing_started_at = status, started
    if added is not None:
        doc.created_at = added
    db.flush()
    return doc


def test_a_label_a_restart_left_mid_reading_can_be_reprocessed(api, db, admin):
    _, headers = admin
    doc_id = upload(api, headers, "metformin.pdf", PDF, "/api/admin/documents").json()["id"]
    now = datetime.now(UTC)
    _left_mid_reading(db, doc_id, "processing", started=now - timedelta(minutes=5))
    assert api.post(f"/api/admin/documents/{doc_id}/reprocess", headers=headers).status_code == 409
    doc = _left_mid_reading(db, doc_id, "processing", started=now - timedelta(minutes=16))
    assert api.post(f"/api/admin/documents/{doc_id}/reprocess", headers=headers).status_code == 200
    db.refresh(doc)
    assert doc.status == "ready"


def test_a_label_never_started_is_stale_from_when_it_was_added(api, db, admin):
    _, headers = admin
    doc_id = upload(api, headers, "metformin.pdf", PDF, "/api/admin/documents").json()["id"]
    now = datetime.now(UTC)
    _left_mid_reading(db, doc_id, "uploaded", added=now - timedelta(minutes=5))
    assert api.post(f"/api/admin/documents/{doc_id}/reprocess", headers=headers).status_code == 409
    _left_mid_reading(db, doc_id, "uploaded", added=now - timedelta(minutes=16))
    assert api.post(f"/api/admin/documents/{doc_id}/reprocess", headers=headers).status_code == 200


def test_a_reprocess_just_accepted_is_not_stale(api, db, admin):
    """An old label queued again counts its reading from now, so a second reprocess waits for it."""

    class Idle:
        def run(self, document_id):
            return None

    _, headers = admin
    doc_id = upload(api, headers, "metformin.pdf", PDF, "/api/admin/documents").json()["id"]
    _left_mid_reading(db, doc_id, "ready", added=datetime.now(UTC) - timedelta(days=30))
    api.app.dependency_overrides[get_ingestor] = lambda: Idle()
    assert api.post(f"/api/admin/documents/{doc_id}/reprocess", headers=headers).status_code == 200
    assert api.post(f"/api/admin/documents/{doc_id}/reprocess", headers=headers).status_code == 409


def test_startup_marks_documents_left_mid_reading_failed_shared_and_peoples(api, db, admin, settings):
    _, headers = admin
    _, person_headers = account(db, settings)
    now = datetime.now(UTC)
    old = now - timedelta(minutes=20)
    shared = upload(api, headers, "metformin.pdf", PDF, "/api/admin/documents").json()["id"]
    mine = upload(api, person_headers, "notes.txt", b"Take with food.").json()["id"]
    fresh = upload(api, person_headers, "fresh.txt", b"Take with water.").json()["id"]
    _left_mid_reading(db, shared, "processing", started=old)
    _left_mid_reading(db, mine, "uploaded", added=old)
    _left_mid_reading(db, fresh, "processing", started=now - timedelta(minutes=2))

    assert fail_stale(db, now) == 2
    db.expire_all()
    for doc_id in (shared, mine):
        doc = db.get(Document, uuid.UUID(doc_id))
        assert doc is not None and doc.status == "failed" and doc.error == RESTARTED
    still = db.get(Document, uuid.UUID(fresh))
    assert still is not None and still.status == "processing"
    rows = api.get("/api/documents", headers=person_headers).json()
    assert any(r["id"] == mine and r["status"] == "failed" for r in rows)


def test_an_old_label_being_parsed_again_is_not_stale(api, db, admin, monkeypatch):
    """Reading counts from the start of the run, so a long parse of an old label is never taken as stale."""
    from cradle.ingest import pipeline

    _, headers = admin
    doc_id = upload(api, headers, "metformin.pdf", PDF, "/api/admin/documents").json()["id"]
    _left_mid_reading(db, doc_id, "ready", added=datetime.now(UTC) - timedelta(days=30))
    seen: list[bool] = []
    real = pipeline.lines_for

    def parsing(data, mime):
        doc = db.get(Document, uuid.UUID(doc_id))
        seen.append(pipeline.is_stale(doc, datetime.now(UTC) + timedelta(minutes=1)))
        return real(data, mime)

    monkeypatch.setattr(pipeline, "lines_for", parsing)
    assert api.post(f"/api/admin/documents/{doc_id}/reprocess", headers=headers).status_code == 200
    assert seen == [False]
