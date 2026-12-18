"""Athlete CSV import: column mapping, value formats, rules, dry run, permissions."""

from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT, EMERGENCY, MINOR
from tests.api.test_member_clubs import _club
from tests.conftest import Seed

MINOR_DOB = date.fromisoformat(MINOR["birth_date"]).strftime("%d.%m.%Y")


def _csv(*lines: str, bom: bool = True) -> bytes:
    return (("\ufeff" if bom else "") + "\r\n".join(lines) + "\r\n").encode("utf-8")


def _import(client: TestClient, data: bytes, **params: object) -> dict:
    r = client.post(
        "/api/v1/athletes/import",
        params=params,
        files={"file": ("athletes.csv", data, "text/csv")},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _names(client: TestClient) -> set[str]:
    items = client.get("/api/v1/athletes", params={"size": 200}).json()["items"]
    return {f"{a['last_name']} {a['first_name']}" for a in items}


def test_ukrainian_headers_formats_and_dry_run(admin_client: TestClient, db: Session) -> None:
    north = _club(admin_client, "Північ")
    data = _csv(
        "Прізвище;Ім'я;Дата народження;Стать;Дисципліни;Клуб;Вага;Телефон;Згода батьків;Щось інше",
        "Бойко;Ольга;05.03.1995;Жіноча;BJJ Gi, bjj_nogi;Північ;61,5;'+380671112233;Так;x",
        "Мельник;Петро;1990-07-01;ч;MMA;;80;;;",
        "Ткач;Ігор;31.02.1990;;;;;;;",
        "Гнатюк;Іра;01.01.2000;;Карате;;;;;",
    )
    body = _import(admin_client, data)
    assert body["dry_run"] is True and body["committed"] is False
    assert body["summary"] == {"create": 2, "propose": 0, "duplicate": 0, "error": 2}
    cols = {c["header"]: c["field"] for c in body["columns"]}
    assert cols["Вага"] == "weight_kg" and cols["Клуб"] == "member_club"
    assert cols["Щось інше"] is None
    rows = {r["name"]: r for r in body["rows"]}
    assert rows["Ткач Ігор"]["errors"] == {"birth_date": "athletes.error.date"}
    assert rows["Гнатюк Іра"]["errors"] == {"disciplines": "athletes.import.error.discipline"}
    assert all(r["athlete_id"] is None for r in body["rows"])
    # A dry run stores nothing and leaves no audit entry.
    assert _names(admin_client) == set()
    assert db.scalar(select(AuditLog).where(AuditLog.action == "import")) is None

    body = _import(admin_client, data, dry_run="false")
    assert body["committed"] is True and body["summary"]["create"] == 2
    items = admin_client.get("/api/v1/athletes", params={"q": "Бойко"}).json()["items"]
    olha = admin_client.get(f"/api/v1/athletes/{items[0]['id']}").json()
    assert olha["birth_date"] == "1995-03-05" and olha["sex"] == "female"
    assert olha["member_club"] == north and olha["phone"] == "+380671112233"
    assert olha["current_weight_kg"] == "61.5" and olha["consent_given"] is True
    assert len(olha["disciplines"]) == 2
    log = db.scalar(select(AuditLog).where(AuditLog.action == "import"))
    assert log is not None and "created=2" in (log.summary or "")


def test_export_round_trip_and_duplicates(admin_client: TestClient) -> None:
    r = admin_client.post("/api/v1/athletes", json={**ADULT, "phone": "0671234567"})
    assert r.status_code == 201, r.text
    export = admin_client.get("/athletes/export.csv").content
    # The exported athlete already exists; the same row twice in a file is imported once.
    assert _import(admin_client, export)["summary"]["duplicate"] == 1
    new = _csv(
        "Спортсмен;Дата народження",
        "Лисенко Микола Віталійович;22.03.1992",
        "лисенко микола;22.03.1992",
    )
    body = _import(admin_client, new, dry_run="false")
    assert [r["outcome"] for r in body["rows"]] == ["create", "duplicate"]
    a = admin_client.get(f"/api/v1/athletes/{body['rows'][0]['athlete_id']}").json()
    assert (a["last_name"], a["first_name"], a["patronymic"]) == (
        "Лисенко",
        "Микола",
        "Віталійович",
    )


def test_old_and_new_header_of_the_address_column(admin_client: TestClient) -> None:
    """The column was "Email" before the label became «Електронна пошта»: a file exported
    then still brings the address, and so does one exported now."""
    files = {
        "Email": ("Старенко", "old@example.com"),
        "E-mail": ("Дефісенко", "hyphen@example.com"),
        "Електронна пошта": ("Новенко", "new@example.com"),
    }
    for header, (last_name, address) in files.items():
        data = _csv(
            f"Прізвище;Ім'я;Дата народження;{header}",
            f"{last_name};Олег;02.02.1990;{address}",
        )
        body = _import(admin_client, data, dry_run="false")
        assert {c["header"]: c["field"] for c in body["columns"]}[header] == "email", header
        assert body["summary"]["create"] == 1, body
        athlete = admin_client.get(f"/api/v1/athletes/{body['rows'][0]['athlete_id']}").json()
        assert athlete["email"] == address, header
    # What the export writes today is read back as the same column.
    export = admin_client.get("/athletes/export.csv").content.decode("utf-8-sig")
    assert "Електронна пошта" in export.splitlines()[0].split(";")


def test_minor_needs_emergency_contact(admin_client: TestClient) -> None:
    data = _csv(
        "last_name;first_name;birth_date;emergency_name;emergency_phone",
        f"{MINOR['last_name']};{MINOR['first_name']};{MINOR_DOB};;",
        f"Коваль;Марічка;{MINOR_DOB};{EMERGENCY['emergency_name']};0671234567",
    )
    rows = _import(admin_client, data)["rows"]
    assert rows[0]["outcome"] == "error" and "emergency_name" in rows[0]["errors"]
    assert rows[1]["outcome"] == "create"


def test_bad_files(admin_client: TestClient) -> None:
    r = admin_client.post(
        "/api/v1/athletes/import",
        files={"file": ("a.csv", _csv("Колір;Розмір", "синій;M"), "text/csv")},
    )
    assert r.status_code == 422 and "athletes.import.error.header" in r.text
    big = _csv("last_name;first_name", *(["Іваненко;Іван"] * 40000))
    r = admin_client.post("/api/v1/athletes/import", files={"file": ("a.csv", big, "text/csv")})
    assert r.status_code == 422 and "athletes.import.error.too_big" in r.text
    # Windows-1251 with comma delimiter is accepted too.
    cp = "Прізвище,Ім'я,Дата народження\r\nСавчук,Денис,01.01.1990\r\n".encode("cp1251")
    assert _import(admin_client, cp)["summary"]["create"] == 1


def test_coach_permissions_and_club_scope(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = _club(admin_client, "Північ", coaches=[seed.coach.id])
    _club(admin_client, "Південь")
    data = _csv(
        "Прізвище;Ім'я;Дата народження;Клуб",
        "Бондар;Олег;01.01.1990;Північ",
        "Кравець;Олег;01.01.1991;Південь",
        "Шумейко;Олег;01.01.1992;",
    )
    set_level(admin_client, seed, "athlete.core", "none")
    r = coach_client.post("/api/v1/athletes/import", files={"file": ("a.csv", data, "text/csv")})
    assert r.status_code == 403
    assert coach_client.get("/athletes/import").status_code == 403

    set_level(admin_client, seed, "athlete.core", "propose")
    body = _import(coach_client, data, dry_run="false")
    out = [r["outcome"] for r in body["rows"]]
    assert out == ["propose", "error", "error"]
    assert body["rows"][1]["errors"] == {"member_club": "athletes.import.error.club"}
    assert body["rows"][2]["errors"] == {"member_club": "athletes.error.club_scope"}
    assert _names(admin_client) == set()  # proposals wait for approval

    set_level(admin_client, seed, "athlete.core", "write")
    body = _import(coach_client, data, dry_run="false", default_club=north)
    assert [r["outcome"] for r in body["rows"]] == ["create", "error", "create"]
    assert _names(admin_client) == {"Бондар Олег", "Шумейко Олег"}


def test_web_preview_then_commit(admin_client: TestClient) -> None:
    page = admin_client.get("/athletes")
    assert 'href="/athletes/import"' in page.text
    template = admin_client.get("/athletes/import/template.csv")
    assert template.status_code == 200
    assert template.content.decode("utf-8-sig").startswith("Прізвище;Ім'я")

    data = _csv("Прізвище;Ім'я;Дата народження", "Гончар;Василь;02.02.1988")
    r = admin_client.post("/athletes/import", files={"file": ("a.csv", data, "text/csv")})
    assert r.status_code == 200
    assert 'data-outcome="create"' in r.text and "02.02.1988" in r.text
    assert _names(admin_client) == set()
    payload = r.text.split('name="payload" value="', 1)[1].split('"', 1)[0]
    r = admin_client.post("/athletes/import", data={"commit": "1", "payload": payload})
    assert r.status_code == 200 and 'id="import-done"' in r.text
    assert _names(admin_client) == {"Гончар Василь"}

    r = admin_client.post("/athletes/import", data={"commit": "1", "payload": "%%%"})
    assert r.status_code == 422


def test_parents_phones_keep_their_places(admin_client: TestClient) -> None:
    data = _csv(
        "Прізвище;Ім'я;Дата народження;Батьки / опікуни;Телефони батьків",
        'Бойко;Ольга;05.03.1995;"Олена (Мати); Петро (Батько)";, 067 111 22 33',
    )
    body = _import(admin_client, data, dry_run="false")
    assert body["summary"]["create"] == 1, body
    items = admin_client.get("/api/v1/athletes", params={"q": "Бойко"}).json()["items"]
    parents = admin_client.get(f"/api/v1/athletes/{items[0]['id']}").json()["parents"]
    got = [(p["name"], p["relation"], p["phone"]) for p in parents]
    assert got == [("Олена", "mother", None), ("Петро", "father", "+380671112233")]
