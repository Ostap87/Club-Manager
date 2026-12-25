"""Dashboard widget: the next 7 days (birthdays, tournaments) and failed deliveries."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import CORE as ATHLETE_CORE
from app.modules.notifications.models import Delivery, DeliveryStatus
from app.modules.notifications.rules import birthday_on
from app.modules.notifications.service import InboxService

DAYS = 7


def upcoming(session: Session, ctx: ClubContext, today: date | None = None) -> dict[str, Any]:
    today = today or ctx.today()
    perms = PermissionService(session, ctx.actor)
    events: list[dict[str, Any]] = []
    if perms.can_read(ATHLETE_CORE):
        athletes = session.execute(
            scoped(
                # Not the athletes themselves: the whole club is read for a few birthdays.
                select(Athlete.id, Athlete.birth_date, Athlete.last_name, Athlete.first_name).where(
                    Athlete.club_id == ctx.club_id,
                    Athlete.deleted_at.is_(None),
                    Athlete.status != AthleteStatus.LEFT.value,
                ),
                ctx,
            )
        )
        days = [today + timedelta(days=offset) for offset in range(DAYS + 1)]
        for a in athletes:
            for offset, day in enumerate(days):
                if birthday_on(a.birth_date, day):
                    events.append(
                        {
                            "kind": "birthday",
                            "on": day,
                            "days": offset,
                            "title": f"{a.last_name} {a.first_name}",
                            "age": day.year - a.birth_date.year,
                            "href": f"/athletes/{a.id}",
                        }
                    )
                    break
    access = ModuleAccess(session, ctx.club_id)
    if "competitions" in registry and access.is_enabled("competitions", ctx.actor.role):
        from app.modules.competitions.models import Tournament

        for t in session.scalars(
            select(Tournament).where(
                Tournament.club_id == ctx.club_id,
                Tournament.deleted_at.is_(None),
                Tournament.starts_on >= today,
                Tournament.starts_on <= today + timedelta(days=DAYS),
            )
        ):
            events.append(
                {
                    "kind": "tournament",
                    "on": t.starts_on,
                    "days": (t.starts_on - today).days,
                    "title": t.name,
                    "href": f"/tournaments/{t.id}",
                }
            )
    events.sort(key=lambda e: (e["on"], e["kind"], e["title"]))
    failed = None
    if ctx.actor.is_admin:
        failed = int(
            session.scalar(
                select(func.count(Delivery.id)).where(
                    Delivery.club_id == ctx.club_id,
                    Delivery.status == DeliveryStatus.FAILED.value,
                )
            )
            or 0
        )
    return {
        "events": events[:12],
        "more": max(0, len(events) - 12),
        "failed": failed,
        "unread": InboxService(session, ctx).unread_count(),
    }
