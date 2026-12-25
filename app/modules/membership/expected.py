"""``athlete.expected``: whoever has a valid membership is expected at trainings, since the
memberships that follow each other began or since the last freeze ended."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import and_, select
from sqlalchemy.orm import Session, lazyload

from app.modules.athletes.extensions import Viewer
from app.modules.membership import domain, trainings
from app.modules.membership.domain import Span, Status
from app.modules.membership.models import Membership, MembershipFreeze
from app.modules.membership.service import MEMBERSHIP, MembershipService, standings

VALID = (Status.ACTIVE, Status.EXPIRING)
# A membership renewed some days late goes on: at most so many days without one.
GAP, DAY = timedelta(days=7), timedelta(days=1)


@dataclass
class _Term:
    """The days of a membership; no more of it is read."""

    id: str
    begins: date
    end: date  # as entered
    numbered: bool  # with a number of trainings
    spans: list[Span] = field(default_factory=list)


def _parts(ids: Sequence[str]) -> Iterator[Sequence[str]]:
    for i in range(0, len(ids), 500):
        yield ids[i : i + 500]


def _valid(
    session: Session, club_id: str, ids: Sequence[str], today: date, viewer: Viewer | None
) -> dict[str, str]:
    """athlete id -> the membership valid today. The rows the page reads for the debts are
    taken where the viewer has them; nothing of them is told."""
    if viewer is not None and viewer.perms.can_read(MEMBERSHIP):
        asked = set(ids)
        rows = MembershipService(session, viewer.ctx, viewer.perms).everybody(today)
        return {
            r.athlete.id: r.membership.id
            for r in rows
            if r.status in VALID and r.athlete.id in asked
        }
    live: list[Membership] = []
    for part in _parts(ids):
        live += session.scalars(
            select(Membership)
            .where(
                Membership.club_id == club_id,
                Membership.deleted_at.is_(None),
                Membership.athlete_id.in_(part),
            )
            .options(lazyload(Membership.payments))
        )
    found = standings(session, club_id, live, today)
    return {a: now.current.id for a, now in found.items() if now.status in VALID}


def _terms(session: Session, ids: Sequence[str]) -> dict[str, dict[str, _Term]]:
    out: dict[str, dict[str, _Term]] = {}
    m, f = Membership, MembershipFreeze
    for part in _parts(ids):
        rows = session.execute(
            select(
                m.athlete_id,
                m.id,
                m.start_date,
                m.end_date,
                m.sessions_total,
                f.start_date,
                f.end_date,
            )
            .outerjoin(f, and_(f.membership_id == m.id, f.deleted_at.is_(None)))
            .where(m.athlete_id.in_(part), m.deleted_at.is_(None))
        )
        for athlete_id, key, begins, end, total, frozen, thawed in rows:
            own = out.setdefault(athlete_id, {})
            term = own.setdefault(key, _Term(key, begins, end, total is not None))
            if frozen is not None:
                term.spans.append(Span(frozen, thawed))
    return out


def _chain(now: _Term, others: Iterable[_Term], today: date) -> list[_Term]:
    """The membership with those it follows, the latest first."""
    chain, begins = [now], now.begins
    earlier = [
        (domain.effective_end(t.end, t.spans, today), t) for t in others if t.begins < begins
    ]
    while found := [t for end, t in earlier if t.begins < begins and end + GAP >= begins - DAY]:
        chain += sorted(found, key=lambda t: t.begins, reverse=True)
        begins = chain[-1].begins
    return chain


def _used_up(session: Session, club_id: str, ids: list[str]) -> set[str]:
    out: set[str] = set()
    for part in _parts(ids):
        found = session.scalars(select(Membership).where(Membership.id.in_(part)))
        usage = trainings.usage_of(session, club_id, found)
        out |= {i for i, used in usage.items() if used.spent}
    return out


def expected_since(
    session: Session,
    club_id: str,
    athlete_ids: Sequence[str],
    _first: date,
    today: date,
    viewer: Viewer | None,
) -> dict[str, date]:
    """Not in the answer: no membership, or one that has not begun, is over, used up or
    frozen today. A membership whose trainings were used up is not gone behind: until the
    next one there was nothing left to come with."""
    valid = _valid(session, club_id, athlete_ids, today, viewer)
    terms = _terms(session, sorted(valid))
    chains = {a: _chain(terms[a][now], terms[a].values(), today) for a, now in valid.items()}
    spent = _used_up(
        session, club_id, sorted(t.id for c in chains.values() for t in c[1:] if t.numbered)
    )
    out: dict[str, date] = {}
    for athlete_id, chain in chains.items():
        since = chain[0].begins
        for term in chain:
            if term.id in spent:
                break
            since = min(since, term.begins)
            thawed = [s.end + DAY for s in term.spans if s.end is not None and s.end < today]
            if thawed:
                since = max(since, *thawed)
                break
        out[athlete_id] = since
    return out
