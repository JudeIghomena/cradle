"""PR 11: renaming a shared label, the bulk DailyMed import, catalogue search, body size caps and the
request id on every log line. DailyMed is an httpx mock transport; no request leaves the machine."""

import contextlib
import contextvars
import json
import logging
import uuid
from datetime import UTC, datetime

import httpx
import pytest
import structlog
from sqlalchemy import select

from cradle.admin.library import TITLE_RULE, BulkImporter, get_bulk_importer
from cradle.core.config import get_settings
from cradle.core.logging import in_request_context, log
from cradle.documents.dailymed import DailyMedClient, get_dailymed
from cradle.ingest.pipeline import RESTARTED_QUEUED, fail_stale, get_ingestor, is_stale
from cradle.models import AuditLog, Document
from tests.test_documents import ADMIN_EMAIL, PDF, account, upload
from tests.test_library import label
from tests.test_netops_library import SET_ID, FakeDailyMed


@pytest.fixture
def admin(db, settings):
    return account(db, settings, kind="admin", email=ADMIN_EMAIL)


@pytest.fixture
def fake_dailymed(api):
    fake = FakeDailyMed()
    client = DailyMedClient(transport=httpx.MockTransport(fake.handler))
    api.app.dependency_overrides[get_dailymed] = lambda: client
    return fake


def ids(n):
    return [str(uuid.uuid4()) for _ in range(n)]


def audits(db, action):
    return db.execute(select(AuditLog).where(AuditLog.action == action)).scalars().all()


# Rename


def rename(api, headers, doc_id, title):
    return api.patch(f"/api/admin/documents/{doc_id}", json={"title": title}, headers=headers)


def test_an_admin_renames_a_shared_label_and_the_change_is_audited(api, db, admin, fake_dailymed):
    _, headers = admin
    row = api.post("/api/admin/documents/dailymed", json={"set_id": SET_ID}, headers=headers).json()
    response = rename(api, headers, row["id"], "  Metformin 500 mg tablets  ")
    assert response.status_code == 200
    body = response.json()
    assert body["title"] == "Metformin 500 mg tablets"  # trimmed
    assert body["source"] == "DailyMed, set 4a0166c7"  # the source line stays
    (entry,) = audits(db, "document.rename")
    assert entry.target_id == row["id"]
    assert entry.details == {"from": "GLUCOPHAGE- metformin hydrochloride tablet", "to": body["title"]}


@pytest.mark.parametrize("title", ["", "   ", "x" * 201, "Line\nbreak", "Tab\there", "zero​width"])
def test_a_title_must_be_1_to_200_plain_characters(api, db, admin, title):
    _, headers = admin
    doc = label(db, admin, "warfarin")
    response = rename(api, headers, doc.id, title)
    assert response.status_code == 422 and response.json()["error"] == TITLE_RULE
    db.refresh(doc)
    assert doc.title != title
    assert rename(api, headers, doc.id, "x" * 200).status_code == 200


def test_a_persons_upload_cannot_be_renamed(api, db, admin, settings):
    _, headers = admin
    _, person = account(db, settings)
    doc_id = upload(api, person, "notes.txt", b"Take with food.").json()["id"]
    assert rename(api, headers, doc_id, "Mine now").status_code == 404
    assert rename(api, headers, uuid.uuid4(), "Nobody").status_code == 404
    assert audits(db, "document.rename") == []


# Bulk import


def bulk(api, headers, set_ids):
    return api.post("/api/admin/documents/dailymed/bulk", json={"set_ids": set_ids}, headers=headers)


def test_a_bulk_import_queues_rows_at_once_and_reports_what_it_skipped(api, db, admin):
    _, headers = admin
    shared = label(db, admin, "warfarin")
    shared.source_kind, shared.source_ref = "dailymed", SET_ID
    db.flush()
    queued: list[list[uuid.UUID]] = []

    class Held:
        def run(self, document_ids):
            queued.append(list(document_ids))

    api.app.dependency_overrides[get_bulk_importer] = lambda: Held()
    one, two = ids(2)
    response = bulk(api, headers, [f" {one.upper()} ", one, "not-a-set-id", SET_ID, two])
    assert response.status_code == 202
    assert response.json() == {
        "accepted": [one, two],
        "skipped": [
            {"set_id": one, "reason": "duplicate"},
            {"set_id": "not-a-set-id", "reason": "invalid"},
            {"set_id": SET_ID, "reason": "already shared"},
        ],
    }
    rows = db.execute(select(Document).where(Document.source_ref.in_([one, two]))).scalars().all()
    assert {(d.status, d.title, d.visibility, d.size_bytes) for d in rows} == {
        ("queued", f"DailyMed set {one[:8]}", "shared", 0),
        ("queued", f"DailyMed set {two[:8]}", "shared", 0),
    }
    assert len(queued) == 1 and set(queued[0]) == {d.id for d in rows}  # one worker for the whole list
    (entry,) = audits(db, "document.bulk_import")
    assert entry.details == {"count": 2, "skipped": 3}
    listed = api.get("/api/admin/library", headers=headers, params={"q": "DailyMed set"}).json()
    assert {r["status"] for r in listed["rows"]} == {"queued"}


def test_the_worker_imports_each_label_and_a_failure_moves_on(api, db, admin, fake_dailymed, store):
    _, headers = admin
    good, missing, also_good = ids(3)
    real = fake_dailymed.handler

    def handler(request):
        if missing in str(request.url):
            fake_dailymed.requests.append(request)
            return httpx.Response(404)
        return real(request)

    client = DailyMedClient(transport=httpx.MockTransport(handler))
    api.app.dependency_overrides[get_dailymed] = lambda: client
    assert bulk(api, headers, [good, missing, also_good]).status_code == 202
    db.expire_all()
    docs = {d.source_ref: d for d in db.execute(select(Document)).scalars() if d.source_ref}
    for set_id in (good, also_good):
        doc = docs[set_id]
        assert doc.status == "ready" and doc.title == "GLUCOPHAGE- metformin hydrochloride tablet"
        assert store.objects[doc.r2_key] == (PDF, "application/pdf") and doc.size_bytes == len(PDF)
    failed = docs[missing]
    assert failed.status == "failed" and failed.error and "DailyMed" in failed.error
    assert failed.r2_key not in store.objects
    uploads = audits(db, "document.shared_upload")
    assert sorted(e.details["set_id"] for e in uploads) == sorted([good, also_good])
    # Never read from DailyMed: reprocess fetches it by its set id (review A1), once DailyMed has it.
    api.app.dependency_overrides[get_dailymed] = lambda: DailyMedClient(transport=httpx.MockTransport(real))
    response = api.post(f"/api/admin/documents/{failed.id}/reprocess", headers=headers)
    assert response.status_code == 200
    db.expire_all()
    again = db.get(Document, failed.id)
    assert again is not None and again.status == "ready" and again.size_bytes == len(PDF)
    assert store.objects[again.r2_key] == (PDF, "application/pdf")


def test_a_label_renamed_while_queued_keeps_its_new_title(api, db, admin, fake_dailymed, store):
    """Review A5: the worker overwrites only the placeholder title."""
    _, headers = admin
    held: list[list[uuid.UUID]] = []

    class Held:
        def run(self, document_ids):
            held.append(list(document_ids))

    api.app.dependency_overrides[get_bulk_importer] = lambda: Held()
    (set_id,) = ids(1)
    assert bulk(api, headers, [set_id]).status_code == 202
    doc = db.execute(select(Document).where(Document.source_ref == set_id)).scalar_one()
    assert rename(api, headers, doc.id, "Metformin, our copy").status_code == 200
    overrides = api.app.dependency_overrides
    importer = BulkImporter(
        ingestor=overrides[get_ingestor](store), dailymed=overrides[get_dailymed](), settings=get_settings()
    )
    importer.run(held[0])
    db.expire_all()
    done = db.get(Document, doc.id)
    assert done is not None and (done.status, done.error) == ("ready", None)
    assert done.title == "Metformin, our copy"


def test_deleting_a_queued_label_with_no_file_works(api, db, admin):
    _, headers = admin

    class Held:
        def run(self, document_ids):
            return None

    api.app.dependency_overrides[get_bulk_importer] = lambda: Held()
    (set_id,) = ids(1)
    assert bulk(api, headers, [set_id]).status_code == 202
    doc = db.execute(select(Document).where(Document.source_ref == set_id)).scalar_one()
    assert api.delete(f"/api/admin/documents/{doc.id}", headers=headers).status_code == 204
    assert db.execute(select(Document).where(Document.source_ref == set_id)).scalar_one_or_none() is None


def test_a_bulk_import_has_its_own_allowance_of_one_per_ten_minutes(api, db, admin, fake_dailymed):
    _, headers = admin
    assert bulk(api, headers, ids(1)).status_code == 202
    again = bulk(api, headers, ids(1))
    assert again.status_code == 429


def test_a_bulk_import_that_queues_nothing_does_not_spend_the_allowance(api, db, admin, fake_dailymed):
    """Review A4."""
    _, headers = admin
    nothing = bulk(api, headers, ["not-a-set-id"])
    assert nothing.status_code == 202 and nothing.json()["accepted"] == []
    assert bulk(api, headers, ids(1)).status_code == 202
    # The single import still has its own allowance.
    assert (
        api.post("/api/admin/documents/dailymed", json={"set_id": SET_ID}, headers=headers).status_code == 201
    )


@pytest.mark.parametrize("set_ids", [[], ["x"] * 51, ["a" * 101]])
def test_a_bulk_import_takes_1_to_50_short_strings(api, admin, set_ids):
    _, headers = admin
    assert bulk(api, headers, set_ids).status_code == 422


def test_bulk_import_and_rename_are_admin_only(api, db, settings):
    _, person = account(db, settings)
    assert bulk(api, person, ids(1)).status_code == 403
    assert rename(api, person, uuid.uuid4(), "x").status_code == 403


def test_startup_fails_a_queued_label_a_restart_left_behind(api, db, admin):
    _, headers = admin

    class Held:
        def run(self, document_ids):
            return None

    api.app.dependency_overrides[get_bulk_importer] = lambda: Held()
    (set_id,) = ids(1)
    assert bulk(api, headers, [set_id]).status_code == 202
    doc = db.execute(select(Document).where(Document.source_ref == set_id)).scalar_one()
    now = datetime.now(UTC)
    assert not is_stale(doc, now)
    # A queued row fails at startup whatever its age (review A1): its worker died with the process.
    assert fail_stale(db, now) == 1
    db.refresh(doc)
    assert doc.status == "failed" and doc.error == RESTARTED_QUEUED


# Catalogue search


def test_the_catalogue_searches_titles_and_pages(api, db, settings, admin):
    _, headers = account(db, settings)
    for title in ("warfarin", "warfarin sodium", "metformin", "100% juice_label"):
        doc = label(db, admin, "metformin")
        doc.title = title
    db.flush()

    def page(**params):
        response = api.get("/api/library/catalogue", headers=headers, params=params)
        assert response.status_code == 200
        return response.json()

    found = page(q="  WARFARIN ")
    assert found["total"] == 2 and [r["title"] for r in found["rows"]] == ["warfarin", "warfarin sodium"]
    assert page(q="%")["total"] == 1 and page(q="_")["total"] == 1  # wildcards are matched literally
    first = page(limit=2)
    second = page(limit=2, offset=2)
    assert first["total"] == second["total"] == 4
    assert [r["title"] for r in first["rows"] + second["rows"]] == sorted(
        ["warfarin", "warfarin sodium", "metformin", "100% juice_label"]
    )
    assert len(page()["rows"]) == 4  # default limit 24


@pytest.mark.parametrize("params", [{"q": "x" * 101}, {"limit": 0}, {"limit": 51}, {"offset": -1}])
def test_catalogue_parameters_are_bounded(api, db, settings, params):
    _, headers = account(db, settings)
    assert api.get("/api/library/catalogue", headers=headers, params=params).status_code == 422


# Body size caps


def test_a_json_body_over_64_kb_is_refused_before_it_is_read(api, db, settings):
    _, headers = account(db, settings)
    big = json.dumps({"question": "x" * (64 * 1024)})
    response = api.post("/api/chat", content=big, headers={**headers, "Content-Type": "application/json"})
    assert response.status_code == 413 and response.json()["error"] == "This request is too large."


def test_a_chunked_json_body_is_refused(api, db, settings):
    _, headers = account(db, settings)

    def chunks():
        yield b'{"question": "hi"}'

    response = api.post(
        "/api/chat", content=chunks(), headers={**headers, "Content-Type": "application/json"}
    )
    assert response.status_code == 411


# Request id on every log line


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list[dict] = []

    def emit(self, record):
        with contextlib.suppress(ValueError):  # a line that is not JSON is not ours
            self.lines.append(json.loads(record.getMessage()))


@pytest.fixture
def lines():
    handler = Lines()
    logger = logging.getLogger("cradle")
    logger.addHandler(handler)
    yield handler.lines
    logger.removeHandler(handler)


def test_a_route_line_and_its_ingest_task_line_carry_the_request_id(api, db, settings, lines):
    _, headers = account(db, settings)
    response = upload(api, headers, "notes.txt", b"Take with food.")
    request_id = response.headers["X-Request-Id"]
    by_event = {line["event"]: line for line in lines}
    assert by_event["document.uploaded"]["request_id"] == request_id
    assert by_event["ingest.ready"]["request_id"] == request_id


def test_a_background_task_keeps_the_request_id_wherever_it_runs(lines):
    structlog.contextvars.bind_contextvars(request_id="r1", path="/api/documents")
    task = in_request_context(lambda: log.info("task.ran"))
    structlog.contextvars.clear_contextvars()  # the request ended
    contextvars.Context().run(task)  # a worker with none of the request's context
    log.info("after.task")
    by_event = {line["event"]: line for line in lines}
    assert by_event["task.ran"]["request_id"] == "r1"
    assert "request_id" not in by_event["after.task"]  # the task's binding did not leak out
