"""What the change log shows for the marks (extension point ``audit.entity``)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.audit.labels import AuditEntity, choice, last_values, load, record_title
from app.core.i18n import Translator
from app.modules.attention.service import installed_sources


def _source(t: Translator, value: Any) -> str | None:
    """The heading of the item's group instead of the key of its source."""
    key = next((s.label_key for _m, s in installed_sources() if s.key == value), None)
    return t.gettext(key) if key else None


def _owner(session: Session, entity_id: str) -> str | None:
    """Whose decision it is: the mark itself has no name."""
    mark = load(session, "attention_mark", entity_id)
    user_id = (
        mark.user_id
        if mark is not None
        else (last_values(session, "attention_mark", entity_id) or {}).get("user_id")
    )
    return record_title(session, "user", str(user_id)) if user_id else None


ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "attention_mark",
        "entity.attention_mark",
        values={"source": _source, "state": choice("attention.mark.")},
        title=_owner,
    )
]
