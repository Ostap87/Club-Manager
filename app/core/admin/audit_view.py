"""How the audit log shows a change: the field as the forms name it and moments the way
the rest of the pages print them, instead of column names and ISO text."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime

from app.core.db import Base
from app.core.i18n import Translator

_MOMENT = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Entries that are not a module's table and name their fields under a core prefix: the
# one-time redaction of core_0011 ("rows", "fields" -> "audit.private.field.*").
_OWN_PREFIX = {"audit_log": "audit.private"}


class AuditView:
    """``label(entity_type, field)`` and ``when(value)`` for ``core/admin/audit.html``."""

    def __init__(
        self,
        t: Translator,
        fmt_dt: Callable[[datetime | None], str],
        fmt_date: Callable[[date | None], str],
    ) -> None:
        self.t = t
        self.fmt_dt = fmt_dt
        self.fmt_date = fmt_date
        # field -> the distinct labels of "<module>.field.<field>" over all modules
        self._labels: dict[str, dict[str, str]] = {}
        for key, text in t.catalog.items():
            prefix, sep, name = key.rpartition(".field.")
            if sep and "." not in name:
                self._labels.setdefault(name, {})[prefix] = text

    def label(self, entity_type: str | None, field: str) -> str:
        """The label of ``<module>.field.<field>`` for the module the entity belongs to
        ("athlete_weight" -> "athletes"); any module's when they all name it the same;
        otherwise the column name as it is."""
        found = self._labels.get(field)
        if not found:
            return field
        if entity_type in _OWN_PREFIX and _OWN_PREFIX[entity_type] in found:
            return found[_OWN_PREFIX[entity_type]]
        if entity_type:
            head = entity_type.split("_", 1)[0]
            for prefix in (entity_type, entity_type + "s", head, head + "s"):
                if prefix in found:
                    return found[prefix]
        texts = {text for prefix, text in found.items() if prefix not in _OWN_PREFIX.values()}
        return texts.pop() if len(texts) == 1 else field

    def when(
        self, value: object, entity_type: str | None = None, field: str | None = None
    ) -> str | None:
        """A moment or a day kept as ISO text, printed as dd.mm.yyyy (HH:MM); None for
        any other value. A moment with an offset, or one without from a column declared
        ``DateTime(timezone=True)`` (SQLite gives those back naive, in UTC), is shown in
        the club's time; one from a plain ``DateTime`` column is a wall-clock time of the
        club (a team leg starts at 10:00) and is shown as it reads, as is one whose column
        is not known."""
        if not isinstance(value, str):
            return None
        try:
            if _DAY.match(value):
                return self.fmt_date(date.fromisoformat(value))
            if _MOMENT.match(value):
                moment = datetime.fromisoformat(value)
                if moment.tzinfo is not None or _utc_column(entity_type, field):
                    return self.fmt_dt(moment)
                return moment.strftime("%d.%m.%Y %H:%M")
        except ValueError:
            return None
        return None


def _utc_column(entity_type: str | None, field: str | None) -> bool:
    """The audited column (``audit_log.entity_type`` is the table name) holds UTC moments."""
    if not entity_type or not field:
        return False
    for mapper in Base.registry.mappers:
        if getattr(mapper.local_table, "name", None) == entity_type:
            column = mapper.columns.get(field)
            return column is not None and bool(getattr(column.type, "timezone", False))
    return False
