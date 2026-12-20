"""How the change log prints a moment kept as text: the way the rest of the pages print
them, instead of ISO text (``app/core/audit/describe.py``; the labels of the fields come
from ``app/core/audit/labels.py``)."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime

from app.core.db import Base
from app.core.i18n import Translator

_MOMENT = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class AuditView:
    """``when(value)`` for the describer of the change log."""

    def __init__(
        self,
        t: Translator,
        fmt_dt: Callable[[datetime | None], str],
        fmt_date: Callable[[date | None], str],
    ) -> None:
        self.t = t
        self.fmt_dt = fmt_dt
        self.fmt_date = fmt_date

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
