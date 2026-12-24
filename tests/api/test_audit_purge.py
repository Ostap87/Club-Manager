"""A removal for good leaves no copy of the record in the change log: the entry keeps
which record it was (its title: the person's name), the names of the fields that were
filled, and no value. For every kind, also for an entry an older version stored whole."""

from __future__ import annotations

import json
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.core.audit.labels import record_title
from app.core.audit.privacy import visible_changes
from app.core.db import utcnow
from app.core.ids import new_id
from app.core.models import AuditLog, ModuleSetting, PermissionGrant
from app.modules.athletes.models import Athlete
from app.modules.dashboard.widgets import recent_changes
from tests.api.conftest_b import athlete
from tests.api.test_competitions import _tournament
from tests.conftest import Seed

SECRETS = ("вул. Тестова", "I-БК 123456", "+380501112233", "1995-05-05", "05.05.1995")
HIDDEN = "приховано"


def _purged(db: Session, entity_type: str, entity_id: str) -> AuditLog:
    db.expire_all()
    return db.scalars(
        select(AuditLog).where(
            AuditLog.action == "purge",
            AuditLog.entity_type == entity_type,
            AuditLog.entity_id == entity_id,
        )
    ).one()


def _card(admin_client: TestClient, db: Session) -> str:
    athlete_id = athlete(admin_client, "Стертий", None)
    a = db.get(Athlete, athlete_id)
    assert a is not None
    a.address = "м. Київ, вул. Тестова, 1"
    a.birth_cert_number = "I-БК 123456"
    a.phone = "+380501112233"
    db.commit()
    return athlete_id


def test_the_entry_of_a_removed_card_holds_names_and_no_values(
    admin_client: TestClient, db: Session
) -> None:
    athlete_id = _card(admin_client, db)
    assert admin_client.delete(f"/api/v1/athletes/{athlete_id}").status_code == 204
    assert admin_client.delete(f"/api/v1/admin/trash/athlete/{athlete_id}").status_code == 204
    db.expire_all()
    assert db.get(Athlete, athlete_id) is None

    row = _purged(db, "athlete", athlete_id)
    changes = row.changes or {}
    stored = json.dumps(changes, ensure_ascii=False)
    assert not any(s in stored for s in SECRETS)
    assert changes["_title"] == "Стертий Тест"
    assert {
        "last_name",
        "first_name",
        "birth_date",
        "address",
        "birth_cert_number",
        "phone",
    } <= set(changes["_private"])
    # Only the fields that were filled, and nothing that is not a field of the form.
    assert "sport_passport_number" not in changes["_private"]
    assert not {"id", "club_id", "deleted_at"} & set(changes["_private"])
    assert set(changes) <= {"_title", "_private", "_files"}
    assert row.important is True


def test_the_log_still_says_who_was_removed(admin_client: TestClient, db: Session) -> None:
    athlete_id = _card(admin_client, db)
    assert admin_client.delete(f"/api/v1/athletes/{athlete_id}").status_code == 204
    assert admin_client.delete(f"/api/v1/admin/trash/athlete/{athlete_id}").status_code == 204

    entries = admin_client.get(
        "/api/v1/admin/audit", params={"entity_type": "athlete", "action": "purge"}
    ).json()
    entry = next(e for e in entries if e["entity_id"] == athlete_id)
    assert entry["title"] == "Стертий Тест"
    assert not any(s in json.dumps(entry, ensure_ascii=False) for s in SECRETS)
    assert entry["changes"]["address"] == [HIDDEN, None]
    html = admin_client.get("/admin/audit", params={"action": "purge"}).text
    assert "Стертий Тест" in html and "data-audit-private" in html
    assert not any(s in html for s in SECRETS)


def test_the_title_does_not_need_the_older_entries(db: Session, seed: Seed) -> None:
    """The entries of the record's life go after their term; the removal's stays longer
    and still names the record."""
    gone = new_id()
    db.execute(
        insert(AuditLog.__table__).values(
            id=new_id(),
            club_id=seed.club.id,
            action="purge",
            entity_type="athlete",
            entity_id=gone,
            changes={"_title": "Давній Петро", "_private": ["first_name", "last_name"]},
            important=True,
            created_at=utcnow(),
        )
    )
    db.commit()
    assert record_title(db, "athlete", gone) == "Давній Петро"


def test_every_kind_of_record_goes_the_same_way(admin_client: TestClient, db: Session) -> None:
    t = _tournament(admin_client, name="Кубок Таємний", location="Таємне місто")
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
    assert admin_client.delete(f"/api/v1/admin/trash/tournament/{t['id']}").status_code == 204
    changes = _purged(db, "tournament", t["id"]).changes or {}
    assert "Кубок Таємний" in changes["_title"]
    assert {"name", "location", "starts_on"} <= set(changes["_private"])
    assert "Таємне місто" not in json.dumps(changes, ensure_ascii=False)
    assert set(changes) <= {"_title", "_private", "_files"}


def test_an_entry_stored_whole_by_an_older_version_is_not_shown(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    gone = new_id()
    old = {
        "last_name": ["Колишній", None],
        "first_name": ["Іван", None],
        "address": ["м. Київ, вул. Тестова, 1", None],
        "phone": ["+380501112233", None],
        "sport_passport_number": [None, None],
        "photo_key": ["athletes/x/photo.jpg", None],
    }
    row_id = new_id()
    db.execute(
        insert(AuditLog.__table__).values(
            id=row_id,
            club_id=seed.club.id,
            actor_name="Old Admin",
            action="purge",
            entity_type="athlete",
            entity_id=gone,
            changes=old,
            important=True,
            created_at=utcnow() + timedelta(minutes=1),
        )
    )
    db.commit()
    entries = admin_client.get("/api/v1/admin/audit", params={"action": "purge"}).json()
    entry = next(e for e in entries if e["id"] == row_id)
    assert entry["title"] == "Колишній Іван"  # the name stays, as the decision says
    assert entry["changes"]["address"] == [HIDDEN, None]
    assert entry["changes"]["last_name"] == [HIDDEN, None]
    assert "sport_passport_number" not in entry["changes"]
    blob = json.dumps(entry["changes"], ensure_ascii=False)
    assert "Тестова" not in blob and "380501112233" not in blob and "photo.jpg" not in blob
    html = admin_client.get("/admin/audit", params={"action": "purge"}).text
    assert "Тестова" not in html and "380501112233" not in html
    # The home block reads the same way.
    from app.core.context import Actor, ClubContext
    from app.core.models import Role

    admin = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN)
    block = recent_changes(db, ClubContext(seed.club.id, admin))
    assert "Тестова" not in json.dumps([r.changes for r in block["rows"]], ensure_ascii=False)
    # Masked when read: the stored row is as it was (the log is append-only).
    db.expire_all()
    assert db.get(AuditLog, row_id).changes == old  # type: ignore[union-attr]


def test_what_the_job_removed_in_numbers_is_not_a_record(db: Session, seed: Seed) -> None:
    """The entries of the retention jobs are «purge» too; their numbers are no card."""
    from app.core.audit.privacy import visible_changes

    changes = {"removed": [None, 12], "removed_until": [None, "2026-01-01"]}
    assert visible_changes("audit_log", changes, str, "purge") == changes


def test_a_right_or_a_setting_that_goes_still_says_what_it_was(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Back to the default deletes the row; the log must say which right or setting it was."""
    for right in (
        PermissionGrant(
            club_id=seed.club.id, user_id=seed.coach.id, resource="medical", level="write"
        ),
        ModuleSetting(club_id=seed.club.id, module="shop", role="*", enabled=False),
    ):
        db.add(right)
        db.commit()
        db.delete(right)
        db.commit()
    rows = {
        r.entity_type: visible_changes(r.entity_type, r.changes, str, r.action) or {}
        for r in db.scalars(select(AuditLog).where(AuditLog.action == "purge"))
    }
    assert rows["permission_grant"]["resource"] == ["medical", None]
    assert rows["permission_grant"]["level"] == ["write", None]
    assert rows["module_setting"]["module"] == ["shop", None]
    assert rows["module_setting"]["enabled"] == [False, None]
