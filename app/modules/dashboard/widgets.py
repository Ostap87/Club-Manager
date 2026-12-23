from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import clock
from app.core.audit.describe import AuditDescriber
from app.core.audit.privacy import default_gettext, visible_entry
from app.core.audit.visibility import visible_to
from app.core.backup import current_health, current_success, mirror
from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.db import Base
from app.core.i18n import get_translator
from app.core.models import AuditLog, Club, ClubRole, Role, User, UserClub
from app.core.modules.registry import ModuleAccess
from app.core.rbac.admin_rights import visible_users
from app.core.storage.space import format_size


def recent_changes(db: Session, ctx: ClubContext) -> dict[str, Any]:
    # The short history is every administrator's (settings specification 4.5); its link
    # to the full log only the super-administrator's (``can_open_audit``).
    if not ctx.actor.is_admin:
        return {}
    rows = db.scalars(
        select(AuditLog)
        .where(
            AuditLog.club_id == ctx.club_id,
            # How a person arranged their own pages is no news of the club, nor is what
            # the program does with the log itself.
            AuditLog.entity_type.not_in(["user_pref", "audit_log"]),
            AuditLog.action.in_(
                ["create", "update", "delete", "restore", "purge", "approve", "reject"]
            ),
            visible_to(db, ctx.actor),
        )
        .order_by(AuditLog.created_at.desc())
        .limit(8)
    ).all()
    # Plain views: the private fields of medical details and notes are never shown, nor
    # anything about the super-administrator to anyone else.
    gettext = default_gettext()
    superadmin = ctx.actor.is_superadmin
    entries = [visible_entry(r, gettext, superadmin=superadmin) for r in rows]
    # What each entry is about, named as the change log names it (``club.logo``:
    # «Логотип клубу»).
    d = AuditDescriber(
        db, get_translator(get_settings().default_locale), clock.club_timezone(db, ctx.club_id)
    )
    labels = {e.entity_type: d.entity_label(e.entity_type) for e in entries}
    return {"rows": entries, "entity_labels": labels}


def team(db: Session, ctx: ClubContext) -> dict[str, Any]:
    counts = dict(
        db.execute(
            select(UserClub.role, func.count())
            .join(User, User.id == UserClub.user_id)
            .where(
                UserClub.club_id == ctx.club_id,
                User.deleted_at.is_(None),
                visible_users(ctx.actor),
                UserClub.club_role != ClubRole.RECEPTION.value,
            )
            .group_by(UserClub.role)
        ).all()
    )
    return {"admins": counts.get(Role.ADMIN.value, 0), "coaches": counts.get(Role.COACH.value, 0)}


def last_backup(db: Session, ctx: ClubContext) -> dict[str, Any]:
    # Backups cover every club, so only the super-admin sees them; {} hides the widget.
    if not ctx.actor.is_superadmin:
        return {}
    health = current_health()
    info = current_success(health)
    mirror_error = bool(mirror.choice(mirror.primary_club(db)).last_error)
    return {
        "health": health,
        "archive": info.name if info else None,
        "archive_size": info.size if info else None,
        "size": format_size,
        "mirror_error": mirror_error,
        "warning": not info or not health or health.level != "ok" or mirror_error,
    }


ONBOARDING_DISMISSED = "onboarding_dismissed"


def _club_rows(db: Session, table_name: str, club_id: str) -> int:
    """Live rows of a module table for the club; the dashboard never imports modules."""
    table = Base.metadata.tables.get(table_name)
    if table is None:
        return 0
    query = select(func.count()).select_from(table).where(table.c.club_id == club_id)
    if "deleted_at" in table.c:
        query = query.where(table.c.deleted_at.is_(None))
    return db.scalar(query) or 0


def first_steps(db: Session, ctx: ClubContext) -> dict[str, Any]:
    """Checklist for a new club: hidden once dismissed or when every step is done."""
    club = db.get(Club, ctx.club_id)
    if club is None or (club.settings or {}).get(ONBOARDING_DISMISSED):
        return {}
    access = ModuleAccess(db, ctx.club_id)
    coaches = team(db, ctx)["coaches"]
    steps = [
        {"key": "club", "href": None, "done": True},
        {"key": "coaches", "href": "/admin/users", "done": coaches > 0},
    ]
    if ctx.actor.is_superadmin:  # where the data is stored is the owner's decision
        answered = mirror.choice(mirror.primary_club(db)).answered
        steps.append({"key": "storage", "href": "/setup/storage", "done": answered})
    if access.is_enabled("athletes"):
        steps += [
            {
                "key": "disciplines",
                "href": "/admin/disciplines",
                "done": _club_rows(db, "discipline", ctx.club_id) > 0,
            },
            {
                "key": "athletes",
                "href": "/athletes",
                "done": _club_rows(db, "athlete", ctx.club_id) > 0,
            },
        ]
    if all(s["done"] for s in steps):
        return {}
    return {"steps": steps, "done": sum(1 for s in steps if s["done"])}
