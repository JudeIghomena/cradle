"""Netops app settings: the External check switch for everyone (Implementation.md 4.6b).

Off by default (a missing row is off). Any admin may change it, within the admin write allowance; every
change is audited with from and to. A person's own setting (people.py) overrides it either way.
"""

from datetime import UTC, datetime

from fastapi import Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from cradle import audit
from cradle.admin import router
from cradle.admin.common import PersonRef, person_ref, reads_allowed
from cradle.auth.deps import admin_write_allowed, require_admin
from cradle.chat.external import SETTING_KEY
from cradle.core.config import get_settings
from cradle.core.db import get_db
from cradle.models import AppSetting, User


class ExternalCheckSetting(BaseModel):
    enabled: bool
    updated_at: datetime | None
    updated_by: PersonRef | None  # null when never changed, or when that admin account is gone
    limit: int  # external checks per person per UTC day (EXTERNAL_CHECK_DAILY_LIMIT)


class ExternalCheckChange(BaseModel):
    enabled: bool


def _setting(db: Session) -> ExternalCheckSetting:
    limit = get_settings().external_check_daily_limit
    row = db.get(AppSetting, SETTING_KEY)
    if row is None:
        return ExternalCheckSetting(enabled=False, updated_at=None, updated_by=None, limit=limit)
    by = db.get(User, row.updated_by) if row.updated_by else None
    return ExternalCheckSetting(
        enabled=isinstance(row.value, dict) and row.value.get("enabled") is True,
        updated_at=row.updated_at,
        updated_by=person_ref(by),
        limit=limit,
    )


@router.get("/settings/external-check")
def external_check_setting(
    request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> ExternalCheckSetting:
    reads_allowed(request, admin)
    return _setting(db)


@router.put("/settings/external-check")
def change_external_check_setting(
    body: ExternalCheckChange, admin: User = Depends(admin_write_allowed), db: Session = Depends(get_db)
) -> ExternalCheckSetting:
    # The row is made if missing (off), then locked, so two admins switching at once apply in turn and
    # each audit row has the right "from".
    db.execute(
        insert(AppSetting)
        .values(key=SETTING_KEY, value={"enabled": False})
        .on_conflict_do_nothing(index_elements=["key"])
    )
    row = db.execute(select(AppSetting).where(AppSetting.key == SETTING_KEY).with_for_update()).scalar_one()
    before = isinstance(row.value, dict) and row.value.get("enabled") is True
    row.value = {"enabled": body.enabled}
    row.updated_at = datetime.now(UTC)
    row.updated_by = admin.id
    audit.record(
        db,
        "settings.external_check",
        actor_id=admin.id,
        target_type="setting",
        target_id=SETTING_KEY,
        details={"from": before, "to": body.enabled},
    )
    db.commit()
    return _setting(db)
