"""Collects ``athlete.flags`` from the enabled modules for a list of athletes."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.ui import module_hidden
from app.modules.athletes.extensions import FLAGS, AthleteFlag, FlagProvider
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import AthleteRepository


def athlete_flags(
    session: Session,
    ctx: ClubContext,
    perms: PermissionService,
    athlete_ids: Iterable[str],
    t: Any,
    day: date | None = None,
    *,
    training: bool = False,
    today: bool = False,
) -> dict[str, list[AthleteFlag]]:
    """Flags per athlete id, only for athletes the viewer may see and only from modules
    that are on for the viewer and whose resource the viewer may read. ``day`` is the
    day the list is about (an attendance sheet of last week); default: today.
    ``training``: the list is the sheet of one training, so the flags that make sense
    only there (``FlagProvider.training_only``) are added. ``today``: the list is the
    coach's page "Today", which adds the flags made for it (``today_only``)."""
    access = ModuleAccess(session, ctx.club_id)
    providers = [
        item
        for module, item in registry.extensions(FLAGS)
        if isinstance(item, FlagProvider)
        and (training or not item.training_only)
        and (today or not item.today_only)
        and access.is_enabled(module, ctx.actor.role)
        and not module_hidden(session, ctx.actor, module)
        and perms.can_read(item.resource)
    ]
    ids = list(dict.fromkeys(athlete_ids))
    if not providers or not ids:
        return {}
    repo = AthleteRepository(session, ctx)
    visible: list[str] = []
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        visible += [a.id for a in repo.list(repo.query().where(Athlete.id.in_(chunk)))]
    out: dict[str, list[AthleteFlag]] = {}
    for provider in providers:
        for athlete_id, flags in provider.flags(
            session, ctx, visible, t, day or ctx.today()
        ).items():
            out.setdefault(athlete_id, []).extend(flags)
    return out


def held(
    session: Session,
    ctx: ClubContext,
    perms: PermissionService,
    athlete_ids: Iterable[str],
    t: Any,
    day: date,
) -> dict[str, str]:
    """Who of these athletes may not train on ``day`` (``FlagProvider.holds``) and
    why, in words. A viewer without the right to the reason learns only that the athlete
    is to be marked by hand: the reason is empty."""
    ids = list(dict.fromkeys(athlete_ids))
    access = ModuleAccess(session, ctx.club_id)
    out: dict[str, str] = {}
    for module, item in registry.extensions(FLAGS):
        if (
            not isinstance(item, FlagProvider)
            or item.holds is None
            or not access.is_enabled(module)
        ):
            continue
        told = (
            access.is_enabled(module, ctx.actor.role)
            and not module_hidden(session, ctx.actor, module)
            and perms.can_read(item.resource)
        )
        for athlete_id, flags in item.holds(session, ctx, ids, t, day).items():
            if flags and not out.get(athlete_id):
                out[athlete_id] = flags[0].label if told else ""
    return out
