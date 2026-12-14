"""``invitation.option`` of the athletes module: the member clubs an invited coach works
with. Without a club a coach sees no athletes, so the choice belongs to the invitation."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.invitations.service import InviteOption
from app.core.models import Role, User
from app.modules.athletes.models import MemberClub, member_club_coach


def _clubs(session: Session, club_id: str) -> list[MemberClub]:
    return list(
        session.scalars(
            select(MemberClub)
            .where(
                MemberClub.club_id == club_id,
                MemberClub.deleted_at.is_(None),
                MemberClub.is_active.is_(True),
            )
            .order_by(MemberClub.sort_order, MemberClub.name)
        )
    )


def _clean(session: Session, club_id: str, values: Sequence[str]) -> list[str]:
    known = [c.id for c in _clubs(session, club_id)]
    return [club for club in known if club in set(values)]


def _apply(session: Session, club_id: str, user: User, value: Any) -> None:
    wanted = set(value) if isinstance(value, list) else set()
    clubs = [c for c in _clubs(session, club_id) if c.id in wanted]  # still there
    if not clubs:
        return
    for c in clubs:
        before = sorted(
            session.scalars(
                select(member_club_coach.c.user_id).where(
                    member_club_coach.c.member_club_id == c.id
                )
            )
        )
        if user.id in before:
            continue
        session.execute(insert(member_club_coach), [{"member_club_id": c.id, "user_id": user.id}])
        after = sorted([*before, user.id])
        record(session, "update", "member_club", c.id, changes={"coaches": [before, after]})


def _describe(session: Session, club_id: str, value: Any) -> str:
    wanted = set(value) if isinstance(value, list) else set()
    return ", ".join(c.label for c in _clubs(session, club_id) if c.id in wanted)


MEMBER_CLUBS = InviteOption(
    key="member_clubs",
    template="athletes/_invite_clubs.html",
    roles=(Role.COACH.value,),
    choices=_clubs,
    clean=_clean,
    apply=_apply,
    describe=_describe,
)
