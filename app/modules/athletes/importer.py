"""CSV import of athletes: column auto-mapping, dry-run preview, then commit.

Every row goes through ``AthleteService.save``, so permissions, the propose flow,
coach club scope and the minor/emergency-contact rules apply exactly as in the form.
Columns are matched by field key or by the (translated) field label, so a CSV made by
the athletes export or the report builder can be imported back as is.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from app.core.contact_ways import FIELD as WAYS_FIELD
from app.core.csvfile import BROKEN, csv_rows, refuse_not_csv
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.rbac.service import PermissionDenied
from app.modules.athletes.disciplines import name_lookup
from app.modules.athletes.duplicates import Duplicates, MatchKeys, norm
from app.modules.athletes.models import AthleteStatus, IdDocType, Sex
from app.modules.athletes.service import (
    CORE,
    DATE_FIELDS,
    FILE_FIELDS,
    GROUP_OF,
    RELATIONS,
    AthleteService,
    MemberClubService,
)

MAX_CSV_BYTES = 512 * 1024
MAX_ROWS = 2000
FULL_NAME = "full_name"
# The parents' phones: a column of its own (as the report exports it) that fills the
# phones of the entries the "parents" column names.
PARENTS_PHONE = "parents_phone"

# Report/export column keys and common spellings that differ from the field key.
ALIASES: dict[str, str] = {
    "weight": "weight_kg",
    "current_weight": "weight_kg",
    "current_weight_kg": "weight_kg",
    "club": "member_club",
    "emergency": "emergency_name",
    "joined": "joined_date",
    "weight_class": "weight_class_target",
    "consent": "consent_given",
    "Згода батьків": "consent_given",  # the label before the consent became one for all
    "name": FULL_NAME,
}
# Field whose label key differs from ``athletes.field.<field>``.
LABEL_KEYS: dict[str, tuple[str, ...]] = {
    "weight_kg": ("athletes.field.current_weight", "athletes.field.weight_kg"),
    FULL_NAME: ("athletes.field.full_name",),
}
TRUE_WORDS = frozenset({"1", "true", "yes", "y", "+", "так", "т", "да", "on", "x", "✓"})
DATE_FORMATS = ("%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%Y-%m-%d", "%Y.%m.%d")
SPLIT = re.compile(r"\s*[,;|]\s*")


_norm = norm  # header/value comparison key


@dataclass
class Column:
    header: str
    field: str | None  # None: not recognised
    allowed: bool = True  # False: recognised, but the user may not set it


@dataclass
class ImportRow:
    line: int
    name: str
    birth_date: str | None
    outcome: str = "create"  # create | propose | duplicate | error
    errors: dict[str, str] = field(default_factory=dict)
    athlete_id: str | None = None
    # Why the row is a possible duplicate: athletes of the club, earlier rows of the file.
    duplicates: Duplicates | None = None
    same_lines: list[int] = field(default_factory=list)

    @property
    def birth_display(self) -> str:
        try:
            return date.fromisoformat(self.birth_date or "").strftime("%d.%m.%Y")
        except ValueError:
            return self.birth_date or ""


@dataclass
class ImportReport:
    columns: list[Column]
    rows: list[ImportRow]
    committed: bool = False

    def count(self, outcome: str) -> int:
        return sum(1 for r in self.rows if r.outcome == outcome)

    @property
    def summary(self) -> dict[str, int]:
        return {k: self.count(k) for k in ("create", "propose", "duplicate", "error")}


class AthleteImporter:
    def __init__(self, svc: AthleteService, t: Translator) -> None:
        self.svc = svc
        self.t = t

    # ---- mapping ----------------------------------------------------------------------

    def fields(self) -> list[str]:
        return [f for f in GROUP_OF if f not in FILE_FIELDS and f != WAYS_FIELD]

    def _lookup(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for f in [*self.fields(), FULL_NAME, PARENTS_PHONE]:
            out.setdefault(_norm(f), f)
            for n in LABEL_KEYS.get(f, (f"athletes.field.{f}",)):
                out.setdefault(_norm(n), f)
                out.setdefault(_norm(self.t.gettext(n)), f)
        for alias, f in ALIASES.items():
            out.setdefault(_norm(alias), f)
        return out

    def map_columns(self, headers: Iterable[str]) -> list[Column]:
        lookup = self._lookup()
        editable = self.svc.editable_fields(create=True)
        seen: set[str] = set()
        cols = []
        for h in headers:
            f = lookup.get(_norm(h or ""))
            if f in seen:
                f = None  # a second column for the same field is ignored
            if f is not None:
                seen.add(f)
            allowed = (
                f is None
                or f == FULL_NAME
                or (f == PARENTS_PHONE and "parents" in editable)
                or f in editable
            )
            cols.append(Column(h or "", f, allowed))
        return cols

    # ---- parsing ----------------------------------------------------------------------

    @staticmethod
    def decode(data: bytes) -> str:
        if len(data) > MAX_CSV_BYTES:
            raise ValidationFailed({"file": "athletes.import.error.too_big"})
        refuse_not_csv(data)
        for enc in ("utf-8-sig", "cp1251"):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                continue
        raise ValidationFailed({"file": "athletes.import.error.encoding"})

    def read(self, data: bytes) -> tuple[list[Column], list[tuple[int, dict[str, str]]]]:
        text = self.decode(data)
        if not text.strip():
            raise ValidationFailed({"file": "athletes.import.error.empty"})
        try:
            return self._read(csv_rows(text))
        except csv.Error:
            raise ValidationFailed({"file": BROKEN}) from None

    def _read(self, reader: Any) -> tuple[list[Column], list[tuple[int, dict[str, str]]]]:
        headers = [h.strip() for h in next(reader, [])]
        cols = self.map_columns(headers)
        mapped = {c.field for c in cols if c.field}
        if not ({"last_name", "first_name"} <= mapped or FULL_NAME in mapped):
            raise ValidationFailed({"file": "athletes.import.error.header"})
        rows: list[tuple[int, dict[str, str]]] = []
        for cells in reader:
            if not any(c.strip() for c in cells):
                continue
            if len(rows) >= MAX_ROWS:
                raise ValidationFailed({"file": "athletes.import.error.too_many"})
            values = {}
            for col, cell in zip(cols, cells, strict=False):
                if col.field and col.allowed:
                    values[col.field] = cell.strip()
            rows.append((reader.line_num, values))
        return cols, rows

    # ---- value conversion -------------------------------------------------------------

    def _choice(self, value: str, options: Iterable[str], prefix: str) -> str:
        key = _norm(value)
        opts = list(options)
        for opt in opts:
            if key in (_norm(opt), _norm(self.t.gettext(f"{prefix}.{opt}"))):
                return opt
        # Short forms such as "ч"/"ж" or "m"/"f": an unambiguous prefix.
        hits = {
            opt
            for opt in opts
            if _norm(opt).startswith(key)
            or _norm(self.t.gettext(f"{prefix}.{opt}")).startswith(key)
        }
        if len(hits) == 1:
            return hits.pop()
        return value  # left as is: AthleteService reports an invalid choice

    @staticmethod
    def _date(value: str) -> str:
        for fmt in DATE_FORMATS:
            try:
                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                continue
        return value

    def convert(
        self, values: Mapping[str, str], lookups: Mapping[str, Mapping[str, str]]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        raw: dict[str, Any] = {}
        errors: dict[str, str] = {}
        for f, value in values.items():
            if value.startswith("'"):  # neutralised by csv_safe() on export
                value = value[1:]
            if f == FULL_NAME:
                parts = value.split()
                if parts and "last_name" not in values and "first_name" not in values:
                    raw["last_name"] = parts[0]
                    raw["first_name"] = " ".join(parts[1:2])
                    if len(parts) > 2 and "patronymic" not in values:
                        raw["patronymic"] = " ".join(parts[2:])
                continue
            if f in ("parents", PARENTS_PHONE):
                continue
            if value == "":
                continue
            if f in DATE_FIELDS:
                raw[f] = self._date(value)
            elif f == "sex":
                raw[f] = self._choice(value, [s.value for s in Sex], "athletes.sex")
            elif f == "status":
                raw[f] = self._choice(value, [s.value for s in AthleteStatus], "athletes.status")
            elif f == "id_doc_type":
                raw[f] = self._choice(value, [d.value for d in IdDocType], "athletes.id_doc_type")
            elif f == "consent_given":
                raw[f] = value.casefold() in TRUE_WORDS or value == self.t.gettext("common.yes")
            elif f == "weight_kg":
                raw[f] = value.replace(",", ".").replace("кг", "").strip()
            elif f == "disciplines":
                ids = []
                for name in SPLIT.split(value):
                    if not name:
                        continue
                    found = lookups["disciplines"].get(_norm(name))
                    if found is None:
                        errors[f] = "athletes.import.error.discipline"
                        break
                    ids.append(found)
                raw[f] = ids
            elif f == "member_club":
                found = lookups["clubs"].get(_norm(value))
                if found is None:
                    errors[f] = "athletes.import.error.club"
                raw[f] = found
            else:
                raw[f] = value
        parents = self._parents(values.get("parents", ""), values.get(PARENTS_PHONE, ""))
        if parents:
            raw["parents"] = parents
        return raw, errors

    def _parents(self, names: str, phones: str) -> list[dict[str, Any]]:
        """Entries from "Name (relation); Name 2" and "phone, phone 2" (the report's
        columns). A phone without a name is left to the service to report."""
        names, phones = names.lstrip("'"), phones.lstrip("'")
        name_list = [n for n in re.split(r"\s*[;|]\s*", names.strip()) if n]
        # The phones keep their places: ", +380..." is the second entry's phone.
        phone_list = SPLIT.split(phones.strip()) if phones.strip() else []
        out: list[dict[str, Any]] = []
        for i in range(max(len(name_list), len(phone_list))):
            text = name_list[i] if i < len(name_list) else ""
            if not text and not (phone_list[i] if i < len(phone_list) else ""):
                continue
            relation = None
            found = re.fullmatch(r"(.*?)\s*\(([^()]*)\)", text)
            if found:
                text = found.group(1)
                relation = self._choice(found.group(2), RELATIONS, "athletes.parents.relation")
            out.append(
                {
                    "name": text or None,
                    "relation": relation,
                    "phone": (phone_list[i] if i < len(phone_list) else "") or None,
                }
            )
        return out

    def _lookups(self) -> dict[str, dict[str, str]]:
        disciplines = name_lookup(self.svc.disciplines.list(), _norm)
        clubs: dict[str, str] = {}
        for c in MemberClubService(self.svc.session, self.svc.ctx).visible():
            for n in (c.name, c.short_name):
                if n:
                    clubs.setdefault(_norm(n), c.id)
        return {"disciplines": disciplines, "clubs": clubs}

    # ---- run --------------------------------------------------------------------------

    def run(
        self,
        data: bytes,
        *,
        default_club: str | None = None,
        confirm: bool | Collection[int] = False,
    ) -> ImportReport:
        """Validate and save every row in the current transaction.

        A row that may be a duplicate (of an athlete of the club, a deleted one too, or of
        an earlier row) is left out unless ``confirm`` names its line (True: every line).

        For a dry run the caller rolls the session back; nothing is dispatched or stored
        before commit (events are queued until commit, no files are involved).
        """
        self.svc.perms.require(f"{CORE}.create", allow_propose=True)
        cols, rows = self.read(data)
        lookups = self._lookups()
        seen: dict[tuple[str, Any], list[int]] = {}  # key -> lines that brought it
        created: set[str] = set()
        report = ImportReport(cols, [])
        for line, values in rows:
            raw, errors = self.convert(values, lookups)
            if default_club and not raw.get("member_club") and "member_club" not in errors:
                raw["member_club"] = default_club
            name = " ".join(
                str(raw.get(k) or "") for k in ("last_name", "first_name", "patronymic")
            ).strip()
            row = ImportRow(line, name, raw.get("birth_date"))
            report.rows.append(row)
            if errors:
                row.outcome, row.errors = "error", errors
                continue
            keys = MatchKeys.of(raw).items()
            confirmed = confirm is True or (confirm is not False and line in confirm)
            if not confirmed:
                row.same_lines = sorted({n for key in keys for n in seen.get(key, ())})
                found = self.svc.possible_duplicates(None, raw)
                # Those this run has created are the earlier rows.
                row.duplicates = found.without(created) if found is not None else None
                if row.same_lines or row.duplicates is not None:
                    row.outcome = "duplicate"
                    # Left out for now, but it may be confirmed: then the rows after it
                    # that look the same must have said so in the preview already.
                    for key in keys:
                        seen.setdefault(key, []).append(line)
                    continue
            try:
                result = self.svc.save(
                    None, raw, confirm_duplicate=confirmed, look_for_duplicates=confirmed
                )
            except ValidationFailed as exc:
                row.outcome, row.errors = "error", dict(exc.errors)
                continue
            except PermissionDenied:
                row.outcome, row.errors = "error", {"file": "athletes.import.error.permission"}
                continue
            for key in keys:
                seen.setdefault(key, []).append(line)
            if result.athlete is not None and not result.proposed:
                row.athlete_id = result.athlete.id
                created.add(result.athlete.id)
            else:
                row.outcome = "propose"
        return report

    def template_csv(self) -> bytes:
        """An empty CSV with the translated headers of every field the user can set."""
        editable = self.svc.editable_fields(create=True)
        headers = []
        for f in self.fields():
            if f in editable:
                key = LABEL_KEYS.get(f, (f"athletes.field.{f}",))[0]
                headers.append(self.t.gettext(key))
                if f == "parents":
                    headers.append(self.t.gettext("athletes.field.parents_phone"))
        buf = io.StringIO()
        csv.writer(buf, delimiter=";", lineterminator="\r\n").writerow(headers)
        return ("\ufeff" + buf.getvalue()).encode("utf-8")
