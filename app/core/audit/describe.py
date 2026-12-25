"""An entry of the change log in words (settings specification 4.5, W-21): who, what
kind of action, which record, the summary line of the list and the rows of the detail,
with every value formatted the way the forms show it.

The page (``core/admin/audit.html``), the API and the CSV export describe entries
through ``AuditDescriber``; the labels come from ``app/core/audit/labels.py``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from sqlalchemy import Numeric, String
from sqlalchemy.orm import Session

from app.core.admin.audit_view import AuditView
from app.core.audit import kinds
from app.core.audit.labels import (
    HIDDEN_COLUMNS,
    AuditEntity,
    decimal,
    default_title,
    entities,
    exists,
    field_key,
    gone_title,
    keyed_record,
    mapper_of,
    module_of,
    ref_table,
)
from app.core.audit.privacy import AuditEntry
from app.core.audit.service import BATCH_PREFIX
from app.core.i18n import Translator
from app.core.modules.registry import registry
from app.core.related import read, relatives

ID_LENGTH = 26  # of a record's identifier (``app.core.ids``)
LONG_TEXT = 200  # characters of a value shown before «Показати повністю»
CREATE_ROWS = 8  # fields of a new record shown before «Показати всі поля»
SUMMARY_FIELDS = 3  # labels in «Змінено: …» before "and {n} more"
CORE_SECTION = "admin.audit.f.section.core"
SYSTEM_NAMES = frozenset({"", "system"})
_CREATE, _PURGE = "create", "purge"
_PLAIN = {
    "create": "admin.audit.sum.create",
    "delete": "admin.audit.sum.delete",
    "restore": "admin.audit.sum.restore",
    "purge": "admin.audit.sum.purge",
}


@dataclass(frozen=True)
class Value:
    """A value of a field as the page prints it."""

    text: str = ""
    empty: bool = False
    # The whole text when ``text`` holds only its first ``LONG_TEXT`` characters.
    full: str | None = None
    mono: bool = False  # an identifier nobody can name otherwise


@dataclass(frozen=True)
class Row:
    label: str
    before: Value
    after: Value


@dataclass(frozen=True)
class Summary:
    text: str
    url: str | None = None
    # The stored summary when no formatter knew it («Технічна примітка»).
    note: str | None = None


@dataclass
class Described:
    entry: AuditEntry
    who: str
    action: str
    tone: str
    entity: str
    title: str | None
    url: str | None
    gone: bool
    summary: Summary
    rows: list[Row] = field(default_factory=list)
    more_rows: list[Row] = field(default_factory=list)  # a new record's fields past 8
    show_before: bool = True
    show_after: bool = True
    private: list[str] = field(default_factory=list)
    section: str = ""
    history_href: str | None = None

    @property
    def what(self) -> str:
        """«Спортсмен · <title>»."""
        return f"{self.entity} · {self.title}" if self.title else self.entity

    @property
    def field_labels(self) -> list[str]:
        return [r.label for r in (*self.rows, *self.more_rows)]


SummaryFormatter = Callable[[Translator, AuditEntry], Summary | None]


def _preset(t: Translator, e: AuditEntry) -> Summary | None:
    key = f"admin.presets.{e.summary}"
    if not e.summary or not t.has(key):
        return None
    return Summary(t.gettext("admin.audit.sum.preset", name=t.gettext(key)))


def _sessions(t: Translator, e: AuditEntry) -> Summary | None:
    kind, _, n = (e.summary or "").partition("=")
    if kind == "one":
        return Summary(t.gettext("admin.audit.sum.sessions_one"))
    if kind in ("all", "others") and n.isdigit():
        return Summary(t.gettext(f"admin.audit.sum.sessions_{kind}", n=int(n)))
    return None


def _backup(t: Translator, e: AuditEntry) -> Summary | None:
    key = f"admin.audit.sum.backup_{e.summary}"
    # Encryption is about all the backups: its entries name no file.
    about_all = (e.summary or "").startswith("encryption_")
    if not (e.entity_id or about_all) or not t.has(key):
        return None
    return Summary(t.gettext(key, file=e.entity_id or ""))


def _request(t: Translator, e: AuditEntry) -> Summary | None:
    kind, _, cr_id = (e.summary or "").partition(":")
    if kind != "change_request" or not cr_id:
        return None
    return Summary(t.gettext("admin.audit.sum.request"), url=f"/changes/{cr_id}")


def _locked(t: Translator, e: AuditEntry) -> Summary | None:
    return Summary(t.gettext("admin.audit.sum.login", login=e.summary)) if e.summary else None


def _server(t: Translator, e: AuditEntry) -> Summary | None:
    return Summary(t.gettext("admin.audit.sum.server")) if e.summary == "cli" else None


def contact_summary(t: Translator, e: AuditEntry) -> Summary | None:
    """A contact saved to a phone (app/core/vcard.py), for the entities that have one:
    ``AuditEntity(..., summary=contact_summary)``."""
    kind, _, what = (e.summary or "").partition(" ")
    if e.action != "export" or kind != "contact" or what not in ("qr", "vcf"):
        return None
    return Summary(t.gettext(f"admin.audit.sum.contact_{what}"))


SUMMARIES: dict[str, SummaryFormatter] = {
    "permission_preset": _preset,
    "session_revoked": _sessions,
    "backup": _backup,
    "propose": _request,
    "approve": _request,
    "reject": _request,
    "withdraw": _request,
    "login_locked": _locked,
    "password_reset": _server,
}


class AuditDescriber:
    """Describes the entries of one page (titles are looked up once per record)."""

    def __init__(self, db: Session, t: Translator, zone: ZoneInfo) -> None:
        self.db = db
        self.t = t
        self.zone = zone
        self.view = AuditView(t, self.moment, self.day)
        self._entities = entities()
        self._titles: dict[tuple[str, str], str | None] = {}
        self._exists: dict[tuple[str, str], bool] = {}
        self._held: list[Any] = []

    def prepare(self, entries: Sequence[AuditEntry]) -> None:
        """Read the records these entries name, one query for a table: each is asked for
        several times below, by its identifier, and is there while it is held here."""
        ask: dict[str, set[str]] = {}
        for e in entries:
            if e.entity_id:
                ask.setdefault(e.entity_type, set()).add(e.entity_id)
            for column, change in (e.changes or {}).items():
                keyed = keyed_record(e.entity_type, column)
                if keyed is not None:
                    ask.setdefault(keyed[1], set()).add(keyed[2])
                target = ref_table(e.entity_type, column)
                if target is None:
                    continue
                for value in change if isinstance(change, list | tuple) else [change]:
                    for v in value if isinstance(value, list | tuple) else [value]:
                        if isinstance(v, str) and v:
                            ask.setdefault(target, set()).add(v)
        held: list[Any] = []
        for table, ids in ask.items():
            mapper = mapper_of(table)
            keys = mapper.primary_key if mapper is not None else ()
            if mapper is None or [k.name for k in keys] != ["id"]:
                continue
            if isinstance(keys[0].type, String):
                held += read(self.db, mapper.class_, sorted(ids))
        near = relatives(self.db, held)
        # A record may be named by a relative of its relative: a freeze by its athlete.
        self._held = [*held, *near, *relatives(self.db, near)]

    # ---- moments ------------------------------------------------------------------------

    def _local(self, value: datetime) -> datetime:
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(self.zone)

    def moment(self, value: datetime | None) -> str:
        return self._local(value).strftime("%d.%m.%Y %H:%M") if value else ""

    def exact(self, value: datetime) -> str:
        """«Точний час»: with seconds."""
        return self._local(value).strftime("%d.%m.%Y %H:%M:%S")

    def iso(self, value: datetime) -> str:
        return self._local(value).isoformat(timespec="seconds")

    @staticmethod
    def day(value: date | None) -> str:
        return value.strftime("%d.%m.%Y") if value else ""

    # ---- names --------------------------------------------------------------------------

    def _gettext(self, key: str, fallback: str) -> str:
        return self.t.gettext(key) if self.t.has(key) else fallback

    def entity(self, entity_type: str) -> AuditEntity | None:
        return self._entities.get(entity_type)

    def entity_label(self, entity_type: str) -> str:
        found = self.entity(entity_type)
        key = found.label_key if found else f"entity.{entity_type}"
        return self._gettext(key, entity_type)

    def action_label(self, action: str) -> str:
        return self._gettext(f"audit.action.{action}", action)

    def field_label(self, entity_type: str | None, column: str) -> str:
        keyed = keyed_record(entity_type, column)
        if keyed is not None:
            return self.title(keyed[1], keyed[2]) or self.t.gettext("admin.audit.record_gone")
        key = field_key(entity_type, column, self.t.has)
        if key is None and entity_type == "audit_log":
            key = f"audit.private.field.{column}"
        return self.t.gettext(key) if key and self.t.has(key) else column

    def who(self, e: AuditEntry) -> str:
        if e.actor_name and e.actor_name not in SYSTEM_NAMES:
            return e.actor_name
        if e.action in ("login_failed", "login_locked") and e.actor_id is None:
            return self.t.gettext("admin.audit.unknown_user")
        return self.t.gettext("admin.audit.system")

    def section(self, entity_type: str) -> str:
        spec = registry.get(module_of(entity_type) or "")
        return self.t.gettext(spec.label_key if spec else CORE_SECTION)

    def title(self, entity_type: str, entity_id: str | None) -> str | None:
        """Which record: the entity's ``title``, else its naming column."""
        if not entity_id:
            return None
        key = (entity_type, entity_id)
        if key not in self._titles:
            found = self.entity(entity_type)
            try:
                # Of a record removed for good: what the entry of its removal kept.
                text = gone_title(self.db, entity_type, entity_id)
                if text is not None:
                    pass
                elif found is not None and found.title is not None:
                    text = found.title(self.db, entity_id)
                else:
                    text = default_title(self.db, entity_type, entity_id)
            except Exception:  # a broken title never breaks the page
                text = None
            self._titles[key] = text
        return self._titles[key]

    def exists(self, entity_type: str, entity_id: str) -> bool:
        key = (entity_type, entity_id)
        if key not in self._exists:
            self._exists[key] = exists(self.db, entity_type, entity_id)
        return self._exists[key]

    def url(self, entity_type: str, entity_id: str | None) -> str | None:
        found = self.entity(entity_type)
        if not entity_id or found is None or found.url is None:
            return None
        if mapper_of(entity_type) is not None and not self.exists(entity_type, entity_id):
            return None
        return found.url(entity_id)

    def gone(self, entity_type: str, entity_id: str | None) -> bool:
        """The entry names a record of a table that is no longer there (or deleted)."""
        if not entity_id or mapper_of(entity_type) is None:
            return False
        return not self.exists(entity_type, entity_id)

    # ---- values -------------------------------------------------------------------------

    def value(self, entity_type: str | None, column: str, raw: Any, *, masked: bool) -> Value:
        """A stored value as words (W-21)."""
        if raw is None or raw == "" or raw == [] or raw == {}:
            return Value("—", empty=True)
        if masked:
            return Value(str(raw))
        found = self.entity(entity_type or "")
        keyed = keyed_record(entity_type, column)
        fmt = found.values.get(keyed[0] if keyed else column) if found else None
        if fmt is not None:
            text = fmt(self.t, raw)
            if text is not None:
                return self._text(text)
        if isinstance(raw, bool):
            return Value(self.t.gettext("common.yes" if raw else "common.no"))
        target = ref_table(entity_type, column)
        if target is not None and isinstance(raw, str):
            title = self.title(target, raw)
            return Value(title) if title else Value(self.t.gettext("admin.audit.record_gone"))
        if target is not None and isinstance(raw, list | tuple):
            gone = self.t.gettext("admin.audit.record_gone")
            # An old entry may hold the names themselves instead of the ids.
            names = [
                self.title(target, str(v)) or (gone if len(str(v)) == ID_LENGTH else str(v))
                for v in raw
            ]
            return self._text(", ".join(names))
        if isinstance(raw, list | tuple):
            return self._text(", ".join(self._item(v) for v in raw))
        if isinstance(raw, Mapping):
            return self._text("; ".join(f"{k}: {self._item(v)}" for k, v in raw.items()), mono=True)
        when = self.view.when(raw, entity_type, column)
        if when:
            return Value(when)
        if self._numeric(entity_type, column) or isinstance(raw, float):
            return Value(decimal(raw) or str(raw))
        return self._text(str(raw))

    def _item(self, value: Any) -> str:
        if isinstance(value, bool):
            return self.t.gettext("common.yes" if value else "common.no")
        if isinstance(value, list | tuple | Mapping):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    @staticmethod
    def _numeric(entity_type: str | None, column: str) -> bool:
        mapper = mapper_of(entity_type)
        col = mapper.columns.get(column) if mapper is not None else None
        return col is not None and isinstance(col.type, Numeric)

    @staticmethod
    def _text(text: str, *, mono: bool = False) -> Value:
        if len(text) > LONG_TEXT:
            return Value(text[:LONG_TEXT].rstrip() + "…", full=text, mono=mono)
        return Value(text, mono=mono)

    # ---- the entry ----------------------------------------------------------------------

    def _pair(self, entity_type: str, column: str, change: Any) -> bool:
        """Whether a stored change is ``[before, after]`` rather than one value."""
        if not isinstance(change, list | tuple) or len(change) != 2:
            return False
        found = self.entity(entity_type)
        if found is not None and column in found.lists:
            return all(v is None or isinstance(v, list | tuple) for v in change)
        return True

    def _rows(self, e: AuditEntry) -> list[Row]:
        rows: list[Row] = []
        changes = e.changes or {}
        for column, change in changes.items():
            if column.startswith("_") or column in HIDDEN_COLUMNS:
                continue
            if column in e.private:
                continue
            # An id written next to the name it stands for (``promoted_athlete_id`` and
            # ``promoted_athlete``): the name says it.
            if column.endswith("_id") and column[:-3] in changes:
                continue
            if self._pair(e.entity_type, column, change):
                before, after = change
            else:
                before, after = None, change
            masked = column.endswith("_key")
            if e.action == _CREATE and after in (None, "", [], {}):
                continue
            if e.action == _PURGE and before in (None, "", [], {}):
                continue
            rows.append(
                Row(
                    self.field_label(e.entity_type, column),
                    self.value(e.entity_type, column, before, masked=masked),
                    self.value(e.entity_type, column, after, masked=masked),
                )
            )
        return rows

    def _changed(self, labels: list[str], private: list[str]) -> str:
        """«Змінено: Телефон, Адреса …»: three labels, then the count of the rest; the
        fields kept without values last."""
        if not labels:
            return self.t.gettext("admin.audit.sum.private_only", fields=", ".join(private))
        shown = ", ".join(labels[:SUMMARY_FIELDS])
        if len(labels) > SUMMARY_FIELDS:
            more = self.t.gettext("admin.audit.sum.more", n=len(labels) - SUMMARY_FIELDS)
            shown = f"{shown} {more}"
        text = self.t.gettext("admin.audit.sum.update", fields=shown)
        if private:
            text += "; " + self.t.gettext("admin.audit.sum.private", fields=", ".join(private))
        return text

    def summary(self, e: AuditEntry, labels: list[str], private: list[str]) -> Summary:
        kind, _, batch_id = (e.summary or "").removeprefix(BATCH_PREFIX).partition(":")
        if (e.summary or "").startswith(BATCH_PREFIX) and batch_id:
            # Part of a bulk action: what changed here, and the way to the whole action.
            part = self.summary(replace(e, summary=None), labels, private)
            href = "/admin/audit?" + urlencode({"entity_type": kind, "entity_id": batch_id})
            text = self.t.gettext("admin.audit.sum.batch", what=part.text)
            return Summary(text, url=href)
        found = self.entity(e.entity_type)
        formatters: list[SummaryFormatter] = [found.summary] if found and found.summary else []
        if e.action in SUMMARIES:
            formatters.append(SUMMARIES[e.action])
        for fmt in formatters:
            done = fmt(self.t, e)
            if isinstance(done, Summary):
                return done
        if e.action in _PLAIN:
            return Summary(self.t.gettext(_PLAIN[e.action]))
        if private and found is not None and found.medical:
            return Summary(self.t.gettext("admin.audit.sum.medical"))
        if (labels or private) and not e.summary:
            return Summary(self._changed(labels, private))
        return Summary(self.t.gettext("admin.audit.details"), note=e.summary or None)

    def describe(self, e: AuditEntry) -> Described:
        rows = self._rows(e)
        private = [self.field_label(e.entity_type, f) for f in e.private]
        labels = [r.label for r in rows]
        title = self.title(e.entity_type, e.entity_id)
        more: list[Row] = []
        if e.action == _CREATE and len(rows) > CREATE_ROWS:
            rows, more = rows[:CREATE_ROWS], rows[CREATE_ROWS:]
        return Described(
            entry=e,
            who=self.who(e),
            action=self.action_label(e.action),
            tone=kinds.tone(e.action),
            entity=self.entity_label(e.entity_type),
            title=title,
            url=self.url(e.entity_type, e.entity_id),
            gone=self.gone(e.entity_type, e.entity_id),
            summary=self.summary(e, labels, private),
            rows=rows,
            more_rows=more,
            show_before=e.action != _CREATE,
            show_after=e.action != _PURGE,
            private=private,
            section=self.section(e.entity_type),
            history_href=(
                "/admin/audit?"
                + urlencode({"entity_type": e.entity_type, "entity_id": e.entity_id})
                if e.entity_id
                else None
            ),
        )

    def record_label(self, entity_type: str, entity_id: str | None) -> str:
        """«Спортсмен · <title>» for the record chip and the export."""
        label = self.entity_label(entity_type)
        title = self.title(entity_type, entity_id)
        return f"{label} · {title}" if title else label
