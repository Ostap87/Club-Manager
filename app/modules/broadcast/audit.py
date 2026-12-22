"""What the change log shows for this module's tables (extension point ``audit.entity``)."""

from __future__ import annotations

from typing import Any

from app.core.audit.labels import AuditEntity, choice, joined, path
from app.core.i18n import Translator
from app.modules.broadcast.sources import KINDS, SEGMENTS


def _selection(t: Translator, value: Any) -> str | None:
    """How many of each kind: the names are in the entry of the sending."""
    if not isinstance(value, dict):
        return None
    parts = [
        f"{t.gettext(f'broadcast.log.{k}')}: {len(value[k])}"
        for k in KINDS
        if k != SEGMENTS and value.get(k)
    ]
    parts += [t.gettext(f"broadcast.segment.{s}") for s in value.get(SEGMENTS) or []]
    return ", ".join(parts) or None


ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "broadcast",
        "entity.broadcast",
        values={
            "audience": choice("broadcast.audience."),
            "channels": joined(choice("broadcast.channel.")),
            "message_type": choice("broadcast.type."),
            "reason": choice("broadcast.reason."),
            "selection": _selection,
        },
        url=path("/broadcasts/{id}"),
        lists=frozenset({"channels"}),
    ),
]
