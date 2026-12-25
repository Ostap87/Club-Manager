"""CSV export of the change log (settings specification 4.5, «Export»): the entries the
page shows for the same filters, newest first, at most ``MAX_ROWS``; the
super-administrator's alone, as the page (2.8).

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
from typing import TYPE_CHECKING

from fastapi.responses import StreamingResponse
from sqlalchemy import func, select

from app.core import clock
from app.core.audit.describe import AuditDescriber, Described
from app.core.audit.privacy import AuditEntry, visible_entry
from app.core.audit.service import record
from app.core.config import get_settings
from app.core.i18n import Translator, get_translator
from app.core.models import AuditLog
from app.core.related import CHUNK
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


class _Cells:
    """How a cell of the file reads: the page's words, the club's time."""

    def __init__(self, d: AuditDescriber) -> None:
        self.d = d

    def changed(self, row: Described) -> str:
        """The labels of the changed fields, never their values."""
        labels = {*row.field_labels, *row.private}
        return LABEL_SEPARATOR.join(sorted(labels, key=str.lower))

    def record(self, e: AuditEntry) -> str:
        """The entity's label and which record: its title, else its identifier (the
        file is read outside the program, where a link cannot tell)."""
        label = self.d.entity_label(e.entity_type)
        if not e.entity_id:
            return label
        which = self.d.title(e.entity_type, e.entity_id) or e.entity_id
        return f"{label}{TITLE_SEPARATOR}{which}"

    def row(self, e: AuditEntry) -> list[str]:
        row = self.d.describe(e)
        return [
            self.d.moment(e.created_at),
            row.who,
            row.action,
            row.section,
            self.record(e),
            self.changed(row),
        ]


def _line(cells: Iterable[str]) -> str:
    buf = io.StringIO()
    csv.writer(buf, delimiter=DELIMITER, lineterminator="\r\n").writerow(csv_safe(c) for c in cells)
    return buf.getvalue()


def csv_lines(entries: list[AuditEntry], d: AuditDescriber) -> list[str]:
    """The file, line by line: the BOM and the header, then a line per entry."""
    cells = _Cells(d)
    header = BOM + _line(d.t.gettext(k) for k in HEADER_KEYS)
    lines = [header]
    for i in range(0, len(entries), CHUNK):
        part = entries[i : i + CHUNK]
        d.prepare(part)
        lines += [_line(cells.row(e)) for e in part]
    return lines


def export_translator() -> Translator:
    """The file's texts: the installation's language, as the other exports."""
    return get_translator(get_settings().default_locale)


def number(n: int) -> str:
    """``10 001``: digits grouped by a space."""
    return f"{n:,}".replace(",", " ")


def summary(n: int, used: list[str], t: Translator) -> str:
    """«Рядків: {n}» and the filters used («Розділ: …»), for the export's own entry."""
    return SUMMARY_SEPARATOR.join([t.gettext("admin.audit.export.summary", n=n), *used])


def csv_response(
    svc: AuditQueryService, f: AuditFilter, d: AuditDescriber, used: list[str]
) -> StreamingResponse:
    """GET /admin/audit/export: the file for ``f`` (the route checks the count first),
    recorded in the change log with the filters ``used``."""
    entries = export_entries(svc, f)
    lines = csv_lines(entries, d)
    record(svc.db, "export", "audit_log", None, summary=summary(len(entries), used, d.t))
    svc.db.commit()
    today = clock.local_now_in(d.zone).date()
    headers = {"Content-Disposition": f'attachment; filename="change-log-{today.isoformat()}.csv"'}
    return StreamingResponse(
        (line.encode("utf-8") for line in lines), media_type=MEDIA_TYPE, headers=headers
    )
