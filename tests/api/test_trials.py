"""Trial sessions: the public form «Записатися на пробне», the staff's trials, newcomers
and the conversion into memberships.

Until the module is in ``DEFAULT_MODULES`` and core mounts the routers of the extension
point ``core.public_router``, this file builds its own application with both (see
``_with_public_routes``): exactly the two changes core needs, and nothing else.

Until then the other tests' databases are migrated without the module, and their checks
"the migrations match the models" compare with ``Base.metadata``. So this file never
imports the module while it is collected, and takes the module's tables out of
``Base.metadata`` again after its tests (``trials_loaded``)."""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.config import Settings
from app.core.db import Base, get_db, utcnow
from app.core.events.bus import bus
from app.core.models import Club, Role
from app.core.modules.registry import ModuleAccess, registry
from app.modules.athletes.models import Athlete, Discipline
from app.modules.groups.models import TrainingGroup, TrainingSlot
from tests.api.conftest_b import club, discipline
from tests.api.test_admin import set_level
from tests.conftest import (
    ADMIN_PASSWORD,
    CSRF_RE,
    TEST_MODULES,
    Seed,
    add_user,
    clock_was_ahead,
    club_day,
    make_settings,
    web_login,
)

if TYPE_CHECKING:
    from app.modules.trials.models import Trial, TrialLink
    from app.modules.trials.public import PER_IP_HOUR
    from app.modules.trials.public_router import PUBLIC_ROUTER_EXTENSION_POINT
    from app.modules.trials.service import TrialRequested, TrialStatusChanged

TRIALS = "app.modules.trials"
MODULES = TEST_MODULES if TRIALS in TEST_MODULES else [*TEST_MODULES, TRIALS]
TODAY = club_day()


@pytest.fixture(scope="module", autouse=True)
def trials_loaded() -> Iterator[None]:
    """Import the module for this file's tests only (see the module's docstring)."""
    global Trial, TrialLink, PER_IP_HOUR, PUBLIC_ROUTER_EXTENSION_POINT
    global TrialRequested, TrialStatusChanged
    from app.modules.trials.models import Trial, TrialLink
    from app.modules.trials.public import PER_IP_HOUR
    from app.modules.trials.public_router import PUBLIC_ROUTER_EXTENSION_POINT
    from app.modules.trials.service import TrialRequested, TrialStatusChanged

    yield
    if TRIALS not in TEST_MODULES:
        for name in (Trial.__tablename__, TrialLink.__tablename__):
            table = Base.metadata.tables.get(name)
            if table is not None:
                Base.metadata.remove(table)


# ---- an application with the module and its public routes ---------------------------------


@pytest.fixture(scope="module")
def trials_template(tmp_path_factory: pytest.TempPathFactory, template_db: Path) -> Path:
    if MODULES == TEST_MODULES:
        return template_db
    data_dir = tmp_path_factory.mktemp("trials-template")
    settings = make_settings(data_dir, modules=MODULES)
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    from alembic import command

    settings.ensure_dirs()
    command.upgrade(cfg, "heads")
    return data_dir / "scm.db"


@pytest.fixture
def settings(tmp_path: Path, trials_template: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    shutil.copy(trials_template, data_dir / "scm.db")
    return make_settings(data_dir, modules=MODULES)


def _with_public_routes(application: FastAPI) -> FastAPI:
    """What core is asked to do (see the module's docstring): mount the routers of
    ``core.public_router`` without the module guard. Skipped once core does it."""
    if "/api/v1/trials/public/{token}" not in application.openapi()["paths"]:
        for _module, router in registry.extensions(PUBLIC_ROUTER_EXTENSION_POINT):
            application.include_router(router)
        application.openapi_schema = None
    return application


@pytest.fixture
def app(settings: Settings) -> Iterator[FastAPI]:
    from app.main import create_app

    application = _with_public_routes(create_app(settings))
    yield application
    get_db().engine.dispose()


@pytest.fixture
def events() -> Iterator[list[Any]]:
    seen: list[Any] = []
    bus.subscribe(TrialRequested, seen.append)
    bus.subscribe(TrialStatusChanged, seen.append)
    yield seen
    # The bus is global: take the handlers away again, so they do not pile up.
    for event_type in (TrialRequested, TrialStatusChanged):
        bus._handlers[event_type].remove(seen.append)


# ---- helpers ------------------------------------------------------------------------------


def _born(years: int) -> str:
    return date(TODAY.year - years, 1, 15).isoformat()


def _link(admin: TestClient, member_club: str | None = None, *, replace: bool = False) -> str:
    r = admin.post("/api/v1/trials/links", json={"member_club_id": member_club, "replace": replace})
    assert r.status_code == 201, r.text
    return str(r.json()["url"]).rsplit("/", 1)[-1]


def _person(**over: str) -> dict[str, str]:
    data = {
        "first_name": "Марко",
        "last_name": "Пробний",
        "birth_date": _born(25),
        "phone": "+380501234567",
        "email": "marko@example.com",
        "comment": "Хочу спробувати",
        "consent": "on",
    }
    data.update(over)
    return data


def _send(c: TestClient, token: str, data: dict[str, str]) -> Any:
    page = c.get(f"/trial/{token}")
    assert page.status_code == 200, page.text
    match = CSRF_RE.search(page.text)
    assert match
    return c.post(
        f"/trial/{token}", data={**data, "csrf_token": match.group(1)}, follow_redirects=False
    )


def _count(db: Session, model: Any) -> int:
    db.expire_all()
    return int(db.scalar(select(func.count(model.id))) or 0)


def _anon(app: FastAPI) -> TestClient:
    return TestClient(app)


# ---- the public form ----------------------------------------------------------------------


def test_public_form_creates_one_athlete_and_one_trial(
    app: FastAPI, admin_client: TestClient, db: Session, events: list[Any]
) -> None:
    token = _link(admin_client)
    athletes = _count(db, Athlete)
    with _anon(app) as c:
        page = c.get(f"/trial/{token}")
        assert page.status_code == 200
        assert 'href="/athletes' not in page.text  # no way into the program
        assert page.headers["referrer-policy"] == "no-referrer"
        r = _send(c, token, _person())
        assert r.status_code == 303, r.text
        done = c.get(r.headers["location"])
        assert "Дякуємо, тренер зв&#39;яжеться з вами." in done.text
    assert _count(db, Athlete) == athletes + 1
    trial = db.scalars(select(Trial)).one()
    athlete = db.get(Athlete, trial.athlete_id)
    assert athlete is not None and athlete.status == "active"
    assert athlete.phone == "+380501234567"
    assert trial.status == "requested" and trial.source == "public_form"
    assert trial.first_contact_on == TODAY and trial.consent_at is not None
    assert trial.possible_duplicate is False and trial.price == Decimal("0")
    assert trial.note == "Хочу спробувати"
    assert [type(e) for e in events] == [TrialRequested]
    # The staff see it at once, with the «Новачок» badge.
    listed = admin_client.get("/api/v1/trials").json()
    assert [t["id"] for t in listed] == [trial.id]
    assert listed[0]["newcomer"] is True
    assert "Новачок" in admin_client.get(f"/athletes/{athlete.id}").text
    assert 'data-trial-row="' in admin_client.get("/trials").text
    links = admin_client.get("/trials/links")
    assert links.status_code == 200 and f"/trial/{token}" in links.text


def test_a_minor_needs_a_parent_s_phone(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    token = _link(admin_client)
    with _anon(app) as c:
        r = _send(c, token, _person(birth_date=_born(10), parent_name="Олена Пробна"))
        assert r.status_code == 422
        assert "f-parent_phone" in r.text
        assert _count(db, Trial) == 0
        r = _send(
            c,
            token,
            _person(birth_date=_born(10), parent_name="Олена Пробна", parent_phone="0671112233"),
        )
        assert r.status_code == 303
    trial = db.scalars(select(Trial)).one()
    athlete = db.get(Athlete, trial.athlete_id)
    assert athlete is not None
    assert athlete.emergency_name == "Олена Пробна"
    assert athlete.emergency_phone == "+380671112233"


def test_the_same_phone_does_not_make_a_second_athlete(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    token = _link(admin_client)
    with _anon(app) as c:
        first = _send(c, token, _person())
        athletes = _count(db, Athlete)
        second = _send(c, token, _person(first_name="Інший", email="other@example.com"))
    assert _count(db, Athlete) == athletes
    trials = list(db.scalars(select(Trial).order_by(Trial.created_at)))
    assert len(trials) == 2 and trials[0].athlete_id == trials[1].athlete_id
    assert trials[1].possible_duplicate is True
    assert trials[1].request_data and trials[1].request_data["first_name"] == "Інший"
    # The athlete's record was not changed by the anonymous form.
    athlete = db.get(Athlete, trials[0].athlete_id)
    assert athlete is not None and athlete.first_name == "Марко"
    # The same answer for a new and an existing person.
    assert first.status_code == second.status_code == 303
    assert first.headers["location"] == second.headers["location"]
    assert "Можливий дублікат" in admin_client.get("/trials").text


@pytest.mark.parametrize("case", ["deleted", "same name"])
def test_the_staff_see_that_a_request_resembles_an_athlete(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    case: str,
) -> None:
    """Neither is certainly the same person: an athlete of their own, marked for the
    staff, and the same answer for the person. A coach gets no way to a deleted athlete."""
    east = club(admin_client, "Клуб Схід", [seed.coach.id])
    token = _link(admin_client, east)
    set_level(admin_client, seed, "trial", "read")
    set_level(admin_client, seed, "athlete.contacts", "read")
    with _anon(app) as c:
        first = _send(c, token, _person())
        old = db.scalars(select(Trial)).one().athlete_id
        if case == "deleted":
            assert admin_client.delete(f"/api/v1/athletes/{old}").status_code == 204
            second = _send(c, token, _person(last_name="Інший"))
        else:
            other = {"phone": "+380671234567", "email": "other@example.com"}
            second = _send(c, token, _person(**other))
        assert c.get(first.headers["location"]).text == c.get(second.headers["location"]).text
    db.expire_all()
    trial = db.scalars(select(Trial).where(Trial.athlete_id != old)).one()
    assert trial.possible_duplicate is True
    assert trial.request_data == {"similar_athlete_id": old}
    link = f'href="/athletes/{old}">Схожий'
    assert link in admin_client.get("/trials").text
    seen = coach_client.get("/trials").text
    assert "data-trial-similar" in seen
    assert (link in seen) is (case == "same name")
    # The API gives no more than the page.
    one = f"/api/v1/trials/{trial.id}"
    assert old in admin_client.get(one).text
    assert (old in coach_client.get(one).text) is (case == "same name")
    [listed] = [t for t in coach_client.get("/api/v1/trials").json() if t["id"] == trial.id]
    assert listed["possible_duplicate"] is True
    assert (listed["request_data"] is not None) is (case == "same name")


def test_a_request_like_an_athlete_of_another_member_club_does_not_say_whom(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    east = club(admin_client, "Клуб Схід", [seed.coach.id])
    west = club(admin_client, "Клуб Захід")
    hidden = {"first_name": "Таємна", "last_name": "Людина", "birth_date": _born(40)}
    hidden |= {"phone": "+380501234567", "member_club": west}
    secret = admin_client.post("/api/v1/athletes", json=hidden).json()["id"]
    token = _link(admin_client, east)
    set_level(admin_client, seed, "trial", "read")
    set_level(admin_client, seed, "athlete.contacts", "read")
    with _anon(app) as c:
        assert _send(c, token, _person()).status_code == 303
    trial = db.scalars(select(Trial)).one()
    assert trial.request_data == {"similar_athlete_id": secret}
    for url in ("/trials", "/api/v1/trials", f"/api/v1/trials/{trial.id}", f"/trials/{trial.id}"):
        r = coach_client.get(url)
        assert secret not in r.text and "Таємна" not in r.text, url
    assert "data-trial-similar" in coach_client.get("/trials").text


def test_what_the_form_typed_is_not_in_the_audit_log(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    from app.core.models import AuditLog

    token = _link(admin_client)
    typed = {"first_name": "Інший", "email": "other@example.com"}
    with _anon(app) as c:
        _send(c, token, _person())
        _send(c, token, _person(**typed))
    trial = db.scalars(select(Trial).order_by(Trial.created_at.desc())).first()
    assert trial is not None and trial.request_data
    (entry,) = db.scalars(
        select(AuditLog).where(AuditLog.entity_id == trial.id, AuditLog.action == "create")
    ).all()
    changes = entry.changes or {}
    assert "request_data" not in changes and "request_data" in changes.get("_private", [])
    stored = str(changes)
    for value in (*typed.values(), "+380501234567", "Хочу спробувати"):
        assert value not in stored, value
    # The readers say the field is there and hidden.
    shown = admin_client.get("/api/v1/admin/audit", params={"entity_id": trial.id})
    assert shown.status_code == 200 and shown.json()
    assert "other@example.com" not in shown.text and "Інший" not in shown.text


def test_an_e_mail_of_an_athlete_of_the_club_attaches_the_request(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    r = admin_client.post(
        "/api/v1/athletes",
        json={
            "last_name": "Відомий",
            "first_name": "Тест",
            "birth_date": _born(30),
            "email": "known@example.com",
        },
    )
    assert r.status_code == 201, r.text
    token = _link(admin_client)
    with _anon(app) as c:
        new = _send(c, token, _person(phone="+380501110000", email="fresh@example.com"))
        known = _send(
            c,
            token,
            _person(phone="+380502220000", email="Known@Example.com", birth_date=_born(30)),
        )
        assert c.get(new.headers["location"]).text == c.get(known.headers["location"]).text
    trial = db.scalars(select(Trial).where(Trial.possible_duplicate.is_(True))).one()
    assert trial.athlete_id == r.json()["id"]


def test_the_honeypot_and_the_rate_limit_refuse(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _link(admin_client)
    with _anon(app) as c:
        robot = _send(c, token, _person(website="http://spam.example"))
        assert robot.status_code == 303  # the same answer, nothing kept
        assert _count(db, Trial) == 0
        for i in range(PER_IP_HOUR):
            r = _send(c, token, _person(phone=f"+38050123450{i}", email=f"p{i}@example.com"))
            assert r.status_code == 303
        r = _send(c, token, _person(phone="+380509999999", email="late@example.com"))
        assert r.status_code == 429
        assert "Забагато заявок" in r.text
    assert _count(db, Trial) == PER_IP_HOUR
    from app.modules.trials import public

    clock_was_ahead(monkeypatch, public)
    with _anon(app) as c:
        r = _send(c, token, _person(phone="+380509999999", email="late@example.com"))
        assert r.status_code == 303


def test_csrf_size_and_files_are_refused(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    token = _link(admin_client)
    with _anon(app) as c:
        assert c.post(f"/trial/{token}", data=_person()).status_code == 403  # no CSRF token
        page = c.get(f"/trial/{token}")
        csrf = CSRF_RE.search(page.text)
        assert csrf
        long = _person(comment="х" * 20000)
        r = c.post(f"/trial/{token}", data={**long, "csrf_token": csrf.group(1)})
        assert r.status_code == 413
        r = c.post(
            f"/trial/{token}",
            data={**_person(), "csrf_token": csrf.group(1)},
            files={"photo": ("a.jpg", b"x", "image/jpeg")},
        )
        assert r.status_code == 415
        # Without Content-Length (chunked) the size cannot be checked first: refused.
        body = urlencode({**_person(), "csrf_token": csrf.group(1)}).encode()
        r = c.post(
            f"/trial/{token}",
            content=iter([body]),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert r.status_code == 411
        r = _send(c, token, _person(phone="12", email="not-an-address", last_name="П" * 101))
        assert r.status_code == 422
        for field in ("f-phone", "f-email", "f-last_name"):
            assert field in r.text
        # What was ticked stays ticked, like the other values; what was not is not.
        tick = re.compile(r'<input[^>]* id="f-consent"[^>]*>')
        assert " checked" in tick.findall(r.text)[0]
        r = _send(c, token, {k: v for k, v in _person().items() if k != "consent"})
        assert r.status_code == 422
        assert " checked" not in tick.findall(r.text)[0]
    assert _count(db, Trial) == 0


def test_a_switched_off_or_replaced_link_answers_404(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    old = _link(admin_client)
    assert _link(admin_client) == old  # switching on again keeps the address
    new = _link(admin_client, replace=True)
    assert new != old and len(new) >= 40
    with _anon(app) as c:
        assert c.get(f"/trial/{old}").status_code == 404
        assert c.get(f"/api/v1/trials/public/{old}").status_code == 404
        assert c.get(f"/trial/{new}").status_code == 200
        link_id = db.scalar(select(TrialLink.id).where(TrialLink.token == new))
        assert admin_client.delete(f"/api/v1/trials/links/{link_id}").status_code == 204
        assert c.get(f"/trial/{new}").status_code == 404
        assert c.get("/trial/not-a-token").status_code == 404


def test_a_whole_club_link_stops_and_stays_listed_once_member_clubs_exist(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    whole = _link(admin_client)  # no member clubs yet: the link of the whole club
    east = club(admin_client, "Клуб Схід")
    with _anon(app) as c:
        # Its requests would belong to no member club, so no coach would see them.
        assert c.get(f"/trial/{whole}").status_code == 404
        assert c.get(f"/api/v1/trials/public/{whole}").status_code == 404
    listed = admin_client.get("/api/v1/trials/links").json()
    stale = [x for x in listed if x["url"].endswith(whole)]
    assert len(stale) == 1 and stale[0]["stale"] is True and stale[0]["member_club_id"] is None
    page = admin_client.get("/trials/links").text
    assert f"/trials/links/{stale[0]['id']}/off" in page and "data-trial-link-stale" in page
    # The administrator can still switch it off, and the member club gets its own link.
    assert admin_client.delete(f"/api/v1/trials/links/{stale[0]['id']}").status_code == 204
    assert all(
        not x["url"].endswith(whole) for x in admin_client.get("/api/v1/trials/links").json()
    )
    own = _link(admin_client, east)
    with _anon(app) as c:
        assert _send(c, own, _person()).status_code == 303
    assert db.scalar(select(Trial.member_club_id)) == east


def test_public_api_has_the_same_protection(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    token = _link(admin_client)
    assert "/api/v1/trials/public/{token}" in app.openapi()["paths"]
    assert "/api/v1/trials" in app.openapi()["paths"]
    with _anon(app) as c:
        form = c.get(f"/api/v1/trials/public/{token}")
        assert form.status_code == 200
        body = {k: v for k, v in _person().items() if k != "consent"} | {"consent": True}
        assert c.post(f"/api/v1/trials/public/{token}", json=body).status_code == 403
        headers = {"X-CSRF-Token": form.json()["csrf_token"]}
        r = c.post(f"/api/v1/trials/public/{token}", json=body, headers=headers)
        assert r.status_code == 202 and r.json() == {"status": "accepted"}
        again = c.post(f"/api/v1/trials/public/{token}", json=body, headers=headers)
        assert again.json() == r.json()
        robot = c.post(
            f"/api/v1/trials/public/{token}", json={**body, "website": "x"}, headers=headers
        )
        assert robot.status_code == 202
        minor = {**body, "birth_date": _born(9), "phone": "+380507770000"}
        r = c.post(f"/api/v1/trials/public/{token}", json=minor, headers=headers)
        assert r.status_code == 422 and "parent_phone" in r.json()["errors"]
    assert _count(db, Trial) == 2


def test_groups_of_the_member_club_with_their_times(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    east = club(admin_client, "Клуб Схід")
    west = club(admin_client, "Клуб Захід")
    seed_club = db.scalar(select(Club.id).where(Club.slug == "test-club"))
    groups = {}
    for name, member, active in (
        ("Діти 7-10", east, True),
        ("Дорослі", west, True),
        ("Стара група", east, False),
    ):
        g = TrainingGroup(club_id=seed_club, member_club_id=member, name=name, is_active=active)
        db.add(g)
        db.flush()
        groups[name] = g.id
    db.add(
        TrainingSlot(
            club_id=seed_club,
            group_id=groups["Діти 7-10"],
            weekday=2,
            starts_at="17:00",
            ends_at="18:00",
            started_on=TODAY - timedelta(days=30),
        )
    )
    db.commit()
    with pytest.raises(AssertionError):
        _link(admin_client)  # a club with member clubs: a link is for one of them
    token = _link(admin_client, east)
    with _anon(app) as c:
        offered = c.get(f"/api/v1/trials/public/{token}").json()["groups"]
        assert [g["name"] for g in offered] == ["Діти 7-10"]
        assert offered[0]["times"] == [{"weekdays": [2], "starts_at": "17:00", "ends_at": "18:00"}]
        assert "17:00" in c.get(f"/trial/{token}").text
        r = _send(c, token, _person(group_id=groups["Дорослі"]))
        assert r.status_code == 422  # a group of another member club
        r = _send(c, token, _person(group_id=groups["Діти 7-10"], preferred_date=str(TODAY)))
        assert r.status_code == 303
    trial = db.scalars(select(Trial)).one()
    athlete = db.get(Athlete, trial.athlete_id)
    assert athlete is not None and athlete.member_club_id == east
    assert trial.member_club_id == east and trial.trial_date == TODAY


def test_a_group_whose_discipline_was_removed_still_takes_requests(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    east = club(admin_client, "Клуб Схід")
    seed_club = db.scalar(select(Club.id).where(Club.slug == "test-club"))
    gone = db.get(Discipline, discipline(admin_client))
    assert gone is not None
    group = TrainingGroup(
        club_id=seed_club,
        member_club_id=east,
        name="Група без дисципліни",
        is_active=True,
        discipline_id=gone.id,
    )
    db.add(group)
    gone.deleted_at = utcnow()
    db.commit()
    token = _link(admin_client, east)
    with _anon(app) as c:
        new = _send(c, token, _person(group_id=group.id))
        known = _send(c, token, _person(group_id=group.id, first_name="Інший"))
    # A new and a known person get the same answer, and nobody is refused for it.
    assert new.status_code == known.status_code == 303
    trials = list(db.scalars(select(Trial).order_by(Trial.created_at)))
    assert len(trials) == 2 and all(t.group_id == group.id for t in trials)
    athlete = db.get(Athlete, trials[0].athlete_id)
    assert athlete is not None and athlete.disciplines == []


# ---- who sees what ------------------------------------------------------------------------


def test_another_club_does_not_see_the_trial(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    token = _link(admin_client)
    with _anon(app) as c:
        assert _send(c, token, _person()).status_code == 303
    trial_id = db.scalar(select(Trial.id))
    other = Club(name="Other Club", slug="other-club")
    db.add(other)
    db.flush()
    add_user(db, other, "other-admin", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as c:
        web_login(c, "other-admin", ADMIN_PASSWORD)
        assert c.get("/api/v1/trials").json() == []
        assert c.get(f"/api/v1/trials/{trial_id}").status_code == 404
        assert c.patch(f"/api/v1/trials/{trial_id}", json={"status": "attended"}).status_code == 404
        assert "data-trial-row" not in c.get("/trials").text
        assert c.get("/api/v1/trials/stats").json()["requests"] == 0


def test_a_coach_needs_trial_read_and_sees_own_member_clubs(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    east = club(admin_client, "Клуб Схід", [seed.coach.id])
    west = club(admin_client, "Клуб Захід")
    east_token, west_token = _link(admin_client, east), _link(admin_client, west)
    with _anon(app) as c:
        assert _send(c, east_token, _person()).status_code == 303
        assert _send(c, west_token, _person(phone="+380500000001", email="w@example.com"))
    assert coach_client.get("/trials").status_code == 403
    assert coach_client.get("/api/v1/trials").status_code == 403
    assert coach_client.get("/api/v1/trials/stats").status_code == 403
    assert "/trials" not in re.findall(r'href="(/trials)"', coach_client.get("/").text)
    assert set_level(admin_client, seed, "trial", "read") == 204
    listed = coach_client.get("/api/v1/trials").json()
    assert len(listed) == 1 and listed[0]["member_club_id"] == east
    assert (
        coach_client.post(
            "/api/v1/trials", json={"athlete_id": listed[0]["athlete_id"]}
        ).status_code
        == 403
    )
    patch = coach_client.patch(f"/api/v1/trials/{listed[0]['id']}", json={"status": "attended"})
    assert patch.status_code == 403
    assert coach_client.get("/trials/links").status_code == 403
    assert (
        coach_client.post("/api/v1/trials/links", json={"member_club_id": east}).status_code == 403
    )
    assert set_level(admin_client, seed, "trial", "write") == 204
    patch = coach_client.patch(f"/api/v1/trials/{listed[0]['id']}", json={"status": "attended"})
    assert patch.status_code == 200 and patch.json()["status"] == "attended"
    assert coach_client.delete(f"/api/v1/trials/{listed[0]['id']}").status_code == 403


# ---- the staff ----------------------------------------------------------------------------


def test_staff_add_trials_for_an_athlete_and_for_a_new_person(
    app: FastAPI, admin_client: TestClient, db: Session, events: list[Any]
) -> None:
    r = admin_client.put("/api/v1/admin/options", json={"key": "trials.price", "value": 150})
    assert r.status_code == 200, r.text
    created = admin_client.post(
        "/api/v1/trials",
        json={
            "person": {
                "first_name": "Нова",
                "last_name": "Людина",
                "birth_date": _born(12),
                "parent_name": "Мама Людини",
                "parent_phone": "+380631234567",
            },
            "trial_date": str(TODAY + timedelta(days=2)),
            "trial_time": "18:30",
            "note": "Прийде з мамою",
        },
    )
    assert created.status_code == 201, created.text
    out = created.json()
    assert out["status"] == "scheduled" and out["source"] == "staff"
    assert out["trial_time"] == "18:30" and Decimal(out["price"]) == Decimal("150")
    assert out["newcomer"] is True
    minor = admin_client.post(
        "/api/v1/trials",
        json={"person": {"first_name": "Без", "last_name": "Батьків", "birth_date": _born(9)}},
    )
    assert minor.status_code == 422
    again = admin_client.post(
        "/api/v1/trials", json={"athlete_id": out["athlete_id"], "trial_time": "25:99"}
    )
    assert again.status_code == 422 and "trial_time" in again.json()["errors"]
    again = admin_client.post("/api/v1/trials", json={"athlete_id": out["athlete_id"]})
    assert again.status_code == 201 and again.json()["status"] == "requested"
    changed = admin_client.patch(f"/api/v1/trials/{out['id']}", json={"status": "no_show"})
    assert changed.json()["status"] == "no_show"
    assert (
        admin_client.patch(f"/api/v1/trials/{out['id']}", json={"status": "converted"}).status_code
        == 422
    )
    kinds = [type(e).__name__ for e in events]
    assert kinds == ["TrialRequested", "TrialRequested", "TrialStatusChanged"]


def test_staff_are_warned_about_an_athlete_of_the_club(
    admin_client: TestClient, db: Session
) -> None:
    known = admin_client.post(
        "/api/v1/athletes",
        json={
            "first_name": "Відома",
            "last_name": "Людина",
            "birth_date": _born(30),
            "phone": "+380631234567",
        },
    ).json()["id"]
    person = {
        "first_name": "Інша",
        "last_name": "Особа",
        "birth_date": _born(25),
        "phone": "063 123 45 67",
    }
    r = admin_client.post("/api/v1/trials", json={"person": person})
    assert r.status_code == 409 and [m["id"] for m in r.json()["duplicates"]] == [known]
    assert _count(db, Athlete) == 1 and _count(db, Trial) == 0
    r = admin_client.post(
        "/api/v1/trials", json={"person": person}, params={"confirm_duplicate": "true"}
    )
    assert r.status_code == 201, r.text
    # The form: the known athlete can be used instead, or the same button confirms.
    typed = {**person, "mode": "new", "phone": "+380631234567", "first_name": "Третя"}
    page = admin_client.post("/trials/new", data=typed)
    assert page.status_code == 409 and "data-duplicate-warning" in page.text
    assert f'href="/trials/new?athlete={known}"' in page.text and 'value="Третя"' in page.text
    token = re.search(r'name="confirm_duplicate" value="([0-9a-f]{32})"', page.text)
    assert token
    r = admin_client.post(
        "/trials/new",
        data={**typed, "confirm_duplicate": token.group(1)},
        follow_redirects=False,
    )
    assert r.status_code == 303 and _count(db, Athlete) == 3
    # The one offered is chosen in the form, also when they have left the club.
    admin_client.patch(f"/api/v1/athletes/{known}", json={"status": "left"})
    form = admin_client.get("/trials/new", params={"athlete": known}).text
    assert f'<option value="{known}" selected>' in form
    assert f'value="{known}"' not in admin_client.get("/trials/new").text
    # A trial of the known athlete asks nothing.
    assert admin_client.post("/api/v1/trials", json={"athlete_id": known}).status_code == 201


def test_a_coach_is_not_told_who_the_hidden_match_of_a_trial_is(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Північ", [seed.coach.id])
    other = club(admin_client, "Південь")
    hidden = {"first_name": "Таємна", "last_name": "Людина", "birth_date": _born(30)}
    contact = {"phone": "+380631234567"}
    r = admin_client.post("/api/v1/athletes", json={**hidden, **contact, "member_club": other})
    secrets = (r.json()["id"], "Таємна", "Південь")
    for resource in ("trial", "athlete.core", "athlete.contacts"):
        set_level(admin_client, seed, resource, "write")
    person = {"first_name": "Інша", "last_name": "Особа", "birth_date": _born(25), **contact}
    answers = [
        coach_client.post("/api/v1/trials", json={"person": {**person, "member_club_id": mine}}),
        coach_client.post("/trials/new", data={**person, "mode": "new", "member_club_id": mine}),
    ]
    assert answers[0].json()["hidden_match"] is True and "data-duplicate-hidden" in answers[1].text
    for answer in answers:
        assert answer.status_code == 409
        assert not [secret for secret in secrets if secret in answer.text]


def test_quick_status_change_on_the_page(admin_client: TestClient, db: Session) -> None:
    created = admin_client.post(
        "/api/v1/trials",
        json={"person": {"first_name": "Швидкий", "last_name": "Статус", "birth_date": _born(30)}},
    ).json()
    page = admin_client.get("/trials")
    assert page.status_code == 200 and "Швидкий" in page.text
    r = admin_client.post(
        f"/trials/{created['id']}/status",
        data={"status": "attended", "back": "/trials?status=requested"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/trials?status=requested"
    htmx = admin_client.post(
        f"/trials/{created['id']}/status",
        data={"status": "declined"},
        headers={"HX-Request": "true"},
    )
    assert htmx.status_code == 200 and 'data-trial-status="declined"' in htmx.text
    form = admin_client.get("/trials/new")
    assert form.status_code == 200 and "data-trial-form" in form.text
    r = admin_client.post(
        "/trials/new",
        data={"mode": "new", "first_name": "", "last_name": "", "birth_date": ""},
    )
    assert r.status_code == 422 and "data-error-summary" in r.text


def test_module_switched_off(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    token = _link(admin_client)
    club_id = db.scalar(select(Club.id).where(Club.slug == "test-club"))
    assert club_id is not None
    ModuleAccess(db, club_id).set("trials", "*", False)
    db.commit()
    assert admin_client.get("/trials").status_code == 404
    assert admin_client.get("/api/v1/trials").status_code == 404
    assert 'href="/trials"' not in admin_client.get("/").text
    with _anon(app) as c:
        assert c.get(f"/trial/{token}").status_code == 404
        assert c.get(f"/api/v1/trials/public/{token}").status_code == 404


# ---- conversion ---------------------------------------------------------------------------


def _membership(db: Session, athlete_id: str, start: date) -> None:
    from app.modules.membership.models import Membership, MembershipPlan

    athlete = db.get(Athlete, athlete_id)
    assert athlete is not None
    plan = db.scalar(select(MembershipPlan).where(MembershipPlan.club_id == athlete.club_id))
    if plan is None:
        plan = MembershipPlan(club_id=athlete.club_id, name="Місяць", price=Decimal("100"))
        db.add(plan)
        db.flush()
    db.add(
        Membership(
            club_id=athlete.club_id,
            athlete_id=athlete_id,
            plan_id=plan.id,
            start_date=start,
            end_date=start + timedelta(days=30),
            price=Decimal("100"),
        )
    )
    db.commit()


def _trial_on(admin: TestClient, last: str, first_contact: date) -> dict[str, Any]:
    r = admin.post(
        "/api/v1/trials",
        json={
            "person": {"first_name": "Тест", "last_name": last, "birth_date": _born(30)},
            "first_contact_on": first_contact.isoformat(),
            "trial_date": first_contact.isoformat(),
        },
    )
    assert r.status_code == 201, r.text
    return dict(r.json())


def test_conversion_is_counted_from_the_first_contact(
    admin_client: TestClient, db: Session
) -> None:
    year = TODAY.year - 1
    bought = _trial_on(admin_client, "Купив", date(year, 10, 1))
    before = _trial_on(admin_client, "Мав", date(year, 10, 1))
    _trial_on(admin_client, "Думає", date(year, 10, 3))
    _membership(db, bought["athlete_id"], date(year, 10, 5))
    _membership(db, before["athlete_id"], date(year, 9, 1))
    period = {"date_from": f"{year}-09-01", "date_to": f"{year}-10-31"}
    stats = admin_client.get("/api/v1/trials/stats", params=period).json()
    # «Мав» was a member before the trial: a request, but not a newcomer (the badge rule).
    assert stats["requests"] == 3 and stats["newcomers"] == 2
    assert stats["converted"] == 1
    assert stats["conversion_rate"] == pytest.approx(50.0)
    assert stats["median_days_to_membership"] == 4
    statuses = {
        t["athlete_name"]: t["status"]
        for t in admin_client.get("/api/v1/trials", params=period).json()
    }
    assert statuses == {
        "Купив Тест": "converted",
        "Мав Тест": "scheduled",
        "Думає Тест": "scheduled",
    }
    page = admin_client.get("/trials", params={"from": f"{year}-09-01", "to": f"{year}-10-31"})
    assert "Купили абонемент: 1 з 2 (50 %)" in page.text
    # A membership of a newcomer of today takes the badge away.
    fresh = _trial_on(admin_client, "Свіжий", TODAY)
    assert fresh["newcomer"] is True
    _membership(db, fresh["athlete_id"], TODAY)
    assert admin_client.get(f"/api/v1/trials/{fresh['id']}").json()["newcomer"] is False


def test_the_list_filtered_to_the_newcomers_of_a_period(
    admin_client: TestClient, db: Session
) -> None:
    year = TODAY.year - 1
    first = _trial_on(admin_client, "Новий", date(year, 10, 2))
    member = _trial_on(admin_client, "Мав", date(year, 10, 3))
    _membership(db, member["athlete_id"], date(year, 9, 1))
    earlier = _trial_on(admin_client, "Раніше", date(year, 9, 20))
    # A second trial of the newcomer and of the one who came first in September.
    for athlete_id in (first["athlete_id"], earlier["athlete_id"]):
        r = admin_client.post(
            "/api/v1/trials",
            json={
                "athlete_id": athlete_id,
                "first_contact_on": f"{year}-10-10",
                "trial_date": f"{year}-10-10",
            },
        )
        assert r.status_code == 201, r.text
    period = {"date_from": f"{year}-10-01", "date_to": f"{year}-10-31"}
    every = admin_client.get("/api/v1/trials", params=period).json()
    assert len(every) == 4
    only = admin_client.get("/api/v1/trials", params={**period, "newcomers": "true"}).json()
    # The newcomer's first trial only: «Мав» was a member, «Раніше» came in September.
    assert [t["id"] for t in only] == [first["id"]]
    stats = admin_client.get("/api/v1/trials/stats", params=period).json()
    assert stats["newcomers"] == len(only)
    page = admin_client.get(
        "/trials", params={"from": f"{year}-10-01", "to": f"{year}-10-31", "newcomers": "1"}
    ).text
    assert re.findall(r'data-trial-row="([^"]+)"', page) == [first["id"]]
    assert re.search(r'name="newcomers" value="1" checked', page)
    plain = admin_client.get("/trials", params={"from": f"{year}-10-01", "to": f"{year}-10-31"})
    assert len(re.findall(r"data-trial-row=", plain.text)) == 4
    assert not re.search(r'name="newcomers" value="1" checked', plain.text)


def test_two_trials_on_the_first_day_give_one_newcomer_row(admin_client: TestClient) -> None:
    year = TODAY.year - 1
    first = _trial_on(admin_client, "Двічі", date(year, 10, 2))
    r = admin_client.post(
        "/api/v1/trials",
        json={
            "athlete_id": first["athlete_id"],
            "first_contact_on": f"{year}-10-02",
            "trial_date": f"{year}-10-02",
        },
    )
    assert r.status_code == 201, r.text
    period = {"date_from": f"{year}-10-01", "date_to": f"{year}-10-31", "newcomers": "true"}
    only = admin_client.get("/api/v1/trials", params=period).json()
    assert [t["id"] for t in only] == [first["id"]]


def test_the_program_converts_a_trial_once_and_names_no_user(
    admin_client: TestClient, db: Session, events: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.models import AuditLog
    from app.modules.trials import service as trials_service

    year = TODAY.year - 1
    trial = _trial_on(admin_client, "Купив", date(year, 10, 1))
    club_id = db.scalar(select(Club.id).where(Club.slug == "test-club"))
    assert club_id is not None
    # A second request has read the trial before the first one converts it.
    late = get_db().session()
    try:
        stale = late.get(Trial, trial["id"])
        assert stale is not None and stale.status == "scheduled"
        _membership(db, trial["athlete_id"], date(year, 10, 5))
        events.clear()
        # Opening the page converts it: the program's change, not the viewer's.
        r = admin_client.get("/api/v1/trials", params={"date_from": f"{year}-10-01"})
        assert r.status_code == 200
        assert trials_service.sync_conversions(late, club_id) == 0
        late.commit()
    finally:
        late.close()
    changes = [e for e in events if isinstance(e, TrialStatusChanged)]
    assert len(changes) == 1
    assert changes[0].actor_id is None and changes[0].new_status == "converted"
    logged = list(
        db.scalars(
            select(AuditLog).where(AuditLog.entity_id == trial["id"], AuditLog.action == "update")
        )
    )
    assert [(a.actor_id, a.changes) for a in logged] == [
        (None, {"status": ["scheduled", "converted"]})
    ]
    # The hourly job: a club that fails does not undo the conversions of another club.
    other = Club(name="Other Club", slug="other-club")
    db.add(other)
    db.commit()
    again = _trial_on(admin_client, "Ще", date(year, 10, 1))
    _membership(db, again["athlete_id"], date(year, 10, 7))
    real = trials_service.sync_conversions

    def failing(session: Session, cid: str) -> int:
        if cid == other.id:
            raise RuntimeError("boom")
        return real(session, cid)

    monkeypatch.setattr(trials_service, "sync_conversions", failing)
    job = get_db().session()
    try:
        trials_service.hourly_sync(job)
    finally:
        job.close()
    db.expire_all()
    assert db.get(Trial, again["id"]).status == "converted"  # type: ignore[union-attr]


def test_a_membership_from_the_day_of_the_trial_is_a_conversion(
    admin_client: TestClient, db: Session
) -> None:
    """The owner's rule: whoever buys a membership right after the trial, the same
    day, is the trial's conversion; a membership from before the first contact is not."""
    year = TODAY.year - 1
    same_day = _trial_on(admin_client, "Одразу", date(year, 10, 1))
    earlier = _trial_on(admin_client, "Раніше", date(year, 10, 1))
    _membership(db, same_day["athlete_id"], date(year, 10, 1))
    _membership(db, earlier["athlete_id"], date(year, 9, 30))
    admin_client.get("/api/v1/trials", params={"date_from": f"{year}-10-01"})
    assert admin_client.get(f"/api/v1/trials/{same_day['id']}").json()["status"] == "converted"
    assert admin_client.get(f"/api/v1/trials/{earlier['id']}").json()["status"] == "scheduled"


def test_conversion_is_not_claimed_without_memberships(
    admin_client: TestClient, db: Session
) -> None:
    _trial_on(admin_client, "Без", TODAY)
    club_id = db.scalar(select(Club.id).where(Club.slug == "test-club"))
    assert club_id is not None
    ModuleAccess(db, club_id).set("membership", "*", False)
    db.commit()
    stats = admin_client.get("/api/v1/trials/stats").json()
    assert stats["requests"] == 1 and stats["converted"] is None
    assert "Абонементи в клубі вимкнено" in admin_client.get("/trials").text


def test_deleted_trial_goes_to_the_trash(admin_client: TestClient, db: Session) -> None:
    out = _trial_on(admin_client, "Видалений", TODAY)
    assert admin_client.delete(f"/api/v1/trials/{out['id']}").status_code == 204
    assert admin_client.get(f"/api/v1/trials/{out['id']}").status_code == 404
    trial = db.get(Trial, out["id"])
    assert trial is not None and trial.deleted_at is not None
    assert trial.deleted_at <= utcnow().replace(tzinfo=trial.deleted_at.tzinfo)


def test_the_cabinet_does_not_see_trials(app: FastAPI, admin_client: TestClient) -> None:
    from tests.api.test_portal import _athlete, _invite, _join

    aid = _athlete(admin_client, "Кабінетний", date(TODAY.year - 20, 3, 3))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "trial-cabinet")
    assert c.get("/trials").status_code == 403
    assert c.get("/api/v1/trials").status_code == 403
    assert c.get("/trials/links").status_code == 403
    assert 'href="/trials"' not in c.get("/my").text


# ---- review: the refused side of the access rules and the per-link limit -------------------


def test_the_link_limit_refuses_requests_from_other_addresses(
    app: FastAPI, admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.trials.public import PER_LINK_HOUR

    token = _link(admin_client)
    with _anon(app) as c:
        assert _send(c, token, _person()).status_code == 303
    first = db.scalars(select(Trial)).one()
    # Requests through the same link from other addresses (no address hash of this one).
    for _ in range(PER_LINK_HOUR - 1):
        db.add(
            Trial(
                club_id=first.club_id,
                athlete_id=first.athlete_id,
                member_club_id=first.member_club_id,
                source="public_form",
                first_contact_on=first.first_contact_on,
                status="requested",
                link_id=first.link_id,
            )
        )
    db.commit()
    with _anon(app) as c:
        r = _send(c, token, _person(phone="+380504440000", email="late@example.com"))
        assert r.status_code == 429
    assert _count(db, Trial) == PER_LINK_HOUR
    from app.modules.trials import public

    clock_was_ahead(monkeypatch, public)
    with _anon(app) as c:
        r = _send(c, token, _person(phone="+380504440000", email="late@example.com"))
        assert r.status_code == 303


def test_another_club_cannot_switch_off_or_read_a_link(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    token = _link(admin_client)
    link_id = db.scalar(select(TrialLink.id).where(TrialLink.token == token))
    other = Club(name="Other Club", slug="other-club")
    db.add(other)
    db.flush()
    add_user(db, other, "other-admin", ADMIN_PASSWORD, Role.ADMIN)
    db.commit()
    with TestClient(app) as c:
        web_login(c, "other-admin", ADMIN_PASSWORD)
        assert c.delete(f"/api/v1/trials/links/{link_id}").status_code == 404
        assert c.post(f"/trials/links/{link_id}/off", follow_redirects=False).status_code == 404
        assert token not in c.get("/trials/links").text
        assert all(token not in link["url"] for link in c.get("/api/v1/trials/links").json())
    with _anon(app) as c:
        assert c.get(f"/trial/{token}").status_code == 200


def test_a_coach_with_write_cannot_touch_a_trial_of_another_member_club(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    club(admin_client, "Клуб Схід", [seed.coach.id])
    west = club(admin_client, "Клуб Захід")
    with _anon(app) as c:
        assert _send(c, _link(admin_client, west), _person()).status_code == 303
    trial_id = db.scalar(select(Trial.id))
    assert set_level(admin_client, seed, "trial", "write") == 204
    assert coach_client.get("/api/v1/trials").json() == []
    assert coach_client.get(f"/api/v1/trials/{trial_id}").status_code == 404
    assert coach_client.get(f"/trials/{trial_id}").status_code == 404
    r = coach_client.patch(f"/api/v1/trials/{trial_id}", json={"status": "declined"})
    assert r.status_code == 404
    r = coach_client.post(f"/trials/{trial_id}/status", data={"status": "declined"})
    assert r.status_code == 404
    assert coach_client.get("/api/v1/trials/stats").json()["requests"] == 0
    db.expire_all()
    assert db.get(Trial, trial_id).status == "requested"  # type: ignore[union-attr]


def test_an_anonymous_visitor_gets_nothing_of_the_staff_side(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    token = _link(admin_client)
    with _anon(app) as c:
        assert _send(c, token, _person()).status_code == 303
        trial_id = db.scalar(select(Trial.id))
        for path in ("/api/v1/trials", "/api/v1/trials/stats", "/api/v1/trials/links"):
            assert c.get(path).status_code == 401, path
        assert c.get(f"/api/v1/trials/{trial_id}").status_code == 401
        for path in ("/trials", "/trials/links", "/trials/new", f"/trials/{trial_id}"):
            r = c.get(path, follow_redirects=False)
            assert r.status_code in (302, 303) and "/login" in r.headers["location"], path
        # The thanks page and the form never show who is in the club.
        done = c.get(f"/trial/{token}/done").text
        form = c.get(f"/trial/{token}").text
        for text in (done, form):
            assert "Марко" not in text and "+380501234567" not in text


def test_what_the_person_typed_needs_the_right_to_read_contacts(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    east = club(admin_client, "Клуб Схід", [seed.coach.id])
    token = _link(admin_client, east)
    with _anon(app) as c:
        assert _send(c, token, _person()).status_code == 303
        assert _send(c, token, _person(first_name="Інший")).status_code == 303
    assert set_level(admin_client, seed, "trial", "read") == 204
    assert set_level(admin_client, seed, "athlete.contacts", "none") == 204
    listed = coach_client.get("/api/v1/trials").json()
    assert len(listed) == 2
    assert all(t["request_data"] is None for t in listed)
    assert "+380501234567" not in coach_client.get("/trials").text
    assert 'data-copy="+380501234567"' in admin_client.get("/trials").text
    shown = [t for t in admin_client.get("/api/v1/trials").json() if t["request_data"]]
    assert len(shown) == 1 and shown[0]["request_data"]["first_name"] == "Інший"


def test_a_preferred_day_in_the_past_is_refused(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    token = _link(admin_client)
    with _anon(app) as c:
        past = str(TODAY - timedelta(days=1))
        assert _send(c, token, _person(preferred_date=past)).status_code == 422
        assert _send(c, token, _person(preferred_date=str(TODAY))).status_code == 303
    trial = db.scalars(select(Trial)).one()
    assert trial.trial_date == TODAY == trial.first_contact_on


# ---- after the QA review ------------------------------------------------------------------


def test_the_required_field_message_is_the_approved_wording() -> None:
    """W-23: «Обов'язкове поле», the same words as core's ``validation.required``."""
    import json

    root = Path(__file__).resolve().parents[2]
    core = json.loads((root / "locale" / "uk.json").read_text(encoding="utf-8"))
    own = json.loads(
        (root / "app" / "modules" / "trials" / "locale" / "uk.json").read_text(encoding="utf-8")
    )
    assert own["trials.error.required"] == core["validation.required"] == "Обов'язкове поле"


def test_requests_wait_for_each_other_between_the_rate_check_and_the_commit(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    """Parallel requests cannot all pass the rate check before one of them is stored."""
    import threading

    from app.modules.trials.public import SUBMIT_LOCK

    token = _link(admin_client)
    answers: list[int] = []
    with _anon(app) as c:
        form = c.get(f"/api/v1/trials/public/{token}")
        headers = {"X-CSRF-Token": form.json()["csrf_token"]}
        body = {k: v for k, v in _person().items() if k != "consent"} | {"consent": True}

        def send() -> None:
            r = c.post(f"/api/v1/trials/public/{token}", json=body, headers=headers)
            answers.append(r.status_code)

        with SUBMIT_LOCK:
            sender = threading.Thread(target=send)
            sender.start()
            sender.join(timeout=0.5)
            assert sender.is_alive() and answers == []  # waits for the lock
            assert _count(db, Trial) == 0
        sender.join(timeout=10)
    assert answers == [202]
    assert _count(db, Trial) == 1


# ---- QA review: edges of the person, the newcomer window and the coach's rights ------------


def test_qa_a_minor_needs_a_parent_s_name_too(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    token = _link(admin_client)
    athletes = _count(db, Athlete)
    with _anon(app) as c:
        r = _send(c, token, _person(birth_date=_born(10), parent_phone="0671112233"))
        assert r.status_code == 422
        assert "f-parent_name" in r.text
    assert _count(db, Trial) == 0
    assert _count(db, Athlete) == athletes


def test_qa_a_phone_typed_another_way_is_the_same_person(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    token = _link(admin_client)
    with _anon(app) as c:
        first = _send(c, token, _person())
        athletes = _count(db, Athlete)
        second = _send(c, token, _person(phone="050 123 45 67", email="another@example.com"))
    assert first.status_code == second.status_code == 303
    assert _count(db, Athlete) == athletes
    trials = list(db.scalars(select(Trial).order_by(Trial.created_at)))
    assert len(trials) == 2 and trials[0].athlete_id == trials[1].athlete_id
    assert trials[1].possible_duplicate is True


def test_qa_the_newcomer_badge_lasts_the_club_s_number_of_days(
    admin_client: TestClient, db: Session
) -> None:
    r = admin_client.put("/api/v1/admin/options", json={"key": "trials.newcomer_days", "value": 10})
    assert r.status_code == 200, r.text
    inside = _trial_on(admin_client, "Межа", TODAY - timedelta(days=10))
    outside = _trial_on(admin_client, "Давній", TODAY - timedelta(days=11))
    assert inside["newcomer"] is True
    assert outside["newcomer"] is False
    # A later trial does not make an old contact a newcomer again: the first contact counts.
    again = admin_client.post("/api/v1/trials", json={"athlete_id": outside["athlete_id"]})
    assert again.status_code == 201 and again.json()["newcomer"] is False


def test_qa_a_coach_who_may_not_create_athletes_cannot_add_a_new_person(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    assert set_level(admin_client, seed, "trial", "write") == 204
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    athletes = _count(db, Athlete)
    r = coach_client.post(
        "/api/v1/trials",
        json={"person": {"first_name": "Без", "last_name": "Права", "birth_date": _born(30)}},
    )
    assert r.status_code == 403, r.text
    assert _count(db, Athlete) == athletes
    assert _count(db, Trial) == 0


def test_qa_an_anonymous_visitor_cannot_use_the_staff_api_or_an_unknown_link(
    app: FastAPI, admin_client: TestClient
) -> None:
    _link(admin_client)
    with _anon(app) as c:
        assert c.get("/trial/" + "x" * 43).status_code == 404
        assert c.get("/api/v1/trials/public/" + "x" * 43).status_code == 404
        assert c.get("/api/v1/trials/links").status_code in (401, 403)
        assert c.get("/api/v1/trials/stats").status_code in (401, 403)


def test_a_parent_s_phone_for_a_second_child_makes_a_second_athlete(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    """QA (D4): a parent types their own phone for each of two children. The second child
    is another person (another birth date): an athlete of their own, marked for the staff
    with the athlete that has the same contact; the answer stays the same."""
    token = _link(admin_client)
    parent = {"parent_name": "Батько Тестовий", "parent_phone": "+380671112233"}
    with _anon(app) as c:
        first = _send(c, token, _person(first_name="Старший", birth_date=_born(12), **parent))
        athletes = _count(db, Athlete)
        second = _send(c, token, _person(first_name="Молодший", birth_date=_born(9), **parent))
        assert c.get(first.headers["location"]).text == c.get(second.headers["location"]).text
    assert first.status_code == second.status_code == 303
    assert _count(db, Athlete) == athletes + 1
    trials = list(db.scalars(select(Trial).order_by(Trial.created_at)))
    assert len(trials) == 2 and trials[0].athlete_id != trials[1].athlete_id
    assert trials[0].possible_duplicate is False
    assert trials[1].possible_duplicate is True
    assert trials[1].request_data == {"similar_athlete_id": trials[0].athlete_id}
    younger = db.get(Athlete, trials[1].athlete_id)
    assert younger is not None and younger.first_name == "Молодший"
    page = admin_client.get("/trials").text
    assert "data-trial-similar" in page and f"/athletes/{trials[0].athlete_id}" in page
    # The same child again (same contact and birth date) is attached to their own record.
    with _anon(app) as c:
        again = _send(c, token, _person(first_name="Молодший", birth_date=_born(9), **parent))
        assert again.status_code == 303
    db.expire_all()
    third = db.scalars(select(Trial).order_by(Trial.created_at.desc()).limit(1)).one()
    assert third.athlete_id == trials[1].athlete_id and third.possible_duplicate is True
    assert _count(db, Athlete) == athletes + 1


def test_the_link_to_the_similar_athlete_needs_the_right_to_read_contacts(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    east = club(admin_client, "Клуб Схід", [seed.coach.id])
    token = _link(admin_client, east)
    with _anon(app) as c:
        assert _send(c, token, _person()).status_code == 303
        assert _send(c, token, _person(birth_date=_born(40))).status_code == 303
    assert set_level(admin_client, seed, "trial", "read") == 204
    assert set_level(admin_client, seed, "athlete.contacts", "none") == 204
    listed = coach_client.get("/api/v1/trials").json()
    assert len(listed) == 2 and all(t["request_data"] is None for t in listed)
    assert "data-trial-similar" not in coach_client.get("/trials").text


def test_a_bought_membership_is_not_undone_by_a_tap_on_the_button(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    """The program sets «Купив абонемент» itself. The list of statuses begins with that
    status, which cannot be sent, and not with «Заявка», which looked like the present one."""
    with _anon(app) as c:
        _send(c, _link(admin_client), _person())
    trial = db.scalars(select(Trial)).one()
    chosen = '<option value="" selected disabled>Купив абонемент</option>'
    assert chosen not in admin_client.get("/trials").text
    trial.status = "converted"
    db.commit()
    assert chosen in admin_client.get("/trials").text


def _shown(client: TestClient, **params: str) -> list[str]:
    page = client.get("/trials", params=params)
    assert page.status_code == 200, page.text
    return re.findall(r'data-trial-row="([^"]+)"', page.text)


def test_the_trials_are_found_and_filtered(app: FastAPI, admin_client: TestClient) -> None:
    home = club(admin_client, "Клуб Схід")
    with _anon(app) as c:
        _send(c, _link(admin_client, home), _person(last_name="Мар'яненко"))
    asked = _shown(admin_client)
    ours = _trial_on(admin_client, "Записаний", TODAY)["id"]
    assert _shown(admin_client, q="мар\u2019ян марко") == asked
    assert _shown(admin_client, q="0501234567") == asked  # by the phone
    assert _shown(admin_client, source="public_form") == asked
    assert _shown(admin_client, source="staff") == [ours]
    assert _shown(admin_client, status="scheduled") == [ours]
    assert _shown(admin_client, q="100%") == []
    nothing = admin_client.get("/trials?q=немає").text
    assert 'mt-2" href="/trials" data-filter-reset' in nothing
    assert "data-trial-stats" in nothing  # the numbers are of the period
    # Older links wrote it in another way.
    assert set(_shown(admin_client, newcomers="true")) == {ours, *asked}


def test_the_trials_have_pages_that_keep_the_filter(admin_client: TestClient) -> None:
    for n in range(22):
        _trial_on(admin_client, f"Сторінка{n:02}", TODAY)
    _trial_on(admin_client, "Інший", TODAY)
    page = admin_client.get("/trials", params={"q": "сторінка", "status": "scheduled"}).text
    assert page.count("data-trial-row=") == 20
    assert "&amp;status=scheduled&amp;page=2" in page
    assert len(_shown(admin_client, q="сторінка", status="scheduled", page="2")) == 2
    assert len(_shown(admin_client, page="all")) == 23


def test_a_coach_finds_only_the_trials_they_see(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    east, west = club(admin_client, "Схід", [seed.coach.id]), club(admin_client, "Захід")
    with _anon(app) as c:
        _send(c, _link(admin_client, east), _person(last_name="Східний"))
        _send(
            c,
            _link(admin_client, west),
            _person(last_name="Західний", phone="+380671112233", email="w@example.com"),
        )
    set_level(admin_client, seed, "trial", "read")
    set_level(admin_client, seed, "athlete.contacts", "none")
    own = _shown(coach_client)
    assert len(own) == 1 and _shown(coach_client, q="східний") == own
    assert _shown(coach_client, q="західний") == []
    assert _shown(coach_client, member_club=west) == own  # not offered, so no filter
    assert _shown(coach_client, q="0501234567") == []  # no right to the contacts
    set_level(admin_client, seed, "athlete.contacts", "read")
    assert _shown(coach_client, q="0501234567") == own


def test_a_name_is_looked_for_among_all_the_trials(admin_client: TestClient) -> None:
    old = _trial_on(admin_client, "Давній", TODAY - timedelta(days=200))["id"]
    new = _trial_on(admin_client, "Новий", TODAY)["id"]
    assert _shown(admin_client, q="давній") == [old]
    since = (TODAY - timedelta(days=5)).isoformat()
    assert _shown(admin_client, q="давній", **{"from": since}) == []
    # One end of the dates alone leaves the other open.
    assert _shown(admin_client, to=since) == [old]
    assert set(_shown(admin_client, **{"from": "2000-01-01"})) == {old, new}
    # The numbers above say that they are of the period and of everybody.
    assert "data-stats-whole" in admin_client.get("/trials?q=давній").text
    assert "data-stats-whole" not in admin_client.get("/trials").text
    assert new in _shown(admin_client)
