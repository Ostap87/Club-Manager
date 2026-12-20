"""CSV export of the change log («Хто що змінив»): the rows the page shows for the same
filters, all of them up to ``MAX_ROWS``.

The rows come from ``AuditQueryService.statement`` (the page's query, with
``visibility.visible_to``) and are shown through ``privacy.visible_entry``: private fields
masked, the super-administrator's entries and the field ``is_superadmin`` left out for
anybody else, other clubs never read. Times are the club's wall clock, as the page prints
them; fields are named and values printed as on the page (``AuditView``).

Format: UTF-8 with a BOM and ``;`` between the cells, as ``app.core.reports.to_csv``:
Excel with the Ukrainian regional settings (list separator ``;``) opens it by a double
click with Cyrillic and columns right. Every cell goes through ``csv_safe`` (a cell that
starts with ``=``, ``+``, ``-``, ``@``, a tab or a CR gets a leading ``'``).

The export is itself an entry of the change log (``export``, like every other export).
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from fastapi.responses import StreamingResponse

from app.core import clock, timezones
from app.core.admin.audit_view import AuditView
from app.core.audit.privacy import AuditEntry, visible_entry
from app.core.audit.service import record
from app.core.config import get_settings
from app.core.i18n import Translator, get_translator
from app.core.models import AuditLog
from app.core.reports import csv_safe

if TYPE_CHECKING:
    # The service lives with the page and its routes (``app/core/admin/audit.py``),
    # which import this module for the export route.
    from app.core.admin.audit import AuditFilter, AuditQueryService

MAX_ROWS = 50_000
DELIMITER = ";"
BOM = "\ufeff"
MEDIA_TYPE = "text/csv; charset=utf-8"
# Set on the response when the file stops at MAX_ROWS (the last line says so too).
CUT_HEADER = "X-Audit-Export-Truncated"
HEADER_KEYS = (
    "admin.audit.csv.when",
    "admin.audit.csv.actor",
    "admin.audit.action",
    "admin.audit.entity",
    "admin.audit.entity_id",
    "admin.audit.csv.details",
)
ARROW = " → "
EMPTY = "—"
SEPARATOR = "; "


def export_entries(svc: AuditQueryService, f: AuditFilter) -> tuple[list[AuditEntry], bool]:
    """The page's entries for ``f``, newest first, at most ``MAX_ROWS``; True when more
    matched. Made visible here, while the session is open: the file is written later."""
    rows = svc.db.scalars(
        svc.statement(f)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(MAX_ROWS + 1)
    ).all()
    superadmin = svc.actor.is_superadmin
    entries = [visible_entry(r, svc.gettext, superadmin=superadmin) for r in rows[:MAX_ROWS]]
    return entries, len(rows) > MAX_ROWS


class _Cells:
    """How a cell of the file reads: the page's texts, the club's time."""

    def __init__(self, t: Translator, zone: ZoneInfo) -> None:
        self.t = t
        self.zone = zone
        self.view = AuditView(t, self.moment, self.day)

    def moment(self, value: datetime | None) -> str:
        if value is None:
            return ""
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(self.zone).strftime("%d.%m.%Y %H:%M")

    def day(self, value: date | None) -> str:
        if value is None:
            return ""
        if isinstance(value, datetime):
            return self.moment(value)[:10]
        return value.strftime("%d.%m.%Y")

    def _named(self, prefix: str, key: str | None) -> str:
        full = f"{prefix}.{key}"
        return self.t.gettext(full) if key and self.t.has(full) else key or ""

    def value(self, v: Any, entity_type: str | None, field: str) -> str:
        if v is None:
            return EMPTY
        if v is True:
            return self.t.gettext("common.yes")
        if v is False:
            return self.t.gettext("common.no")
        when = self.view.when(v, entity_type, field)
        if when:
            return when
        if isinstance(v, Mapping | list | tuple):
            return json.dumps(v, ensure_ascii=False, default=str)
        return str(v)

    def details(self, e: AuditEntry) -> str:
        parts = []
        for field, change in sorted((e.changes or {}).items(), key=lambda kv: kv[0].lower()):
            label = self.view.label(e.entity_type, field)
            if isinstance(change, list | tuple) and len(change) == 2:
                before = self.value(change[0], e.entity_type, field)
                after = self.value(change[1], e.entity_type, field)
                parts.append(f"{label}: {before}{ARROW}{after}")
            else:
                parts.append(f"{label}: {self.value(change, e.entity_type, field)}")
        return SEPARATOR.join(parts)

    def row(self, e: AuditEntry) -> list[str]:
        return [
            self.moment(e.created_at),
            e.actor_name or self.t.gettext("admin.audit.system"),
            self._named("audit.action", e.action),
            self._named("entity", e.entity_type),
            e.entity_id or "",
            self.details(e),
        ]


def _line(cells: Iterable[str]) -> str:
    buf = io.StringIO()
    csv.writer(buf, delimiter=DELIMITER, lineterminator="\r\n").writerow(csv_safe(c) for c in cells)
    return buf.getvalue()


def csv_lines(entries: list[AuditEntry], cut: bool, t: Translator, zone: ZoneInfo) -> Iterator[str]:
    """The file, line by line: the BOM and the header, a line per entry, and the notice
    when the file stops at ``MAX_ROWS``."""
    cells = _Cells(t, zone)
    yield BOM + _line(t.gettext(k) for k in HEADER_KEYS)
    for e in entries:
        yield _line(cells.row(e))
    if cut:
        yield _line([t.gettext("admin.audit.csv.cut", n=f"{MAX_ROWS:,}".replace(",", " "))])


def export_translator() -> Translator:
    """The file's texts: the installation's language, as the other exports."""
    return get_translator(get_settings().default_locale)


def csv_response(svc: AuditQueryService, f: AuditFilter, t: Translator) -> StreamingResponse:
    """GET /api/v1/admin/audit/export: the file for ``f``, written as it is sent."""
    db, actor = svc.db, svc.actor
    entries, cut = export_entries(svc, f)
    zone = (
        clock.club_timezone(db, actor.club_id) if actor.club_id else timezones.installation_zone()
    )
    record(db, "export", "audit_log", None, summary=f"change-log.csv rows={len(entries)}")
    db.commit()
    today = clock.local_now_in(zone).date()
    headers = {"Content-Disposition": f'attachment; filename="change-log-{today.isoformat()}.csv"'}
    if cut:
        headers[CUT_HEADER] = str(MAX_ROWS)
    return StreamingResponse(
        (line.encode("utf-8") for line in csv_lines(entries, cut, t, zone)),
        media_type=MEDIA_TYPE,
        headers=headers,
    )
