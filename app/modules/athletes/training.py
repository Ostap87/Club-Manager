"""Collects ``athlete.training_count`` from the enabled modules."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.ui import module_hidden
from app.modules.athletes.extensions import TRAINING_COUNT, TrainingCounter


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
