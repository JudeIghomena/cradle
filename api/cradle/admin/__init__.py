"""Admin API. Every route here hangs off this router, so require_admin runs for all of them even if a
route forgets to ask for it. The Worker blocks /api/admin on the app host too; this is the second check."""

from fastapi import APIRouter, Depends

from cradle.auth.deps import require_admin

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin)])
