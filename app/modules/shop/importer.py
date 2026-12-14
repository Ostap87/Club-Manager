"""Catalogue import: a CSV of items (and their photos), preview first, then apply.

Columns: ``code; name; category; price; currency; sizes; availability; description;
photo; active``. The ``code`` is the club's own short code of an item: a second import
finds the item by it and updates it instead of creating a twin. Every row goes through
``ShopService.save_item``, so the rules of the form apply; nothing is deleted (an item
missing from the file stays, ``active=no`` takes it off the catalogue).

Photos come from a zip (the page) or a folder (the command line), matched by file name.
A zip that is not a plain set of images is refused whole; a single bad photo refuses its
row only.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import secrets
import time
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.storage.images import square_photo
from app.modules.shop.models import ShopItem
from app.modules.shop.service import AVAILABILITY, CATEGORIES, ShopService, clean_code

MAX_CSV_BYTES = 512 * 1024
MAX_ROWS = 1000
ZIP_MAX_BYTES = 200 * 1024 * 1024  # the archive as uploaded
ZIP_MAX_FILES = 500
ZIP_MAX_TOTAL = 600 * 1024 * 1024  # all photos unpacked
PHOTO_TYPES = (".jpg", ".jpeg", ".png", ".webp")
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
)
REQUIRED = ("code", "name", "category")
# Fields compared for "what changes", in the order of the preview.
COMPARED = (
    "name",
    "category",
    "price",
    "currency",
    "sizes",
    "availability",
    "description",
    "is_active",
)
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
    ),
)


def _norm(text: str) -> str:
    return re.sub("[\\s_\\-.()'`\u2019\u02bc]+", "", text.casefold())


class ZipRefused(Exception):
    """The archive as a whole is refused; ``key`` says why (an i18n key)."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def _photo_name_ok(name: str) -> bool:
    return (
        bool(name)
        and "/" not in name
        and "\\" not in name
        and name not in (".", "..")
        and not name.startswith(".")
        and name.casefold().endswith(PHOTO_TYPES)
    )


class Photos:
    """Photo files by name (case-insensitive). ``get`` returns the bytes read up to the
    size limit plus one, or None when there is no such file."""

    def __init__(self, reader: Mapping[str, Callable[[int], bytes]]) -> None:
        self._reader = {k.casefold(): v for k, v in reader.items()}

    @property
    def supplied(self) -> bool:
        return True

    def __len__(self) -> int:
        return len(self._reader)

    def get(self, name: str, limit: int) -> bytes | None:
        read = self._reader.get(name.casefold())
        return None if read is None else read(limit + 1)

    @classmethod
    def from_zip(cls, data: bytes) -> Photos:
        """Read a zip safely: plain file names only (folders inside are allowed, the
        names must not climb out of it), images only, a cap on the count and the size."""
        if len(data) > ZIP_MAX_BYTES:
            raise ZipRefused("shop.import.zip.too_large")
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
            infos = archive.infolist()
        except (zipfile.BadZipFile, OSError, ValueError):
            raise ZipRefused("shop.import.zip.bad") from None
        files = [i for i in infos if not i.is_dir()]
        if len(files) > ZIP_MAX_FILES:
            raise ZipRefused("shop.import.zip.too_many")
        if sum(i.file_size for i in files) > ZIP_MAX_TOTAL:
            raise ZipRefused("shop.import.zip.too_large")
        readers: dict[str, Callable[[int], bytes]] = {}
        for info in infos:
            raw = info.filename
            path = PurePosixPath(raw.replace("\\", "/"))
            if (
                raw.startswith(("/", "\\"))
                or ":" in raw
                or ".." in path.parts
                or "\x00" in raw
                or info.flag_bits & 0x1  # encrypted
                or (info.external_attr >> 16) & 0o170000 == 0o120000  # a symbolic link
            ):
                raise ZipRefused("shop.import.zip.unsafe")
            if info.is_dir():
                continue
            name = path.name
            if not _photo_name_ok(name):
                raise ZipRefused("shop.import.zip.not_images")
            if name.casefold() in {k.casefold() for k in readers}:
                raise ZipRefused("shop.import.zip.duplicate")

            def read(limit: int, info: zipfile.ZipInfo = info) -> bytes:
                try:
                    with archive.open(info) as handle:
                        return handle.read(limit)
                except (zipfile.BadZipFile, OSError, ValueError, RuntimeError):
                    return b""  # damaged: the image check refuses the row

            readers[name] = read
        return cls(readers)

    @classmethod
    def from_dir(cls, folder: Path) -> Photos:
        """The photos of a folder (the command line): its image files, not subfolders."""
        readers: dict[str, Callable[[int], bytes]] = {}
        for p in sorted(folder.iterdir()):
            if p.is_file() and not p.is_symlink() and _photo_name_ok(p.name):

                def read(limit: int, p: Path = p) -> bytes:
                    with p.open("rb") as handle:
                        return handle.read(limit)

                readers[p.name] = read
        return cls(readers)


class NoPhotos(Photos):
    """No archive was given: rows keep the photo they have."""

    def __init__(self) -> None:
        super().__init__({})

    @property
    def supplied(self) -> bool:
        return False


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
    outcome: str = "create"  # create | update | same | error
    errors: dict[str, str] = field(default_factory=dict)
    changes: list[Change] = field(default_factory=list)
    photo: str = ""  # the file named in the row
    photo_state: str = ""  # "" | new | same | not_supplied
    item_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)
    photo_bytes: bytes | None = field(default=None, repr=False)


@dataclass
class ImportReport:
    rows: list[ImportRow]
    ignored: list[str]  # headers that are not columns of the import
    photos: int | None  # files in the archive; None: no archive
    committed: bool = False

    def count(self, outcome: str) -> int:
        return sum(1 for r in self.rows if r.outcome == outcome)

    @property
    def summary(self) -> dict[str, int]:
        return {k: self.count(k) for k in ("create", "update", "same", "error")}


def _text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValidationFailed({"file": "shop.import.error.encoding"})


def _display(field_name: str, value: Any, t: Translator) -> str:
    if value is None or value == "":
        return "—"
    if field_name == "price" and isinstance(value, Decimal):
        return f"{value:.2f}".replace(".", ",")
    if field_name == "category":
        return t.gettext(f"shop.category.{value}")
    if field_name == "availability":
        return t.gettext(f"shop.availability.{value}")
    if field_name == "is_active":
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

    def _headers(self, header: list[str]) -> tuple[dict[int, str], list[str]]:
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
        missing = [c for c in REQUIRED if c not in mapping.values()]
        if missing:
            raise ValidationFailed({"file": "shop.import.error.columns"})
        return mapping, ignored

    def _records(self, data: bytes) -> tuple[list[tuple[int, dict[str, str]]], list[str]]:
        if len(data) > MAX_CSV_BYTES:
            raise ValidationFailed({"file": "shop.import.error.too_large"})
        text = _text(data)
        if not text.strip():
            raise ValidationFailed({"file": "shop.import.error.empty"})
        first = text.splitlines()[0]
        delimiter = ";" if first.count(";") >= first.count(",") else ","
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        try:
            header = next(reader)
        except (StopIteration, csv.Error):
            raise ValidationFailed({"file": "shop.import.error.empty"}) from None
        mapping, ignored = self._headers(header)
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
        is left out: an update keeps what the item has."""
        raw: dict[str, Any] = {}
        for col in ("code", "name", "price", "currency", "sizes", "description"):
            if col in rec:
                raw[col] = rec[col]
        if "currency" in raw:
            raw["currency"] = raw["currency"].upper()
        for col in ("category", "availability"):
            if col not in rec:
                continue
            if not rec[col]:
                if col == "category":
                    errors[col] = "shop.import.error.category_required"
                continue  # availability: the form's default
            key = self._choices[col].get(_norm(rec[col]))
            if key is None:
                errors[col] = f"shop.error.{col}"
            else:
                raw[col] = key
        if "active" in rec:
            word = rec["active"].casefold()
            if not word or word in YES:
                raw["is_active"] = True
            elif word in NO:
                raw["is_active"] = False
            else:
                errors["active"] = "shop.import.error.active"
        return raw

    def _photo(self, row: ImportRow, existing: ShopItem | None, photos: Photos) -> None:
        if not row.photo:
            return
        if not _photo_name_ok(row.photo):
            row.errors["photo"] = "shop.import.error.photo_name"
            return
        if not photos.supplied:
            row.photo_state = "not_supplied"
            return
        max_mb = self.svc.max_upload_mb
        data = photos.get(row.photo, max_mb * 1024 * 1024)
        if data is None:
            row.errors["photo"] = "shop.import.error.photo_missing"
            return
        digest = hashlib.sha256(data).hexdigest()
        if existing is not None and existing.photo_key and existing.photo_sha256 == digest:
            row.photo_state = "same"
            return
        try:
            square_photo(data, max_mb=max_mb, field="photo")
        except ValidationFailed as exc:
            row.errors["photo"] = next(iter(exc.errors.values()))
            return
        row.photo_state = "new"
        row.photo_bytes = data

    def _row(
        self,
        line: int,
        rec: dict[str, str],
        known: dict[str, ShopItem],
        seen: set[str],
        photos: Photos,
    ) -> ImportRow:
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
                        if old != new:
                            row.changes.append(
                                Change(f, _display(f, old, self.t), _display(f, new, self.t))
                            )
        self._photo(row, existing, photos)
        row.raw = raw
        if row.errors:
            row.outcome = "error"
        elif existing is None:
            row.outcome = "create"
        elif row.changes or row.photo_state == "new":
            row.outcome = "update"
        else:
            row.outcome = "same"
        return row

    def preview(self, data: bytes, photos: Photos | None = None) -> ImportReport:
        photos = photos if photos is not None else NoPhotos()
        records, ignored = self._records(data)
        known = self.svc.by_code()
        seen: set[str] = set()
        rows = [self._row(line, rec, known, seen, photos) for line, rec in records]
        return ImportReport(rows, ignored, len(photos) if photos.supplied else None)

    def apply(self, report: ImportReport) -> None:
        """Write the rows that are to be created or updated. The caller commits."""
        known = self.svc.by_code()
        for row in report.rows:
            if row.outcome not in ("create", "update"):
                continue
            photo = row.photo_bytes if row.photo_state == "new" else None
            item = self.svc.save_item(row.raw, known.get(row.code), photo=photo)
            row.item_id = item.id
        report.committed = True


# ---- the photo archive between preview and apply --------------------------------------

STAGE_DIR = ".shop-import"  # under the data directory; not in backups, not in the cloud
STAGE_HOURS = 2
TOKEN = re.compile(r"[A-Za-z0-9_-]{16,64}")


def _stage_path(data_dir: Path, club_id: str, user_id: str | None, token: str) -> Path | None:
    if not TOKEN.fullmatch(token):
        return None
    owner = hashlib.sha256(f"{club_id}:{user_id}".encode()).hexdigest()[:16]
    return data_dir / STAGE_DIR / f"{owner}-{token}.zip"


def stage_zip(data_dir: Path, club_id: str, user_id: str | None, data: bytes) -> str:
    """Keep an uploaded archive until "Застосувати" (the page sends only its token back).
    Archives older than two hours are removed on the way."""
    folder = data_dir / STAGE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    limit = time.time() - STAGE_HOURS * 3600
    for old in folder.glob("*.zip"):
        try:
            if old.stat().st_mtime < limit:
                old.unlink()
        except OSError:
            pass
    token = secrets.token_urlsafe(24)
    path = _stage_path(data_dir, club_id, user_id, token)
    assert path is not None
    path.write_bytes(data)
    return token


def staged_zip(data_dir: Path, club_id: str, user_id: str | None, token: str) -> bytes | None:
    """The archive kept by ``stage_zip`` for this user in this club, or None."""
    path = _stage_path(data_dir, club_id, user_id, token)
    if path is None or not path.is_file():
        return None
    return path.read_bytes()


def drop_staged(data_dir: Path, club_id: str, user_id: str | None, token: str) -> None:
    path = _stage_path(data_dir, club_id, user_id, token)
    if path is not None:
        path.unlink(missing_ok=True)
