"""Collects ``athlete.training_count``, ``athlete.training_visits``, ``athlete.pauses`` and
``athlete.expected`` from the enabled modules."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.ui import module_hidden
from app.modules.athletes.extensions import (
    EXPECTED,
    PAUSES,
    TRAINING_COUNT,
    TRAINING_VISITS,
    Away,
    ExpectedSource,
    PauseSource,
    TrainingCounter,
    TrainingVisit,
    Viewer,
    VisitSource,
)


def training_counts(
    session: Session, ctx: ClubContext, perms: PermissionService, since: Mapping[str, date]
) -> dict[str, int] | None:
    """Trainings each athlete attended after their own date. None when no module that is
    on for the viewer, and whose resource the viewer may read, counts trainings. The
    caller passes ids of athletes the viewer may see."""
    access = ModuleAccess(session, ctx.club_id)
    providers = [
        item
        for module, item in registry.extensions(TRAINING_COUNT)
        if isinstance(item, TrainingCounter)
        and access.is_enabled(module, ctx.actor.role)
        and not module_hidden(session, ctx.actor, module)
        and perms.can_read(item.resource)
    ]
    if not providers:
        return None
    out = dict.fromkeys(since, 0)
    for provider in providers:
        for athlete_id, n in provider.count(session, ctx, since).items():
            if athlete_id in out:
                out[athlete_id] += n
    return out


def training_visits(
    session: Session,
    club_id: str,
    athlete_ids: Sequence[str],
    first: date,
    last: date,
    *,
    only_private: bool = False,
) -> list[TrainingVisit] | None:
    """The trainings the athletes attended from ``first`` to ``last`` (both included),
    oldest first, for a module's own arithmetic (how many trainings a membership has
    left). There is no viewer and no permission here: the caller may show the numbers it
    derives to whoever may read its own data, and the single visits only to a viewer for
    whom :func:`may_read_visits` is true. None when no module that is on for the club
    records trainings: nothing can be counted then."""
    access = ModuleAccess(session, club_id)
    sources = [
        item
        for module, item in registry.extensions(TRAINING_VISITS)
        if isinstance(item, VisitSource)
        and access.is_enabled(module)
        and (item.private or not only_private)
    ]
    if not sources:
        return None
    ids = list(dict.fromkeys(athlete_ids))
    out: list[TrainingVisit] = []
    for source in sources:
        out += source.visits(session, club_id, ids, first, last)
    if len(sources) > 1:
        out.sort(key=lambda v: v.on)
    return out


def records_visits(session: Session, club_id: str, *, private: bool = False) -> bool:
    """A module that records trainings of this kind (private ones or all the others) is
    on for the club."""
    access = ModuleAccess(session, club_id)
    return any(
        isinstance(item, VisitSource) and item.private == private and access.is_enabled(module)
        for module, item in registry.extensions(TRAINING_VISITS)
    )


def may_read_visits(
    session: Session, ctx: ClubContext, perms: PermissionService, *, private: bool = False
) -> bool:
    """The viewer may be shown single trainings (``private``: the private ones) of an
    athlete they may see: a module that records them is on for the viewer and the viewer
    may read its resource."""
    access = ModuleAccess(session, ctx.club_id)
    return any(
        isinstance(item, VisitSource)
        and item.private == private
        and access.is_enabled(module, ctx.actor.role)
        and not module_hidden(session, ctx.actor, module)
        and perms.can_read(item.resource)
        for module, item in registry.extensions(TRAINING_VISITS)
    )


def private_visits(
    session: Session,
    club_id: str,
    viewer: ClubContext | None,
    athlete_id: str,
    first: date,
    last: date,
) -> list[TrainingVisit]:
    """The private trainings one athlete attended, as far as the viewer may see them: an
    administrator all, a coach the own ones. ``viewer`` None: the athlete's cabinet, whose
    owner has all of them on the card of the private trainings."""
    if viewer is None:
        access = ModuleAccess(session, club_id)
        shown = any(
            isinstance(item, VisitSource) and item.private and access.is_enabled(m, Role.ATHLETE)
            for m, item in registry.extensions(TRAINING_VISITS)
        )
    else:
        perms = PermissionService(session, viewer.actor)
        shown = may_read_visits(session, viewer, perms, private=True)
    if not shown:
        return []
    visits = training_visits(session, club_id, [athlete_id], first, last, only_private=True) or []
    return [
        v
        for v in visits
        if v.private
        and (
            viewer is None
            or viewer.actor.is_admin
            or (v.coach_user_id and v.coach_user_id == viewer.actor.user_id)
        )
    ]


def pause_days(
    session: Session,
    club_id: str,
    viewer: ClubContext | None,
    athlete_id: str,
    first: date,
    last: date,
) -> tuple[set[date], bool]:
    """The days the athlete did not have to come, and whether the viewer may be told that
    it was a pause (``viewer`` None: the cabinet). The days are the same for everybody, or
    two people would see two different shares; whom it may not be told, the caller shows
    another word."""
    access = ModuleAccess(session, club_id)
    days: set[date] = set()
    named = True
    for module, item in registry.extensions(PAUSES):
        if not isinstance(item, PauseSource) or not access.is_enabled(module):
            continue
        found = item.days(session, club_id, athlete_id, first, last)
        if not found:
            continue
        days |= found
        if viewer is None:
            named = named and access.is_enabled(module, Role.ATHLETE)
        else:
            named = (
                named
                and access.is_enabled(module, viewer.actor.role)
                and not module_hidden(session, viewer.actor, module)
                and PermissionService(session, viewer.actor).can_read(item.resource)
            )
    return days, named


def _expected(session: Session, club_id: str) -> list[ExpectedSource]:
    access = ModuleAccess(session, club_id)
    return [
        item
        for module, item in registry.extensions(EXPECTED)
        if isinstance(item, ExpectedSource) and access.is_enabled(module)
    ]


def expected_from(
    session: Session,
    club_id: str,
    athlete_ids: Sequence[str],
    first: date,
    today: date,
    viewer: Viewer | None = None,
) -> dict[str, date]:
    """Since which day each athlete is expected at trainings (after today: not now). Not in
    the answer: whoever has no valid membership; nobody is expected in a club where no
    module that is on knows about memberships. For arithmetic, without a viewer."""
    sources = [s for s in _expected(session, club_id) if s.since is not None]
    if not any(s.required for s in sources):
        return {}
    out = dict.fromkeys(athlete_ids, date.min)
    for source in sorted(sources, key=lambda s: not s.required):
        if not out or source.since is None:
            break
        found = source.since(session, club_id, list(out), first, today, viewer)
        if source.required:
            out = {a: day for a, day in out.items() if a in found}
        for a, day in found.items():
            if a in out:
                out[a] = max(out[a], day)
    return out


def told_away(
    session: Session, club_id: str, athlete_ids: Sequence[str], first: date, today: date
) -> dict[str, list[Away]]:
    """What the families said beforehand about trainings between these days. For arithmetic,
    without a viewer."""
    out: dict[str, list[Away]] = {}
    if not athlete_ids:
        return out
    for source in _expected(session, club_id):
        if source.away is not None:
            for a, words in source.away(session, club_id, athlete_ids, first, today).items():
                out.setdefault(a, []).extend(words)
    return out
