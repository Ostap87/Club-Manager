"""What the change log shows for this module's tables (extension point
``audit.entity``). An anonymous vote has no entry at all: see ``models``."""

from __future__ import annotations

from typing import Any

from app.core.audit.labels import AuditEntity, choice, named, owned, path
from app.core.i18n import Translator


def _positions(t: Translator, value: Any) -> str | None:
    if not isinstance(value, list):
        return None
    if not value:
        return t.gettext("polls.results.no_answer")
    return t.gettext("polls.audit.options", numbers=", ".join(str(int(i) + 1) for i in value))


def _lines(_t: Translator, value: Any) -> str | None:
    return "; ".join(str(v) for v in value) if isinstance(value, list) else None


ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "poll",
        "entity.poll",
        values={
            "kind": choice("polls.kind."),
            "status": choice("polls.status."),
            "options": _lines,
        },
        refs={"broadcast_id": "broadcast"},
        title=named("poll", "question"),
        url=path("/polls/{id}"),
    ),
    AuditEntity(
        "poll_answer",
        "entity.poll_answer",
        values={"choices": _positions, "channel": choice("polls.channel.")},
        title=owned("poll_answer", "athlete_id", "athlete"),
    ),
]
