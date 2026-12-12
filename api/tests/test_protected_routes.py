"""Every /api route needs a session unless it is on the short public list (Security.md promise).

Two checks: a static one (the route's dependency tree includes current_user) and a behavioural one
(calling it with no session returns 401). The behavioural check holds even if FastAPI changes how it
stores included routers, which is why the static walk alone is not trusted.
"""

import re
import uuid

import pytest
from fastapi import HTTPException
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.datastructures import Headers
from starlette.routing import BaseRoute

from cradle.admin import router as admin_router
from cradle.auth.deps import current_user, require_admin
from cradle.auth.routes import PUBLIC_ROUTES
from cradle.main import create_app
from tests.conftest import make_app
from tests.conftest_env import edge_headers


def _depends_on(dependant: Dependant, target: object) -> bool:
    return any(d.call is target or _depends_on(d, target) for d in dependant.dependencies)


def _flatten(routes: list[BaseRoute]) -> list[APIRoute]:
    """FastAPI 0.16x keeps included routers as lazy wrappers holding the original router."""
    found: list[APIRoute] = []
    for route in routes:
        if isinstance(route, APIRoute):
            found.append(route)
        elif hasattr(route, "original_router"):
            found.extend(_flatten(route.original_router.routes))
    return found


def _api_routes() -> list[APIRoute]:
    routes = [r for r in _flatten(create_app().routes) if r.path.startswith("/api")]
    assert routes, "found no /api routes; the walk no longer matches how FastAPI stores routers"
    return routes


def test_every_api_route_depends_on_current_user():
    unprotected = [
        r.path
        for r in _api_routes()
        if r.path not in PUBLIC_ROUTES and not _depends_on(r.dependant, current_user)
    ]
    assert unprotected == []


def test_every_api_route_refuses_a_request_without_a_session(db):
    with TestClient(make_app(db)) as client:
        for route in _api_routes():
            if route.path in PUBLIC_ROUTES:
                continue
            path = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), route.path)
            for method in sorted(route.methods or ()):
                response = client.request(method, path, headers=edge_headers(origin=True), json={})
                assert response.status_code == 401, f"{method} {route.path} answered {response.status_code}"


def test_public_list_has_no_stale_entries():
    assert {r.path for r in _api_routes()} >= PUBLIC_ROUTES


def test_every_admin_route_depends_on_require_admin():
    unguarded = [
        r.path
        for r in _api_routes()
        if r.path.startswith("/api/admin") and not _depends_on(r.dependant, require_admin)
    ]
    assert unguarded == []
    assert any(d.dependency is require_admin for d in admin_router.dependencies)


class _Req:
    def __init__(self, host: str):
        self.headers = Headers(edge_headers(host))


@pytest.mark.parametrize(("kind", "host"), [("user", "netops.test"), ("admin", "app.test")])
def test_require_admin_refuses_the_wrong_kind_or_host(kind, host):
    from cradle.models import User

    with pytest.raises(HTTPException) as refused:
        require_admin(_Req(host), User(kind=kind))  # type: ignore[arg-type]
    assert refused.value.status_code == 403
