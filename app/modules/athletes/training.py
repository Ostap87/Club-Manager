"""Collects ``athlete.training_count`` and ``athlete.training_visits`` from the enabled
modules."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.ui import module_hidden
from app.modules.athletes.extensions import (
    TRAINING_COUNT,
    TRAINING_VISITS,
    TrainingCounter,
    TrainingVisit,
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
    session: Session, club_id: str, athlete_ids: Sequence[str], first: date, last: date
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
        if isinstance(item, VisitSource) and access.is_enabled(module)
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
