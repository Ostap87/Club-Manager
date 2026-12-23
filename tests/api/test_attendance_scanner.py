"""The scanner of a signed-in person (``/attendance/scan``): who may scan, at which member
clubs, whose name stays, and what the role of the person at the reception sees."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.context import Actor, ClubContext
from app.core.i18n import get_translator
from app.core.models import Role, User
from app.core.rbac.service import PermissionService
from app.modules.attendance import qr
from app.modules.attendance.models import AttendanceSession
from app.modules.attendance.scan_routes import SCANNER_PATH
from app.modules.teams.service import TeamService
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_attendance_qr import API, Hall, _at, _marks, _scan, _scans
from tests.api.test_coach_appoint import _row, _staff, _user
from tests.api.test_entry_code import Door
from tests.conftest import Seed, make_settings

SCAN = f"{API}/scan"
BUTTON = "data-scanner-open"


@pytest.fixture(autouse=True)
def _fresh_limiter() -> Iterator[None]:
    qr.limiter.reset()
    yield
    qr.limiter.reset()


def _assign(admin: TestClient, member_club: str, name: str, *people: str) -> None:
    r = admin.post(
        f"/admin/member-clubs/{member_club}",
        data={
            "name": name,
            "color": "blue",
            "sort_order": "1",
            "is_active": "true",
            "coaches": list(people),
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def _reception(
    app: FastAPI, admin: TestClient, db: Session, *clubs: tuple[str, str]
) -> tuple[str, TestClient]:
    user_id, client = _staff(app, admin, db, "reception", "reception")
    for member_club, name in clubs:
        _assign(admin, member_club, name, user_id)
    return user_id, client


def _read(client: TestClient, code: str, expect: int = 200, **body: Any) -> dict[str, Any]:
    r = client.post(SCAN, json={"code": code, **body})
    assert r.status_code == expect, r.text
    return dict(r.json())


# ---- a scan -----------------------------------------------------------------------------


def test_the_reception_scans_and_is_named(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    user_id, desk = _reception(app, admin_client, db, (hall.club, "Оболонь"))
    _at(monkeypatch, "18:02")
    told = _read(desk, hall.code)
    assert told == {
        "result": "marked",
        "tone": "success",
        "name": "Коваленко Іван",
        "message": "Відмічено",
        "training": "Дорослі вечір · 18:00",
        "notice": "",
    }
    again = _read(desk, hall.code, member_club_id=hall.club)
    assert again["result"] == "already" and again["message"].startswith("Уже відмічено о ")

    (mark,) = _marks(db, hall.athlete)
    assert (mark.status, mark.source) == ("present", "qr")
    session = db.get(AttendanceSession, mark.session_id)
    assert session is not None
    # Whoever stands at the door does not lead the training.
    assert session.coach_user_id != user_id
    rows = _scans(db)
    assert [r.changes["result"][1] for r in rows] == ["marked", "already"]
    assert {(r.actor_id, r.actor_name, r.entity_type) for r in rows} == {
        (user_id, "Reception", "attendance_code")
    }
    assert rows[0].changes["athlete_id"][1] == hall.athlete
    assert rows[0].changes["member_club_id"][1] == hall.club


def test_no_training_writes_nothing(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    _, desk = _reception(app, admin_client, db, (hall.club, "Оболонь"))
    _at(monkeypatch, "12:00")
    told = _read(desk, hall.code)
    assert told["result"] == "no_training" and told["name"] == "Коваленко Іван"
    assert told["message"] == "Зараз немає тренування. Не відмічено."
    assert _read(desk, "hello")["result"] == "unknown"
    # Somebody else's QR code, a long one: unknown too, and no fault of the scanner.
    assert _read(desk, "https://example.org/" + "a" * 2900)["result"] == "unknown"
    assert _marks(db, hall.athlete) == []
    assert db.scalars(select(AttendanceSession)).all() == []


def test_the_visitors_phone_folds_its_code(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    door = Door(app, admin_client)
    _at(monkeypatch, "18:02")
    assert _read(admin_client, door.code)["result"] == "marked"
    (scan,) = door.told()
    assert scan["result"] == "marked" and scan["message"] == "Відмічено"


def test_a_correction_of_the_coach_stays(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whichever scanner counted the card first, the other one does not undo the coach."""
    hall = Hall(admin_client)
    _, desk = _reception(app, admin_client, db, (hall.club, "Оболонь"))
    _at(monkeypatch, "18:02")
    assert _read(desk, hall.code)["result"] == "marked"
    (mark,) = _marks(db, hall.athlete)
    r = admin_client.patch(
        f"{API}/sessions/{mark.session_id}",
        json={"marks": [{"athlete_id": hall.athlete, "status": "absent"}]},
    )
    assert r.status_code == 200, r.text
    assert _read(desk, hall.code)["result"] == "by_coach"
    assert _scan(app, hall.device, hall.code)["result"] == "by_coach"
    assert [m.status for m in _marks(db, hall.athlete)] == ["absent"]


def test_a_correction_after_the_scanner_of_the_sheet_stays_too(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    _at(monkeypatch, "18:02")
    r = admin_client.post(
        "/api/v1/today/scan",
        json={"source": f"group:{hall.group['id']}", "time": "18:00", "code": hall.code},
    )
    assert r.status_code == 200 and r.json()["result"] == "marked", r.text
    (mark,) = _marks(db, hall.athlete)
    (row,) = _scans(db)
    assert row.changes["session_id"][1] == mark.session_id
    r = admin_client.patch(
        f"{API}/sessions/{mark.session_id}",
        json={"marks": [{"athlete_id": hall.athlete, "status": "absent"}]},
    )
    assert r.status_code == 200, r.text
    assert _scan(app, hall.device, hall.code)["result"] == "by_coach"
    assert _read(admin_client, hall.code)["result"] == "by_coach"
    assert [m.status for m in _marks(db, hall.athlete)] == ["absent"]


# ---- where ------------------------------------------------------------------------------


def test_only_the_member_clubs_of_the_person(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    other = club(admin_client, "Троєщина")
    third = club(admin_client, "Поділ")
    _, desk = _reception(app, admin_client, db, (other, "Троєщина"))
    _at(monkeypatch, "18:02")
    assert [c["id"] for c in desk.get(f"{SCAN}/clubs").json()] == [other]
    # The training is at a member club that is not theirs.
    _read(desk, hall.code, expect=422, member_club_id=hall.club)
    # At their own the visitor of another member club is not let in.
    guest = _read(desk, hall.code)
    assert guest["result"] == "other_club" and guest["name"] == ""
    assert _marks(db, hall.athlete) == []
    # With several clubs it has to be said which one.
    assert "data-scan-club" not in desk.get(SCANNER_PATH).text
    _read(admin_client, hall.code, expect=422)
    _read(admin_client, hall.code, expect=422, member_club_id="nowhere")
    page = admin_client.get(SCANNER_PATH).text
    assert "data-scan-club" in page and all(f'value="{c}"' in page for c in (other, third))


def test_without_a_member_club(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    hall = Hall(admin_client)
    _, desk = _reception(app, admin_client, db)
    page = desk.get(SCANNER_PATH)
    assert page.status_code == 200
    assert "data-scan-no-clubs" in page.text and "data-scan-url" not in page.text
    assert desk.get(f"{SCAN}/clubs").json() == []
    _read(desk, hall.code, expect=422)


# ---- who may not ------------------------------------------------------------------------


def _refused(client: TestClient, code: str, status: int = 403) -> None:
    assert client.get(SCANNER_PATH).status_code == status
    assert client.get(f"{SCAN}/clubs").status_code == status
    _read(client, code, expect=status)


def test_without_the_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    hall = Hall(admin_client)
    _assign(admin_client, hall.club, "Оболонь", seed.coach.id)
    set_level(admin_client, seed, "attendance", "write")  # marking is not scanning
    _refused(coach_client, hall.code)
    assert BUTTON not in coach_client.get("/account/settings").text
    set_level(admin_client, seed, "attendance.scan", "write")
    assert coach_client.get(SCANNER_PATH).status_code == 200
    assert BUTTON in coach_client.get("/account/settings").text
    set_level(admin_client, seed, "attendance.scan", "none")
    _refused(coach_client, hall.code)
    assert _marks(db, hall.athlete) == []


def test_an_athletes_account_and_a_guest(app: FastAPI, admin_client: TestClient) -> None:
    door = Door(app, admin_client)
    assert door.cabinet.post(SCAN, json={"code": door.code}).status_code in (403, 404)
    assert door.cabinet.get(SCANNER_PATH).status_code in (403, 404)
    assert BUTTON not in door.cabinet.get("/my").text
    with TestClient(app) as guest:
        assert guest.get(f"{SCAN}/clubs").status_code == 401


def test_the_module_off(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    hall = Hall(admin_client)
    _, desk = _reception(app, admin_client, db, (hall.club, "Оболонь"))
    disable_module(admin_client, "attendance")
    for client in (desk, admin_client):
        assert client.post(SCAN, json={"code": hall.code}).status_code in (403, 404)
        assert client.get(SCANNER_PATH).status_code in (403, 404)
        assert BUTTON not in client.get("/account/settings").text


def test_too_many_scans(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    _at(monkeypatch, "18:02")
    monkeypatch.setattr(qr.limiter, "allow", lambda key: not key.startswith("user:"))
    told = _read(admin_client, hall.code, expect=429)
    assert told["result"] == "rate_limited" and _marks(db, hall.athlete) == []


def test_the_right_is_yes_or_no(admin_client: TestClient, seed: Seed) -> None:
    for level in ("read", "propose"):
        r = admin_client.put(
            "/api/v1/admin/permissions",
            json={"user_id": seed.coach.id, "resource": "attendance.scan", "level": level},
        )
        assert r.status_code == 422, r.text


# ---- the person at the reception --------------------------------------------------------


def test_the_reception_sees_the_schedule_and_little_else(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    hall = Hall(admin_client)
    user_id, desk = _reception(app, admin_client, db, (hall.club, "Оболонь"))
    start = desk.get("/", follow_redirects=False)
    assert start.status_code == 303 and start.headers["location"] == SCANNER_PATH
    page = desk.get(SCANNER_PATH)
    assert BUTTON in page.text and "camera=(self)" in page.headers["permissions-policy"]
    assert "Дорослі вечір" in desk.get("/schedule").text
    for path in (
        "/athletes",
        f"/athletes/{hall.athlete}",
        "/attendance",
        "/today",
        "/medical",
        "/memberships",
        "/reports",
        "/admin/users",
        f"/api/v1/athletes/{hall.athlete}",
        f"{API}/codes/{hall.athlete}",
        f"{API}/devices",
    ):
        assert desk.get(path).status_code in (403, 404), path
    r = admin_client.get("/api/v1/groups/coaches")
    if r.status_code == 200:
        assert user_id not in r.text
    # Nobody at the reception leads a group.
    r = admin_client.post(
        "/api/v1/groups",
        json={"name": "Нова", "member_club_id": hall.club, "coach_user_id": user_id},
    )
    assert r.status_code == 422, r.text


def test_the_people_of_a_group_are_not_for_the_schedule_alone(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Members, the waiting list with its note and the responsible person's contacts: for
    the roles that work with the athletes, not for the reception."""
    hall = Hall(admin_client)
    waits = athlete(admin_client, "Чергова", hall.club, first="Ніна")
    keeper = db.get(User, seed.coach.id)
    assert keeper is not None
    keeper.email = "keeper@example.test"
    db.commit()
    gid = hall.group["id"]
    body = {"responsible_user_id": keeper.id, "capacity": 1, "note": "Нотатка тренера"}
    r = admin_client.patch(f"/api/v1/groups/{gid}", json=body)
    assert r.status_code == 200, r.text
    r = admin_client.post(
        f"/api/v1/groups/{gid}/waitlist", json={"athlete_ids": [waits], "note": "Дзвонити мамі"}
    )
    assert r.status_code == 201, r.text
    secrets = ("Коваленко", "Чергова", "Дзвонити мамі", "keeper@example.test", "Нотатка тренера")
    staff = {}
    for role in ("head_coach", "coach", "reception"):
        staff[role] = _staff(app, admin_client, db, f"at_{role}", role)
    _assign(admin_client, hall.club, "Оболонь", *(user_id for user_id, _c in staff.values()))
    for role, (_id, client) in staff.items():
        sees = role != "reception"
        page = client.get(f"/schedule/groups/{gid}")
        assert page.status_code == 200, role
        for text in secrets:
            assert (text in page.text) is sees, (role, text)
        listed = client.get("/api/v1/groups")
        assert listed.status_code == 200, role
        assert ("Нотатка тренера" in listed.text) is sees, role
        for path in ("members", "waitlist"):
            got = client.get(f"/api/v1/groups/{gid}/{path}")
            assert got.status_code == (200 if sees else 403), (role, path)
            assert (hall.athlete in got.text or waits in got.text) is sees


def test_the_reception_is_no_staff_of_a_team(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    reception = _user(admin_client, "desk", "reception")
    actor = Actor(seed.admin.id, None, seed.club.id, Role.ADMIN)
    svc = TeamService(
        db, ClubContext(seed.club.id, actor), PermissionService(db, actor), get_translator("uk")
    )
    offered = {u.id for u in svc.staff_users()}
    assert seed.coach.id in offered and reception not in offered


def test_the_scanner_stays_when_attendance_is_hidden(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    hall = Hall(admin_client)
    _, desk = _reception(app, admin_client, db, (hall.club, "Оболонь"))
    r = admin_client.put(
        "/api/v1/admin/interface",
        json={"element": "nav:/attendance", "user_id": "*", "visible": False},
    )
    assert r.status_code in (200, 204), r.text
    _at(monkeypatch, "18:02")
    assert desk.get(SCANNER_PATH).status_code == 200
    assert _read(desk, hall.code)["result"] == "marked"


def test_the_roles_are_explained_when_a_person_is_added(
    app: FastAPI, admin_client: TestClient
) -> None:
    page = admin_client.get("/admin/users").text
    for role in ("head_coach", "coach", "assistant", "reception"):
        assert page.count(f'data-role-hint="{role}"') == 2, role  # invite, create
    user_id = _user(admin_client, "someone", "reception")
    page = admin_client.get(f"/admin/users/{user_id}").text
    assert 'data-role-hint="reception"' in page and "Адміністратор залу" in page
    r = admin_client.post("/api/v1/admin/invitations", json={"role": "reception"})
    assert r.status_code == 201, r.text


def test_the_button_survives_the_choice_of_a_person(admin_client: TestClient) -> None:
    """The rights page changes the person with htmx, and the whole page with it."""
    page = admin_client.get("/admin/permissions", headers={"HX-Request": "true"})
    assert BUTTON in page.text


# ---- the migration ----------------------------------------------------------------------


def test_migration_keeps_what_the_club_decided(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    path = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "core@core_0015")

    people = {
        # name: (role, has the role's defaults, own level of attendance)
        "usual": ("coach", 1, None),
        "barred": ("coach", 1, "read"),
        "granted": ("coach", 0, "write"),
        "bare": ("coach", 0, "none"),
        "lowered": ("assistant", 1, None),
        "raised": ("assistant", 1, "write"),
    }
    with sqlite3.connect(path) as c:
        _row(c, "club", id="C1", name="Club", slug="club")
        _row(
            c,
            "role_grant",
            id="R1",
            club_id="C1",
            role="assistant",
            resource="attendance",
            level="read",
        )
        for name, (club_role, inherit, level) in people.items():
            _row(c, "user", id=name, username=name, display_name=name)
            _row(
                c,
                "user_club",
                user_id=name,
                club_id="C1",
                role="coach",
                club_role=club_role,
                inherit_defaults=inherit,
            )
            if level:
                _row(
                    c,
                    "permission_grant",
                    id=f"G-{name}",
                    club_id="C1",
                    user_id=name,
                    resource="attendance",
                    level=level,
                )
    command.upgrade(cfg, "heads")
    scan = "SELECT {}, level FROM {} WHERE resource = 'attendance.scan'"
    with sqlite3.connect(path) as c:
        own = dict(c.execute(scan.format("user_id", "permission_grant")))
        assert own == {"barred": "none", "granted": "write", "raised": "write"}
        assert dict(c.execute(scan.format("role", "role_grant"))) == {"assistant": "none"}
        _row(c, "user", id="desk", username="desk", display_name="desk")
        _row(
            c,
            "user_club",
            user_id="desk",
            club_id="C1",
            role="coach",
            club_role="reception",
            inherit_defaults=1,
        )
    command.downgrade(cfg, "core@core_0015")
    with sqlite3.connect(path) as c:
        row = c.execute(
            "SELECT club_role, inherit_defaults FROM user_club WHERE user_id = 'desk'"
        ).fetchone()
        assert row == ("assistant", 0)
        assert c.execute("SELECT count(*) FROM user_club").fetchone()[0] == len(people) + 1
    command.upgrade(cfg, "heads")
