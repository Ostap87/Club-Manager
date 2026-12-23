"""Exchange packages: export from one installation, import into another."""

from __future__ import annotations

import io
import json
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from zlib import crc32

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit.service import bind_actor
from app.core.context import Actor
from app.core.db import get_db, utcnow
from app.core.models import AuditLog, Club, ModuleSetting
from app.core.rbac.permissions import Role
from app.modules.athletes.models import Athlete
from app.modules.exchange.models import ExchangeLink, ImportRecord
from app.modules.insurance.models import InsurancePolicy
from app.modules.medical.models import MedicalCertificate
from app.modules.regalia.models import RankAward
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_member_clubs import _club
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, club_day, make_settings, web_login

PASS = "correct horse battery"
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
TODAY = club_day()


def _rank(client: TestClient, scale: str, code: str) -> str:
    ranks = client.get("/api/v1/ranks", params={"scale": scale}).json()
    return str(next(r["id"] for r in ranks if r["code"] == code))


def _rich_athlete(client: TestClient, last: str = "Шевченко") -> str:
    # Everybody has a phone of their own: a shared one would warn about a duplicate.
    own = 2233 if last == "Шевченко" else crc32(last.encode()) % 10000
    r = client.post(
        "/api/v1/athletes",
        json={
            **ADULT,
            "last_name": last,
            "patronymic": "Григорович",
            "phone": f"067 111 {own:04d}",
            "id_doc_type": "passport_book",
            "id_doc_series": "АА",
            "id_doc_number": "123456",
        },
    )
    assert r.status_code == 201, r.text
    aid = str(r.json()["id"])
    cert = {
        "athlete_id": aid,
        "issued_on": (TODAY - timedelta(days=5)).isoformat(),
        "valid_until": (TODAY + timedelta(days=200)).isoformat(),
        "issuer": "Диспансер",
    }
    r = client.post(
        "/api/v1/medical/certificates", data=cert, files={"file": ("c.pdf", PDF, "application/pdf")}
    )
    assert r.status_code == 201, r.text
    r = client.post(
        f"/api/v1/athletes/{aid}/insurance",
        json={
            "provider": "Страхова",
            "policy_number": "P-1",
            "valid_until": (TODAY + timedelta(days=90)).isoformat(),
        },
    )
    assert r.status_code == 201, r.text
    r = client.post(
        f"/api/v1/athletes/{aid}/ranks",
        json={"rank_id": _rank(client, "bjj", "blue"), "stripes": 2, "awarded_on": "2024-02-15"},
    )
    assert r.status_code == 201, r.text
    return aid


ALL_COLUMNS = [
    "full_name",
    "birth_date",
    "sex",
    "phone",
    "id_doc_type",
    "belt",
    "belt_stripes",
    "medical_valid_until",
    "insurance_until",
    "age",
]


def _export(
    client: TestClient,
    ids: list[str],
    *,
    columns: list[str] | None = None,
    files: list[str] | None = None,
    passphrase: str | None = PASS,
    expect: int = 200,
) -> bytes:
    body: dict[str, Any] = {
        "athlete_ids": ids,
        "columns": ALL_COLUMNS if columns is None else columns,
        "file_categories": ["medical_scan"] if files is None else files,
    }
    if passphrase:
        body["passphrase"] = passphrase
    r = client.post("/api/v1/exchange/export", json=body)
    assert r.status_code == expect, r.text
    return r.content


def _preview(
    client: TestClient, data: bytes, passphrase: str = PASS, expect: int = 200
) -> dict[str, Any]:
    r = client.post(
        "/api/v1/exchange/import/preview",
        files={"file": ("p.gce", data, "application/octet-stream")},
        data={"passphrase": passphrase},
    )
    assert r.status_code == expect, r.text
    return dict(r.json())


@contextmanager
def other_installation(
    tmp_path: Path, template_db: Path
) -> Iterator[tuple[TestClient, Session, str]]:
    """A second, independent installation (own database, own installation id)."""
    from app.main import create_app

    data_dir = tmp_path / "other"
    data_dir.mkdir()
    shutil.copy(template_db, data_dir / "scm.db")
    app = create_app(make_settings(data_dir))
    session = get_db().session()
    bind_actor(session, Actor(None, "test", None, None))
    club = Club(name="Other Club", slug="other-club")
    session.add(club)
    session.flush()
    add_user(session, club, "admin", ADMIN_PASSWORD, Role.ADMIN, superadmin=True)
    with TestClient(app) as c:
        web_login(c, "admin", ADMIN_PASSWORD)
        yield c, session, club.id
    session.close()


@pytest.fixture
def package(admin_client: TestClient) -> tuple[bytes, str]:
    aid = _rich_athlete(admin_client)
    return _export(admin_client, [aid]), aid


# ---- round trip --------------------------------------------------------------------------------


def test_round_trip_between_installations(
    package: tuple[bytes, str], tmp_path: Path, template_db: Path
) -> None:
    data, source_id = package
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        prev = _preview(b, data)
        assert prev["encrypted"] is True
        [row] = prev["rows"]
        assert row["status"] == "new" and row["default_action"] == "create"
        assert {h["key"] for h in row["handlers"]} >= {
            "athletes.core",
            "athletes.contacts",
            "athletes.identity",
            "medical.certificate",
            "insurance.policy",
            "regalia.ranks",
        }
        assert "age" in row["reference"].values() or row["reference"]  # read-only column kept
        r = b.post(
            "/api/v1/exchange/import/commit",
            json={
                "token": prev["token"],
                "actions": {row["source_id"]: "create"},
                "columns": prev["importable_columns"],
                "target_member_club_id": target,
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["created"] == 1

        a = session.scalars(select(Athlete).where(Athlete.last_name == "Шевченко")).one()
        assert a.member_club_id == target
        assert a.patronymic == "Григорович" and a.phone and a.id_doc_number == "123456"
        cert = session.scalars(
            select(MedicalCertificate).where(MedicalCertificate.athlete_id == a.id)
        ).one()
        assert cert.valid_until == TODAY + timedelta(days=200) and cert.file_key
        pol = session.scalars(
            select(InsurancePolicy).where(InsurancePolicy.athlete_id == a.id)
        ).one()
        assert pol.policy_number == "P-1" and pol.scan_key is None  # scan was not selected
        award = session.scalars(select(RankAward).where(RankAward.athlete_id == a.id)).one()
        assert award.stripes == 2
        link = session.scalars(select(ExchangeLink)).one()
        assert link.athlete_id == a.id and link.source_athlete_id == source_id
        assert session.scalars(select(ImportRecord)).one().counts["created"] == 1
        audit = session.scalars(select(AuditLog).where(AuditLog.action == "import")).one()
        assert "created=1" in (audit.summary or "")

        # The same package again: recognised through the link, nothing new to apply.
        prev2 = _preview(b, data)
        [row2] = prev2["rows"]
        assert row2["status"] == "duplicate" and row2["matched_by"] == "link"
        r = b.post(
            "/api/v1/exchange/import/commit",
            json={
                "token": prev2["token"],
                "actions": {row2["source_id"]: "update"},
                "columns": prev2["importable_columns"],
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["created"] == 0
        assert len(session.scalars(select(Athlete)).all()) == 1
        assert len(session.scalars(select(MedicalCertificate)).all()) == 1


def test_duplicate_by_name_and_selected_columns_only(
    admin_client: TestClient, tmp_path: Path, template_db: Path
) -> None:
    aid = _rich_athlete(admin_client)
    data = _export(admin_client, [aid])
    with other_installation(tmp_path, template_db) as (b, session, _c):
        r = b.post("/api/v1/athletes", json={**ADULT, "phone": "050 000 00 00"})
        existing = r.json()["id"]
        prev = _preview(b, data)
        [row] = prev["rows"]
        assert row["status"] == "duplicate" and row["matched_by"] == "name"
        assert row["match_id"] == existing
        # Update only the medical certificate: the phone stays as it is.
        r = b.post(
            "/api/v1/exchange/import/commit",
            json={
                "token": prev["token"],
                "actions": {row["source_id"]: "update"},
                "columns": ["medical_valid_until"],
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["updated"] == 1
        a = session.get(Athlete, existing)
        session.refresh(a)
        assert a.phone == "+380500000000" and a.id_doc_number is None
        assert session.scalars(select(MedicalCertificate)).one().athlete_id == existing
        assert session.scalars(select(ExchangeLink)).one().athlete_id == existing


def test_skip_and_upload_token_single_use(
    package: tuple[bytes, str], tmp_path: Path, template_db: Path
) -> None:
    data, _sid = package
    with other_installation(tmp_path, template_db) as (b, session, _c):
        prev = _preview(b, data)
        body = {"token": prev["token"], "actions": {}, "columns": []}
        r = b.post("/api/v1/exchange/import/commit", json=body)
        assert r.json() == {"created": 0, "updated": 0, "proposed": 0, "skipped": 1, "errors": 0}
        r = b.post("/api/v1/exchange/import/commit", json=body)
        assert r.status_code == 422 and r.json()["code"] == "exchange.error.upload_expired"
        assert session.scalars(select(Athlete)).all() == []


def test_a_package_of_text_alone_is_not_too_large(admin_client: TestClient) -> None:
    """Athletes' data is text and packs to a small part of its size; a package without
    photos or scans is as welcome as one with them (the copy kept between the preview
    and the import was once measured against its own packed size, which ten athletes
    without files exceeded)."""
    ids = [_rich_athlete(admin_client, f"Спортсмен{n}") for n in range(10)]
    for passphrase in (PASS, None):  # encrypted (with the sensitive columns) and plain
        columns = None if passphrase else ["full_name", "birth_date", "sex", "phone", "belt"]
        data = _export(admin_client, ids, columns=columns, files=[], passphrase=passphrase)
        prev = _preview(admin_client, data, passphrase or "")
        assert len(prev["rows"]) == 10
        r = admin_client.post(
            "/api/v1/exchange/import/commit",
            json={"token": prev["token"], "actions": {}, "columns": []},
        )
        assert r.status_code == 200 and r.json()["skipped"] == 10, r.text


def test_create_needs_target_club(
    package: tuple[bytes, str], tmp_path: Path, template_db: Path
) -> None:
    data, _sid = package
    with other_installation(tmp_path, template_db) as (b, _s, _c):
        prev = _preview(b, data)
        r = b.post(
            "/api/v1/exchange/import/commit",
            json={
                "token": prev["token"],
                "actions": {prev["rows"][0]["source_id"]: "create"},
                "columns": [],
            },
        )
        assert r.status_code == 422
        assert r.json()["errors"] == {"target_member_club_id": "exchange.error.target_club"}


def test_disabled_module_data_is_skipped(
    package: tuple[bytes, str], tmp_path: Path, template_db: Path
) -> None:
    data, _sid = package
    with other_installation(tmp_path, template_db) as (b, session, club_id):
        session.add(ModuleSetting(club_id=club_id, module="medical", role="*", enabled=False))
        session.commit()
        target = _club(b, "Філія")
        prev = _preview(b, data)
        states = {h["key"]: h["status"] for h in prev["rows"][0]["handlers"]}
        assert states["medical.certificate"] == "module_disabled"
        r = b.post(
            "/api/v1/exchange/import/commit",
            json={
                "token": prev["token"],
                "actions": {prev["rows"][0]["source_id"]: "create"},
                "columns": prev["importable_columns"],
                "target_member_club_id": target,
            },
        )
        assert r.json()["created"] == 1
        assert session.scalars(select(MedicalCertificate)).all() == []


# ---- encryption --------------------------------------------------------------------------------


def test_sensitive_fields_require_passphrase(admin_client: TestClient) -> None:
    aid = admin_client.post("/api/v1/athletes", json=ADULT).json()["id"]
    r = admin_client.post(
        "/api/v1/exchange/export",
        json={"athlete_ids": [aid], "columns": ["full_name", "id_doc_type"]},
    )
    assert r.status_code == 422
    assert r.json()["errors"]["passphrase"] == "exchange.error.passphrase_required"
    r = admin_client.post(
        "/api/v1/exchange/export",
        json={"athlete_ids": [aid], "columns": ["full_name"], "file_categories": ["medical_scan"]},
    )
    assert r.status_code == 422
    r = admin_client.post(
        "/api/v1/exchange/export",
        json={"athlete_ids": [aid], "columns": ["full_name"], "passphrase": "short"},
    )
    assert r.json()["errors"]["passphrase"] == "exchange.error.passphrase_short"
    # Plain fields may travel unencrypted.
    data = _export(
        admin_client, [aid], columns=["full_name", "birth_date", "sex"], files=[], passphrase=None
    )
    assert data[:2] == b"PK"


def test_wrong_or_missing_passphrase(package: tuple[bytes, str], admin_client: TestClient) -> None:
    data, _sid = package
    assert (
        _preview(admin_client, data, "wrong passphrase!!", 422)["code"]
        == "exchange.error.passphrase_wrong"
    )
    assert _preview(admin_client, data, "", 422)["code"] == "exchange.error.passphrase_needed"
    assert _preview(admin_client, data[:-5], PASS, 422)["code"] == "exchange.error.passphrase_wrong"
    assert _preview(admin_client, b"not a zip", "", 422)["code"] == "exchange.error.not_package"


def test_export_is_audited_without_values(package: tuple[bytes, str], db: Session) -> None:
    row = db.scalars(select(AuditLog).where(AuditLog.action == "export")).one()
    assert "athletes=1" in (row.summary or "") and "encrypted=yes" in (row.summary or "")
    assert "123456" not in (row.summary or "") and "067" not in (row.summary or "")


# ---- permissions -------------------------------------------------------------------------------


def test_coach_needs_exchange_permission(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    aid = admin_client.post("/api/v1/athletes", json=ADULT).json()["id"]
    assert coach_client.get("/exchange/export").status_code == 403
    body = {"athlete_ids": [aid], "columns": ["full_name"]}
    assert coach_client.post("/api/v1/exchange/export", json=body).status_code == 403
    assert set_level(admin_client, seed, "exchange", "read") == 204
    assert coach_client.get("/exchange/import").status_code == 200
    assert coach_client.post("/api/v1/exchange/export", json=body).status_code == 403
    assert set_level(admin_client, seed, "exchange", "propose") != 204  # no propose level


def test_coach_exports_only_visible_athletes_and_readable_fields(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = _club(admin_client, "Моя", [seed.coach.id])
    other = _club(admin_client, "Чужа")
    a_mine = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": mine}).json()["id"]
    a_other = admin_client.post(
        "/api/v1/athletes", json={**ADULT, "last_name": "Інший", "member_club": other}
    ).json()["id"]
    set_level(admin_client, seed, "exchange", "write")
    set_level(admin_client, seed, "athlete.core", "read")
    fields = coach_client.get("/api/v1/exchange/fields").json()
    keys = {c["key"] for c in fields["columns"]}
    assert "full_name" in keys and "phone" not in keys and "id_doc_type" not in keys
    ids = {a["id"] for a in coach_client.get("/api/v1/exchange/athletes").json()}
    assert ids == {a_mine}
    r = coach_client.post(
        "/api/v1/exchange/export",
        json={"athlete_ids": [a_other], "columns": ["full_name"]},
    )
    assert r.status_code == 422 and r.json()["errors"]["athletes"] == "exchange.error.no_athletes"
    data = _export(
        coach_client, [a_mine, a_other], columns=["full_name", "phone"], files=[], passphrase=None
    )
    prev = _preview(admin_client, data, "")
    assert [r["name"] for r in prev["rows"]] == ["Шевченко Тарас"]
    assert all(
        "phone" not in h["key"]
        for r in prev["rows"]
        for h in r["handlers"]
        if h["key"] != "athletes.core"
    )


def test_coach_imports_into_own_club_only(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    mine = _club(admin_client, "Моя", [seed.coach.id])
    other = _club(admin_client, "Чужа")
    aid = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": other}).json()["id"]
    data = _export(
        admin_client, [aid], columns=["full_name", "birth_date"], files=[], passphrase=None
    )
    db.execute(Athlete.__table__.update().values(deleted_at=utcnow()))  # gone locally
    db.commit()
    set_level(admin_client, seed, "exchange", "write")
    set_level(admin_client, seed, "athlete.core", "write")
    prev = _preview(coach_client, data, "")
    src = prev["rows"][0]["source_id"]
    body = {
        "token": prev["token"],
        "actions": {src: "create"},
        "columns": [],
        "target_member_club_id": other,
        "confirm_duplicates": [prev["rows"][0]["confirm_token"]],  # deleted here
    }
    r = coach_client.post("/api/v1/exchange/import/commit", json=body)
    assert r.status_code == 422
    body["target_member_club_id"] = mine
    r = coach_client.post("/api/v1/exchange/import/commit", json=body)
    assert r.json()["created"] == 1


def test_propose_level_creates_change_request(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    mine = _club(admin_client, "Моя", [seed.coach.id])
    aid = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": mine}).json()["id"]
    data = _export(
        admin_client, [aid], columns=["full_name", "birth_date"], files=[], passphrase=None
    )
    db.execute(Athlete.__table__.update().values(deleted_at=utcnow()))
    db.commit()
    set_level(admin_client, seed, "exchange", "write")
    set_level(admin_client, seed, "athlete.core", "propose")
    prev = _preview(coach_client, data, "")
    src = prev["rows"][0]["source_id"]
    r = coach_client.post(
        "/api/v1/exchange/import/commit",
        json={
            "token": prev["token"],
            "actions": {src: "create"},
            "columns": [],
            "target_member_club_id": mine,
            "confirm_duplicates": [prev["rows"][0]["confirm_token"]],  # deleted here
        },
    )
    assert r.json()["proposed"] == 1
    assert db.scalars(select(Athlete).where(Athlete.deleted_at.is_(None))).all() == []


def test_upload_belongs_to_its_user(
    package: tuple[bytes, str], admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    data, _sid = package
    prev = _preview(admin_client, data)
    set_level(admin_client, seed, "exchange", "write")
    r = coach_client.post(
        "/api/v1/exchange/import/commit",
        json={"token": prev["token"], "actions": {}, "columns": []},
    )
    assert r.status_code == 422 and r.json()["code"] == "exchange.error.upload_expired"


# ---- presets, admin, web -----------------------------------------------------------------------


def test_presets_are_personal(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    r = admin_client.post(
        "/api/v1/exchange/presets",
        json={"name": "Збори", "columns": ["full_name", "unknown"], "file_categories": ["photo"]},
    )
    assert r.status_code == 201, r.text
    assert r.json()["columns"] == ["full_name"]
    set_level(admin_client, seed, "exchange", "write")
    assert coach_client.get("/api/v1/exchange/presets").json() == []
    pid = r.json()["id"]
    assert coach_client.delete(f"/api/v1/exchange/presets/{pid}").status_code == 404
    assert admin_client.delete(f"/api/v1/exchange/presets/{pid}").status_code == 204
    assert admin_client.get("/api/v1/exchange/presets").json() == []


def test_admin_tab_and_installation(admin_client: TestClient, coach_client: TestClient) -> None:
    inst = admin_client.get("/api/v1/exchange/installation").json()["id"]
    page = admin_client.get("/admin/exchange")
    assert page.status_code == 200 and inst in page.text
    assert admin_client.get("/api/v1/exchange/installation").json()["id"] == inst
    assert coach_client.get("/admin/exchange").status_code == 403
    assert admin_client.get("/api/v1/exchange/imports").json() == []
    assert "data-history-empty" in page.text and 'href="/exchange/import"' in page.text


def test_web_pages(admin_client: TestClient, package: tuple[bytes, str]) -> None:
    data, _sid = package
    r = admin_client.get("/exchange", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/exchange/export"
    page = admin_client.get("/exchange/export")
    assert page.status_code == 200 and "Шевченко" in page.text
    assert "data-empty=" not in page.text and "data-filters-reset" not in page.text
    empty = admin_client.get("/exchange/export", params={"q": "nobody-like-this"}).text
    assert 'data-empty="filtered"' in empty and "data-empty-reset" in empty
    assert "data-filters-reset" in empty
    r = admin_client.post(
        "/exchange/import",
        files={"file": ("p.gce", io.BytesIO(data), "application/octet-stream")},
        data={"passphrase": PASS},
    )
    assert r.status_code == 200 and 'data-status="duplicate"' in r.text
    assert 'role="region"' in r.text and "data-diff-table" in r.text
    r = admin_client.post(
        "/exchange/import", files={"file": ("p.gce", io.BytesIO(b"xx"), "application/octet-stream")}
    )
    assert r.status_code == 422 and 'data-error="exchange.error.not_package"' in r.text


def test_web_export_download(admin_client: TestClient) -> None:
    aid = admin_client.post("/api/v1/athletes", json=ADULT).json()["id"]
    r = admin_client.post(
        "/exchange/export",
        data={"athletes": [aid], "columns": ["full_name", "phone"], "action": "export"},
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-disposition"].endswith('.gce"') and r.content[:2] == b"PK"
    r = admin_client.post(
        "/exchange/export",
        data={
            "athletes": [aid],
            "columns": ["full_name"],
            "passphrase": "0123456789a",
            "passphrase_confirm": "x",
        },
    )
    assert r.status_code == 422


def test_module_disabled(admin_client: TestClient, db: Session, seed: Seed) -> None:
    assert 'href="/exchange"' in admin_client.get("/athletes").text
    db.add(ModuleSetting(club_id=seed.club.id, module="exchange", role="*", enabled=False))
    db.commit()
    assert admin_client.get("/exchange/export").status_code == 404
    assert admin_client.get("/api/v1/exchange/fields").status_code == 404
    assert admin_client.get("/admin/exchange").status_code == 404
    page = admin_client.get("/athletes").text
    assert 'href="/exchange"' not in page and 'href="/admin/exchange"' not in page


def test_preview_shows_the_parents_in_words(
    admin_client: TestClient, tmp_path: Path, template_db: Path
) -> None:
    parent = {
        "name": "Петро Коваль",
        "relation": "father",
        "phone": "067 111 22 33",
        "email": "petro@example.com",
        "telegram": "petro_k",
    }
    aid = admin_client.post("/api/v1/athletes", json={**ADULT, "parents": [parent]}).json()["id"]
    data = _export(admin_client, [aid], columns=["full_name", "parents"], files=[])
    with other_installation(tmp_path, template_db) as (b, _session, _club_id):
        text = json.dumps(_preview(b, data), ensure_ascii=False)
    assert "Петро Коваль (Батько)" in text
    assert "petro@example.com" in text and "@petro_k" in text
