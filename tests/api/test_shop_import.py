"""Shop catalogue import: preview and apply, updates by the item's code, photos from a
zip (and a folder on the command line), what is refused, who may import, the audit."""

from __future__ import annotations

import io
import re
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.models import AuditLog
from app.modules.shop.models import ShopItem, ShopOrder
from tests.api.test_admin import set_level
from tests.conftest import Seed, page_csrf

HEADER = "code;name;category;price;currency;sizes;availability;description;photo;active"
COLUMNS = f"{HEADER};stock;expected"


def _png(color: tuple[int, int, int] = (200, 30, 30), size: tuple[int, int] = (300, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def _csv(*rows: str, header: str = HEADER) -> bytes:
    return ("\r\n".join([header, *rows]) + "\r\n").encode("utf-8")


def _api(
    client: TestClient,
    data: bytes,
    photos: bytes | None = None,
    dry_run: bool = True,
    expect: int = 200,
) -> dict[str, Any]:
    files: dict[str, Any] = {"file": ("catalogue.csv", data, "text/csv")}
    if photos is not None:
        files["photos"] = ("photos.zip", photos, "application/zip")
    r = client.post("/api/v1/shop/import", params={"dry_run": str(dry_run).lower()}, files=files)
    assert r.status_code == expect, r.text
    return dict(r.json())


ROWS = (
    "KIM-A-WHITE;Кімоно BJJ біле;kimono;2400;UAH;A1, A2;to_order;Щільна тканина;kim.png;yes",
    "MERCH-TEE;Клубна футболка;Клубна атрибутика;;;S,M,L;Є в наявності;;;так",
    "BAD-1;Без категорії;;100;UAH;;;;;yes",
    ";Без коду;belt;100;UAH;;;;;yes",
    "BELT-W;Пояс білий;belt;сто;UAH;;;;;yes",
    "GLV;Рукавиці;gloves;800;UAH;;невідомо;;;yes",
)


def _items(db: Session) -> dict[str, ShopItem]:
    db.expire_all()
    return {i.code: i for i in db.scalars(select(ShopItem)) if i.code}


# ---- preview and apply ------------------------------------------------------------------


def test_preview_writes_nothing_then_apply(admin_client: TestClient, db: Session) -> None:
    data = _csv(*ROWS)
    photos = _zip({"kim.png": _png()})
    report = _api(admin_client, data, photos)
    assert report["dry_run"] is True and report["committed"] is False
    assert report["summary"] == {"create": 2, "update": 0, "same": 0, "error": 4, "changed": 0}
    rows = {r["line"]: r for r in report["rows"]}
    assert rows[2]["outcome"] == "create" and rows[2]["photo_state"] == "new"
    assert rows[3]["outcome"] == "create"  # labels instead of keys, empty price and currency
    assert rows[4]["errors"] == {"category": "shop.import.error.category_required"}
    assert rows[5]["errors"] == {"code": "shop.import.error.code_required"}
    assert rows[6]["errors"] == {"price": "shop.error.price"}
    assert rows[7]["errors"] == {"availability": "shop.error.availability"}
    assert db.scalars(select(ShopItem)).all() == []  # nothing written on preview

    report = _api(admin_client, data, photos, dry_run=False)
    assert report["committed"] is True and report["summary"]["create"] == 2
    items = _items(db)
    kim, tee = items["KIM-A-WHITE"], items["MERCH-TEE"]
    assert kim.price == Decimal("2400") and kim.sizes == "A1, A2" and kim.photo_key
    assert kim.availability == "to_order" and kim.description == "Щільна тканина"
    assert tee.category == "merch" and tee.price is None and tee.currency == "UAH"
    assert tee.availability == "in_stock" and tee.photo_key is None and tee.is_active
    assert set(items) == {"KIM-A-WHITE", "MERCH-TEE"}
    # The photo was cut to a square and re-encoded.
    full = admin_client.get(f"/shop/items/{kim.id}/photo")
    assert full.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(full.content)) as img:
        assert img.size[0] == img.size[1]
    # The import is in the audit log, and so is every item it created.
    audit = db.scalars(select(AuditLog).where(AuditLog.entity_type == "shop_item")).all()
    assert any(a.action == "import" and "created=2" in (a.summary or "") for a in audit)
    assert sum(1 for a in audit if a.action == "create") == 2


def test_second_import_changes_nothing_and_prices_update(
    admin_client: TestClient, db: Session
) -> None:
    rows = ROWS[:2]
    photos = _zip({"kim.png": _png()})
    _api(admin_client, _csv(*rows), photos, dry_run=False)
    kim = _items(db)["KIM-A-WHITE"]
    photo_key = kim.photo_key
    # An order made at the old price.
    order = admin_client.post(
        "/api/v1/shop/orders", json={"item_id": kim.id, "customer": "Гість", "size": "A1"}
    )
    assert order.status_code == 201, order.text

    # The same file again (with the same photo): nothing to do.
    again = _api(admin_client, _csv(*rows), photos, dry_run=False)
    assert again["summary"] == {"create": 0, "update": 0, "same": 2, "error": 0, "changed": 0}
    assert again["committed"] is False
    assert again["rows"][0]["photo_state"] == "same"
    assert _items(db)["KIM-A-WHITE"].photo_key == photo_key

    # A new price and taking the T-shirt off: an update with the difference.
    changed = (
        "KIM-A-WHITE;Кімоно BJJ біле;kimono;2600,50;UAH;A1, A2;to_order;Щільна тканина;;yes",
        "MERCH-TEE;Клубна футболка;merch;;UAH;S,M,L;in_stock;;;ні",
    )
    report = _api(admin_client, _csv(*changed))
    first = report["rows"][0]
    assert first["outcome"] == "update"
    assert first["changes"] == [{"field": "price", "old": "2400,00", "new": "2600,50"}]
    assert report["rows"][1]["changes"] == [{"field": "is_active", "old": "так", "new": "ні"}]
    _api(admin_client, _csv(*changed), dry_run=False)
    items = _items(db)
    assert items["KIM-A-WHITE"].price == Decimal("2600.50")
    assert items["KIM-A-WHITE"].photo_key == photo_key  # no photo in the row: kept
    assert items["MERCH-TEE"].is_active is False  # off the catalogue, not deleted
    assert len(db.scalars(select(ShopItem)).all()) == 2
    # The past order keeps the price that was agreed.
    db.expire_all()
    assert db.scalars(select(ShopOrder)).one().price == Decimal("2400")

    # An item missing from the file stays as it is.
    _api(admin_client, _csv(changed[0]), dry_run=False)
    assert _items(db)["MERCH-TEE"].name == "Клубна футболка"


def test_bom_and_both_separators(admin_client: TestClient) -> None:
    semicolon = "\ufeff".encode() + _csv(ROWS[1])
    assert _api(admin_client, semicolon)["summary"]["create"] == 1
    comma = _csv(
        'MERCH-TEE,"Клубна футболка",merch,"1200,50",UAH,"S, M",in_stock,,,yes',
        header=HEADER.replace(";", ","),
    )
    report = _api(admin_client, comma, dry_run=False)
    assert report["summary"]["create"] == 1, report
    item = admin_client.get("/api/v1/shop/items").json()[0]
    assert item["price"] == "1200.50" and item["sizes"] == ["S", "M"]
    assert item["code"] == "MERCH-TEE"
    # Windows-1251 (an older Excel) is read too; Ukrainian headers are understood.
    legacy = "Код;Назва;Категорія\r\nX-1;Шорти;Шорти\r\n".encode("cp1251")
    assert _api(admin_client, legacy)["summary"]["create"] == 1


def test_file_level_refusals(admin_client: TestClient) -> None:
    r = _api(admin_client, b"name;price\r\n\xd0\x9a;1\r\n", expect=422)
    assert r["errors"] == {"file": "shop.import.error.columns"}
    assert _api(admin_client, _csv(), expect=422)["errors"] == {"file": "shop.import.error.empty"}
    big = _csv(*[f"C-{i};Товар {i};other;1;UAH;;;;;yes" for i in range(1001)])
    assert _api(admin_client, big, expect=422)["errors"]["file"] in (
        "shop.import.error.too_many",
        "shop.import.error.too_large",
    )
    # The same code twice in one file: the second row is refused.
    twice = _api(admin_client, _csv(ROWS[1], ROWS[1]))
    assert twice["rows"][1]["errors"] == {"code": "shop.import.error.code_twice"}
    # A code taken by another item is not a problem: the import updates that item.
    item = admin_client.post(
        "/api/v1/shop/items", json={"name": "Футболка", "category": "merch", "code": "merch-tee"}
    )
    assert item.json()["code"] == "MERCH-TEE"
    assert _api(admin_client, _csv(ROWS[1]))["rows"][0]["outcome"] == "update"
    bad = admin_client.post("/api/v1/shop/items", json={"name": "X", "code": "код з пробілом"})
    assert bad.status_code == 422 and bad.json()["errors"] == {"code": "shop.error.code"}
    taken = admin_client.post("/api/v1/shop/items", json={"name": "X", "code": "MERCH-TEE"})
    assert taken.json()["errors"] == {"code": "shop.error.code_taken"}


# ---- photos -----------------------------------------------------------------------------


def test_bad_photo_refuses_its_row_only(admin_client: TestClient) -> None:
    rows = (
        "A-1;Перший;other;1;UAH;;;;a.png;yes",
        "B-2;Другий;other;1;UAH;;;;b.jpg;yes",
        "C-3;Третій;other;1;UAH;;;;missing.png;yes",
        "D-4;Четвертий;other;1;UAH;;;;../d.png;yes",
    )
    photos = _zip({"a.png": _png(), "b.jpg": b"not an image at all"})
    report = _api(admin_client, _csv(*rows), photos)
    out = {r["code"]: r for r in report["rows"]}
    assert out["A-1"]["outcome"] == "create" and out["A-1"]["photo_state"] == "new"
    assert out["B-2"]["errors"] == {"photo": "error.upload.not_image"}
    assert out["C-3"]["errors"] == {"photo": "shop.import.error.photo_missing"}
    assert out["D-4"]["errors"] == {"photo": "shop.import.error.photo_name"}
    # Without an archive a named photo is only a note: the row is applied without it.
    plain = _api(admin_client, _csv(rows[0]))
    assert plain["rows"][0]["photo_state"] == "not_supplied"
    assert plain["rows"][0]["outcome"] == "create"


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"../evil.png": b"x"}, "shop.import.zip.unsafe"),
        ({"/abs.png": b"x"}, "shop.import.zip.unsafe"),
        ({"C:/win.png": b"x"}, "shop.import.zip.unsafe"),
        ({"script.sh": b"#!/bin/sh"}, "shop.import.zip.not_images"),
        ({"a.png": b"x", "sub/A.PNG": b"y"}, "shop.import.zip.duplicate"),
    ],
)
def test_hostile_zip_is_refused_whole(
    admin_client: TestClient, files: dict[str, bytes], reason: str
) -> None:
    r = _api(admin_client, _csv(ROWS[1]), _zip(files), expect=422)
    assert r["errors"] == {"photos": reason}


def test_zip_that_is_not_a_zip_or_too_many(admin_client: TestClient) -> None:
    r = _api(admin_client, _csv(ROWS[1]), b"PK not really", expect=422)
    assert r["errors"] == {"photos": "shop.import.zip.bad"}
    many = _zip({f"p{i}.png": b"x" for i in range(501)})
    r = _api(admin_client, _csv(ROWS[1]), many, expect=422)
    assert r["errors"] == {"photos": "shop.import.zip.too_many"}
    # A symbolic link inside.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        info = zipfile.ZipInfo("link.png")
        info.external_attr = (0o120777 << 16) | 0
        z.writestr(info, "/etc/passwd")
    r = _api(admin_client, _csv(ROWS[1]), buf.getvalue(), expect=422)
    assert r["errors"] == {"photos": "shop.import.zip.unsafe"}


# ---- the page ---------------------------------------------------------------------------


def test_page_preview_photos_step_and_apply(
    admin_client: TestClient, db: Session, settings: Settings
) -> None:
    html = admin_client.get("/shop").text
    assert 'href="/shop/import"' in html
    template = admin_client.get("/shop/import/template.csv")
    assert template.status_code == 200 and template.content.startswith(b"\xef\xbb\xbf")
    assert template.text.lstrip("\ufeff").splitlines()[0] == COLUMNS
    # The sample can be imported as it is (its photo is a note without an archive).
    sample = _api(admin_client, template.content)
    assert sample["summary"] == {"create": 2, "update": 0, "same": 0, "error": 0, "changed": 0}

    token = page_csrf(admin_client, "/shop/import")
    r = admin_client.post(
        "/shop/import",
        data={"csrf_token": token},
        files={"file": ("c.csv", _csv(ROWS[0], ROWS[2]), "text/csv")},
    )
    assert r.status_code == 200 and 'data-outcome="create"' in r.text
    assert 'data-outcome="error"' in r.text
    assert db.scalars(select(ShopItem)).all() == []
    payload = re.search(r'name="payload" value="([^"]+)"', r.text)
    assert payload
    # Step two: the photos.
    r = admin_client.post(
        "/shop/import",
        data={"csrf_token": token, "payload": payload.group(1)},
        files={"photos": ("p.zip", _zip({"kim.png": _png()}), "application/zip")},
    )
    assert r.status_code == 200 and "kim.png" in r.text
    staged = re.search(r'name="token" value="([^"]+)"', r.text)
    assert staged and staged.group(1)
    assert list((settings.data_dir / ".shop-import").glob("*.zip"))
    # Apply: the archive kept between the steps is used, then removed.
    r = admin_client.post(
        "/shop/import",
        data={
            "csrf_token": token,
            "payload": payload.group(1),
            "token": staged.group(1),
            "seen": '{"KIM-A-WHITE": {}}',
            "commit": "1",
        },
    )
    assert r.status_code == 200 and 'id="import-done"' in r.text
    assert _items(db)["KIM-A-WHITE"].photo_key
    assert not list((settings.data_dir / ".shop-import").glob("*.zip"))
    # A token of another user or a made-up one is not found.
    r = admin_client.post(
        "/shop/import",
        data={"csrf_token": token, "payload": payload.group(1), "token": "x" * 32, "commit": "1"},
    )
    assert r.status_code == 422 and "вже недоступний" in r.text


# ---- who may import ---------------------------------------------------------------------


def test_coach_needs_the_write_level(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    data = _csv(ROWS[1])
    files = {"file": ("c.csv", data, "text/csv")}
    assert coach_client.get("/shop/import").status_code == 403
    assert coach_client.post("/api/v1/shop/import", files=files).status_code == 403
    set_level(admin_client, seed, "shop.item", "read")
    assert coach_client.get("/shop/import").status_code == 403
    assert coach_client.get("/shop/import/template.csv").status_code == 403
    assert coach_client.post("/api/v1/shop/import", files=files).status_code == 403
    assert 'href="/shop/import"' not in coach_client.get("/shop").text
    set_level(admin_client, seed, "shop.item", "write")
    assert coach_client.get("/shop/import").status_code == 200
    r = coach_client.post("/api/v1/shop/import", params={"dry_run": "false"}, files=files)
    assert r.status_code == 200 and r.json()["summary"]["create"] == 1


# ---- the command line -------------------------------------------------------------------


def test_cli_gives_the_same_result(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from app.modules.shop import __main__ as cli

    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "kim.png").write_bytes(_png())
    csv_file = tmp_path / "catalogue.csv"
    csv_file.write_bytes(_csv(*ROWS))
    page = _api(admin_client, _csv(*ROWS), _zip({"kim.png": _png()}))

    monkeypatch.setattr(cli, "Settings", lambda: settings)
    args = [str(csv_file), "--photos", str(folder), "--club", "test-club"]
    cli.main(["import", *args, "--dry-run"])
    out = capsys.readouterr().out
    s = page["summary"]
    assert f"create={s['create']} update=0 same=0 refused={s['error']}" in out
    assert "dry run" in out
    assert db.scalars(select(ShopItem)).all() == []
    cli.main(["import", *args])
    assert "(applied)" in capsys.readouterr().out
    items = _items(db)
    assert set(items) == {"KIM-A-WHITE", "MERCH-TEE"} and items["KIM-A-WHITE"].photo_key
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "import")).all()
    assert any("shop catalogue cli" in (a.summary or "") for a in audit)
    with pytest.raises(SystemExit):
        cli.main(["import", *args[:3], "--club", "no-such-club"])
