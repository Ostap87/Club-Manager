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

from app.core.context import ClubContext
from app.core.models import PermissionGrant, Role
from app.modules.dashboard.widgets import recent_changes
from tests.api.conftest_b import athlete, club
from tests.api.test_admin_rights import _signed_in, _staff
from tests.api.test_audit_superadmin import AUDIT, CLOSED, _actor, _plant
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


def test_dates_the_wrong_way_round_mean_the_days_between(admin_client: TestClient) -> None:
    html = admin_client.get(
        "/admin/audit", params={"date_from": "2026-05-10", "date_to": "2026-05-01"}
    ).text
    assert 'name="date_from" value="2026-05-01"' in html
    assert 'name="date_to" value="2026-05-10"' in html


def test_the_filters_of_the_page_are_the_shared_bar(admin_client: TestClient, seed: Seed) -> None:
    who = athlete(admin_client, "Журнальна", club(admin_client, "В"))
    asked = f"action=g:data&entity_type=section:athletes&actor={seed.admin.id}"
    html = admin_client.get(f"/admin/audit?{asked}").text
    assert '<optgroup label="Дані">' in html and '<optgroup label="Спортсмени' in html
    for chosen in ("g:data", "section:athletes", seed.admin.id):
        assert f'<option value="{chosen}" selected>' in html, chosen
    # Each chosen value has a chip whose link leaves the others.
    chips = re.findall(r'href="([^"]+)" data-filter-remove', html)
    assert len(chips) == 3 and all(c.count("=") == 2 for c in chips), chips
    assert "Вид дії: Дані" in html and "Розділ: Спортсмени" in html
    # The history of one record: named by its name; «Скинути все» leads to the whole log.
    html = admin_client.get(f"/admin/audit?entity_type=athlete&entity_id={who}").text
    assert "Журнальна" in html and html.count("data-filter-remove") == 1
    asked = f"/admin/audit?record=athlete:{who}"
    same = admin_client.get(asked).text
    assert same.count("data-audit-row") == html.count("data-audit-row") >= 1
    assert f"/admin/audit/export?entity_type=athlete&amp;entity_id={who}" in same
    # A section chosen after it takes its place.
    other = admin_client.get(f"{asked}&entity_type=section:core").text
    assert "Розділ: Користувачі й доступ" in other and other.count("data-filter-remove") == 1
    assert 'href="/admin/audit" data-filter-reset' in html
    # A value the log has nothing of filters all the same and can be taken away.
    html = admin_client.get("/admin/audit?action=never_done").text
    assert 'data-audit-empty="filters"' in html and "data-filter-remove" in html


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


def test_explicit_entries_are_shown_in_words(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Entries written with their own keys (a logo, a mailbox, the released appointees)
    name them in words on the page, in the API's summary and in the export."""
    club_id = seed.club.id
    logo = _plant(
        db, club_id, "club.logo", club_id, {"logo": [None, "a1b2c3d4e5f6"], "plate": [None, "dark"]}
    )
    sent = _plant(db, club_id, "mailbox", "mb1", {"recipients": 2, "size": 1536, "attachments": 1})
    edited = _plant(db, club_id, "mailbox", "mb1", {"fields": ["imap_port", "password"]})
    released = _plant(
        db, club_id, "user", seed.admin.id, {"appointees": [seed.admin.id]}, action="update"
    )
    rows = {r["id"]: r for r in admin_client.get(AUDIT).json()}
    assert rows[logo]["entity_label"] == "Логотип клубу"
    assert rows[logo]["summary_text"] == "Змінено: Зображення, Тло під логотипом"
    assert "Скільки одержувачів" in rows[sent]["summary_text"]
    assert rows[edited]["summary_text"] == "Змінено: Змінені налаштування"
    assert "Кого ця людина призначила" in rows[released]["summary_text"]

    html = admin_client.get("/admin/audit").text
    for words in (
        ">Тло під логотипом</th>",
        "Темне",
        "Власний логотип",
        ">Розмір листа</th>",
        "1,5 КБ",
        "Порт IMAP, Пароль додатка від пошти",
        f">{seed.admin.display_name}<",
    ):
        assert words in html, words
    for raw in (">plate<", ">logo<", ">size<", "imap_port", ">appointees<", "a1b2c3d4e5f6"):
        assert raw not in html, raw

    csv = admin_client.get("/admin/audit/export").content.decode("utf-8-sig")
    assert "Зображення, Тло під логотипом" in csv
    assert "plate" not in csv and "recipients" not in csv

    # The home block «Останні зміни» names it the same way.
    block = recent_changes(db, ClubContext(club_id, _actor(db, seed, seed.admin.id)))
    assert block["entity_labels"]["club.logo"] == "Логотип клубу"


def test_numbers_and_days_out_of_range_are_left_out(admin_client: TestClient) -> None:
    """A page past any end and days no calendar of the log holds: no error, the filter
    leaves them out."""
    huge = str(10**23)
    r = admin_client.get("/admin/audit", params={"p": huge})
    assert r.status_code == 200, r.text
    r = admin_client.get(AUDIT, params={"page": huge})
    assert r.status_code == 200 and r.json() == [], r.text
    for dates in ({"date_from": "0001-01-01"}, {"date_to": "9999-12-31"}):
        for path in CLOSED:
            r = admin_client.get(path, params=dates)
            assert r.status_code == 200, (path, dates, r.text)
    html = admin_client.get("/admin/audit").text
    assert 'min="2000-01-01" max="2999-12-31"' in html
    # The page says the day was left out rather than quietly showing the whole log.
    html = admin_client.get("/admin/audit", params={"date_to": "1999-12-31"}).text
    assert "Дата має бути між 01.01.2000 і 31.12.2999." in html
    html = admin_client.get("/admin/audit", params={"date_from": "2026-01-01"}).text
    assert "Дата має бути між" not in html
