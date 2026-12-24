"""The filter "with a personal cabinet" of the athletes (the report builder and the
lists)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.models import User
from app.core.reports import DatasetExtension, ReportFilter, RunContext
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import minor_cond, somebody_has
from app.modules.portal.models import PortalLink
from app.modules.portal.service import ACCOUNT


def _cabinet(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    """Somebody opens the athlete's cabinet today: a live link of an account in use; a
    parent's one counts until the athlete is 18 (``service.link_valid``)."""
    linked = (
        select(PortalLink.id)
        .join(User, User.id == PortalLink.user_id)
        .where(
            PortalLink.athlete_id == Athlete.id,
            PortalLink.club_id == rc.ctx.club_id,
            PortalLink.deleted_at.is_(None),
            PortalLink.ended_at.is_(None),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
            or_(PortalLink.relation != "parent", minor_cond(rc.today)),
        )
        .correlate(Athlete)
        .exists()
    )
    if value == "yes":
        return stmt.where(linked)
    return stmt.where(~linked) if value == "no" else stmt


def _list_options(s: Session, c: ClubContext, _t: Translator) -> list[tuple[str, str]]:
    """Offered once somebody has a cabinet."""
    used = somebody_has(s, c, PortalLink, PortalLink.ended_at.is_(None))
    return [("yes", ""), ("no", "")] if used else []


EXTENSION = DatasetExtension(
    dataset="athletes",
    filters=[
        ReportFilter(
            "cabinet",
            "portal.filter.cabinet",
            "bool",
            ACCOUNT,
            _cabinet,
            group="athletes.report.group.profile",
            order=120,
            list_filter=True,
            section="person",
            list_options=_list_options,
        )
    ],
)
