"""Upload, list, read and delete documents (Phase 2.1), including the IDOR probes."""

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cradle.auth.sessions import SESSION_COOKIE, issue_session
from cradle.documents.files import clean_filename
from cradle.models import AuditLog, Document, User
from cradle.storage import get_store
from tests.conftest import make_app
from tests.conftest_env import edge_headers

LABELS = Path(__file__).resolve().parents[2] / "eval" / "labels"
ADMIN_EMAIL = "ops-ada@cradlenest.app"


def account(db, settings, kind: str = "user", email: str | None = None) -> tuple[User, dict[str, str]]:
    user = User(
        google_sub=f"sub-{uuid.uuid4()}",
        email=email or f"{uuid.uuid4().hex[:8]}@example.com",
        name="Test",
        kind=kind,
    )
    db.add(user)
    db.flush()
    token, _ = issue_session(user.id, kind, user.session_epoch, settings)
    host = "netops.test" if kind == "admin" else "app.test"
    return user, edge_headers(host, origin=True) | {"Cookie": f"{SESSION_COOKIE}={token}"}


def upload(api, headers, name: str, data: bytes, path: str = "/api/documents"):
    return api.post(path, headers=headers, files={"file": (name, data, "application/octet-stream")})


PDF = (LABELS / "metformin.pdf").read_bytes()


# Happy paths


def test_a_pdf_label_is_stored_under_a_random_key(api, db, settings, store):
    _, headers = account(db, settings)
    response = upload(api, headers, "metformin.pdf", PDF)
    assert response.status_code == 201
    body = response.json()
    assert body["mime_type"] == "application/pdf" and body["page_count"] == 23
    assert body["status"] == "uploaded" and body["visibility"] == "private" and body["mine"] is True
    assert body["title"] == "metformin"
    doc = db.get(Document, uuid.UUID(body["id"]))
    assert doc is not None and "metformin" not in doc.r2_key
    assert store.objects[doc.r2_key] == (PDF, "application/pdf")
    assert "r2_key" not in body


@pytest.mark.parametrize(("name", "mime"), [("notes.md", "text/markdown"), ("notes.txt", "text/plain")])
def test_text_and_markdown_are_accepted(api, db, settings, name, mime):
    _, headers = account(db, settings)
    response = upload(api, headers, name, b"# Dosage\n2.1 Adults: 500 mg twice daily.\n")
    assert response.status_code == 201 and response.json()["mime_type"] == mime


@pytest.mark.parametrize("name", ["../../etc/passwd.txt", "..\\..\\windows\\passwd.txt"])
def test_the_file_name_cannot_carry_a_path(api, db, settings, name):
    _, headers = account(db, settings)
    assert upload(api, headers, name, b"hello").json()["filename"] == "passwd.txt"


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("pass\x07wd.txt", "passwd.txt"),
        ("a\nb.txt", "ab.txt"),
        ("", "Untitled"),
        (None, "Untitled"),
        ("x" * 400 + ".pdf", "x" * 300),
    ],
)
def test_file_names_lose_control_characters_and_are_capped(raw, clean):
    assert clean_filename(raw) == clean


# Refusals


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("label.pdf", b"MZ\x90\x00\x03\x00\x00\x00"),  # a Windows program renamed to .pdf
        ("photo.txt", b"\x89PNG\r\n\x1a\n\x00\x00"),  # binary with a text name
        ("latin.txt", "café".encode("latin-1")),  # not UTF-8
        ("empty.pdf", b""),
    ],
    ids=["program-named-pdf", "binary-named-txt", "not-utf8", "empty"],
)
def test_the_type_is_decided_by_content_not_name(api, db, settings, store, name, data):
    _, headers = account(db, settings)
    response = upload(api, headers, name, data)
    assert response.status_code == 422
    assert store.objects == {} and db.execute(select(Document)).first() is None


@pytest.mark.parametrize(
    ("name", "data", "says"),
    [
        ("label.pdf", b"Plain words, not a PDF at all.\n", "says PDF"),
        ("LABEL.PDF", b"# Markdown pretending\n", "says PDF"),
        ("notes.txt", PDF, "says text"),
        ("notes.md", PDF, "says text"),
    ],
    ids=["text-named-pdf", "upper-case-pdf", "pdf-named-txt", "pdf-named-md"],
)
def test_a_name_that_disagrees_with_the_bytes_is_refused(api, db, settings, store, name, data, says):
    # Grand Masters phase 2: a text file named .pdf used to be stored as text/plain.
    _, headers = account(db, settings)
    response = upload(api, headers, name, data)
    assert response.status_code == 422 and says in response.json()["error"]
    assert store.objects == {} and db.execute(select(Document)).first() is None


@pytest.mark.parametrize(("name", "mime"), [("label", "application/pdf"), ("label.bin", "application/pdf")])
def test_a_name_without_a_known_extension_is_decided_by_its_bytes(api, db, settings, name, mime):
    _, headers = account(db, settings)
    response = upload(api, headers, name, PDF)
    assert response.status_code == 201 and response.json()["mime_type"] == mime


def test_a_damaged_pdf_is_refused(api, db, settings):
    _, headers = account(db, settings)
    response = upload(api, headers, "broken.pdf", b"%PDF-1.7\n" + b"x" * 200)
    assert response.status_code == 422 and "could not be read" in response.json()["error"]


def test_a_file_over_the_size_limit_is_refused(api, db, settings, store, monkeypatch):
    monkeypatch.setattr(settings, "upload_max_bytes", 1000)
    _, headers = account(db, settings)
    response = upload(api, headers, "big.txt", b"a" * 1001)
    assert response.status_code == 413 and store.objects == {}
    assert upload(api, headers, "ok.txt", b"a" * 1000).status_code == 201


def test_a_pdf_over_the_page_limit_is_refused(api, db, settings, monkeypatch):
    monkeypatch.setattr(settings, "upload_max_pages", 22)
    _, headers = account(db, settings)
    response = upload(api, headers, "metformin.pdf", PDF)
    assert response.status_code == 422 and "23 pages" in response.json()["error"]


def test_upload_answers_503_until_storage_is_set_up(db, settings):
    _, headers = account(db, settings)
    with TestClient(make_app(db)) as plain:  # no store override, and no R2 settings in tests
        assert upload(plain, headers, "a.txt", b"hi").status_code == 503


def test_a_row_that_cannot_be_written_leaves_no_file(db, settings, store, monkeypatch):
    _, headers = account(db, settings)
    app = make_app(db)
    app.dependency_overrides[get_store] = lambda: store

    def fail() -> None:
        raise RuntimeError("database went away")

    monkeypatch.setattr(db, "commit", fail)
    with TestClient(app, raise_server_exceptions=False) as c:
        response = upload(c, headers, "a.txt", b"hi")
    assert response.status_code == 500 and "database" not in response.text
    assert store.objects == {}


# Isolation (IDOR probes)


def test_another_users_document_is_invisible(api, db, settings):
    _, ana = account(db, settings)
    _, ben = account(db, settings)
    doc_id = upload(api, ana, "a.txt", b"ana's notes").json()["id"]
    assert api.get(f"/api/documents/{doc_id}", headers=ben).status_code == 404
    assert api.get("/api/documents", headers=ben).json() == []
    assert api.delete(f"/api/documents/{doc_id}", headers=ben).status_code == 404
    assert api.get(f"/api/documents/{doc_id}", headers=ana).status_code == 200


def test_a_missing_and_a_foreign_document_answer_the_same(api, db, settings):
    _, ana = account(db, settings)
    _, ben = account(db, settings)
    foreign = api.get(f"/api/documents/{upload(api, ana, 'a.txt', b'x').json()['id']}", headers=ben)
    missing = api.get(f"/api/documents/{uuid.uuid4()}", headers=ben)
    assert (foreign.status_code, foreign.json()["error"]) == (missing.status_code, missing.json()["error"])


def test_documents_need_a_session(api):
    assert api.get("/api/documents", headers=edge_headers()).status_code == 401
    response = api.post("/api/documents", headers=edge_headers(origin=True), files={"file": ("a.txt", b"x")})
    assert response.status_code == 401


def test_owner_deletes_their_document_and_its_file(api, db, settings, store):
    _, ana = account(db, settings)
    doc_id = upload(api, ana, "a.txt", b"x").json()["id"]
    assert api.delete(f"/api/documents/{doc_id}", headers=ana).status_code == 204
    assert store.objects == {} and api.get(f"/api/documents/{doc_id}", headers=ana).status_code == 404


# Shared library


def test_admin_shares_a_label_that_users_add_and_remove_without_deleting_it(api, db, settings, store):
    admin, ada = account(db, settings, kind="admin", email=ADMIN_EMAIL)
    _, ben = account(db, settings)
    response = upload(
        api, ada, "warfarin.pdf", (LABELS / "warfarin.pdf").read_bytes(), "/api/admin/documents"
    )
    assert response.status_code == 201 and response.json()["visibility"] == "shared"
    doc_id = response.json()["id"]
    assert db.execute(select(AuditLog).where(AuditLog.action == "document.shared_upload")).scalar_one()
    # A catalogue entry until Ben adds it.
    assert api.get("/api/documents", headers=ben).json() == []
    assert [c["id"] for c in api.get("/api/library/catalogue", headers=ben).json()["rows"]] == [doc_id]
    assert api.post(f"/api/library/{doc_id}", headers=ben).status_code == 201
    [seen] = api.get("/api/documents", headers=ben).json()
    assert seen["id"] == doc_id and seen["mine"] is False and seen["kind"] == "label"
    # Removing it takes it out of Ben's library only: the label and its file stay.
    assert api.delete(f"/api/documents/{doc_id}", headers=ben).status_code == 204
    assert api.get("/api/documents", headers=ben).json() == []
    assert db.get(Document, uuid.UUID(doc_id)) is not None and store.objects
    assert api.delete(f"/api/admin/documents/{doc_id}", headers=ada).status_code == 204
    assert store.objects == {}


def test_a_user_cannot_use_the_shared_upload(api, db, settings):
    _, ben = account(db, settings)
    assert upload(api, ben, "a.txt", b"x", "/api/admin/documents").status_code in (401, 403)


# Review fixes: upload limits


def test_uploads_are_limited_per_hour(api, db, settings):
    from cradle.core.throttle import SlidingWindow

    api.app.state.upload_throttle = SlidingWindow(1, 3600)
    _, ana = account(db, settings)
    assert upload(api, ana, "a.txt", b"one").status_code == 201
    second = upload(api, ana, "b.txt", b"two")
    assert second.status_code == 429 and "an hour" in second.json()["error"]
    _, ben = account(db, settings)
    assert upload(api, ben, "c.txt", b"three").status_code == 201  # each user has their own allowance


def test_a_user_can_keep_a_limited_number_of_documents(api, db, settings, monkeypatch):
    monkeypatch.setattr(settings, "documents_per_user", 1)
    _, ana = account(db, settings)
    first = upload(api, ana, "a.txt", b"one")
    refused = upload(api, ana, "b.txt", b"two")
    assert refused.status_code == 409 and "up to 1 documents" in refused.json()["error"]
    api.delete(f"/api/documents/{first.json()['id']}", headers=ana)
    assert upload(api, ana, "b.txt", b"two").status_code == 201
