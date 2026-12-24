"""Q13: medical details and notes about a person are recorded in the change log as
changed, never with a value; the readers (page, API, home block, profile history) never
show a value, also not one an old row still holds."""

from __future__ import annotations

import io
import json
from datetime import timedelta
from decimal import Decimal
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.db import utcnow
from app.core.ids import new_id
from app.core.models import AuditLog, Club, Role
from app.modules.athletes.models import WeightEntry
from app.modules.dashboard.widgets import recent_changes
from app.modules.medical.models import MedicalCertificate
from tests.api.conftest_b import athlete, club, set_level
from tests.conftest import Seed, club_day

TODAY = club_day()
CERTS = "/api/v1/medical/certificates"
HIDDEN = "приховано"


def _png(colour: tuple[int, int, int] = (200, 30, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 60), colour).save(out, "PNG")
    return out.getvalue()


def _rows(db: Session, entity_type: str, entity_id: str | None = None) -> list[AuditLog]:
    db.expire_all()
    stmt = select(AuditLog).where(AuditLog.entity_type == entity_type)
    if entity_id:
        stmt = stmt.where(AuditLog.entity_id == entity_id)
    return list(db.scalars(stmt.order_by(AuditLog.created_at, AuditLog.id)))


def _text(rows: list[AuditLog]) -> str:
    return json.dumps([r.changes for r in rows], ensure_ascii=False)


def _by_action(rows: list[AuditLog], action: str) -> list[dict[str, Any]]:
    return [r.changes or {} for r in rows if r.action == action]


def test_medical_certificate_records_names_and_file_events_never_values(
    admin_client: TestClient, db: Session
) -> None:
    a = athlete(admin_client, "Довідченко", club(admin_client, "Дім"))
    data = {
        "athlete_id": a,
        "issued_on": TODAY.isoformat(),
        "valid_until": (TODAY + timedelta(days=200)).isoformat(),
        "issuer": "SECRET-ISSUER",
        "note": "SECRET-DIAGNOSIS",
    }
    r = admin_client.post(CERTS, data=data, files={"file": ("a.png", _png(), "image/png")})
    assert r.status_code == 201, r.text
    cert_id = r.json()["id"]
    first_key = db.get(MedicalCertificate, cert_id).file_key  # type: ignore[union-attr]
    r = admin_client.patch(
        f"{CERTS}/{cert_id}",
        data={"note": "SECRET-SECOND", "valid_until": (TODAY + timedelta(days=300)).isoformat()},
        files={"file": ("b.png", _png((10, 10, 200)), "image/png")},
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    second_key = db.get(MedicalCertificate, cert_id).file_key  # type: ignore[union-attr]
    assert first_key and second_key and first_key != second_key
    assert admin_client.delete(f"{CERTS}/{cert_id}").status_code == 204

    rows = _rows(db, "medical_certificate", cert_id)
    stored = _text(rows)
    for secret in ("SECRET-ISSUER", "SECRET-DIAGNOSIS", "SECRET-SECOND", first_key, second_key):
        assert secret not in stored
    [created] = _by_action(rows, "create")
    assert created["_private"] == ["file_key", "issuer", "note"]
    assert created["_files"] == {"file_key": "added"}
    assert created["valid_until"][1] == data["valid_until"]  # not private: kept with values
    [updated] = _by_action(rows, "update")
    assert updated["_private"] == ["file_key", "note"]
    assert updated["_files"] == {"file_key": "replaced"}
    later = (TODAY + timedelta(days=300)).isoformat()
    assert updated["valid_until"] == [data["valid_until"], later]
    assert _by_action(rows, "delete")

    # The readers print the event of the file and never the storage key.
    api = admin_client.get(
        "/api/v1/admin/audit", params={"entity_type": "medical_certificate"}
    ).json()
    shown = {e["action"]: e["changes"] for e in api if e["entity_id"] == cert_id}
    assert shown["update"]["file_key"] == [None, "файл замінено"]
    assert shown["update"]["note"] == [HIDDEN, HIDDEN]
    assert shown["create"]["file_key"] == [None, "файл додано"]
    assert shown["create"]["issuer"] == [None, HIDDEN]
    assert "_private" not in shown["update"] and "_files" not in shown["update"]
    html = admin_client.get(f"/admin/audit?entity_type=medical_certificate&entity_id={cert_id}")
    assert html.status_code == 200
    assert "файл замінено" in html.text and "файл додано" in html.text
    for secret in ("SECRET-ISSUER", "SECRET-DIAGNOSIS", "SECRET-SECOND", first_key, second_key):
        assert secret not in html.text


def test_restriction_policy_athlete_and_weight_notes_are_names_only(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = athlete(admin_client, "Нотаткин", club(admin_client, "Дім"))
    url = f"/api/v1/athletes/{a}/restrictions"
    until = (TODAY + timedelta(days=10)).isoformat()
    body = {"title": "SECRET-INJURY", "level": "no_training", "until": until}
    r = admin_client.post(url, json=body)
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    r = admin_client.patch(f"{url}/{rid}", json={"level": "limited", "note": "SECRET-NOTE"})
    assert r.status_code == 200, r.text
    rows = _rows(db, "restriction", rid)
    assert "SECRET-INJURY" not in _text(rows) and "SECRET-NOTE" not in _text(rows)
    assert _by_action(rows, "create")[0]["_private"] == ["title"]
    [updated] = _by_action(rows, "update")
    assert updated["_private"] == ["note"]
    assert updated["level"] == ["no_training", "limited"]  # the level keeps its values

    url = f"/api/v1/athletes/{a}/insurance"
    policy = {
        "provider": "Demo Insurer",
        "policy_number": "P-1",
        "valid_from": TODAY.isoformat(),
        "valid_until": (TODAY + timedelta(days=100)).isoformat(),
        "notes": "SECRET-POLICY",
    }
    r = admin_client.post(url, json=policy)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    r = admin_client.patch(f"{url}/{pid}", json={"notes": "SECRET-POLICY-2"})
    assert r.status_code == 200, r.text
    assert admin_client.delete(f"{url}/{pid}").status_code == 204
    rows = _rows(db, "insurance_policy", pid)
    assert "SECRET-POLICY" not in _text(rows)
    [created] = _by_action(rows, "create")
    assert created["_private"] == ["notes"] and created["provider"] == [None, "Demo Insurer"]
    assert created["policy_number"] == [None, "P-1"]
    assert _by_action(rows, "update") == [{"_private": ["notes"]}]

    r = admin_client.patch(f"/api/v1/athletes/{a}", json={"notes": "SECRET-ATHLETE"})
    assert r.status_code == 200, r.text
    rows = _rows(db, "athlete", a)
    assert "SECRET-ATHLETE" not in _text(rows)
    assert {"_private": ["notes"]} in _by_action(rows, "update")

    # A weight note, written and purged through the ORM (the hook is the same).
    entry = WeightEntry(
        club_id=seed.club.id,
        athlete_id=a,
        measured_on=TODAY,
        weight_kg=Decimal("61.5"),
        note="SECRET-WEIGHT",
    )
    db.add(entry)
    db.commit()
    entry.note = "SECRET-WEIGHT-2"
    db.commit()
    db.delete(entry)
    db.commit()
    rows = _rows(db, "athlete_weight", entry.id)
    assert "SECRET-WEIGHT" not in _text(rows)
    assert [r.action for r in rows] == ["create", "update", "purge"]
    created, updated, purged = (r.changes or {} for r in rows)
    assert created["_private"] == ["note"] and created["weight_kg"] == [None, "61.5"]
    assert updated == {"_private": ["note"]}
    # A removal for good keeps the names of the fields that were filled, private or not.
    assert {"note", "weight_kg", "measured_on"} <= set(purged["_private"])
    assert "61.5" not in json.dumps(purged)


def test_proposal_and_approval_by_a_coach_carry_no_private_value(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    a = athlete(admin_client, "Пропозицієнко", club(admin_client, "Дім", [seed.coach.id]))
    assert set_level(admin_client, seed, "medical", "propose") == 204
    data = {
        "athlete_id": a,
        "issued_on": TODAY.isoformat(),
        "valid_until": "2099-01-01",
        "issuer": "SECRET-CLINIC",
        "note": "SECRET-PROPOSED",
    }
    r = coach_client.post(CERTS, data=data, files={"file": ("s.png", _png(), "image/png")})
    assert r.status_code == 202, r.text
    change = r.json()["change_id"]
    r = admin_client.post(f"/api/v1/changes/{change}/approve", json={"note": ""})
    assert r.status_code == 200, r.text

    rows = _rows(db, "medical_certificate")
    assert {r.action for r in rows} >= {"propose", "approve", "create"}
    stored = _text(rows)
    assert "SECRET-CLINIC" not in stored and "SECRET-PROPOSED" not in stored
    assert "medical/" not in stored and ".jpg" not in stored  # no storage key either
    for action in ("propose", "approve"):
        [changes] = _by_action(rows, action)
        assert changes["_private"] == ["file_key", "issuer", "note"]
        assert changes["_files"] == {"file_key": "added"}
        assert changes["valid_until"] == [None, "2099-01-01"]


def _plant(db: Session, club_id: str, entity_type: str, entity_id: str, changes: dict) -> str:
    """An old row as it looked before Q13: the values of the private fields stored."""
    row_id = new_id()
    db.execute(
        insert(AuditLog.__table__).values(
            id=row_id,
            club_id=club_id,
            actor_id=None,
            actor_name="Old Admin",
            action="update",
            entity_type=entity_type,
            entity_id=entity_id,
            changes=changes,
            summary=None,
            ip=None,
            created_at=utcnow() + timedelta(minutes=1),
        )
    )
    db.commit()
    return row_id


OLD_CERT = {
    "note": ["OLD-SECRET-A", "OLD-SECRET-B"],
    "issuer": [None, "OLD-SECRET-CLINIC"],
    "file_key": ["club/medical/old-scan.jpg", "club/medical/new-scan.jpg"],
    "valid_until": ["2026-01-01", "2027-01-01"],
}


def test_readers_never_show_a_private_value_of_an_old_row(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    a = athlete(admin_client, "Старорядко", club(admin_client, "Дім"))
    cert = _plant(db, seed.club.id, "medical_certificate", new_id(), OLD_CERT)
    old_notes = {"notes": ["OLD-SECRET-NOTES", None], "city": ["A", "B"]}
    _plant(db, seed.club.id, "athlete", a, old_notes)
    secrets = ("OLD-SECRET", "old-scan.jpg", "new-scan.jpg")

    # API
    entries = admin_client.get("/api/v1/admin/audit").json()
    blob = json.dumps(entries, ensure_ascii=False)
    assert not any(s in blob for s in secrets)
    shown = next(e for e in entries if e["id"] == cert)["changes"]
    assert shown == {
        "note": [HIDDEN, HIDDEN],
        "issuer": [HIDDEN, HIDDEN],
        "file_key": [None, "файл замінено"],
        "valid_until": ["2026-01-01", "2027-01-01"],
    }
    athlete_row = next(e for e in entries if e["entity_id"] == a and e["actor_name"] == "Old Admin")
    assert athlete_row["changes"]["city"] == ["A", "B"]  # not private: shown as stored

    # The «Журнал змін» page
    html = admin_client.get("/admin/audit").text
    assert not any(s in html for s in secrets)
    # The private fields are named without values in a line of their own.
    assert "data-audit-private" in html and "файл замінено" in html and "2027" in html

    # «Історія» on the athlete profile
    html = admin_client.get(f"/athletes/{a}?tab=history").text
    assert "Old Admin" in html and "notes" in html  # the entry and the field's name
    assert "OLD-SECRET" not in html

    # The home block «Останні зміни»
    admin = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN)
    block = recent_changes(db, ClubContext(seed.club.id, admin))
    assert not any(s in json.dumps([r.changes for r in block["rows"]]) for s in secrets)
    planted = next(r for r in block["rows"] if r.id == cert)
    assert planted.changes["note"] == [HIDDEN, HIDDEN]

    # Masked when read, never rewritten: the stored row is as it was.
    db.expire_all()
    assert db.get(AuditLog, cert).changes == OLD_CERT  # type: ignore[union-attr]

    # Who may not read the log at all still may not.
    assert coach_client.get("/api/v1/admin/audit").status_code == 403
    assert coach_client.get("/admin/audit").status_code in (302, 303, 403)


def test_another_clubs_old_rows_stay_invisible(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other = Club(name="Other Club", slug="other-club")
    db.add(other)
    db.commit()
    planted = _plant(db, other.id, "medical_certificate", new_id(), OLD_CERT)
    entries = admin_client.get("/api/v1/admin/audit").json()
    assert planted not in {e["id"] for e in entries}


# ---- review additions -------------------------------------------------------------------


def test_restriction_title_and_athlete_notes_stay_out_on_create_and_delete(
    admin_client: TestClient, db: Session
) -> None:
    home = club(admin_client, "Дім")
    r = admin_client.post(
        "/api/v1/athletes",
        json={
            "last_name": "Створенко",
            "first_name": "Тест",
            "birth_date": "1995-05-05",
            "member_club": home,
            "disciplines": [],
            "notes": "SECRET-BORN-WITH",
        },
    )
    assert r.status_code == 201, r.text
    a = r.json()["id"]
    url = f"/api/v1/athletes/{a}/restrictions"
    body = {"title": "SECRET-TITLE", "note": "SECRET-RNOTE", "level": "limited"}
    r = admin_client.post(url, json=body)
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert admin_client.delete(f"{url}/{rid}").status_code == 204
    assert admin_client.delete(f"/api/v1/athletes/{a}").status_code == 204

    rows = _rows(db, "restriction", rid) + _rows(db, "athlete", a)
    stored = _text(rows)
    for secret in ("SECRET-BORN-WITH", "SECRET-TITLE", "SECRET-RNOTE"):
        assert secret not in stored
    athlete_created = _by_action(_rows(db, "athlete", a), "create")[0]
    assert "notes" in athlete_created["_private"]
    assert athlete_created["last_name"] == [None, "Створенко"]  # not private
    [created] = _by_action(_rows(db, "restriction", rid), "create")
    assert created["_private"] == ["note", "title"]
    assert _by_action(_rows(db, "restriction", rid), "delete")
    assert _by_action(_rows(db, "athlete", a), "delete")

    # The readers show the field name with «приховано» and never the value.
    entries = admin_client.get("/api/v1/admin/audit", params={"entity_id": rid}).json()
    shown = next(e for e in entries if e["action"] == "create")["changes"]
    assert shown["title"] == [None, HIDDEN] and shown["note"] == [None, HIDDEN]
    html = admin_client.get("/admin/audit").text
    assert "SECRET-" not in html


def test_rejected_and_withdrawn_proposals_carry_no_private_value(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    a = athlete(admin_client, "Відхиленко", club(admin_client, "Дім", [seed.coach.id]))
    assert set_level(admin_client, seed, "athlete.restriction", "propose") == 204
    url = f"/api/v1/athletes/{a}/restrictions"
    body = {"title": "SECRET-REJECTED", "note": "SECRET-RJ-NOTE", "level": "limited"}
    r = coach_client.post(url, json=body)
    assert r.status_code == 202, r.text
    first = r.json()["change_id"]
    r = admin_client.post(f"/api/v1/changes/{first}/reject", json={"note": ""})
    assert r.status_code == 200, r.text
    r = coach_client.post(url, json={**body, "title": "SECRET-WITHDRAWN"})
    assert r.status_code == 202, r.text
    second = r.json()["change_id"]
    assert coach_client.post(f"/api/v1/changes/{second}/withdraw").status_code == 200

    rows = _rows(db, "restriction")
    assert {r.action for r in rows} >= {"propose", "reject", "withdraw"}
    stored = _text(rows)
    for secret in ("SECRET-REJECTED", "SECRET-RJ-NOTE", "SECRET-WITHDRAWN"):
        assert secret not in stored
    for action in ("propose", "reject", "withdraw"):
        for changes in _by_action(rows, action):
            assert changes["_private"] == ["note", "title"]
            assert changes["level"] == [None, "limited"]  # not private: kept


def test_the_log_stays_closed_to_an_anonymous_visitor_and_a_coach(
    client: TestClient, coach_client: TestClient
) -> None:
    assert client.get("/api/v1/admin/audit").status_code == 401
    assert client.get("/admin/audit", follow_redirects=False).status_code in (302, 303, 401)
    assert coach_client.get("/api/v1/admin/audit").status_code == 403


# ---- after QA: the "redact" entry of core_0011 ------------------------------------------


def _plant_redact(db: Session, club_id: str, rows: int, fields: list[str]) -> str:
    """A "redact" entry as migration core_0011 writes it into a club's own log."""
    row_id = new_id()
    db.execute(
        insert(AuditLog.__table__).values(
            id=row_id,
            club_id=club_id,
            actor_id=None,
            actor_name=None,
            action="redact",
            entity_type="audit_log",
            entity_id=None,
            changes={"rows": rows, "fields": fields},
            summary=None,
            ip=None,
            created_at=utcnow() + timedelta(minutes=1),
        )
    )
    db.commit()
    return row_id


def test_redact_entry_lists_its_fields_as_one_text_and_stays_in_its_club(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    own = _plant_redact(db, seed.club.id, 7, ["athlete.notes", "restriction.title"])
    other = Club(name="Other Club", slug="other-club-redact")
    db.add(other)
    db.commit()
    foreign = _plant_redact(db, other.id, 999, ["medical_certificate.note"])

    entries = admin_client.get("/api/v1/admin/audit").json()
    ids = {e["id"] for e in entries}
    assert own in ids and foreign not in ids
    shown = next(e for e in entries if e["id"] == own)["changes"]
    # Two fields are not a [before, after] pair.
    assert shown == {"rows": 7, "fields": "athlete.notes, restriction.title"}

    html = admin_client.get("/admin/audit").text
    assert "athlete.notes, restriction.title" in html
    # The two fields of the entry are named in words, not as "rows" / "fields".
    assert "Записів очищено" in html and "Поля без значень" in html
    # The count is looked for in its cell: a bare "999" also turns up in the version
    # stamps of the static files (their mtime, the time of the checkout).
    assert '<td class="diff-new"><span class="break-words">7</span></td>' in html
    assert "medical_certificate.note" not in html
    assert '<td class="diff-new"><span class="break-words">999</span></td>' not in html

    # The stored entry keeps the list.
    db.expire_all()
    assert db.get(AuditLog, own).changes["fields"] == [  # type: ignore[union-attr]
        "athlete.notes",
        "restriction.title",
    ]
