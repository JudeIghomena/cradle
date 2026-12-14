"""Every branch of decide_sign_in, without a database or network (policy.py is pure)."""

import pytest

from cradle.auth.google import GoogleIdentity
from cradle.auth.policy import decide_sign_in
from cradle.models import User

ADMIN = "ops-ada@cradlenest.app"
PERSON = "ana.reyes@example.com"


def identity(email: str, verified: bool = True) -> GoogleIdentity:
    return GoogleIdentity(sub="sub-1", email=email, email_verified=verified, name="Someone")


def account(kind: str, active: bool = True) -> User:
    return User(google_sub="sub-1", email="x@example.com", name="Someone", kind=kind, is_active=active)


CASES = [
    # (email, scope, existing account, invite mode, invited, allowed, reason or kind)
    (PERSON, "user", None, False, False, True, "user"),
    (PERSON, "user", None, True, False, False, "Not invited, sign up is invite only"),
    (PERSON, "user", None, True, True, True, "user"),
    (PERSON, "user", account("user"), True, False, True, "user"),  # returning users skip the invite check
    (PERSON, "user", account("user", active=False), False, False, False, "Account is disabled"),
    (ADMIN, "user", None, False, False, False, "Admin account, admins sign in on netops"),
    # An admin account whose email was later removed from the list is still an admin account.
    (PERSON, "user", account("admin"), False, False, False, "Admin account, admins sign in on netops"),
    (ADMIN, "admin", None, False, False, True, "admin"),
    (PERSON, "admin", None, False, False, False, "Personal account, not on the admin list"),
    # A user account whose email was later added to the admin list stays a user account.
    (ADMIN, "admin", account("user"), False, False, False, "This Google account is a user account"),
    (ADMIN, "admin", account("admin", active=False), False, False, False, "Admin account is disabled"),
]


@pytest.mark.parametrize(("email", "scope", "existing", "invite_mode", "invited", "allowed", "expect"), CASES)
def test_decide_sign_in(settings, monkeypatch, email, scope, existing, invite_mode, invited, allowed, expect):
    monkeypatch.setattr(settings, "signup_mode", "invite" if invite_mode else "open")
    decision = decide_sign_in(identity(email), scope, settings=settings, existing=existing, invited=invited)
    assert decision.allowed is allowed
    assert (decision.kind if allowed else decision.reason) == expect


@pytest.mark.parametrize("scope", ["user", "admin"])
def test_unverified_email_is_refused_everywhere(settings, scope):
    email = ADMIN if scope == "admin" else PERSON
    decision = decide_sign_in(
        identity(email, verified=False), scope, settings=settings, existing=None, invited=True
    )
    assert (decision.allowed, decision.reason) == (False, "Google has not verified this email")


PORTAL_ADMIN = "ops-tunde@cradlenest.app"

GRANT_CASES = [
    # (email, scope, existing account, active portal grant, allowed, reason or kind)
    (PORTAL_ADMIN, "admin", None, True, True, "admin"),
    (PORTAL_ADMIN, "admin", account("admin"), True, True, "admin"),
    # Removed (or never granted): refused on netops, like any personal account.
    (PORTAL_ADMIN, "admin", account("admin"), False, False, "Personal account, not on the admin list"),
    (PORTAL_ADMIN, "admin", account("admin", active=False), True, False, "Admin account is disabled"),
    (PORTAL_ADMIN, "admin", account("user"), True, False, "This Google account is a user account"),
    # A granted email can never become a user account on the app host.
    (PORTAL_ADMIN, "user", None, True, False, "Admin account, admins sign in on netops"),
]


@pytest.mark.parametrize(("email", "scope", "existing", "granted", "allowed", "expect"), GRANT_CASES)
def test_portal_admin_grants(settings, email, scope, existing, granted, allowed, expect):
    decision = decide_sign_in(
        identity(email), scope, settings=settings, existing=existing, invited=False, granted=granted
    )
    assert decision.allowed is allowed
    assert (decision.kind if allowed else decision.reason) == expect
