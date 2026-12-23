"""Coming tournaments in the personal cabinet: those the athlete is entered for, those of
the own member club (and the ones for everybody), and those of the other clubs of the
installation the account chose to follow.

Only what is fit for everybody is shown: the name, the dates, the place, the club and the
last day of entering. Never the participants, the notes or the organiser's papers."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.prefs import get_pref, set_pref
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.competitions.models import Registration, RegistrationStatus, Tournament

PREF_KEY = "competitions.followed_clubs"  # ids of member clubs, per account
LIMIT = 100


@dataclass(frozen=True)
class Coming:
    tournament: Tournament
    club: MemberClub | None  # None: for everybody
    # The athlete's own entries (one per discipline), empty: not entered.
    entries: tuple[Registration, ...] = ()

    @property
    def entered(self) -> bool:
        return bool(self.entries)


def _live(club: MemberClub | None) -> MemberClub | None:
    return club if club is not None and club.deleted_at is None else None


def _upcoming(session: Session, club_id: str, today: date) -> list[Tournament]:
    return list(
        session.scalars(
            select(Tournament)
            .where(
                Tournament.club_id == club_id,
                Tournament.deleted_at.is_(None),
                func.coalesce(Tournament.ends_on, Tournament.starts_on) >= today,
            )
            .order_by(Tournament.starts_on, Tournament.name, Tournament.id)
        )
    )


def coming(
    session: Session, club_id: str, athlete: Athlete, today: date, followed: Collection[str] = ()
) -> list[Coming]:
    """Entered first, then the own club's and everybody's, then the followed clubs'; by
    date within each."""
    entries: dict[str, list[Registration]] = {}
    for r in session.scalars(
        select(Registration)
        .where(
            Registration.club_id == club_id,
            Registration.athlete_id == athlete.id,
            Registration.deleted_at.is_(None),
            Registration.status != RegistrationStatus.WITHDRAWN.value,
        )
        .order_by(Registration.created_at, Registration.id)
    ):
        entries.setdefault(r.tournament_id, []).append(r)
    first: list[Coming] = []
    own: list[Coming] = []
    others: list[Coming] = []
    for t in _upcoming(session, club_id, today):
        club = _live(t.member_club)
        if t.id in entries:
            first.append(Coming(t, club, tuple(entries[t.id])))
        elif t.hidden:
            continue
        elif t.member_club_id is None or t.member_club_id == athlete.member_club_id:
            own.append(Coming(t, club))
        elif club is not None and club.is_active and club.id in followed:
            others.append(Coming(t, club))
    return [*first, *own, *others][:LIMIT]


def other_clubs(session: Session, club_id: str, athlete: Athlete) -> list[MemberClub]:
    """The clubs of the installation besides the athlete's own: the choice to follow."""
    return list(
        session.scalars(
            select(MemberClub)
            .where(
                MemberClub.club_id == club_id,
                MemberClub.deleted_at.is_(None),
                MemberClub.is_active.is_(True),
                MemberClub.id != (athlete.member_club_id or ""),
            )
            .order_by(MemberClub.sort_order, MemberClub.name)
        )
    )


def followed_clubs(session: Session, ctx: ClubContext) -> set[str]:
    if ctx.actor.user_id is None:
        return set()
    raw = get_pref(session, ctx.actor.user_id, ctx.club_id, PREF_KEY, [])
    return {str(i) for i in raw} if isinstance(raw, list) else set()


def follow(session: Session, ctx: ClubContext, athlete: Athlete, chosen: Iterable[str]) -> None:
    """Keep which of the offered clubs the account follows. A club that was not offered
    (the own one of this athlete, followed for another child) stays as it was; an id that
    is no club of the installation is dropped. Does not commit."""
    assert ctx.actor.user_id is not None
    offered = {c.id for c in other_clubs(session, ctx.club_id, athlete)}
    kept = followed_clubs(session, ctx) - offered
    ids = sorted(kept | (offered & set(chosen)))
    set_pref(session, ctx.actor.user_id, ctx.club_id, PREF_KEY, ids or None)
