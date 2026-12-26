"""Dashboard widget and athlete profile section of the medical module."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionService
from app.modules.athletes.models import Athlete
from app.modules.medical import domain
from app.modules.medical.domain import Status
from app.modules.medical.service import MEDICAL, MedicalService
from app.modules.portal.uploads import is_image


def overview(db: Session, ctx: ClubContext) -> dict[str, Any]:
    rows = MedicalService(db, ctx, PermissionService(db, ctx.actor)).everybody(ctx.today())
    return {
        "expiring": sum(1 for r in rows if r.status == Status.EXPIRING),
        "expired": sum(1 for r in rows if r.status == Status.EXPIRED),
        "missing": sum(1 for r in rows if r.status == Status.MISSING),
    }


def profile(db: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    perms = PermissionService(db, ctx.actor)
    history = MedicalService(db, ctx, perms).history(athlete.id)
    current = domain.current_by_athlete(history).get(athlete.id)
    st = domain.status(current, ctx.today())
    return {
        "athlete": athlete,
        "cert": current,
        "status": st,
        "badge": domain.STATUS_BADGE[st],
        "history": [c for c in history if c is not current][:5],
        "is_image": is_image(current.file_key) if current else False,
        "can_create": perms.decision(f"{MEDICAL}.create") != Decision.DENY,
    }
