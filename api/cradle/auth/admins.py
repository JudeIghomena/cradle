"""Who is a netops admin: owners (ADMIN_EMAILS in Railway) and portal admins (active admin_grants rows).

Owners add and remove portal admins in netops; nothing in the app can change who is an owner.
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cradle.core.config import Settings
from cradle.models import AdminGrant


def is_owner(email: str, settings: Settings) -> bool:
    return email.strip().lower() in settings.admin_emails


def has_active_grant(db: Session, email: str) -> bool:
    found = db.execute(
        select(AdminGrant.id).where(
            AdminGrant.email == email.strip().lower(), AdminGrant.removed_at.is_(None)
        )
    ).first()
    return found is not None


def is_admin_email(db: Session, email: str, settings: Settings) -> bool:
    return is_owner(email, settings) or has_active_grant(db, email)


def admin_count(db: Session, settings: Settings) -> int:
    """Owners plus active portal admins, the number ADMINS_MAX caps. An owner email that also has a grant
    (added before it went into ADMIN_EMAILS) counts once."""
    grants = db.execute(
        select(func.count(AdminGrant.id)).where(
            AdminGrant.removed_at.is_(None), AdminGrant.email.not_in(list(settings.admin_emails) or [""])
        )
    ).scalar_one()
    return len(settings.admin_emails) + int(grants)
