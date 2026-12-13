"""Who may sign in where. Pure function: no database, no network, so every rule is unit tested.

Reasons are written for the netops Activity log, matching the approved design's wording.
"""

from dataclasses import dataclass
from typing import Literal

from cradle.auth.google import GoogleIdentity
from cradle.core.config import Settings
from cradle.core.edge import Scope
from cradle.models import User


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    kind: Literal["user", "admin"] | None = None


def _refuse(reason: str) -> Decision:
    return Decision(allowed=False, reason=reason)


def decide_sign_in(
    identity: GoogleIdentity,
    scope: Scope,
    *,
    settings: Settings,
    existing: User | None,
    invited: bool,
    granted: bool = False,
) -> Decision:
    """granted: the email has an active portal admin grant (added in netops by an owner)."""
    if not identity.email_verified:
        return _refuse("Google has not verified this email")
    # Owners live in Railway settings (ADMIN_EMAILS); portal admins are added by an owner after a fresh
    # Google sign in, and removing one deactivates the grant, which refuses their next sign in here.
    on_admin_list = identity.email in settings.admin_emails or granted

    if scope == "admin":
        if not on_admin_list:
            return _refuse("Personal account, not on the admin list")
        if existing is not None and existing.kind != "admin":
            return _refuse("This Google account is a user account")
        if existing is not None and not existing.is_active:
            return _refuse("Admin account is disabled")
        return Decision(allowed=True, reason="Admin signed in", kind="admin")

    # User host. Admin accounts are dedicated and never double as user accounts.
    if on_admin_list or (existing is not None and existing.kind == "admin"):
        return _refuse("Admin account, admins sign in on netops")
    if existing is not None:
        if not existing.is_active:
            return _refuse("Account is disabled")
        # Already admitted. Removing access later is done by disabling the account in netops,
        # so a returning user is not re-checked against the invite list.
        return Decision(allowed=True, reason="Signed in", kind="user")
    if settings.signup_mode == "invite" and not invited:
        return _refuse("Not invited, sign up is invite only")
    return Decision(allowed=True, reason="Account created", kind="user")
