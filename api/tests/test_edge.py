"""The API trusts only requests that came through the Worker, on a known host, from a same origin page."""

from fastapi.testclient import TestClient

from tests.conftest import make_app
from tests.conftest_env import edge_headers


def test_healthz_is_public_and_checks_the_database(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_request_without_proxy_secret_is_refused(client):
    response = client.get("/api/anything", headers={"X-Cradle-Host": "app.test"})
    assert response.status_code == 404
    assert response.json()["error"] == "Not found"


def test_wrong_proxy_secret_is_refused(client):
    headers = edge_headers() | {"X-Cradle-Proxy": "x" * 64}
    assert client.get("/api/anything", headers=headers).status_code == 404


def test_unknown_public_host_is_refused(client):
    assert client.get("/api/anything", headers=edge_headers(host="evil.example")).status_code == 404


def test_unsafe_method_without_origin_is_blocked(client):
    response = client.post("/api/anything", headers=edge_headers())
    assert response.status_code == 403


def test_unsafe_method_from_other_origin_is_blocked(client):
    headers = edge_headers() | {"Origin": "http://netops.test"}
    assert client.post("/api/anything", headers=headers).status_code == 403


def test_same_origin_post_passes_the_edge_guard(client):
    # Reaches routing (404 because the route does not exist yet), not the guard's 403.
    response = client.post("/api/anything", headers=edge_headers(origin=True))
    assert response.status_code == 404


def test_security_headers_and_request_id_on_every_response(client):
    response = client.get("/healthz", headers={"X-Request-Id": "abc12345-req"})
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"] == "abc12345-req"


def test_malformed_request_id_is_replaced(client):
    response = client.get("/healthz", headers={"X-Request-Id": "<script>"})
    assert response.headers["x-request-id"] != "<script>"
    assert len(response.headers["x-request-id"]) == 32


def test_errors_are_generic_with_request_id(client):
    body = client.get("/api/missing", headers=edge_headers()).json()
    assert set(body) == {"error", "request_id"}
    assert "Traceback" not in body["error"]


def test_unhandled_error_is_generic_and_keeps_security_headers(db):
    app = make_app(db)

    @app.get("/api/boom")
    def boom() -> None:
        raise RuntimeError("internal detail that must not leak")

    with TestClient(app, raise_server_exceptions=False) as c:
        response = c.get("/api/boom", headers=edge_headers() | {"X-Request-Id": "boom1234-req"})
    assert response.status_code == 500
    assert "internal detail" not in response.text
    assert response.json()["request_id"] == "boom1234-req"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-request-id"] == "boom1234-req"
