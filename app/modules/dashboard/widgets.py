from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.backup import current_health
from app.core.context import ClubContext
from app.core.models import AuditLog, Role, User, UserClub


def recent_changes(db: Session, ctx: ClubContext) -> dict[str, Any]:
    rows = db.scalars(
        select(AuditLog)
        .where(
            AuditLog.club_id == ctx.club_id,
            AuditLog.action.in_(
                ["create", "update", "delete", "restore", "purge", "approve", "reject"]
            ),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(8)
    ).all()
    return {"rows": rows}


def team(db: Session, ctx: ClubContext) -> dict[str, Any]:
    counts = dict(
        db.execute(
            select(UserClub.role, func.count())
            .join(User, User.id == UserClub.user_id)
            .where(UserClub.club_id == ctx.club_id, User.deleted_at.is_(None))
            .group_by(UserClub.role)
        ).all()
    )
    return {"admins": counts.get(Role.ADMIN.value, 0), "coaches": counts.get(Role.COACH.value, 0)}


def last_backup(_db: Session, ctx: ClubContext) -> dict[str, Any]:
    # Backups cover every club, so only the super-admin sees them; {} hides the widget.
    if not ctx.actor.is_superadmin:
        return {}
    return {"health": current_health()}
