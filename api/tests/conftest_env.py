"""Test environment. Imported first by conftest, before any cradle module reads settings."""

import os
import secrets

os.environ.update(
    {
        "ENVIRONMENT": "test",
        "DATABASE_URL": os.environ.get("TEST_DATABASE_URL", "postgresql:///cradle_test"),
        "JWT_SECRET": secrets.token_urlsafe(48),
        "PROXY_SHARED_SECRET": secrets.token_urlsafe(48),
        "APP_HOST": "app.test",
        "ADMIN_HOST": "netops.test",
        "GOOGLE_CLIENT_ID": "test-client-id.apps.googleusercontent.com",
        "GOOGLE_CLIENT_SECRET": "test-client-secret",
        "ADMIN_EMAILS": "ops-ada@cradlenest.app",
        "SIGNUP_MODE": "open",
        # The fake bag of words embedder scores lower than Voyage; the keyword floor is tuned on the eval set
        # with real vectors (evals/retrieval.py) and tested on its own in test_retrieval.py.
        "RETRIEVAL_KEYWORD_MIN_SIMILARITY": "0.05",
    }
)

CLIENT_ID = os.environ["GOOGLE_CLIENT_ID"]


def edge_headers(host: str = "app.test", origin: bool = False) -> dict[str, str]:
    """Headers the Worker adds to every proxied request."""
    headers = {
        "X-Cradle-Proxy": os.environ["PROXY_SHARED_SECRET"],
        "X-Cradle-Host": host,
    }
    if origin:
        headers["Origin"] = f"http://{host}"
    return headers
