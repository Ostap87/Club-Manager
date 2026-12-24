"""Private trainings (A2): the write-off from a membership, who sees what, the screens,
the cabinet, the change log and the deleted records."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.context import Actor, ClubContext
from app.core.db import Base
from app.core.models import AuditLog, Role, User
from app.modules.private_training.models import PrivateTraining, PrivateTrainingAthlete
from app.modules.private_training.service import coach_trainings, home_today
from tests.api.conftest_b import athlete, club, disable_module, nav_hrefs, set_level
from tests.api.test_portal import _athlete as portal_athlete
from tests.api.test_portal import _born, _invite, _join
from tests.conftest import (
    ADMIN_PASSWORD,
    Seed,
    add_user,
    club_day,
    make_settings,
    page_csrf,
    web_login,
)

API = "/api/v1/private-trainings"
WEB = "/private-trainings"
MEMBERSHIPS = "/api/v1/membership"
TODAY = club_day()


def _plan(
    client: TestClient, sessions: int | None = 8, private: bool = True, name: str = "8 тренувань"
) -> str:
    body: dict[str, Any] = {
        "name": name,
        "price": "900",
        "duration_months": 1,
        "counts_private": private,
    }
    if sessions is not None:
        body["sessions_count"] = sessions
    r = client.post(f"{MEMBERSHIPS}/plans", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["counts_private"] is private
    return str(r.json()["id"])


def _membership(client: TestClient, athlete_id: str, plan: str) -> str:
    r = client.post(
        MEMBERSHIPS,
        json={
            "athlete_id": athlete_id,
            "plan_id": plan,
            "start_date": (TODAY - timedelta(days=20)).isoformat(),
            "end_date": (TODAY + timedelta(days=20)).isoformat(),
        },
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _used(client: TestClient, membership_id: str) -> int:
    r = client.get(f"{MEMBERSHIPS}/{membership_id}")
    assert r.status_code == 200, r.text
    return int(r.json()["sessions_used"])


def _train(
    client: TestClient, athletes: list[str], back: int = 0, expect: int = 201, **extra: Any
) -> dict[str, Any]:
    body = {
        "athlete_ids": athletes,
        "held_on": (TODAY - timedelta(days=back)).isoformat(),
        "starts_at": "18:00",
        **extra,
    }
    r = client.post(API, json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _patch(client: TestClient, tid: str, expect: int = 200, **body: Any) -> dict[str, Any]:
    r = client.patch(f"{API}/{tid}", json=body)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _state(training: dict[str, Any], athlete_id: str) -> Any:
    return next(p["charge"] for p in training["participants"] if p["athlete_id"] == athlete_id)


@pytest.fixture
def coached(admin_client: TestClient, seed: Seed) -> str:
    """A member club of the test's coach."""
    return club(admin_client, "Північ", [seed.coach.id])


# ---- the write-off ---------------------------------------------------------------------


def test_held_writes_one_training_off_and_cancelled_none(
    admin_client: TestClient, coached: str
) -> None:
    a = athlete(admin_client, "Приватний", coached)
    m = _membership(admin_client, a, _plan(admin_client))
    t = _train(admin_client, [a])
    assert t["status"] == "planned" and t["duration_min"] == 60 and t["ends_at"] == "19:00"
    assert _used(admin_client, m) == 0  # planned: nothing yet
    held = _patch(admin_client, t["id"], status="held")
    assert _state(held, a) == "charged"
    assert held["participants"][0]["sessions_left"] == 7
    assert _used(admin_client, m) == 1
    _patch(admin_client, t["id"], status="held")  # twice is once
    assert _used(admin_client, m) == 1
    assert _state(_patch(admin_client, t["id"], status="cancelled"), a) == "cancelled"
    assert _used(admin_client, m) == 0
    _patch(admin_client, t["id"], status="held")
    _patch(admin_client, t["id"], status="planned")  # going back returns it
    assert _used(admin_client, m) == 0


def test_only_a_plan_that_counts_private_trainings_is_charged(
    admin_client: TestClient, coached: str
) -> None:
    a = athlete(admin_client, "Груповий", coached)
    plan = _plan(admin_client, private=False)
    m = _membership(admin_client, a, plan)
    t = _train(admin_client, [a], status="held")
    assert _state(t, a) == "not_counted" and _used(admin_client, m) == 0
    # The setting is asked every time: it counts for a membership already issued.
    body = {"name": "8 тренувань", "price": "900", "duration_months": 1, "sessions_count": 8}
    for change in ({"counts_private": True}, {"price": "950"}):  # the second leaves it alone
        r = admin_client.patch(f"{MEMBERSHIPS}/plans/{plan}", json={**body, **change})
        assert r.status_code == 200, r.text
        assert r.json()["counts_private"] is True and _used(admin_client, m) == 1
    r = admin_client.patch(f"{MEMBERSHIPS}/plans/{plan}", json={**body, "counts_private": False})
    assert r.status_code == 200 and _used(admin_client, m) == 0


def test_every_athlete_pays_from_the_own_membership_and_the_one_without_is_shown(
    admin_client: TestClient, coached: str
) -> None:
    a, b, c, d = (athlete(admin_client, n, coached) for n in ("Перший", "Другий", "Без", "Строк"))
    plan = _plan(admin_client)
    ma, mb = _membership(admin_client, a, plan), _membership(admin_client, b, plan)
    _membership(admin_client, d, _plan(admin_client, None, name="Місячний"))
    t = _train(admin_client, [a, b, c, d], status="held")
    assert [_state(t, x) for x in (a, b, c, d)] == ["charged", "charged", "none", "by_time"]
    assert (_used(admin_client, ma), _used(admin_client, mb)) == (1, 1)
    page = admin_client.get(f"{WEB}/{t['id']}").text
    assert 'data-charge="none"' in page and "немає чинного абонемента" in page
    # Taken off the training, the athlete gets the training back.
    t = _patch(admin_client, t["id"], athlete_ids=[a, c, d])
    assert _used(admin_client, mb) == 0 and len(t["participants"]) == 3
    _patch(admin_client, t["id"], athlete_ids=[a, b])
    assert _used(admin_client, mb) == 1


def test_a_used_up_membership_goes_over_the_limit(admin_client: TestClient, coached: str) -> None:
    a = athlete(admin_client, "Понад", coached)
    m = _membership(admin_client, a, _plan(admin_client, 1))
    _train(admin_client, [a], back=1, status="held")
    ahead = _train(admin_client, [a])
    assert _state(ahead, a) == "over"  # told before it is held
    assert _state(_patch(admin_client, ahead["id"], status="held"), a) == "over"
    body = admin_client.get(f"{MEMBERSHIPS}/{m}").json()
    assert (body["sessions_used"], body["sessions_over"]) == (1, 1)


def test_counts_without_attendance_and_not_while_the_module_is_off(
    admin_client: TestClient, coached: str
) -> None:
    a, b = athlete(admin_client, "Лічений", coached), athlete(admin_client, "Нелічений", coached)
    ma = _membership(admin_client, a, _plan(admin_client))
    mb = _membership(admin_client, b, _plan(admin_client, private=False, name="Групові"))
    _train(admin_client, [a, b], status="held")
    disable_module(admin_client, "attendance")
    assert _used(admin_client, ma) == 1
    assert admin_client.get(f"{MEMBERSHIPS}/{mb}").json()["sessions_used"] is None
    disable_module(admin_client, "private_training")
    assert admin_client.get(f"{MEMBERSHIPS}/{ma}").json()["sessions_used"] is None


def test_deleting_returns_the_training_and_restoring_takes_it_again(
    admin_client: TestClient, coached: str, db: Session
) -> None:
    a = athlete(admin_client, "Видалений", coached)
    m = _membership(admin_client, a, _plan(admin_client))
    t = _train(admin_client, [a], status="held")
    assert admin_client.delete(f"{API}/{t['id']}").status_code == 204
    assert _used(admin_client, m) == 0
    assert admin_client.get(f"{API}/{t['id']}").status_code == 404
    assert db.get(PrivateTraining, t["id"]) is not None  # soft
    r = admin_client.post(
        f"/admin/trash/private_training/{t['id']}/restore",
        data={"csrf_token": admin_client.headers["X-CSRF-Token"]},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert _used(admin_client, m) == 1


def test_a_planned_training_is_told_after_the_planned_ones_before_it(
    admin_client: TestClient, coached: str
) -> None:
    a = athlete(admin_client, "Черговий", coached)
    _membership(admin_client, a, _plan(admin_client, 1))
    second = _train(admin_client, [a], starts_at="09:00")
    first = _train(admin_client, [a], starts_at="08:00")
    states = {t["id"]: _state(t, a) for t in admin_client.get(API).json()}
    assert states == {first["id"]: "charged", second["id"]: "over"}


def test_a_frozen_membership_is_named(admin_client: TestClient, coached: str) -> None:
    a = athlete(admin_client, "Заморожений", coached)
    m = _membership(admin_client, a, _plan(admin_client))
    r = admin_client.post(
        f"{MEMBERSHIPS}/{m}/freezes",
        json={"start_date": (TODAY - timedelta(days=2)).isoformat()},
    )
    assert r.status_code == 201, r.text
    t = _train(admin_client, [a], status="held")
    assert _state(t, a) == "frozen" and _used(admin_client, m) == 0
    assert "заморожено" in admin_client.get(f"{WEB}/{t['id']}").text


# ---- what is refused -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"held_on": "1900-01-01"}, "held_on"),
        ({"starts_at": "25:00"}, "starts_at"),
        ({"duration_min": 4}, "duration_min"),
        ({"duration_min": 601}, "duration_min"),
        ({"athlete_ids": []}, "athlete_ids"),
        ({"athlete_ids": ["nobody"]}, "athlete_ids"),
        ({"discipline_id": "nothing"}, "discipline_id"),
        ({"coach_user_id": "nobody"}, "coach_user_id"),
        ({"held_on": (TODAY + timedelta(days=1)).isoformat(), "status": "held"}, "status"),
    ],
)
def test_wrong_values_are_refused_by_field(
    admin_client: TestClient, coached: str, body: dict[str, Any], field: str
) -> None:
    a = athlete(admin_client, "Хибний", coached)
    answer = _train(admin_client, body.pop("athlete_ids", [a]), expect=422, **body)
    assert field in answer["errors"]
    assert admin_client.get(API).json() == []


def test_a_held_training_cannot_move_to_a_day_ahead(admin_client: TestClient, coached: str) -> None:
    a = athlete(admin_client, "Майбутній", coached)
    t = _train(admin_client, [a], status="held")
    tomorrow = (TODAY + timedelta(days=1)).isoformat()
    assert "held_on" in _patch(admin_client, t["id"], 422, held_on=tomorrow)["errors"]
    # Null is "leave it", not the default of a new training.
    _patch(admin_client, t["id"], duration_min=90)
    kept = _patch(admin_client, t["id"], status=None, duration_min=None)
    assert (kept["status"], kept["duration_min"]) == ("held", 90)


def test_the_same_training_is_not_entered_twice(admin_client: TestClient, coached: str) -> None:
    a, b = athlete(admin_client, "Двічі", coached), athlete(admin_client, "Інший", coached)
    first = _train(admin_client, [a])
    assert "starts_at" in _train(admin_client, [a, b], expect=422)["errors"]
    _train(admin_client, [b])  # another athlete at the same hour is another training
    _patch(admin_client, first["id"], place="Зал 1", starts_at="18:00")  # itself is no copy
    _patch(admin_client, first["id"], status="cancelled")
    copy = _train(admin_client, [a])
    assert "starts_at" in _patch(admin_client, first["id"], 422, status="planned")["errors"]
    # A deleted one does not come back next to its copy either.
    admin_client.delete(f"{API}/{copy['id']}")
    _patch(admin_client, first["id"], status="planned")
    admin_client.post(
        f"/admin/trash/private_training/{copy['id']}/restore",
        data={"csrf_token": admin_client.headers["X-CSRF-Token"]},
    )
    assert admin_client.get(f"{API}/{copy['id']}").status_code == 404


def test_an_old_form_does_not_take_held_back(
    admin_client: TestClient, seed: Seed, coached: str
) -> None:
    a = athlete(admin_client, "Застарілий", coached)
    t = _train(admin_client, [a])
    assert 'name="status"' not in admin_client.get(f"{WEB}/{t['id']}/edit").text
    _patch(admin_client, t["id"], status="held")
    data = {
        "csrf_token": admin_client.headers["X-CSRF-Token"],
        "athlete_id": a,
        "held_on": TODAY.isoformat(),
        "starts_at": "18:00",
        "status": "planned",
        "coach_user_id": seed.admin.id,
        "note": "а\r\n" * 999,
    }
    r = admin_client.post(f"{WEB}/{t['id']}/edit", data=data, follow_redirects=False)
    assert r.status_code == 303
    assert admin_client.get(f"{API}/{t['id']}").json()["status"] == "held"
    r = admin_client.post(f"{WEB}/new", data={**data, "coach_user_id": "", "starts_at": "10:00"})
    assert r.status_code == 422 and 'id="coach_user_id-error"' in r.text


def test_a_deleted_athlete_is_told_as_deleted(admin_client: TestClient, coached: str) -> None:
    a, b = athlete(admin_client, "Лишився", coached), athlete(admin_client, "Зник", coached)
    t = _train(admin_client, [a, b])
    assert admin_client.delete(f"/api/v1/athletes/{b}").status_code == 204
    got = admin_client.get(f"{API}/{t['id']}").json()
    assert (got["hidden_participants"], got["deleted_participants"]) == (0, 1)
    page = admin_client.get(f"{WEB}/{t['id']}").text
    assert "запис якого видалено" in page and "якого ви не бачите" not in page
    assert "data-private-deleted" in admin_client.get(f"{WEB}/{t['id']}/edit").text


# ---- rights ----------------------------------------------------------------------------


def test_a_coach_sees_and_changes_only_the_own_trainings(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, coached: str
) -> None:
    a = athlete(admin_client, "Спільний", coached)
    other = _train(admin_client, [a], note="Чужа нотатка")  # the administrator's own
    # Without the right: nothing at all.
    for path in (API, f"{API}/{other['id']}", WEB, f"{WEB}/{other['id']}", f"{WEB}/new"):
        assert coach_client.get(path).status_code == 403, path
    assert WEB not in nav_hrefs(coach_client)
    # With the full right: only the own ones.
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "private_training", "write")
    assert WEB in nav_hrefs(coach_client)
    assert coach_client.get(API).json() == []
    assert coach_client.get(f"{API}?coach_user_id={seed.admin.id}").json() == []
    assert coach_client.get(f"{API}/{other['id']}").status_code == 404
    _patch(coach_client, other["id"], 404, status="held")
    csrf = {"csrf_token": coach_client.headers["X-CSRF-Token"]}
    for path in (f"{WEB}/{other['id']}", f"{WEB}/{other['id']}/edit"):
        assert coach_client.get(path).status_code == 404
    r = coach_client.post(f"{WEB}/{other['id']}/status", data={**csrf, "status": "held"})
    assert r.status_code == 404
    profile = coach_client.get(f"/athletes/{a}").text
    assert other["id"] not in profile and "Чужа нотатка" not in profile
    own = _train(coach_client, [a])
    assert own["coach_user_id"] == seed.coach.id
    assert [t["id"] for t in coach_client.get(API).json()] == [own["id"]]
    assert len(admin_client.get(API).json()) == 2
    # Nobody but an administrator gives a training to another coach or deletes one.
    refused = _patch(coach_client, own["id"], 422, coach_user_id=seed.admin.id)
    assert "coach_user_id" in refused["errors"]
    assert coach_client.delete(f"{API}/{own['id']}").status_code == 403
    r = coach_client.post(f"{WEB}/{own['id']}/delete", data=csrf)
    assert r.status_code == 403
    assert f"{WEB}/{own['id']}/delete" not in coach_client.get(f"{WEB}/{own['id']}").text


def test_reading_does_not_let_a_coach_write(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, coached: str
) -> None:
    a = athlete(admin_client, "Читаний", coached)
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "private_training", "read")
    t = _train(admin_client, [a], coach_user_id=seed.coach.id)
    assert [x["id"] for x in coach_client.get(API).json()] == [t["id"]]
    _train(coach_client, [a], expect=403)
    _patch(coach_client, t["id"], 403, status="held")
    csrf = {"csrf_token": coach_client.headers["X-CSRF-Token"]}
    for path in ("new", f"{t['id']}/edit", f"{t['id']}/status"):
        assert coach_client.post(f"{WEB}/{path}", data=csrf).status_code == 403, path
    page = coach_client.get(f"{WEB}/{t['id']}").text
    assert "data-private-marks" not in page and "data-private-edit" not in page
    assert "data-private-add" not in coach_client.get(WEB).text


def test_an_athlete_of_another_club_is_neither_offered_nor_named(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, coached: str
) -> None:
    mine = athlete(admin_client, "Видимий", coached)
    foreign = athlete(admin_client, "Невидимий", club(admin_client, "Південь"))
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "private_training", "write")
    assert "Невидимий" not in coach_client.get(f"{WEB}/new").text
    assert "athlete_ids" in _train(coach_client, [foreign], expect=422)["errors"]
    t = _train(admin_client, [mine, foreign], coach_user_id=seed.coach.id)
    seen = coach_client.get(f"{API}/{t['id']}").json()
    assert [p["athlete_id"] for p in seen["participants"]] == [mine]
    assert seen["hidden_participants"] == 1
    # The coach's change keeps the athlete the coach cannot see.
    _patch(coach_client, t["id"], athlete_ids=[mine], place="Зал 1")
    assert len(admin_client.get(f"{API}/{t['id']}").json()["participants"]) == 2


def test_the_plan_is_told_only_to_those_who_read_memberships(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, coached: str
) -> None:
    a, b = athlete(admin_client, "Платник", coached), athlete(admin_client, "Боржник", coached)
    _membership(admin_client, a, _plan(admin_client, name="Таємний тариф"))
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "private_training", "write")
    t = _train(coach_client, [a, b], status="held")
    assert (_state(t, a), _state(t, b)) == ("charged", "not_charged")
    assert all(p["plan_name"] is None and p["sessions_left"] is None for p in t["participants"])
    page = coach_client.get(f"{WEB}/{t['id']}").text
    assert "Таємний тариф" not in page
    assert 'data-charge="yes"' in page and 'data-charge="no"' in page
    set_level(admin_client, seed, "membership", "read")
    assert "Таємний тариф" in coach_client.get(f"{WEB}/{t['id']}").text


def test_the_used_list_of_a_membership_links_a_private_training_only_to_its_readers(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, coached: str
) -> None:
    a = athlete(admin_client, "Списаний", coached)
    m = _membership(admin_client, a, _plan(admin_client))
    t = _train(admin_client, [a], place="Окремий зал", status="held")
    for resource in ("athlete.core", "membership", "attendance", "private_training"):
        set_level(admin_client, seed, resource, "read")
    assert f"{WEB}/{t['id']}" in admin_client.get(f"/membership/{m}").text
    page = coach_client.get(f"/membership/{m}")
    assert page.status_code == 200
    assert t["id"] not in page.text and "Окремий зал" not in page.text


def test_the_super_administrator_is_kept_but_never_offered(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed, coached: str
) -> None:
    a = athlete(admin_client, "Прихований", coached)
    t = _train(admin_client, [a])  # the test's administrator is the super-administrator
    add_user(db, seed.club, "second", ADMIN_PASSWORD, Role.ADMIN)
    second = TestClient(app)
    web_login(second, "second", ADMIN_PASSWORD)
    form = second.get(f"{WEB}/{t['id']}/edit")
    assert form.status_code == 200
    assert "data-kept-coach" in form.text and seed.admin.id not in form.text
    data = {
        "csrf_token": page_csrf(second, f"{WEB}/{t['id']}/edit"),
        "athlete_id": a,
        "held_on": TODAY.isoformat(),
        "starts_at": "19:00",
        "coach_user_id": "",
        "status": "planned",
    }
    r = second.post(f"{WEB}/{t['id']}/edit", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    saved = db.get(PrivateTraining, t["id"])
    assert saved is not None
    db.refresh(saved)
    assert saved.coach_user_id == seed.admin.id and saved.starts_at == "19:00"


def test_the_module_switches(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, coached: str
) -> None:
    set_level(admin_client, seed, "private_training", "write")
    disable_module(admin_client, "private_training", "coach")
    assert coach_client.get(API).status_code in (403, 404)
    assert admin_client.get(API).status_code == 200
    disable_module(admin_client, "private_training")
    assert admin_client.get(API).status_code in (403, 404)
    assert WEB not in nav_hrefs(admin_client)


# ---- the screens -----------------------------------------------------------------------


def test_the_forms_add_edit_and_mark(admin_client: TestClient, seed: Seed, coached: str) -> None:
    a, b = athlete(admin_client, "Формовий", coached), athlete(admin_client, "Доданий", coached)
    assert "data-private-empty" in admin_client.get(WEB).text
    form = admin_client.get(f"{WEB}/new?athlete={a}").text
    assert f'value="{a}" checked' in form and f'value="{b}" checked' not in form
    data = {
        "csrf_token": admin_client.headers["X-CSRF-Token"],
        "athlete_id": [a, b],
        "held_on": TODAY.isoformat(),
        "starts_at": "",
        "duration_min": "45",
        "coach_user_id": seed.coach.id,
        "place": "Зал 3",
        "status": "planned",
    }
    bad = admin_client.post(f"{WEB}/new", data=data)
    assert bad.status_code == 422 and 'id="starts_at-error"' in bad.text
    assert f'value="{a}" checked' in bad.text and "Зал 3" in bad.text  # nothing typed is lost
    ok = admin_client.post(f"{WEB}/new", data={**data, "starts_at": "09:15"})
    assert ok.status_code == 200 and "09:15–10:00" in ok.text
    tid = admin_client.get(API).json()[0]["id"]
    csrf = {"csrf_token": data["csrf_token"]}
    r = admin_client.post(
        f"{WEB}/{tid}/status",
        data={**csrf, "status": "held", "next": "//evil.example/private-trainings"},
        follow_redirects=False,
    )
    assert r.headers["location"] == f"{WEB}/{tid}"
    r = admin_client.post(
        f"{WEB}/{tid}/status",
        data={**csrf, "next": f"{WEB}?status=held"},
        follow_redirects=False,
    )
    assert r.headers["location"] == f"{WEB}?status=held"
    assert admin_client.get(f"{API}/{tid}").json()["status"] == "held"  # an empty status: no-op
    listed = admin_client.get(f"{WEB}?status=held").text
    assert tid in listed and "Формовий" in listed
    assert tid not in admin_client.get(f"{WEB}?status=cancelled").text
    assert admin_client.get(f"{API}?coach_user_id={seed.admin.id}").json() == []
    r = admin_client.post(f"{WEB}/{tid}/delete", data=csrf, follow_redirects=False)
    assert r.status_code == 303 and admin_client.get(API).json() == []


def test_the_profile_shows_them_under_history(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, coached: str
) -> None:
    a = athlete(admin_client, "Профільний", coached)
    set_level(admin_client, seed, "athlete.core", "read")
    assert "data-profile-private" not in coach_client.get(f"/athletes/{a}").text
    set_level(admin_client, seed, "private_training", "write")
    t = _train(coach_client, [a], place="Зал профілю")
    page = coach_client.get(f"/athletes/{a}").text
    panel = page[page.index('data-tab-panel="history"') :]
    assert "Проведено: 0, заплановано: 1" in panel and "data-profile-private-cut" not in panel
    assert "data-profile-private" in panel and f"{WEB}/{t['id']}" in panel


def test_the_profile_counts_all_and_lists_the_latest(
    admin_client: TestClient, db: Session, seed: Seed, coached: str
) -> None:
    a = athlete(admin_client, "Давній", coached)
    for n in range(51):
        db.add(
            PrivateTraining(
                club_id=seed.club.id,
                coach_user_id=seed.coach.id,
                held_on=TODAY - timedelta(days=n),
                starts_at="10:00",
                duration_min=60,
                status="held",
                participants=[PrivateTrainingAthlete(club_id=seed.club.id, athlete_id=a)],
            )
        )
    db.commit()
    page = admin_client.get(f"/athletes/{a}").text
    assert "Проведено: 51, заплановано: 0" in page and "data-profile-private-cut" in page
    assert page.count("10:00–11:00") == 50


def test_the_cabinet_shows_the_own_ones_without_the_note_and_the_others(
    app: FastAPI, admin_client: TestClient, seed: Seed
) -> None:
    mine = portal_athlete(admin_client, "Кабінетний", _born(20))
    other = portal_athlete(admin_client, "Сусідній", _born(22))
    _train(
        admin_client, [mine, other], note="Службова нотатка", place="Малий зал", status="cancelled"
    )
    _train(admin_client, [mine], back=3, status="held", starts_at="07:45")
    _train(admin_client, [other], place="Чужий зал")
    me = _join(app, _invite(admin_client, mine, "self")["url"], "cabinet_user")
    page = me.get("/my/training").text
    assert "data-portal-private" in page and "Малий зал" in page and "07:45" in page
    assert 'data-portal-private-status="cancelled"' in page
    for secret in ("Службова нотатка", "Сусідній", "Чужий зал", WEB):
        assert secret not in page, secret
    assert me.get(API).status_code in (403, 404) and me.get(WEB).status_code in (403, 404)
    disable_module(admin_client, "private_training", "athlete")
    assert "data-portal-private" not in me.get("/my/training").text


# ---- for «Сьогодні» --------------------------------------------------------------------


def _ctx(db: Session, seed: Seed, user: User, role: Role) -> ClubContext:
    actor = Actor(user_id=user.id, role=role, club_id=seed.club.id, display_name=user.display_name)
    return ClubContext(club_id=seed.club.id, actor=actor)


def test_coach_trainings_of_a_day(
    admin_client: TestClient, db: Session, seed: Seed, coached: str
) -> None:
    a = athlete(admin_client, "Сьогоднішній", coached)
    set_level(admin_client, seed, "athlete.core", "read")
    own = {"coach_user_id": seed.coach.id}
    late = _train(admin_client, [a], starts_at="20:00", **own)
    early = _train(admin_client, [a], starts_at="08:00", **own)
    off = _train(admin_client, [a], starts_at="12:00", status="cancelled", **own)
    _train(admin_client, [a], back=1, **own)
    _train(admin_client, [a])
    coach = _ctx(db, seed, seed.coach, Role.COACH)
    assert coach_trainings(db, coach, seed.coach.id, TODAY) == []  # no right
    set_level(admin_client, seed, "private_training", "read")
    db.expire_all()
    rows = coach_trainings(db, coach, seed.coach.id, TODAY)
    assert [r.training.id for r in rows] == [early["id"], off["id"], late["id"]]
    assert coach_trainings(db, coach, seed.admin.id, TODAY) == []
    assert [href for _text, href in home_today(db, coach)] == [
        f"{WEB}/{early['id']}",
        f"{WEB}/{late['id']}",
    ]
    disable_module(admin_client, "private_training")
    db.expire_all()
    assert coach_trainings(db, coach, seed.coach.id, TODAY) == []


# ---- the change log, the migration -----------------------------------------------------


def test_the_change_log_has_everything_but_the_note(
    admin_client: TestClient, db: Session, coached: str
) -> None:
    a, b = athlete(admin_client, "Журнальний", coached), athlete(admin_client, "Знятий", coached)
    t = _train(admin_client, [a, b], note="Скаржився на коліно")
    _patch(admin_client, t["id"], status="held", note="Коліно вже краще", athlete_ids=[a])
    logs = db.scalars(select(AuditLog).where(AuditLog.entity_id == t["id"])).all()
    changes = [x.changes for x in logs]
    assert ["planned", "held"] in [c.get("status") for c in changes if c]
    assert "оліно" not in str(changes) and "note" in str(changes)
    count = select(func.count()).select_from(AuditLog)
    rows = db.scalar(count.where(AuditLog.entity_type == PrivateTrainingAthlete.__tablename__))
    assert rows == 3  # two added, one taken off
    page = admin_client.get(f"/admin/audit?entity_type=private_training&entity_id={t['id']}")
    assert page.status_code == 200 and "Проведено" in page.text


def test_migrations_round_trip(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    engine = create_engine(settings.db_url)

    def state() -> tuple[bool, bool, bool]:
        look = inspect(engine)
        tables = set(look.get_table_names())
        plan = {c["name"] for c in look.get_columns("membership_plan")}
        return (
            "private_training" in tables,
            "private_training_athlete" in tables,
            "counts_private" in plan,
        )

    command.upgrade(cfg, "heads")
    assert state() == (True, True, True)
    command.downgrade(cfg, "private_training@base")
    command.downgrade(cfg, "membership@membership_0003")
    assert state() == (False, False, False)
    command.upgrade(cfg, "heads")
    assert state() == (True, True, True)
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()


def test_the_period_of_the_list(admin_client: TestClient, coached: str) -> None:
    a = athlete(admin_client, "Періодний", coached)
    old = _train(admin_client, [a], back=60)["id"]
    assert admin_client.get(API).json() == []
    since: date = TODAY - timedelta(days=61)
    found = admin_client.get(f"{API}?date_from={since.isoformat()}").json()
    assert [t["id"] for t in found] == [old]
    assert admin_client.get(f"{WEB}?from=nonsense&to=9999-99-99").status_code == 200
