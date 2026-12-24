"""Shop catalogue import, what the reviews asked for: the work stays off the event loop, a
photo is read and decoded once, archives made by a computer are accepted and damaged ones
refused without a crash, the archive kept between the steps does not pile up, a failed
apply leaves no files, empty cells and encodings."""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import struct
import time
import unicodedata
import zipfile
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.models import AuditLog
from app.core.storage import space
from app.core.storage.space import DiskUsage
from app.modules.shop import importer, photos, staging
from app.modules.shop import service as shop_service
from app.modules.shop.models import ShopItem
from tests.api.conftest_b import disable_module
from tests.api.test_admin import set_level
from tests.api.test_shop_import import _api, _csv, _items, _png, _zip
from tests.conftest import Seed, page_csrf

ROOT = Path(__file__).resolve().parents[2]
GB = 1024 * photos.MB


def _row(code: str, photo: str = "", name: str = "Товар", rest: str = "other;1;UAH;;;") -> str:
    return f"{code};{name};{rest};{photo};yes"


def _staged(settings: Settings) -> list[Path]:
    folder = settings.data_dir / staging.STAGE_DIR
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _shop_files(settings: Settings, club_id: str) -> list[Path]:
    folder = settings.uploads_dir / club_id / "shop"
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _field(html: str, name: str) -> str:
    found = re.search(rf'name="{name}" value="([^"]*)"', html)
    assert found, name
    return found.group(1)


def _preview(client: TestClient, token: str, data: bytes, archive: bytes | None = None) -> Any:
    files: dict[str, Any] = {"file": ("c.csv", data, "text/csv")}
    if archive is not None:
        files["photos"] = ("p.zip", archive, "application/zip")
    return client.post("/shop/import", data={"csrf_token": token}, files=files)


def _apply(client: TestClient, token: str, page: str) -> Any:
    form = {
        "csrf_token": token,
        "payload": _field(page, "payload"),
        "token": _field(page, "token"),
        "seen": unescape(_field(page, "seen")),
        "commit": "1",
    }
    return client.post("/shop/import", data=form)


# ---- off the event loop; one read and one decode per photo file -------------------------


def test_import_runs_in_the_thread_pool_and_decodes_a_photo_once(
    admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    on_loop: list[bool] = []
    decoded: list[int] = []
    read: list[str] = []
    real_run, real_square, real_read = (
        importer.CatalogueImporter.run,
        importer.square_photo,
        photos.Photos.read,
    )

    def run(self: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real_run(self, *args, **kwargs)

    def square(data: bytes, **kwargs: Any) -> Any:
        decoded.append(len(data))
        return real_square(data, **kwargs)

    def counted_read(self: Any, name: str, limit: int) -> Any:
        read.append(name)
        return real_read(self, name, limit)

    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the import decoded a photo a second time")

    monkeypatch.setattr(importer.CatalogueImporter, "run", run)
    monkeypatch.setattr(importer, "square_photo", square)
    monkeypatch.setattr(photos.Photos, "read", counted_read)
    monkeypatch.setattr(shop_service, "square_photo", never)

    # Thirty rows name one photo: it is read and decoded once, in a check and in an apply.
    data = _csv(*[_row(f"P-{n}", "one.png") for n in range(30)])
    archive = _zip({"one.png": _png()})
    report = _api(admin_client, data, archive)
    assert report["summary"]["create"] == 30
    assert (len(read), len(decoded), on_loop) == (1, 1, [False])
    report = _api(admin_client, data, archive, dry_run=False)
    assert report["committed"] is True and report["summary"]["create"] == 30
    assert (len(read), len(decoded), on_loop) == (2, 2, [False, False])
    items = _items(db)
    keys = {i.photo_key for i in items.values()}
    assert len(items) == 30 and None not in keys and len(keys) == 30  # a file of its own each
    # The same archive again: the items have this very photo, nothing is decoded at all.
    again = _api(admin_client, data, archive, dry_run=False)
    assert again["summary"]["same"] == 30 and (len(read), len(decoded)) == (3, 2)
    # Nothing of a photo stays on a row of the report.
    assert not any("bytes" in str(f.type) for f in importer.ImportRow.__dataclass_fields__.values())

    # The page does its work in the thread pool too.
    token = page_csrf(admin_client, "/shop/import")
    page = _preview(admin_client, token, _csv(_row("Q-1", "one.png")), archive)
    assert page.status_code == 200 and on_loop[-1] is False
    assert _apply(admin_client, token, page.text).status_code == 200
    assert on_loop[-1] is False and len(decoded) == 4  # once per request, the apply included


def test_photo_over_the_pixel_limit_is_refused_per_row_and_read_once(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    buf = io.BytesIO()
    Image.new("1", (6500, 6500)).save(buf, "PNG")  # 42 megapixels in a few kilobytes
    assert len(buf.getvalue()) < 100_000
    read: list[str] = []
    real_read = photos.Photos.read

    def counted_read(self: Any, name: str, limit: int) -> Any:
        read.append(name)
        return real_read(self, name, limit)

    monkeypatch.setattr(photos.Photos, "read", counted_read)
    rows = [_row(f"BIG-{n}", "big.png") for n in range(4)] + [_row("OK-1", "ok.png")]
    report = _api(admin_client, _csv(*rows), _zip({"big.png": buf.getvalue(), "ok.png": _png()}))
    out = {r["code"]: r for r in report["rows"]}
    for n in range(4):
        assert out[f"BIG-{n}"]["errors"] == {"photo": "error.upload.too_many_pixels"}
    assert out["OK-1"]["outcome"] == "create"
    assert sorted(read) == ["big.png", "ok.png"]


# ---- what an archive may hold -----------------------------------------------------------


def _data_offset(archive: bytes, name: str) -> int:
    info = zipfile.ZipFile(io.BytesIO(archive)).getinfo(name)
    name_len, extra_len = struct.unpack_from("<HH", archive, info.header_offset + 26)
    return info.header_offset + 30 + name_len + extra_len


def test_damaged_and_oversized_entries_refuse_their_rows_only(admin_client: TestClient) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("good.png", _png())
        z.writestr("deflate.png", b"photo " * 2000, zipfile.ZIP_DEFLATED)
        z.writestr("crc.png", _png((10, 20, 30)))
        z.writestr("huge.png", bytes(15 * photos.MB + 1), zipfile.ZIP_DEFLATED)
    archive = bytearray(buf.getvalue())
    at = _data_offset(bytes(archive), "deflate.png")
    archive[at : at + 8] = b"\xff" * 8  # not a deflate stream any more
    at = _data_offset(bytes(archive), "crc.png")
    archive[at + 40] ^= 0xFF  # the content no longer matches its checksum
    rows = [_row(f"R-{n}", f"{f}.png") for n, f in enumerate(("good", "deflate", "crc", "huge"))]
    report = _api(admin_client, _csv(*rows), bytes(archive))  # 200: never a server error
    out = [(r["outcome"], r["errors"]) for r in report["rows"]]
    assert out == [
        ("create", {}),
        ("error", {"photo": "shop.import.error.photo_damaged"}),
        ("error", {"photo": "shop.import.error.photo_damaged"}),
        ("error", {"photo": "error.upload.too_large"}),
    ]
    assert report["photos_in_archive"] == 4

    # An encrypted entry refuses the archive: mark one in the table of contents.
    plain = bytearray(_zip({"a.png": _png()}))
    entry = plain.index(b"PK\x01\x02")
    struct.pack_into("<H", plain, entry + 8, 0x1)
    r = _api(admin_client, _csv(_row("E-1", "a.png")), bytes(plain), expect=422)
    assert r["errors"] == {"photos": "shop.import.zip.unsafe"}


def test_what_the_computer_adds_is_skipped_and_names_match(admin_client: TestClient) -> None:
    composed = "Кімоно-білий.png"  # as typed in the table
    decomposed = unicodedata.normalize("NFD", composed)  # as macOS stores the file name
    assert composed != decomposed
    legacy = "фото.png"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("photos/", b"")
        z.writestr(f"photos/{decomposed}", _png())
        z.writestr(f"__MACOSX/photos/._{decomposed}", b"\x00\x05\x16\x07 resource fork")
        z.writestr("photos/.DS_Store", b"\x00\x00\x00\x01Bud1")
        z.writestr("Thumbs.db", b"\xd0\xcf\x11\xe0")
        z.writestr("photos/desktop.ini", b"[.ShellClassInfo]")
        z.writestr("photos/._belt.jpg", b"\x00\x05\x16\x07")
        z.writestr("photos/BELT.JPG", _png((1, 2, 3)))
        z.writestr("XXXX.png", _png((9, 9, 9)))
    # An older Windows writes Cyrillic names in cp866 without the "UTF-8" mark.
    archive = buf.getvalue().replace(b"XXXX.png", legacy.encode("cp866"))
    rows = (_row("N-1", composed), _row("N-2", "belt.jpg"), _row("N-3", legacy))
    report = _api(admin_client, _csv(*rows), archive)
    assert [(r["outcome"], r["photo_state"]) for r in report["rows"]] == [("create", "new")] * 3
    assert report["photos_in_archive"] == 3  # the photos, not what came with them
    # Anything else that is not a photo still refuses the archive.
    r = _api(admin_client, _csv(rows[0]), _zip({"a.png": _png(), ".hidden": b"x"}), expect=422)
    assert r["errors"] == {"photos": "shop.import.zip.not_images"}


def _with_zip64(archive: bytes, entries: int) -> bytes:
    """The same archive with a zip64 end record that says it has ``entries`` entries."""
    end = archive.rindex(b"PK\x05\x06")
    size, offset = struct.unpack_from("<LL", archive, end + 12)
    assert offset + size == end
    record = struct.pack(
        "<4sQ2H2L4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, entries, entries, size, offset
    )
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, end, 1)
    return archive[:end] + record + locator + archive[end:]


def test_entry_count_is_checked_before_the_table_of_contents_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    small = _zip({"a.png": b"x", "b.png": b"y"})
    commented = io.BytesIO()
    with zipfile.ZipFile(commented, "w") as z:
        z.writestr("a.png", b"x")
        z.comment = b"photos of the club, " * 20
    # The record at the end says what zipfile itself will find.
    for archive in (small, commented.getvalue(), _with_zip64(small, 2)):
        infos = zipfile.ZipFile(io.BytesIO(archive)).infolist()
        declared = photos._declared_directory(io.BytesIO(archive), len(archive))
        assert declared is not None and declared[0] == len(infos)
        assert len(photos.Photos.from_zip(archive)) == len(infos)
    assert photos._declared_directory(io.BytesIO(b"PK not a zip"), 12) is None

    many = io.BytesIO()
    with zipfile.ZipFile(many, "w") as z:
        for n in range(photos.ZIP_MAX_ENTRIES + 1):
            z.writestr(f"d{n}/", b"")
    lying = bytearray(small)  # two entries declared, a table of contents of megabytes
    struct.pack_into("<L", lying, lying.rindex(b"PK\x05\x06") + 12, photos.ZIP_MAX_DIRECTORY + 1)

    def never(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the table of contents was read")

    monkeypatch.setattr(photos.zipfile, "ZipFile", never)
    for archive in (many.getvalue(), bytes(lying), _with_zip64(small, 70_000)):
        with pytest.raises(photos.ZipRefused) as refused:
            photos.Photos.from_zip(archive)
        assert refused.value.key == "shop.import.zip.too_many"
    monkeypatch.setattr(photos, "ZIP_MAX_BYTES", len(small) - 1)
    with pytest.raises(photos.ZipRefused) as refused:
        photos.Photos.from_zip(small)
    assert refused.value.key == "shop.import.zip.too_large"


def test_the_archive_limit_passes_the_shipped_proxy(admin_client: TestClient) -> None:
    caddy = (ROOT / "deploy" / "Caddyfile").read_text("utf-8")
    proxy = re.search(r"max_size\s+(\d+)MB", caddy)
    assert proxy  # Caddy counts a megabyte as a million bytes
    # The largest request of the import: the archive, the table (as a file or as the
    # form's base64 copy of it) and the form around them.
    largest = photos.ZIP_MAX_BYTES + importer.MAX_CSV_BYTES * 4 // 3 + 64 * 1024
    assert largest < int(proxy.group(1)) * 1_000_000
    megabytes = photos.ZIP_MAX_BYTES // photos.MB
    assert f"До {megabytes} МБ" in admin_client.get("/shop/import").text
    # The messages name the limits the code has.
    text = json.loads((ROOT / "app/modules/shop/locale/uk.json").read_text("utf-8"))
    assert f"не більше {megabytes} МБ" in text["shop.import.zip.too_large"]
    assert f"не більше {photos.ZIP_MAX_FILES}" in text["shop.import.zip.too_many"]
    assert f"понад {photos.ZIP_MAX_TOTAL // photos.MB} МБ" in text["shop.import.zip.unpacked"]
    assert f"не більше {importer.MAX_ROWS}" in text["shop.import.error.too_many"]


# ---- the archive between the preview and "apply" ----------------------------------------


def test_one_staged_archive_cancel_and_two_hours(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    settings: Settings,
    db: Session,
) -> None:
    token = page_csrf(admin_client, "/shop/import")
    data = _csv(_row("S-1", "a.png"))
    archive = _zip({"a.png": _png()})
    first = _preview(admin_client, token, data, archive)
    assert first.status_code == 200 and len(_staged(settings)) == 1
    # "Check with photos" again and again: the new archive replaces the one kept.
    form = {"csrf_token": token, "payload": _field(first.text, "payload")}
    for colour in ((1, 1, 1), (2, 2, 2), (3, 3, 3)):
        again = admin_client.post(
            "/shop/import", data=form, files={"photos": ("p.zip", _zip({"a.png": _png(colour)}))}
        )
        assert again.status_code == 200 and len(_staged(settings)) == 1
    assert _field(again.text, "token") != _field(first.text, "token")
    # The page of the first preview refers to an archive that is gone.
    stale = _apply(admin_client, token, first.text)
    assert stale.status_code == 422 and "вже недоступний" in stale.text
    assert db.scalars(select(ShopItem)).all() == []

    # Another user cannot use this user's archive, even with its real token.
    set_level(admin_client, seed, "shop.item", "write")
    theirs = _apply(coach_client, page_csrf(coach_client, "/shop/import"), again.text)
    assert theirs.status_code == 422 and "вже недоступний" in theirs.text
    assert len(_staged(settings)) == 1 and db.scalars(select(ShopItem)).all() == []
    real = _field(again.text, "token")
    assert staging.staged_zip(settings.data_dir, seed.club.id, seed.admin.id, real) is not None
    assert staging.staged_zip(settings.data_dir, seed.club.id, seed.coach.id, real) is None
    assert staging.staged_zip(settings.data_dir, "another-club", seed.admin.id, real) is None

    # "Скасувати" is a form that removes the archive at once.
    assert 'action="/shop/import/cancel"' in again.text
    r = admin_client.post("/shop/import/cancel", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/shop/import"
    assert _staged(settings) == []
    plain = TestClient(admin_client.app, cookies=admin_client.cookies)
    assert plain.post("/shop/import/cancel").status_code == 403  # not without the CSRF token

    # A table that is refused keeps nothing; neither does an archive that is refused,
    # and it takes the archive of the step before with it.
    assert _preview(admin_client, token, b"name;price\r\nx;1\r\n", archive).status_code == 422
    assert _staged(settings) == []
    kept = _preview(admin_client, token, data, archive)
    assert len(_staged(settings)) == 1
    bad = admin_client.post(
        "/shop/import",
        data={"csrf_token": token, "payload": _field(kept.text, "payload")},
        files={"photos": ("p.zip", _zip({"run.sh": b"#!/bin/sh"}))},
    )
    assert bad.status_code == 422 and 'data-outcome="create"' in bad.text
    assert _staged(settings) == []

    # Two hours: opening the page removes what is older, whoever left it.
    kept = _preview(admin_client, token, data, archive)
    (old,) = _staged(settings)
    long_ago = time.time() - (staging.STAGE_HOURS * 3600 + 60)
    os.utime(old, (long_ago, long_ago))
    assert coach_client.get("/shop/import").status_code == 200
    assert _staged(settings) == []
    # An archive that old is not handed out even before anything removed it.
    kept = _preview(admin_client, token, data, archive)
    (old,) = _staged(settings)
    os.utime(old, (long_ago, long_ago))
    late = _apply(admin_client, token, kept.text)
    assert late.status_code == 422 and "вже недоступний" in late.text
    assert _staged(settings) == [] and db.scalars(select(ShopItem)).all() == []
    # The scheduled job does the same when nobody opens the page.
    from app.core.jobs import collect_jobs
    from app.core.modules.registry import registry

    kept = _preview(admin_client, token, data, archive)
    (old,) = _staged(settings)
    old.with_suffix(".tmp").write_bytes(b"half a copy")
    for path in _staged(settings):
        os.utime(path, (long_ago, long_ago))
    job = next(j for j in collect_jobs(registry) if j.id == "shop.import_cleanup")
    job.func()
    assert _staged(settings) == []

    # Applied: the archive is removed with it.
    kept = _preview(admin_client, token, data, archive)
    done = _apply(admin_client, token, kept.text)
    assert 'id="import-done"' in done.text and _staged(settings) == []
    assert _items(db)["S-1"].photo_key


class _Disk:
    """A disk that is full when told so, or once enough photo files are on it (whoever
    else looks at the disk meanwhile does not change that)."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.full = False
        self.full_at_files: int | None = None

    def __call__(self, _path: object) -> DiskUsage:
        files = len(list(self.folder.iterdir())) if self.folder.is_dir() else 0
        full = self.full or (self.full_at_files is not None and files >= self.full_at_files)
        free = 10 * photos.MB if full else 50 * GB
        return DiskUsage(100 * GB, 100 * GB - free, free)


def test_full_disk_and_failed_apply_leave_no_files(
    admin_client: TestClient,
    seed: Seed,
    settings: Settings,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [_row(f"F-{n}", f"p{n}.png") for n in range(5)]
    archive = _zip({f"p{n}.png": _png((n, n, n)) for n in range(5)})
    token = page_csrf(admin_client, "/shop/import")
    disk = _Disk(settings.uploads_dir / seed.club.id / "shop")
    monkeypatch.setattr(space, "disk_usage_provider", disk)

    # No room for the archive: it is not kept, the table is still shown.
    disk.full = True
    page = _preview(admin_client, token, _csv(*rows), archive)
    assert page.status_code == 422 and "На диску закінчується місце" in page.text
    assert 'data-outcome="create"' in page.text and _staged(settings) == []

    # The disk fills up after three items: nothing of the import stays, rows or files.
    disk.full, disk.full_at_files = False, 6
    r = _api(admin_client, _csv(*rows), archive, dry_run=False, expect=422)
    assert r["errors"]["photo"] == "storage.error.disk_full"
    assert db.scalars(select(ShopItem)).all() == []
    assert _shop_files(settings, seed.club.id) == []
    # The same through the page ("apply" with the archive kept from the preview).
    page = _preview(admin_client, token, _csv(*rows), archive)
    assert page.status_code == 200 and len(_staged(settings)) == 1
    failed = _apply(admin_client, token, page.text)
    assert failed.status_code == 422 and "На диску закінчується місце" in failed.text
    assert db.scalars(select(ShopItem)).all() == []
    assert _shop_files(settings, seed.club.id) == [] and _staged(settings) == []

    # Any other failure half-way does the same.
    disk.full_at_files = None
    real_save = shop_service.ShopService.save_item
    calls: list[int] = []

    def save(self: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 4:
            raise RuntimeError("the fourth row fails")
        return real_save(self, *args, **kwargs)

    monkeypatch.setattr(shop_service.ShopService, "save_item", save)
    with pytest.raises(RuntimeError):
        _api(admin_client, _csv(*rows), archive, dry_run=False)
    assert db.scalars(select(ShopItem)).all() == []
    assert _shop_files(settings, seed.club.id) == []
    monkeypatch.setattr(shop_service.ShopService, "save_item", real_save)

    # And when it works, every item has its two files and nothing else is there.
    done = _api(admin_client, _csv(*rows), archive, dry_run=False)
    assert done["committed"] is True
    assert len(_shop_files(settings, seed.club.id)) == 10
    # A new photo for an item: the old files go after the commit, the new ones stay.
    _api(admin_client, _csv(rows[0]), _zip({"p0.png": _png((200, 0, 0))}), dry_run=False)
    assert len(_shop_files(settings, seed.club.id)) == 10


# ---- cells and encodings ----------------------------------------------------------------


def test_empty_cells_on_update_keep_currency_and_active(
    admin_client: TestClient, db: Session
) -> None:
    made = admin_client.post(
        "/api/v1/shop/items",
        json={
            "code": "EUR-1",
            "name": "Кімоно з Європи",
            "category": "kimono",
            "price": "100",
            "currency": "EUR",
            "availability": "in_stock",
            "is_active": False,
        },
    )
    assert made.status_code == 201, made.text
    # A file with new prices only: the other cells are empty.
    report = _api(admin_client, _csv("EUR-1;Кімоно з Європи;kimono;120;;;;;;"))
    assert report["rows"][0]["changes"] == [{"field": "price", "old": "100,00", "new": "120,00"}]
    _api(admin_client, _csv("EUR-1;Кімоно з Європи;kimono;120;;;;;;"), dry_run=False)
    item = _items(db)["EUR-1"]
    assert (item.currency, item.is_active, item.availability) == ("EUR", False, "in_stock")
    assert str(item.price) == "120.00"
    # A new item with the same empty cells gets the defaults of the form.
    _api(admin_client, _csv("NEW-1;Новий;other;5;;;;;;"), dry_run=False)
    new = _items(db)["NEW-1"]
    assert (new.currency, new.is_active, new.availability) == ("UAH", True, "to_order")
    # A value in the cell still changes the item.
    _api(admin_client, _csv("EUR-1;Кімоно з Європи;kimono;120;UAH;;out;;;так"), dry_run=False)
    item = _items(db)["EUR-1"]
    assert (item.currency, item.is_active, item.availability) == ("UAH", True, "out")


def test_broken_utf8_is_refused_not_read_as_windows_1251(admin_client: TestClient) -> None:
    good = _csv("X-1;Кімоно біле для змагань;kimono;1;UAH;;;;;yes")
    assert _api(admin_client, good)["rows"][0]["name"] == "Кімоно біле для змагань"
    # One stray byte in a UTF-8 file: it must not come back as a garbled "new" item.
    for broken in (good.replace(b"kimono;1", b"kimono\xff;1"), good[:-20] + b"\xd0"):
        r = _api(admin_client, broken, expect=422)
        assert r["errors"] == {"file": "shop.import.error.encoding"}
    # A real Windows-1251 file is still read, with its Ukrainian letters.
    legacy = "code;name;category\r\nX-2;Рукавиці боксерські, сині;gloves\r\n".encode("cp1251")
    assert _api(admin_client, legacy)["rows"][0]["name"] == "Рукавиці боксерські, сині"
    # 1251 that names no known column, UTF-16 and a file that is no text are refused.
    for odd, error in (
        ("Назва товару;Скільки\r\nШорти;1\r\n".encode("cp1251"), "shop.import.error.encoding"),
        (good.decode("utf-8").encode("utf-16"), "error.upload.workbook"),
        (b"code;name;category\r\n\x00\x01\x02\xe0\xe1\xe2;x;other\r\n", "error.upload.workbook"),
    ):
        r = _api(admin_client, odd, expect=422)
        assert r["errors"] == {"file": error}


# ---- the page: escaping, a second import, who may ---------------------------------------


def test_page_escapes_repeats_without_changes_and_follows_the_module_switch(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    token = page_csrf(admin_client, "/shop/import")
    nasty = '<script>alert(1)</script>"><b>'
    data = _csv(_row("XSS-1", name=nasty), _row("OK-2", "a.png"))
    archive = _zip({"a.png": _png()})
    page = _preview(admin_client, token, data, archive)
    assert page.status_code == 200
    assert "<script>alert(1)" not in page.text and "&lt;script&gt;alert(1)" in page.text
    assert 'id="import-done"' in _apply(admin_client, token, page.text).text
    assert _items(db)["XSS-1"].name == nasty

    def imports() -> int:
        db.expire_all()
        return len(db.scalars(select(AuditLog).where(AuditLog.action == "import")).all())

    assert imports() == 1
    # The same table and photos through the page again: nothing to apply, nothing done.
    page = _preview(admin_client, token, data, archive)
    assert 'data-count="same">2<' in page.text and 'data-count="create">0<' in page.text
    assert re.search(r'id="import-commit"[^>]* disabled', page.text)
    again = _apply(admin_client, token, page.text)
    assert again.status_code == 200 and 'id="import-done"' not in again.text
    assert imports() == 1 and len(_items(db)) == 2

    # A coach with the write level, then the interface entry hidden, then the module off.
    set_level(admin_client, seed, "shop.item", "write")
    coach_token = page_csrf(coach_client, "/shop/import")
    files = {"file": ("c.csv", data, "text/csv")}

    def closed() -> list[int]:
        return [
            coach_client.get("/shop/import").status_code,
            coach_client.get("/shop/import/template.csv").status_code,
            coach_client.post("/shop/import", data={"csrf_token": coach_token}).status_code,
            coach_client.post("/shop/import/cancel", data={"csrf_token": coach_token}).status_code,
            coach_client.post("/api/v1/shop/import", files=files).status_code,
        ]

    assert coach_client.post("/api/v1/shop/import", files=files).status_code == 200
    hide = {"element": "nav:/shop", "user_id": seed.coach.id, "visible": False}
    assert admin_client.put("/api/v1/admin/interface", json=hide).status_code in (200, 204)
    assert closed() == [404] * 5
    hide["visible"] = True
    admin_client.put("/api/v1/admin/interface", json=hide)
    assert coach_client.get("/shop/import").status_code == 200
    disable_module(admin_client, "shop", "coach")
    assert closed() == [404] * 5


# ---- the command line -------------------------------------------------------------------


def test_cli_report_survives_an_output_that_has_no_cyrillic(
    admin_client: TestClient,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    from app.modules.shop import __main__ as cli

    csv_file = tmp_path / "catalogue.csv"
    csv_file.write_bytes(_csv("KIM-1;Кімоно BJJ;kimono;сто;UAH;;;;;yes", _row("OK-1")))
    monkeypatch.setattr(cli, "Settings", lambda: settings)
    # What a redirected or piped output is on a Windows PC.
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    cli.main(["import", str(csv_file), "--club", "test-club"])
    sys.stdout.flush()
    out = raw.getvalue().decode("utf-8")
    assert "Кімоно BJJ" in out and "Вкажіть ціну числом" in out and "(applied)" in out
