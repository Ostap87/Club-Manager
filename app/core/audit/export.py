"""CSV export of the change log (settings specification 4.5, «Export»): the entries the
page shows for the same filters, newest first, at most ``MAX_ROWS``; the head
administrator's alone (2.8).

The rows come from ``AuditQueryService.statement`` (the page's query, with
``visibility.visible_to``) and are made visible through ``privacy.visible_entry``. The
file holds six columns, «Час», «Хто», «Дія», «Розділ», «Запис», «Що змінено», and labels
only: no value before or after, no address of a device; the values stay in the program.
Times are the club's wall clock, as the page prints them.

Format: UTF-8 with a BOM and ``;`` between the cells, as ``app.core.reports.to_csv``:
Excel with the Ukrainian regional settings (list separator ``;``) opens it by a double
click with Cyrillic and columns right. Every cell goes through ``csv_safe`` (a cell that
starts with ``=``, ``+``, ``-``, ``@``, a tab or a CR gets a leading ``'``).

The export is itself an entry of the change log: action ``export``, entity
``audit_log``, summary «Рядків: {n}» and the filters used.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import clock, timezones
from app.core.admin.audit_view import AuditView
from app.core.audit.labels import entities
from app.core.audit.privacy import AuditEntry, visible_entry
from app.core.audit.service import record
from app.core.config import get_settings
from app.core.db import Base
from app.core.i18n import Translator, get_translator
from app.core.models import AuditLog
from app.core.modules.registry import registry
from app.core.reports import csv_safe

if TYPE_CHECKING:
    # The service lives with the page and its routes (``app/core/admin/audit.py``),
    # which import this module for the export route.
    from app.core.admin.audit import AuditFilter, AuditQueryService

MAX_ROWS = 10_000
DELIMITER = ";"
BOM = "\ufeff"
MEDIA_TYPE = "text/csv; charset=utf-8"
HEADER_KEYS = (
    "admin.audit.col.time",
    "admin.audit.col.who",
    "admin.audit.action",
    "admin.audit.f.section",
    "admin.audit.export.record",
    "admin.audit.export.changed",
)
CORE_SECTION = "admin.audit.f.section.core"
TITLE_SEPARATOR = " · "
LABEL_SEPARATOR = ", "
SUMMARY_SEPARATOR = "; "


def count(svc: AuditQueryService, f: AuditFilter) -> int:
    """How many entries the page holds for ``f``: what the file would hold."""
    stmt = svc.statement(f)
    return int(svc.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)


def export_entries(svc: AuditQueryService, f: AuditFilter) -> list[AuditEntry]:
    """The page's entries for ``f``, newest first, at most ``MAX_ROWS``, made visible."""
    rows = svc.db.scalars(
        svc.statement(f).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(MAX_ROWS)
    ).all()
    superadmin = svc.actor.is_superadmin
    return [visible_entry(r, svc.gettext, superadmin=superadmin) for r in rows]


def _named(t: Translator, prefix: str, key: str | None) -> str:
    full = f"{prefix}.{key}"
    return t.gettext(full) if key and t.has(full) else key or ""


def module_of(table: str | None) -> str:
    """The module whose model owns ``table`` (a contributed ``AuditEntity`` first, then
    the mapper registry: core never imports a module); empty for core's own tables and
    for anything that is not a table."""
    if not table:
        return ""
    contributed = entities().get(table)
    if contributed is not None:
        return contributed.module
    for mapper in Base.registry.mappers:
        if getattr(mapper.local_table, "name", None) == table:
            parts = mapper.class_.__module__.split(".")
            return parts[2] if parts[:2] == ["app", "modules"] and len(parts) > 2 else ""
    return ""


class _Cells:
    """How a cell of the file reads: the page's labels, the club's time."""

    def __init__(self, db: Session, t: Translator, zone: ZoneInfo) -> None:
        self.db = db
        self.t = t
        self.zone = zone
        self.view = AuditView(t, self.moment, lambda d: d.strftime("%d.%m.%Y") if d else "")
        self._titles: dict[tuple[str, str], str | None] = {}

    def moment(self, value: datetime | None) -> str:
        if value is None:
            return ""
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(self.zone).strftime("%d.%m.%Y %H:%M")

    def section(self, e: AuditEntry) -> str:
        spec = registry.get(module_of(e.entity_type) or "")
        return self.t.gettext(spec.label_key if spec else CORE_SECTION)

    def _title(self, entity_type: str, entity_id: str) -> str | None:
        key = (entity_type, entity_id)
        if key not in self._titles:
            contributed = entities().get(entity_type)
            title = contributed.title if contributed else None
            self._titles[key] = title(self.db, entity_id) if title else None
        return self._titles[key]

    def record(self, e: AuditEntry) -> str:
        """The entity's label and which record: its title where the entity gives one,
        otherwise its identifier."""
        label = _named(self.t, "entity", e.entity_type)
        if not e.entity_id:
            return label
        which = self._title(e.entity_type, e.entity_id) or e.entity_id
        return f"{label}{TITLE_SEPARATOR}{which}"

    def changed(self, e: AuditEntry) -> str:
        """The labels of the changed fields, never their values."""
        labels = {self.view.label(e.entity_type, field) for field in (e.changes or {})}
        return LABEL_SEPARATOR.join(sorted(labels, key=str.lower))

    def row(self, e: AuditEntry) -> list[str]:
        return [
            self.moment(e.created_at),
            e.actor_name or self.t.gettext("admin.audit.system"),
            _named(self.t, "audit.action", e.action),
            self.section(e),
            self.record(e),
            self.changed(e),
        ]


def _line(cells: Iterable[str]) -> str:
    buf = io.StringIO()
    csv.writer(buf, delimiter=DELIMITER, lineterminator="\r\n").writerow(csv_safe(c) for c in cells)
    return buf.getvalue()


def csv_lines(db: Session, entries: list[AuditEntry], t: Translator, zone: ZoneInfo) -> list[str]:
    """The file, line by line: the BOM and the header, then a line per entry."""
    cells = _Cells(db, t, zone)
    return [BOM + _line(t.gettext(k) for k in HEADER_KEYS)] + [_line(cells.row(e)) for e in entries]


def export_translator() -> Translator:
    """The file's texts: the installation's language, as the other exports."""
    return get_translator(get_settings().default_locale)


def number(n: int) -> str:
    """``10 001``: digits grouped by a space."""
    return f"{n:,}".replace(",", " ")


def summary(n: int, f: AuditFilter, t: Translator) -> str:
    """«Рядків: {n}» and the filters used, for the export's own entry."""
    used = (
        ("admin.audit.action", _named(t, "audit.action", f.action) if f.action else None),
        ("admin.audit.entity", _named(t, "entity", f.entity_type) if f.entity_type else None),
        ("admin.audit.entity_id", f.entity_id),
        ("common.date_from", f.date_from.strftime("%d.%m.%Y") if f.date_from else None),
        ("common.date_to", f.date_to.strftime("%d.%m.%Y") if f.date_to else None),
    )
    parts = [t.gettext("admin.audit.export.summary", n=n)]
    parts.extend(f"{t.gettext(key)}: {value}" for key, value in used if value)
    return SUMMARY_SEPARATOR.join(parts)


def csv_response(svc: AuditQueryService, f: AuditFilter, t: Translator) -> StreamingResponse:
    """GET /admin/audit/export: the file for ``f`` (the route checks the count first),
    recorded in the change log."""
    db, actor = svc.db, svc.actor
    entries = export_entries(svc, f)
    zone = (
        clock.club_timezone(db, actor.club_id) if actor.club_id else timezones.installation_zone()
    )
    lines = csv_lines(db, entries, t, zone)
    record(db, "export", "audit_log", None, summary=summary(len(entries), f, t))
    db.commit()
    today = clock.local_now_in(zone).date()
    headers = {"Content-Disposition": f'attachment; filename="change-log-{today.isoformat()}.csv"'}
    return StreamingResponse(
        (line.encode("utf-8") for line in lines), media_type=MEDIA_TYPE, headers=headers
    )
