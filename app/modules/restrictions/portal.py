"""The personal cabinet: injuries and restrictions that are in force now. The coach's
note stays with the staff."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import PORTAL_TRAINING, PortalBrief, PortalCard
from app.modules.athletes.models import Athlete
from app.modules.restrictions.models import Restriction
from app.modules.restrictions.service import LEVEL_COLOR


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    active = [
        r
        for r in session.scalars(
            select(Restriction)
            .where(
                Restriction.club_id == club_id,
                Restriction.athlete_id == athlete.id,
                Restriction.deleted_at.is_(None),
            )
            .order_by(Restriction.since.desc())
        )
        if r.active_on(today)
    ]
    if not active:
        return None
    return {"active": active, "colors": LEVEL_COLOR}


def brief(
    session: Session, ctx: ClubContext, athlete: Athlete, card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    return [
        PortalBrief(
            t.gettext("restrictions.portal.brief_until", title=r.title, date=f"{r.until:%d.%m.%Y}")
            if r.until
            else t.gettext("restrictions.portal.brief", title=r.title),
            "warning",
        )
        for r in card["active"]
    ]


def out(card: dict[str, Any]) -> dict[str, Any]:
    return {
        "active": [
            {
                "title": r.title,
                "level": r.level,
                "since": r.since.isoformat(),
                "until": r.until and r.until.isoformat(),
            }
            for r in card["active"]
        ]
    }


CARD = PortalCard(
    key="restrictions",
    label_key="restrictions.portal.title",
    template="restrictions/_portal.html",
    context=card,
    icon="alert",
    order=5,
    section=PORTAL_TRAINING,
    brief=brief,
    out=out,
)
