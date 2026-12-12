"""A stand-in for Google's token and key endpoints, so sign in is tested end to end with no network.

It signs real RS256 ID tokens with a key made for the test run, serves the matching JWKS, and checks the
PKCE verifier against the challenge the browser was sent, as Google does.
"""

import base64
import hashlib
import json
import time
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from cradle.auth.google import JWKS_URL, TOKEN_URL
from cradle.auth.sessions import SIGNIN_COOKIE
from tests.conftest_env import CLIENT_ID, edge_headers

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class GoogleStub:
    kid = "test-key-1"

    def __init__(self) -> None:
        jwk = json.loads(RSAAlgorithm.to_jwk(_KEY.public_key()))
        jwk.update(kid=self.kid, use="sig", alg="RS256")
        self.jwks = {"keys": [jwk]}
        self.claims: dict[str, Any] = {}
        self.expected_challenge = ""
        self.token_calls = 0

    def id_token(self, claims: dict[str, Any], kid: str | None = None) -> str:
        return jwt.encode(claims, _KEY, algorithm="RS256", headers={"kid": kid or self.kid})

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == JWKS_URL:
            return httpx.Response(200, json=self.jwks)
        if url == TOKEN_URL:
            self.token_calls += 1
            form = parse_qs(request.content.decode())
            verifier = form["code_verifier"][0]
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            )
            if challenge != self.expected_challenge or form["client_id"][0] != CLIENT_ID:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"id_token": self.id_token(self.claims)})
        return httpx.Response(404)


def default_claims(nonce: str, /, **overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "google-sub-ana",
        "email": "ana.reyes@example.com",
        "email_verified": True,
        "name": "Ana Reyes",
        "iat": now,
        "exp": now + 600,
        "nonce": nonce,
    }
    claims.update(overrides)
    return claims


def cookie_from(response: httpx.Response, name: str) -> str | None:
    for header in response.headers.get_list("set-cookie"):
        jar: SimpleCookie = SimpleCookie()
        jar.load(header)
        if name in jar:
            return jar[name].value
    return None


def set_cookie_header(response: httpx.Response, name: str) -> str:
    return next(h for h in response.headers.get_list("set-cookie") if h.startswith(f"{name}="))


def sign_in(
    client: Any, google: GoogleStub, host: str = "app.test", **claim_overrides: Any
) -> httpx.Response:
    """Runs the browser's half of the flow: start, then Google's redirect back to the callback."""
    start = client.get("/api/auth/google/start", headers=edge_headers(host), follow_redirects=False)
    assert start.status_code == 302, start.text
    query = parse_qs(urlparse(start.headers["location"]).query)
    google.expected_challenge = query["code_challenge"][0]
    google.claims = default_claims(query["nonce"][0], **claim_overrides)
    pending = cookie_from(start, SIGNIN_COOKIE)
    return client.get(
        "/api/auth/google/callback",
        params={"code": "auth-code-1", "state": query["state"][0]},
        headers=edge_headers(host) | {"Cookie": f"{SIGNIN_COOKIE}={pending}"},
        follow_redirects=False,
    )
