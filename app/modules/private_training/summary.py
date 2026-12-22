"""Head line of the block «Приватні тренування» on the athlete profile."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.core.i18n import Translator
from app.modules.athletes.extensions import BlockSummary
from app.modules.private_training.models import TrainingStatus


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    counts = ctx.get("counts") or {}
    if not counts:
        return BlockSummary(t.gettext("private_training.profile.empty"))
    held = counts.get(TrainingStatus.HELD.value, 0)
    planned = counts.get(TrainingStatus.PLANNED.value, 0)
    return BlockSummary(t.gettext("private_training.profile.summary", held=held, planned=planned))
