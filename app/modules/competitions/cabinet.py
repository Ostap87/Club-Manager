"""Coming tournaments in the personal cabinet: those the athlete is entered for, those of
the own member club (and the ones for everybody), and those of the other clubs of the
installation the account chose to follow.

Only what is fit for everybody is shown: the name, the dates, the place, the club and the
last day of entering. Never the participants, the notes or the organiser's papers."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import read_once, utcnow
from app.core.prefs import get_pref, set_pref
from app.modules.athletes.models import Athlete, AthleteStatus, MemberClub
from app.modules.competitions.models import (
    Registration,
    RegistrationStatus,
    Tournament,
    TournamentRequest,
)
from app.modules.portal.models import ACCEPTED, DECLINED, PENDING, WITHDRAWN

PREF_KEY = "competitions.followed_clubs"  # ids of member clubs, per account
LIMIT = 100
SHOWN_DAYS = 30  # how long the cabinet shows why a request was declined


@dataclass(frozen=True)
class Coming:
    tournament: Tournament
    club: MemberClub | None  # None: for everybody
    # The athlete's own entries (one per discipline), empty: not entered.
    entries: tuple[Registration, ...] = ()
    # The newest request to take part, when it still says something (``requests_of``).
    request: TournamentRequest | None = None
    may_ask: bool = False

    @property
    def entered(self) -> bool:
        return bool(self.entries)

    @property
    def asked(self) -> bool:
        return not self.entries and self.request is not None and self.request.status != ACCEPTED

    @property
    def only_listed(self) -> bool:
        """Entered by an answered request, and nothing is said about the organiser yet."""
        return (
            self.request is not None
            and self.request.status == ACCEPTED
            and any(e.status == RegistrationStatus.REGISTERED.value for e in self.entries)
        )


def _live(club: MemberClub | None) -> MemberClub | None:
    return club if club is not None and club.deleted_at is None else None


def shown_to(t: Tournament, athlete: Athlete, followed: Collection[str] | None = None) -> bool:
    """Whether the cabinet of an athlete who is not entered shows the tournament.
    ``followed`` are the clubs the account follows; without them the question is whether
    it could be shown to an account that follows its club."""
    if t.hidden or t.deleted_at is not None:
        return False
    if t.member_club_id is None or t.member_club_id == athlete.member_club_id:
        return True
    club = _live(t.member_club)
    return club is not None and club.is_active and (followed is None or club.id in followed)


def entering_closed(t: Tournament, today: date) -> bool:
    return t.registration_deadline is not None and t.registration_deadline < today


def requests_of(session: Session, club_id: str, athlete_id: str) -> dict[str, TournamentRequest]:
    """The newest request per tournament: a waiting one, an answered one, one declined
    lately. One that was taken back says nothing."""
    key = ("competitions.requests", club_id, athlete_id)
    return dict(read_once(session, key, lambda: _requests_of(session, club_id, athlete_id)))


def _requests_of(session: Session, club_id: str, athlete_id: str) -> dict[str, TournamentRequest]:
    found: dict[str, TournamentRequest] = {}
    for r in session.scalars(
        select(TournamentRequest)
        .where(
            TournamentRequest.club_id == club_id,
            TournamentRequest.athlete_id == athlete_id,
            TournamentRequest.deleted_at.is_(None),
            TournamentRequest.status != WITHDRAWN,
        )
        .order_by(TournamentRequest.created_at, TournamentRequest.id)
    ):
        found[r.tournament_id] = r
    since = utcnow().replace(tzinfo=None) - timedelta(days=SHOWN_DAYS)
    return {
        tid: r
        for tid, r in found.items()
        if r.status != DECLINED
        or (r.decided_at is not None and r.decided_at.replace(tzinfo=None) > since)
    }


@dataclass(frozen=True)
class Elsewhere:
    """A request about a tournament the list does not show (hidden since, cancelled, of a
    club nobody follows here): only its name and what became of the request."""

    tournament: Tournament
    request: TournamentRequest

    @property
    def cancelled(self) -> bool:
        return self.tournament.deleted_at is not None


def elsewhere(
    session: Session, club_id: str, athlete: Athlete, today: date, rows: Iterable[Coming]
) -> list[Elsewhere]:
    seen = {r.tournament.id for r in rows}
    left = {
        tid: r
        for tid, r in requests_of(session, club_id, athlete.id).items()
        if tid not in seen and r.status in (PENDING, DECLINED)
    }
    if not left:
        return []
    return [
        Elsewhere(t, left[t.id])
        for t in session.scalars(
            select(Tournament)
            .where(
                Tournament.club_id == club_id,
                Tournament.id.in_(left),
                Tournament.starts_on > today,
            )
            .order_by(Tournament.starts_on, Tournament.id)
        )
    ]


def _upcoming(session: Session, club_id: str, today: date) -> list[Tournament]:
    """The same for every child of the account: read once a request."""
    stmt = (
        select(Tournament)
        .where(
            Tournament.club_id == club_id,
            Tournament.deleted_at.is_(None),
            func.coalesce(Tournament.ends_on, Tournament.starts_on) >= today,
        )
        .order_by(Tournament.starts_on, Tournament.name, Tournament.id)
    )
    key = ("competitions.upcoming", club_id, today)
    return [*read_once(session, key, lambda: list(session.scalars(stmt)))]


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
    asked = requests_of(session, club_id, athlete.id)
    first: list[Coming] = []
    own: list[Coming] = []
    others: list[Coming] = []
    for t in _upcoming(session, club_id, today):
        club = _live(t.member_club)
        if t.id in entries:
            first.append(Coming(t, club, tuple(entries[t.id]), asked.get(t.id)))
        elif shown_to(t, athlete, followed):
            request = asked.get(t.id)
            may_ask = (
                t.starts_on > today
                and athlete.status != AthleteStatus.LEFT.value
                and not entering_closed(t, today)
                and (request is None or request.status != PENDING)
            )
            row = Coming(t, club, request=request, may_ask=may_ask)
            mine = t.member_club_id is None or t.member_club_id == athlete.member_club_id
            (own if mine else others).append(row)
    return [*first, *own, *others][:LIMIT]


def other_clubs(session: Session, club_id: str, athlete: Athlete) -> list[MemberClub]:
    """The clubs of the installation besides the athlete's own: the choice to follow."""
    own = athlete.member_club_id or ""
    stmt = (
        select(MemberClub)
        .where(
            MemberClub.club_id == club_id,
            MemberClub.deleted_at.is_(None),
            MemberClub.is_active.is_(True),
            MemberClub.id != own,
        )
        .order_by(MemberClub.sort_order, MemberClub.name)
    )
    key = ("competitions.other_clubs", club_id, own)
    return [*read_once(session, key, lambda: list(session.scalars(stmt)))]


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
