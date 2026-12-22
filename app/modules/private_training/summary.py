"""Head line of the block «Приватні тренування» on the athlete profile."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary
from app.modules.private_training.models import TrainingStatus


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    rows = ctx.get("rows") or []
    if not rows:
        return BlockSummary(t.gettext("private_training.profile.empty"))
    held = sum(r.training.status == TrainingStatus.HELD.value for r in rows)
    planned = sum(r.training.status == TrainingStatus.PLANNED.value for r in rows)
    return BlockSummary(t.gettext("private_training.profile.summary", held=held, planned=planned))
