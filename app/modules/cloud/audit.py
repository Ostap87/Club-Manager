"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from collections.abc import Mapping
from typing import Any

from app.core.audit.labels import AuditEntity
from app.core.i18n import Translator


def _backups(t: Translator, value: Any) -> str | None:
    """``{"mode": "all", "keep": 5}`` as the settings form says it."""
    if not isinstance(value, Mapping):
        return None
    if value.get("mode") == "all":
        return t.gettext("cloud.audit.value.backups_all", keep=value.get("keep"))
    key = f"cloud.backups.opt.{value.get('mode')}"
    return t.gettext(key) if t.has(key) else None


def _areas(t: Translator, value: Any) -> str | None:
    """The sections whose copies changed: «Медичні довідки: Автоматично, шифрується»."""
    if not isinstance(value, Mapping):
        return None
    parts = []
    for area, cfg in value.items():
        mode, sealed = f"cloud.mode.{cfg.get('mode')}", "yes" if cfg.get("encrypt") else "no"
        name = f"storage.area.{area}"
        parts.append(
            f"{t.gettext(name) if t.has(name) else area}: "
            f"{t.gettext(mode) if t.has(mode) else cfg.get('mode')}, "
            f"{t.gettext(f'cloud.audit.value.encrypt_{sealed}')}"
        )
    return "; ".join(parts)


# Not a table: the entries about the club's cloud copies.
ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "cloud",
        "entity.cloud",
        important=True,
        fields={
            "mirror_deletions": "cloud.audit.field.mirror_deletions",
            "backups": "cloud.backups.title",
            "areas": "cloud.areas.title",
            "count": "cloud.audit.field.count",
        },
        values={"backups": _backups, "areas": _areas},
    )
]
