"""Google OpenID Connect: authorization URL, code exchange and ID token checks.

The code exchange is a single POST made with httpx. ID tokens are verified with PyJWT against Google's
published keys. The httpx transport can be swapped, so tests run against a stub with no network.
"""

import base64
import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from cradle.core.config import get_settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105  (a URL, not a secret)
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ["https://accounts.google.com", "accounts.google.com"]
JWKS_TTL_SECONDS = 3600


class GoogleError(Exception):
    """Sign in with Google failed. The reason goes to the server log, never to the browser."""


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    email_verified: bool
    name: str
    # Seconds since the epoch when the person last entered their password at Google. Present when the
    # request asked for max_age (the owner step up for adding an admin); null otherwise.
    auth_time: int | None = None
    # When Google issued the ID token (seconds since the epoch); required by verify_id_token.
    issued_at: int | None = None
    # Profile photo URL; downloaded only through auth/avatars.py, which allowlists Google's photo hosts.
    picture: str | None = None


def new_pkce_pair() -> tuple[str, str]:
    """PKCE verifier and its S256 challenge (RFC 7636)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class GoogleClient:
    def __init__(self, client_id: str, client_secret: str, transport: httpx.BaseTransport | None = None):
        self.client_id = client_id
        self._client_secret = client_secret
        self._http = httpx.Client(transport=transport, timeout=10.0)
        self._keys: dict[str, Any] = {}
        self._keys_at = 0.0
        self._lock = threading.Lock()

    def authorization_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        nonce: str,
        code_challenge: str,
        step_up_hint: str | None = None,
    ) -> str:
        """step_up_hint: the signed in owner's email. Asks Google for a new sign in on that account
        (documented select_account prompt, max_age 0, login_hint). The callback checks the result itself:
        same Google subject, a fresh ID token and a round trip within 5 minutes."""
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
        if step_up_hint is not None:
            params.update(prompt="select_account", max_age="0", login_hint=step_up_hint)
        return f"{AUTH_URL}?{urlencode(params)}"

    def exchange_code(self, *, code: str, redirect_uri: str, code_verifier: str) -> str:
        try:
            response = self._http.post(
                TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": self.client_id,
                    "client_secret": self._client_secret,
                    "code_verifier": code_verifier,
                },
            )
        except httpx.HTTPError as exc:
            raise GoogleError("token endpoint unreachable") from exc
        if response.status_code != 200:
            raise GoogleError(f"token endpoint returned {response.status_code}")
        id_token = response.json().get("id_token")
        if not isinstance(id_token, str):
            raise GoogleError("token response had no id_token")
        return id_token

    def _signing_key(self, kid: str) -> Any:
        with self._lock:
            stale = time.monotonic() - self._keys_at > JWKS_TTL_SECONDS
            if stale or kid not in self._keys:  # Google rotates keys; refetch once on an unknown kid.
                try:
                    response = self._http.get(JWKS_URL)
                    response.raise_for_status()
                    jwks = jwt.PyJWKSet.from_dict(response.json())
                except (httpx.HTTPError, jwt.PyJWTError, ValueError) as exc:
                    raise GoogleError("could not load Google signing keys") from exc
                self._keys = {k.key_id: k.key for k in jwks.keys if k.key_id}
                self._keys_at = time.monotonic()
            if kid not in self._keys:
                raise GoogleError("id token signed with an unknown key")
            return self._keys[kid]

    def verify_id_token(self, id_token: str, *, nonce: str) -> GoogleIdentity:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise GoogleError("malformed id token") from exc
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise GoogleError("id token has an unexpected algorithm or key id")
        try:
            claims = jwt.decode(
                id_token,
                key=self._signing_key(header["kid"]),
                algorithms=["RS256"],
                audience=self.client_id,
                issuer=ISSUERS,
                options={"require": ["exp", "iat", "iss", "aud", "sub", "email"]},
                leeway=30,
            )
        except jwt.PyJWTError as exc:
            raise GoogleError(f"id token rejected: {type(exc).__name__}") from exc
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise GoogleError("nonce mismatch")
        auth_time = claims.get("auth_time")
        picture = claims.get("picture")
        return GoogleIdentity(
            sub=str(claims["sub"]),
            email=str(claims["email"]).strip().lower(),
            email_verified=claims.get("email_verified") is True,
            name=str(claims.get("name", ""))[:200],
            auth_time=auth_time if isinstance(auth_time, int) and not isinstance(auth_time, bool) else None,
            issued_at=int(claims["iat"]) if isinstance(claims["iat"], (int, float)) else None,
            picture=picture if isinstance(picture, str) and len(picture) <= 2048 else None,
        )


@lru_cache
def get_google() -> GoogleClient:
    settings = get_settings()
    return GoogleClient(settings.google_client_id, settings.google_client_secret.get_secret_value())
