"""``athlete.program_chat``: the thread of an athlete as a way to reach the other side."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.models import User
from app.core.rbac.service import PermissionService
from app.modules.athletes.extensions import ProgramChat
from app.modules.athletes.models import Athlete
from app.modules.messages.service import CHUNK, MESSAGE, cabinets_on
from app.modules.portal.models import PortalLink


def _cabinet(athlete: Athlete) -> str:
    return f"/my/messages?a={athlete.id}"


def _staff(session: Session, ctx: ClubContext, perms: PermissionService, athlete: Athlete) -> str:
    if athlete.deleted_at is not None or not perms.can(f"{MESSAGE}.update"):
        return ""
    read = session.scalar(
        select(
            exists().where(
                PortalLink.club_id == ctx.club_id,
                PortalLink.athlete_id == athlete.id,
                PortalLink.ended_at.is_(None),
                PortalLink.deleted_at.is_(None),
            )
        )
    )
    return f"/messages/{athlete.id}" if read else ""


def _threads(
    session: Session, ctx: ClubContext, perms: PermissionService, athlete_ids: Sequence[str]
) -> dict[str, tuple[str, frozenset[str]]]:
    if not perms.can(f"{MESSAGE}.update") or not cabinets_on(session, ctx.club_id):
        return {}
    readers: dict[str, set[str]] = {}
    ids = list(athlete_ids)
    for i in range(0, len(ids), CHUNK):
        rows = session.execute(
            select(PortalLink.athlete_id, PortalLink.relation)
            .join(User, User.id == PortalLink.user_id)
            .where(
                PortalLink.club_id == ctx.club_id,
                PortalLink.athlete_id.in_(ids[i : i + CHUNK]),
                PortalLink.ended_at.is_(None),
                PortalLink.deleted_at.is_(None),
                User.is_active.is_(True),
                User.deleted_at.is_(None),
            )
        )
        for athlete_id, relation in rows:
            readers.setdefault(athlete_id, set()).add(relation)
    return {a: (f"/messages/{a}", frozenset(found)) for a, found in readers.items()}


CHAT = ProgramChat(cabinet=_cabinet, staff=_staff, threads=_threads)
