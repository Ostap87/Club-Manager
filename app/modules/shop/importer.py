"""Catalogue import: a CSV of items (and their photos), preview first, then apply.

Columns: ``code; name; category; price; currency; sizes; availability; description;
photo; active; stock; expected``. The ``code`` is the club's own short code of an item: a
second import finds the item by it and updates it instead of creating a twin. Every row goes through
``ShopService.save_item``, so the rules of the form apply; nothing is deleted (an item
missing from the file stays, ``active=no`` takes it off the catalogue).

``stock`` is the number left of each size, "S=3, M=0" (or "5" for an item with no sizes):
the item begins to count, a number that differs is corrected with the import as the
reason. A file without the column, or an empty cell, changes no number. The preview tells
which numbers it was made with (``ImportReport.seen``); a row whose numbers are others by
the time the file is applied (somebody was given an item) is not written: "changed".

Photos come from a zip (the page) or a folder (the command line), matched by file name.
A zip that is not a plain set of images is refused whole; a single bad photo refuses its
row only. A photo file is read and decoded at most once in a run, however many rows name
it, and nothing of it is kept on the rows: the memory a run needs does not grow with the
file.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any

from app.core.csvfile import refuse_not_csv
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.storage.images import square_photo
from app.modules.shop.models import ShopItem
from app.modules.shop.photos import MB, NoPhotos, PhotoRefused, Photos, photo_key, photo_name_ok
from app.modules.shop.service import (
    CATEGORIES,
    PreparedPhoto,
    ShopService,
    clean_code,
)
from app.modules.shop.stock import AVAILABILITY, clean_names, clean_number

log = logging.getLogger("scm.shop.import")

MAX_CSV_BYTES = 512 * 1024
MAX_ROWS = 1000
COLUMNS = (
    "code",
    "name",
    "category",
    "price",
    "currency",
    "sizes",
    "availability",
    "description",
    "photo",
    "active",
    "stock",
    "expected",
)
REQUIRED = ("code", "name", "category")
# Fields compared for "what changes", in the order of the preview.
COMPARED = (
    "name",
    "category",
    "price",
    "currency",
    "sizes",
    "count_stock",
    "availability",
    "expected_on",
    "description",
    "is_active",
)
_STOCK = re.compile(r"([^=:]+?)\s*[=:]\s*(\d{1,5})")
LABELS: dict[str, tuple[str, ...]] = {
    "code": ("shop.field.code",),
    "name": ("shop.field.name",),
    "category": ("shop.field.category",),
    "price": ("shop.field.price",),
    "currency": ("shop.field.currency",),
    "sizes": ("shop.field.sizes",),
    "availability": ("shop.field.availability",),
    "description": ("shop.field.description",),
    "photo": ("shop.field.photo",),
    "active": ("shop.field.is_active", "shop.import.col.active"),
    "stock": ("shop.field.stock",),
    "expected": ("shop.field.expected_on",),
}
YES = frozenset({"1", "yes", "y", "true", "+", "так", "т", "on", "x"})
NO = frozenset({"0", "no", "n", "false", "-", "ні", "н", "off"})
SAMPLE_ROWS = (
    (
        "KIM-A-WHITE",
        "Кімоно BJJ, біле",
        "kimono",
        "2400",
        "UAH",
        "A1, A2, A3",
        "to_order",
        "Щільна тканина, підходить для змагань.",
        "KIM-A-WHITE.jpg",
        "yes",
        "",
        "",
    ),
    (
        "MERCH-TEE",
        "Клубна футболка",
        "merch",
        "",
        "UAH",
        "S, M, L, XL",
        "in_stock",
        "",
        "",
        "yes",
        "S=3, M=5, L=0, XL=2",
        "",
    ),
)


def parse_stock(text: str) -> dict[str, int] | None:
    """The numbers of a cell by the name of the size ("": the item has no sizes); None
    when they cannot be read."""
    number = clean_number(text)
    if number is not None:
        return {"": number}
    found: dict[str, int] = {}
    for part in text.replace(";", ",").split(","):
        if not part.strip():
            continue
        m = _STOCK.fullmatch(part.strip())
        name = " ".join(m[1].split()) if m else ""
        number = clean_number(m[2]) if m else None
        if number is None or name.casefold() in {n.casefold() for n in found}:
            return None
        found[name] = number
    return found or None


def _norm(text: str) -> str:
    return re.sub("[\\s_\\-.()'`\u2019\u02bc]+", "", text.casefold())


@dataclass
class _Use:
    """Who needs a photo file in this run."""

    left: int = 0  # rows that still wait for it
    # The photos (their SHA-256, None: no photo) the items of those rows have now.
    have: set[str | None] = field(default_factory=set)


@dataclass
class _File:
    """What is known about a photo file once it was read."""

    digest: str = ""
    error: str = ""  # an i18n key: the file cannot be used
    prepared: PreparedPhoto | None = None  # kept while rows wait for it, when writing


class _PhotoFiles:
    """The photo files of one run: each is read and decoded once, when the first row
    that names it comes up; the rows after it get what was found then. The processed
    picture is kept only when the run writes, and only until the last row that names the
    file took it."""

    def __init__(self, photos: Photos, uses: dict[str, _Use], max_mb: int, keep: bool) -> None:
        self.photos = photos
        self.uses = uses
        self.max_mb = max_mb
        self.keep = keep
        self._files: dict[str, _File] = {}

    def take(self, name: str) -> _File:
        key = photo_key(name)
        use = self.uses[key]
        use.left -= 1
        found = self._files.get(key)
        if found is None:
            found = self._files[key] = self._load(key, use)
        out = replace(found)
        if use.left <= 0:
            found.prepared = None
        return out

    def _load(self, key: str, use: _Use) -> _File:
        try:
            data = self.photos.read(key, self.max_mb * MB)
        except PhotoRefused as exc:
            return _File(error=exc.key)
        if data is None:
            return _File(error="shop.import.error.photo_missing")
        digest = hashlib.sha256(data).hexdigest()
        if use.have == {digest}:
            # Every row that names the file has this very photo already: these bytes
            # were accepted once, there is nothing to decode.
            return _File(digest)
        try:
            image = square_photo(data, max_mb=self.max_mb, field="photo")
        except ValidationFailed as exc:
            return _File(digest, next(iter(exc.errors.values())))
        except Exception as exc:
            # A decoder can fail in ways of its own on a damaged file: a row error.
            log.warning("Photo refused, the decoder failed: %s", type(exc).__name__)
            return _File(digest, "error.upload.not_image")
        return _File(digest, prepared=PreparedPhoto(image, digest) if self.keep else None)


Seen = dict[str, dict[str, int]]


def parse_seen(text: str) -> Seen:
    """``ImportReport.seen`` as the page or the caller of the API sends it back. What is
    not understood says nothing was seen, so no number is replaced by it."""
    try:
        found = json.loads(text or "{}")
        return {
            str(code): {str(size): int(n) for size, n in numbers.items()}
            for code, numbers in found.items()
        }
    except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
        return {}


@dataclass
class Change:
    field: str
    old: str
    new: str


@dataclass
class ImportRow:
    line: int
    code: str
    name: str
    outcome: str = "create"  # create | update | same | error | changed
    errors: dict[str, str] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)
    photo: str = ""  # the file named in the row
    photo_state: str = ""  # "" | new | same | not_supplied
    item_id: str | None = None


@dataclass
class ImportReport:
    rows: list[ImportRow]
    ignored: list[str]  # headers that are not columns of the import
    photos: int | None  # files in the archive; None: no archive
    applied: int = 0  # rows written by this run (still to be committed by the caller)
    committed: bool = False
    # The numbers left that the rows would replace, by code and size, as they were read:
    # sent back with "apply".
    seen: Seen = field(default_factory=dict)

    def count(self, outcome: str) -> int:
        return sum(1 for r in self.rows if r.outcome == outcome)

    @property
    def summary(self) -> dict[str, int]:
        return {k: self.count(k) for k in ("create", "update", "same", "error", "changed")}


def _text(raw: bytes) -> tuple[str, bool]:
    """The file as text, and whether it had to be read as Windows-1251 (an older Excel).
    UTF-8 is tried first and strictly. Windows-1251 is taken only for a file that does
    not look like UTF-8 with a few damaged bytes: read as 1251 such a file would give
    garbled names that import without a complaint."""
    try:
        return raw.decode("utf-8-sig"), False
    except UnicodeDecodeError:
        pass
    refused = ValidationFailed({"file": "shop.import.error.encoding"})
    loose = raw.decode("utf-8", errors="replace")
    damaged = loose.count("\ufffd")
    whole = sum(1 for ch in loose if ord(ch) > 127) - damaged
    if whole > damaged:
        raise refused
    try:
        text = raw.decode("cp1251")
    except UnicodeDecodeError:
        raise refused from None
    if any(ord(ch) < 32 and ch not in "\t\r\n" for ch in text):
        raise refused  # not a text file at all
    return text, True


def _display(field_name: str, value: Any, t: Translator) -> str:
    if value is None or value == "":
        return "—"
    if field_name == "price" and isinstance(value, Decimal):
        return f"{value:.2f}".replace(".", ",")
    if field_name == "category":
        return t.gettext(f"shop.category.{value}")
    if field_name == "availability":
        return t.gettext(f"shop.availability.{value}")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    if field_name in ("is_active", "count_stock"):
        return t.gettext("shop.import.yes" if value else "shop.import.no")
    return str(value)


class CatalogueImporter:
    def __init__(self, svc: ShopService, t: Translator) -> None:
        self.svc = svc
        self.t = t
        self._choices = {
            "category": self._words(CATEGORIES, "shop.category"),
            "availability": self._words(AVAILABILITY, "shop.availability"),
        }

    def _words(self, keys: tuple[str, ...], prefix: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for k in keys:
            out[_norm(k)] = k
            out[_norm(self.t.gettext(f"{prefix}.{k}"))] = k
        return out

    # ---- the file -----------------------------------------------------------------------

    def template_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
        writer.writerow(COLUMNS)
        writer.writerows(SAMPLE_ROWS)
        return buf.getvalue()

    def _headers(self, header: list[str], legacy: bool) -> tuple[dict[int, str], list[str]]:
        lookup: dict[str, str] = {}
        for col in COLUMNS:
            lookup[_norm(col)] = col
            for key in LABELS[col]:
                lookup.setdefault(_norm(self.t.gettext(key)), col)
        mapping: dict[int, str] = {}
        ignored: list[str] = []
        for i, h in enumerate(header):
            col = lookup.get(_norm(h or ""))
            if col is None or col in mapping.values():
                if (h or "").strip():
                    ignored.append(h.strip())
                continue
            mapping[i] = col
        if legacy and not mapping:
            # Read as Windows-1251 and not one known column: it is not such a file.
            raise ValidationFailed({"file": "shop.import.error.encoding"})
        missing = [c for c in REQUIRED if c not in mapping.values()]
        if missing:
            raise ValidationFailed({"file": "shop.import.error.columns"})
        return mapping, ignored

    def _records(self, data: bytes) -> tuple[list[tuple[int, dict[str, str]]], list[str]]:
        if len(data) > MAX_CSV_BYTES:
            raise ValidationFailed({"file": "shop.import.error.too_large"})
        refuse_not_csv(data)
        text, legacy = _text(data)
        if not text.strip():
            raise ValidationFailed({"file": "shop.import.error.empty"})
        first = text.splitlines()[0]
        delimiter = ";" if first.count(";") >= first.count(",") else ","
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        try:
            header = next(reader)
        except (StopIteration, csv.Error):
            raise ValidationFailed({"file": "shop.import.error.empty"}) from None
        mapping, ignored = self._headers(header, legacy)
        records: list[tuple[int, dict[str, str]]] = []
        try:
            for cells in reader:
                if not any(c.strip() for c in cells):
                    continue
                if len(records) >= MAX_ROWS:
                    raise ValidationFailed({"file": "shop.import.error.too_many"})
                rec = {
                    col: (cells[i].strip() if i < len(cells) else "") for i, col in mapping.items()
                }
                records.append((reader.line_num, rec))
        except csv.Error:
            raise ValidationFailed({"file": "shop.import.error.broken"}) from None
        if not records:
            raise ValidationFailed({"file": "shop.import.error.empty"})
        return records, ignored

    # ---- rows ---------------------------------------------------------------------------

    def _raw(self, rec: dict[str, str], errors: dict[str, str]) -> dict[str, Any]:
        """The row as ``ShopService.save_item`` takes it. A column that is not in the file
        is left out: an update keeps what the item has. So does an empty cell of
        ``currency``, ``availability`` and ``active`` (a new item gets the form's
        defaults); an empty ``price``, ``sizes`` or ``description`` says "none"."""
        raw: dict[str, Any] = {}
        for col in ("code", "name", "price", "sizes", "description"):
            if col in rec:
                raw[col] = rec[col]
        if rec.get("currency"):
            raw["currency"] = rec["currency"].upper()
        for col in ("category", "availability"):
            if col not in rec:
                continue
            if not rec[col]:
                if col == "category":
                    errors[col] = "shop.import.error.category_required"
                continue  # availability: what the item has, or the form's default
            key = self._choices[col].get(_norm(rec[col]))
            if key is None:
                errors[col] = f"shop.error.{col}"
            else:
                raw[col] = key
        if "active" in rec:
            word = rec["active"].casefold()
            if not word:
                pass  # what the item has; a new item is shown
            elif word in YES:
                raw["is_active"] = True
            elif word in NO:
                raw["is_active"] = False
            else:
                errors["active"] = "shop.import.error.active"
        if "expected" in rec:
            raw["expected_on"] = rec["expected"]
        return raw

    @staticmethod
    def _stock(
        rec: dict[str, str], raw: dict[str, Any], row: ImportRow, existing: ShopItem | None
    ) -> dict[str, int]:
        """The numbers of the row by the name of the size, checked against the sizes the
        item will have. An item with no sizes yet gets those named with the numbers."""
        cell = rec.get("stock", "")
        if not cell:
            return {}
        if cell == "-":  # a dash for "nothing to say", as an empty cell
            return {}
        if cell.casefold() in NO - {"0"}:
            raw["count_stock"] = False
            return {}
        numbers = parse_stock(cell)
        if numbers is None:
            row.errors["stock"] = "shop.import.error.stock"
            return {}
        has_sizes = existing is not None and existing.size_list and "sizes" not in raw
        if not raw.get("sizes") and not has_sizes and "" not in numbers:
            raw["sizes"] = ", ".join(numbers)
        try:
            names = clean_names(raw["sizes"]) if "sizes" in raw else None
        except ValueError:
            return {}  # the row is refused for its sizes
        if names is None:
            names = existing.size_list if existing is not None else []
        known = {n.casefold(): n for n in names or [""]}
        if not {n.casefold() for n in numbers} <= set(known):
            row.errors["stock"] = "shop.import.error.stock_sizes"
            return {}
        raw["count_stock"] = True
        return {known[n.casefold()]: v for n, v in numbers.items()}

    def _stock_changes(
        self, row: ImportRow, numbers: dict[str, int], existing: ShopItem | None
    ) -> None:
        have = {s.name.casefold(): s.stock for s in existing.size_rows} if existing else {}
        for name, number in numbers.items():
            old = have.get(name.casefold(), 0)
            if old != number:
                label = f"{name}: " if name else ""
                row.changes.append(Change("stock", f"{label}{old}", f"{label}{number}"))

    @staticmethod
    def _numbers_now(numbers: dict[str, int], existing: ShopItem | None) -> dict[str, int]:
        """What is left now of the sizes the row names, when the row would change any."""
        if existing is None:
            return {}
        want = {name.casefold(): n for name, n in numbers.items()}  # "s" is the size "S"
        now = {s.name: s.stock for s in existing.size_rows if s.name.casefold() in want}
        have = {name.casefold(): n for name, n in now.items()}
        differs = any(have.get(name, 0) != n for name, n in want.items())
        return now if differs else {}

    @staticmethod
    def _moved_on(
        existing: ShopItem | None, now: dict[str, int], was: dict[str, int] | None
    ) -> bool:
        """Whether the row is about something else than the preview showed: other numbers,
        a code that was new then and is somebody's item now, or the other way round.
        ``was``: what ``ImportReport.seen`` had; an empty one stands for a new item."""
        if existing is None:
            return was != {}
        return was == {} or bool(now and was != now)

    def _write_stock(self, item: ShopItem, numbers: dict[str, int], dated: bool) -> None:
        """``dated``: the file names the day the goods are expected, so it is kept."""
        before = {s.id: s.stock for s in item.size_rows}
        for size in list(item.size_rows):
            if size.name in numbers:
                self.svc.stock.correct(
                    item.id, size.id, numbers[size.name], self.t.gettext("shop.import.reason")
                )
        came = [s for s in item.size_rows if s.stock > before[s.id]]
        self.svc.stock.arrived(item, came, keep_item_day=dated)

    def _photo(
        self, row: ImportRow, existing: ShopItem | None, files: _PhotoFiles
    ) -> PreparedPhoto | None:
        if not row.photo:
            return None
        if not photo_name_ok(row.photo):
            row.errors["photo"] = "shop.import.error.photo_name"
            return None
        if not files.photos.supplied:
            row.photo_state = "not_supplied"
            return None
        found = files.take(row.photo)
        if found.error:
            row.errors["photo"] = found.error
            return None
        # A photo the item has besides the main one is no news either: the staff chose which
        # of them is the main.
        if existing is not None and found.digest in existing.photo_marks:
            row.photo_state = "same"
            return None
        row.photo_state = "new"
        return found.prepared

    @staticmethod
    def _code(rec: dict[str, str]) -> str | None:
        try:
            return clean_code(rec.get("code"))
        except ValueError:
            return None

    def _uses(
        self, records: list[tuple[int, dict[str, str]]], known: dict[str, ShopItem]
    ) -> dict[str, _Use]:
        """Which photo files the rows name, how many rows each, and which photo the items
        of those rows have now."""
        uses: dict[str, _Use] = {}
        for _line, rec in records:
            name = rec.get("photo", "")
            if not photo_name_ok(name):
                continue
            use = uses.setdefault(photo_key(name), _Use())
            use.left += 1
            existing = known.get(self._code(rec) or "")
            has_photo = existing is not None and existing.photo_key
            use.have.add(existing.photo_sha256 if existing is not None and has_photo else None)
        return uses

    def _row(
        self,
        line: int,
        rec: dict[str, str],
        known: dict[str, ShopItem],
        seen: set[str],
        files: _PhotoFiles,
    ) -> tuple[ImportRow, dict[str, Any], ShopItem | None, PreparedPhoto | None, dict[str, int]]:
        """The row for the report, and what saving it takes: the values, the item it
        updates, its new photo and the numbers left."""
        row = ImportRow(line=line, code=rec.get("code", ""), name=rec.get("name", ""))
        row.photo = rec.get("photo", "")
        try:
            code = clean_code(rec.get("code"))
        except ValueError:
            row.errors["code"] = "shop.error.code"
            code = None
        if code is None and "code" not in row.errors:
            row.errors["code"] = "shop.import.error.code_required"
        elif code is not None:
            row.code = code
            if code in seen:
                row.errors["code"] = "shop.import.error.code_twice"
            seen.add(code)
        existing = known.get(code) if code else None
        raw = self._raw(rec, row.errors)
        if code:
            raw["code"] = code
        numbers = self._stock(rec, raw, row, existing)
        if not row.errors:
            try:
                values = self.svc.clean_item(raw, existing)
            except ValidationFailed as exc:
                row.errors.update(exc.errors)
            else:
                if existing is not None:
                    row.item_id = existing.id
                    for f in COMPARED:
                        old, new = getattr(existing, f), values[f]
                        if f == "sizes":
                            new = ", ".join(new) or None
                        if old != new:
                            row.changes.append(
                                Change(f, _display(f, old, self.t), _display(f, new, self.t))
                            )
                    self._stock_changes(row, numbers, existing)
        prepared = self._photo(row, existing, files)
        if row.errors:
            row.outcome = "error"
        elif existing is None:
            row.outcome = "create"
            if numbers:  # what the cell of numbers was understood as
                if raw.get("sizes"):
                    row.changes.append(Change("sizes", "—", str(raw["sizes"])))
                self._stock_changes(row, numbers, None)
        elif row.changes or row.photo_state == "new":
            row.outcome = "update"
        else:
            row.outcome = "same"
        return row, raw, existing, prepared, numbers

    def run(
        self,
        data: bytes,
        photos: Photos | None = None,
        *,
        write: bool = False,
        seen_stock: Seen | None = None,
    ) -> ImportReport:
        """Check the file row by row and report what each row does. With ``write`` a row
        that is to be created or updated is saved as soon as it was checked (so one
        photo is in memory at a time); the caller commits, or rolls back when anything
        fails. Without it nothing is written.

        ``seen_stock``: the numbers the preview showed; None: there was no preview (the
        command line, a program), the file replaces what is there."""
        photos = photos if photos is not None else NoPhotos()
        records, ignored = self._records(data)
        known = self.svc.by_code()
        if write:
            # Nobody gives out a thing of these items between the check and the write.
            codes = {self._code(rec) or "" for _, rec in records}
            self.svc.stock.lock_many(item.id for code, item in known.items() if code in codes)
        files = _PhotoFiles(photos, self._uses(records, known), self.svc.max_upload_mb, write)
        seen: set[str] = set()
        report = ImportReport([], ignored, len(photos) if photos.supplied else None)
        for line, rec in records:
            row, raw, existing, prepared, numbers = self._row(line, rec, known, seen, files)
            if row.outcome in ("create", "update"):
                now = self._numbers_now(numbers, existing)
                if seen_stock is not None and self._moved_on(
                    existing, now, seen_stock.get(row.code)
                ):
                    row.outcome = "changed"
                elif now or existing is None:
                    report.seen[row.code] = now
            if write and row.outcome in ("create", "update"):
                item = self.svc.save_item(raw, existing, prepared=prepared)
                self._write_stock(item, numbers, bool(raw.get("expected_on")))
                row.item_id = item.id
                report.applied += 1
            report.rows.append(row)
        return report

    def preview(self, data: bytes, photos: Photos | None = None) -> ImportReport:
        return self.run(data, photos)
