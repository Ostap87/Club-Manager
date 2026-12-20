"""The «Журнал змін» page (settings specification 4.5, 2.8): the super-administrator's
alone, page, API and export alike, with the same neutral refusal for everyone else;
filters by group of actions, section and kind of author; values in words; the home
block «Остання резервна копія» offered to the super-administrator only."""

from __future__ import annotations

import re
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.models import PermissionGrant, Role
from tests.api.conftest_b import athlete, club
from tests.api.test_admin_rights import _signed_in, _staff
from tests.api.test_audit_superadmin import AUDIT, CLOSED, _plant
from tests.conftest import Seed, add_user

NEUTRAL = "Ця сторінка вам недоступна."
HINTS = re.compile(r"головн\w* адміністратор|суперадмін|власник\w* програми", re.I)


def _refused_neutrally(c: TestClient) -> None:
    for path in CLOSED:
        r = c.get(path)
        assert r.status_code == 403, (path, r.text)
        if path == AUDIT:
            assert r.json()["message"] == "admin.head_only.denied"
        else:
            assert NEUTRAL in r.text
        assert not HINTS.search(r.text), path


def _ids(c: TestClient, **params: Any) -> set[str | None]:
    r = c.get(AUDIT, params=params)
    assert r.status_code == 200, r.text
    return {row["id"] for row in r.json()}


def test_only_the_superadministrator_opens_the_log(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    athlete(admin_client, "Журнал", club(admin_client, "Ж"))
    for path in CLOSED:
        assert admin_client.get(path).status_code == 200, path
    _staff(admin_client, db, "deputy", "admin")
    _refused_neutrally(_signed_in(app, "deputy"))
    _refused_neutrally(coach_client)


def test_filters_by_group_section_and_kind_of_author(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    who = athlete(admin_client, "Фільтр", club(admin_client, "Ф"))
    made = {
        row["id"]
        for row in admin_client.get(AUDIT, params={"entity_id": who}).json()
        if row["action"] == "create"
    }
    assert made
    robot = _plant(db, seed.club.id, "athlete", who, {"note": ["a", "b"]})
    pupil = add_user(db, seed.club, "pupil", "x-Password-1", Role.ATHLETE)
    by_pupil = _plant(db, seed.club.id, "athlete", who, {"note": ["b", "c"]}, actor_id=pupil.id)

    assert made <= _ids(admin_client, action="g:data", entity_id=who)
    assert not _ids(admin_client, action="g:security", entity_id=who)
    assert made <= _ids(admin_client, section="athletes", entity_id=who)
    assert not _ids(admin_client, section="core", entity_id=who)
    # The «Розділ» select sends a whole section as ``entity_type=section:<module>``.
    assert made <= _ids(admin_client, entity_type="section:athletes", entity_id=who)
    assert _ids(admin_client, actor="system", entity_id=who) == {robot}
    assert _ids(admin_client, actor="cabinet", entity_id=who) == {by_pupil}
    assert made <= _ids(admin_client, actor=seed.admin.id, entity_id=who)

    export = admin_client.get("/admin/audit/export", params={"actor": "system"})
    assert export.status_code == 200 and "text/csv" in export.headers["content-type"]


def test_dates_the_wrong_way_round_are_named_and_left_out(admin_client: TestClient) -> None:
    html = admin_client.get(
        "/admin/audit", params={"date_from": "2026-05-10", "date_to": "2026-05-01"}
    ).text
    assert "Дата «по» не може бути раніше дати «з»." in html


def test_values_are_shown_in_words(admin_client: TestClient) -> None:
    who = athlete(admin_client, "Було", club(admin_client, "В"))
    r = admin_client.patch(f"/api/v1/athletes/{who}", json={"last_name": "Стало"})
    assert r.status_code == 200, r.text
    rows = admin_client.get(AUDIT, params={"entity_id": who, "action": "update"}).json()
    assert rows and rows[0]["action_label"] and rows[0]["entity_label"] == "Спортсмен"
    assert "Прізвище" in rows[0]["summary_text"]
    html = admin_client.get(
        "/admin/audit", params={"entity_type": "athlete", "entity_id": who}
    ).text
    assert ">Прізвище</th>" in html
    assert '<td class="diff-old"><span class="break-words">Було</span></td>' in html
    assert '<td class="diff-new"><span class="break-words">Стало</span></td>' in html
    # The record's code only among the details' facts, never in the rows themselves.
    assert html.count(f">{who}<") == html.count(f'font-mono text-xs">{who}</dd>') >= 1


def test_an_old_grant_of_the_removed_right_opens_and_shows_nothing(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    deputy = _staff(admin_client, db, "deputy", "admin")
    db.add(
        PermissionGrant(club_id=seed.club.id, user_id=deputy, resource="admin.audit", level="read")
    )
    db.commit()
    _refused_neutrally(_signed_in(app, "deputy"))
    for path in ("/api/v1/admin/admin-rights", "/admin/admin-rights", f"/admin/users/{deputy}"):
        r = admin_client.get(path)
        assert r.status_code == 200, (path, r.text)
        assert "admin.audit" not in r.text, path


def test_the_backup_block_is_offered_to_the_superadministrator_only(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    label = "Остання резервна копія"
    assert 'value="last_backup"' in admin_client.get("/dashboard/customize").text
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    page = deputy.get("/dashboard/customize").text
    assert 'value="last_backup"' not in page and label not in page
