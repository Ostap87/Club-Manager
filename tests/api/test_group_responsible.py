"""A group has a coach or, without one, a responsible person (owner's decisions of
19.12.2026): an account registered in the club (staff or a personal cabinet) with contact
details. A coach who creates a group leads it. Groups made before the rule got their
creator as the coach (groups_0004) where possible; the rest are marked and cannot be
saved without one. The schedule and the plans name the responsible person of a group
without a coach."""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path
from types import ModuleType
from typing import Any

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core import migrate
from app.core.context import Actor, ClubContext
from app.core.db import Base
from app.core.errors import ValidationFailed
from app.core.models import Role, User, UserClub
from app.core.rbac.service import PermissionService
from app.modules.athletes.models import Athlete
from app.modules.groups.models import TrainingGroup
from app.modules.groups.service import GroupService
from app.modules.profiles.models import UserProfile
from tests.api.conftest_b import athlete, club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_admin_rights import _club_b
from tests.api.test_groups import _slot
from tests.api.test_superadmin_pickers_groups_mail import _options, _others
from tests.conftest import Seed, add_user, make_settings, page_csrf

API = "/api/v1/groups"
PASSWORD = "Responsible-Pass-2026!"


def _post(client: TestClient, home: str, name: str, **body: Any) -> Any:
    return client.post(API, json={"name": name, "member_club_id": home, **body})


def _errors(r: Any) -> dict[str, str]:
    assert r.status_code == 422, r.text
    return dict(r.json()["errors"])


def _web(client: TestClient, url: str, **fields: str) -> Any:
    data = {"csrf_token": page_csrf(client, url), "color": "sky", **fields}
    return client.post(url, data=data, follow_redirects=False)


def _person(
    db: Session, seed: Seed, username: str, role: Role = Role.COACH, email: str | None = None
) -> User:
    """An account of the test club; ``email`` gives it contact details."""
    user = add_user(db, seed.club, username, PASSWORD, role)
    user.email = email
    db.commit()
    return user


def _disabled(html: str, name: str) -> set[str]:
    """The values a <select name=...> of the page shows disabled (no contact details)."""
    select_html = html.split(f'name="{name}"', 1)[1].split("</select>", 1)[0]
    return {
        part.split('"', 1)[0]
        for part in select_html.split('<option value="')[1:]
        if "data-no-contact" in part.split(">", 1)[0]
    }


# ---- the rule -----------------------------------------------------------------------------


def test_a_group_needs_a_coach_or_a_registered_responsible_person(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Правило", [seed.coach.id])
    keeper = _person(db, seed, "keeper", email="keeper@example.test")
    # Neither: refused on the coach field (the form's summary links to it).
    assert _errors(_post(admin_client, home, "Нікого")) == {
        "coach_user_id": "groups.error.coach_or_responsible"
    }
    led = _post(admin_client, home, "З тренером", coach_user_id=seed.coach.id)
    assert led.status_code == 201 and led.json()["unattended"] is False
    rented = _post(admin_client, home, "Оренда", responsible_user_id=keeper.id).json()
    assert rented["coach_user_id"] is None and rented["responsible_user_id"] == keeper.id
    # Nobody else than an account of the club: an unknown id is refused.
    assert _errors(
        _post(admin_client, home, "Б", responsible_user_id="01NOBODY0000000000000000000")
    ) == {"responsible_user_id": "groups.error.responsible"}
    # An outside person by name and phone is no more: the API does not take the fields.
    stray = {"responsible_name": "Хтось", "responsible_phone": "+380500000000"}
    assert _post(admin_client, home, "Б", **stray).status_code == 422
    assert "responsible_name" not in rented and "responsible_phone" not in rented
    # Update: the coach cannot be taken away without naming a responsible person.
    gid = led.json()["id"]
    r = admin_client.patch(f"{API}/{gid}", json={"coach_user_id": ""})
    assert _errors(r) == {"coach_user_id": "groups.error.coach_or_responsible"}
    r = admin_client.patch(
        f"{API}/{gid}", json={"coach_user_id": None, "responsible_user_id": keeper.id}
    )
    assert r.status_code == 200 and r.json()["coach_user_id"] is None
    r = admin_client.patch(f"{API}/{gid}", json={"responsible_user_id": ""})
    assert _errors(r) == {"coach_user_id": "groups.error.coach_or_responsible"}


def test_a_person_without_contact_details_is_refused(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Контакти")
    silent = _person(db, seed, "silent")
    form = admin_client.get("/schedule/groups/new").text
    # Offered disabled, with the reason; the server refuses him all the same.
    assert silent.id in _disabled(form, "responsible_user_id")
    assert "(немає пошти чи телефону)" in form
    r = _post(admin_client, home, "Тиха", responsible_user_id=silent.id)
    assert _errors(r) == {"responsible_user_id": "groups.error.responsible_contact"}
    r = _web(
        admin_client,
        "/schedule/groups/new",
        name="Тиха",
        member_club_id=home,
        responsible_user_id=silent.id,
    )
    assert r.status_code == 422 and "Спершу вона має додати електронну пошту або телефон" in r.text
    # A phone in his profile is enough (while the profiles module is on).
    profile = UserProfile(club_id=seed.club.id, user_id=silent.id, phone="+380501112233")
    db.add(profile)
    db.commit()
    assert silent.id not in _disabled(
        admin_client.get("/schedule/groups/new").text, "responsible_user_id"
    )
    r = _post(admin_client, home, "Тиха", responsible_user_id=silent.id)
    assert r.status_code == 201, r.text
    gid = r.json()["id"]
    disable_module(admin_client, "profiles")
    r = _post(admin_client, home, "Ще тиха", responsible_user_id=silent.id)
    assert _errors(r) == {"responsible_user_id": "groups.error.responsible_contact"}
    # The group he answers for already keeps him: saving it is not refused.
    form = admin_client.get(f"/schedule/groups/{gid}/edit").text
    assert silent.id in _options(form, "responsible_user_id")
    assert silent.id not in _disabled(form, "responsible_user_id")
    r = admin_client.patch(f"{API}/{gid}", json={"note": "далі"})
    assert r.status_code == 200 and r.json()["responsible_user_id"] == silent.id


def test_a_personal_cabinet_may_answer_for_a_group(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Кабінети")
    parent = _person(db, seed, "parent_acc", Role.ATHLETE, email="parent@example.test")
    r = _post(admin_client, home, "Батьківська", responsible_user_id=parent.id)
    assert r.status_code == 201 and r.json()["responsible_user_id"] == parent.id
    # A cabinet is never a coach.
    assert "coach_user_id" in _errors(_post(admin_client, home, "Б", coach_user_id=parent.id))
    # An athlete's own cabinet without an e-mail: the athlete's phone is enough.
    own = _person(db, seed, "athlete_acc", Role.ATHLETE)
    aid = athlete(admin_client, "Кабінетний", home)
    record = db.get(Athlete, aid)
    assert record is not None
    membership = db.scalars(select(UserClub).where(UserClub.user_id == own.id)).one()
    membership.athlete_id = aid
    db.commit()
    assert _errors(_post(admin_client, home, "Своя", responsible_user_id=own.id)) == {
        "responsible_user_id": "groups.error.responsible_contact"
    }
    record.phone = "+380671112233"
    db.commit()
    r = _post(admin_client, home, "Своя", responsible_user_id=own.id)
    assert r.status_code == 201, r.text


def test_schedule_and_plans_name_the_responsible_person(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Сторінки")
    keeper = _person(db, seed, "hall_keeper", email="hall@example.test")
    keeper.display_name = "Черговий Залу"
    db.commit()
    rented = _post(admin_client, home, "Оренда", responsible_user_id=keeper.id).json()
    _slot(admin_client, rented["id"])
    named = "Відповідальна особа: Черговий Залу"
    for url in (
        f"/schedule/groups/{rented['id']}",
        "/schedule/groups",
        "/schedule",
        "/schedule/plans",
    ):
        assert named in admin_client.get(url).text, url
    # With a coach, the coach is named on the schedule and the plans instead.
    r = admin_client.patch(f"{API}/{rented['id']}", json={"coach_user_id": seed.coach.id})
    assert r.status_code == 200, r.text
    for url in ("/schedule", "/schedule/plans", "/schedule/groups"):
        page = admin_client.get(url).text
        assert named not in page and seed.coach.display_name in page, url


def test_the_web_form_names_the_responsible_person(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Форма", [seed.coach.id])
    keeper = _person(db, seed, "form_keeper", email="form@example.test")
    new = "/schedule/groups/new"
    r = _web(admin_client, new, name="Порожня", member_club_id=home)
    assert r.status_code == 422 and 'href="#f-coach_user_id"' in r.text
    r = _web(admin_client, new, name="Своя", member_club_id=home, responsible_user_id=keeper.id)
    assert r.status_code == 303, r.text
    gid = r.headers["location"].rsplit("/", 1)[1]
    assert admin_client.get(f"{API}/{gid}").json()["responsible_user_id"] == keeper.id
    # Clearing him on the edit form of a group without a coach: refused.
    r = _web(
        admin_client,
        f"/schedule/groups/{gid}/edit",
        name="Своя",
        member_club_id=home,
        responsible_user_id="",
        is_active="1",
    )
    assert r.status_code == 422 and 'href="#f-coach_user_id"' in r.text


def test_a_coach_who_creates_a_group_leads_it(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Мій", [seed.coach.id])
    keeper = _person(db, seed, "coach_keeper", email="ck@example.test")
    assert set_level(admin_client, seed, "training.group", "write") == 204
    r = _post(coach_client, home, "Мої діти")
    assert r.status_code == 201 and r.json()["coach_user_id"] == seed.coach.id
    # The form picks him already, and an empty choice on it means him too.
    assert (
        f'<option value="{seed.coach.id}" selected>'
        in coach_client.get("/schedule/groups/new").text
    )
    r = _web(coach_client, "/schedule/groups/new", name="Вечірня", member_club_id=home)
    assert r.status_code == 303, r.text
    gid = r.headers["location"].rsplit("/", 1)[1]
    assert coach_client.get(f"{API}/{gid}").json()["coach_user_id"] == seed.coach.id
    # A coach who names a responsible person instead makes a group without a coach.
    r = _post(coach_client, home, "Оренда", responsible_user_id=keeper.id)
    assert r.status_code == 201 and r.json()["coach_user_id"] is None
    # An update is no creation: clearing the coach is refused, not turned into him.
    r = coach_client.patch(f"{API}/{gid}", json={"coach_user_id": ""})
    assert _errors(r) == {"coach_user_id": "groups.error.coach_or_responsible"}
    # An administrator is not made a coach by creating a group: he names one.
    deputy = _others(app, admin_client, db, seed)["deputy"]
    assert _errors(_post(deputy, home, "Адмінська")) == {
        "coach_user_id": "groups.error.coach_or_responsible"
    }


def test_a_responsible_person_nobody_else_may_see_is_kept(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    root = seed.admin  # the super-administrator
    root.email = "root@example.test"
    db.commit()
    home = club(admin_client, "Прихований")
    hidden = _post(admin_client, home, "Його", responsible_user_id=root.id).json()
    assert hidden["responsible_user_id"] == root.id
    led = _post(admin_client, home, "Веде він", coach_user_id=root.id).json()
    for who, c in _others(app, admin_client, db, seed).items():
        for url in ("/schedule/groups/new", f"/schedule/groups/{hidden['id']}/edit"):
            form = c.get(url).text
            assert root.id not in _options(form, "responsible_user_id"), (who, url)
            assert root.id not in _options(form, "coach_user_id"), (who, url)
        # A crafted choice of him is refused.
        r = _post(c, home, f"Х {who}", responsible_user_id=root.id)
        assert _errors(r) == {"responsible_user_id": "groups.error.responsible"}, who
        # Saving the form (his choice is empty there) or the API keeps him.
        r = _web(
            c,
            f"/schedule/groups/{hidden['id']}/edit",
            name="Його",
            member_club_id=home,
            responsible_user_id="",
            is_active="1",
        )
        assert r.status_code == 303, (who, r.text)
        r = c.patch(f"{API}/{hidden['id']}", json={"note": who})
        assert r.status_code == 200 and r.json()["responsible_user_id"] == root.id, who
        # The rule of #169 still holds: his group keeps him as its coach.
        r = _web(
            c,
            f"/schedule/groups/{led['id']}/edit",
            name="Веде він",
            member_club_id=home,
            coach_user_id="",
            is_active="1",
        )
        assert r.status_code == 303, (who, r.text)
        assert c.get(f"{API}/{led['id']}").json()["coach_user_id"] == root.id, who


def test_a_group_with_neither_is_marked_and_must_get_one(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Давня")
    old = TrainingGroup(club_id=seed.club.id, member_club_id=home, name="Без нікого")
    db.add(old)
    db.commit()
    assert admin_client.get(f"{API}/{old.id}").json()["unattended"] is True
    assert "data-unattended" in admin_client.get(f"/schedule/groups/{old.id}").text
    assert "data-unattended" in admin_client.get("/schedule/groups").text
    r = admin_client.patch(f"{API}/{old.id}", json={"name": "Нова назва"})
    assert _errors(r) == {"coach_user_id": "groups.error.coach_or_responsible"}
    r = admin_client.patch(f"{API}/{old.id}", json={"coach_user_id": seed.coach.id})
    assert r.status_code == 200 and r.json()["unattended"] is False
    assert "data-unattended" not in admin_client.get(f"/schedule/groups/{old.id}").text


def test_another_club_has_its_own_people(db: Session, seed: Seed) -> None:
    other, admin_b = _club_b(db)
    coach_b = add_user(db, other, "coach_b", "Coach-B-Pass-2026!", Role.COACH)
    seed.coach.email = "coach@example.test"
    db.commit()
    actor = Actor(admin_b.id, None, other.id, Role.ADMIN)
    svc = GroupService(db, ClubContext(other.id, actor), PermissionService(db, actor))
    mc = svc.clubs()
    raw = {"name": "Б", "member_club_id": mc[0].id if mc else ""}
    try:
        svc.create({**raw, "responsible_user_id": seed.coach.id})
    except ValidationFailed as exc:
        assert exc.errors.get("responsible_user_id") == "groups.error.responsible"
    else:  # pragma: no cover - the coach of club A is nobody club B may name
        raise AssertionError("club B named a coach of club A")
    assert coach_b.id in {u.id for u in svc.responsible_choices(None)}
    assert seed.coach.id not in {u.id for u in svc.responsible_choices(None)}


# ---- the migration ----------------------------------------------------------------------

NOW = "2026-01-01 00:00:00"


def _migration() -> ModuleType:
    path = (
        Path(__file__).resolve().parents[2]
        / "app/modules/groups/migrations/groups_0004_responsible.py"
    )
    spec = importlib.util.spec_from_file_location("groups_0004", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_makes_the_creator_the_coach_once(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    settings.ensure_dirs()
    cfg = migrate.alembic_config(settings)
    cfg.attributes["no_logging"] = True
    db = Path(str(cfg.get_main_option("sqlalchemy.url")).removeprefix("sqlite:///"))
    engine = create_engine(settings.db_url)
    command.upgrade(cfg, "heads")
    command.downgrade(cfg, "groups@groups_0003")
    with sqlite3.connect(db) as c:
        for cid in ("C1", "C2"):
            c.execute(
                "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
                " VALUES (?, ?, ?, '{}', ?, ?)",
                (cid, cid, cid.lower(), NOW, NOW),
            )
            c.execute(
                "INSERT INTO member_club (id, club_id, name, color, sort_order, is_active,"
                " created_at, updated_at) VALUES (?, ?, 'M', 'sky', 0, 1, ?, ?)",
                (f"M{cid}", cid, NOW, NOW),
            )
        # user, active, (club, role)
        for uid, active, club_id, role in (
            ("U1", 1, "C1", "coach"),  # still coaches in C1
            ("U2", 0, "C1", "coach"),  # switched off
            ("U3", 1, "C2", "admin"),  # staff of the other club only
            ("U4", 1, "C1", "athlete"),  # a parent's cabinet: not staff
            ("U5", 1, "C2", "coach"),
        ):
            c.execute(
                "INSERT INTO user (id, username, display_name, password_hash, is_active,"
                " is_superadmin, must_change_password, totp_enabled, created_at, updated_at)"
                " VALUES (?, ?, ?, 'x', ?, 0, 0, 0, ?, ?)",
                (uid, uid.lower(), uid, active, NOW, NOW),
            )
            c.execute(
                "INSERT INTO user_club (user_id, club_id, role, club_role, inherit_defaults,"
                " admin_rights) VALUES (?, ?, ?, ?, 1, 0)",
                (uid, club_id, role, "parent" if role == "athlete" else role),
            )
        # group, club, coach, creator (None: no create entry)
        groups = (
            ("G1", "C1", None, "U1"),  # assigned
            ("G2", "C1", None, None),  # nobody to assign
            ("G3", "C1", None, "U2"),  # creator switched off
            ("G4", "C1", None, "U3"),  # creator not staff of this club
            ("G5", "C1", None, "U4"),  # creator not staff
            ("G6", "C1", "U1", "U2"),  # has a coach: untouched
            ("G7", "C2", "U5", "U3"),  # the other club's group: untouched
        )
        for n, (gid, club_id, coach, creator) in enumerate(groups):
            c.execute(
                "INSERT INTO training_group (id, club_id, member_club_id, name, color,"
                " is_active, coach_user_id, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'sky', 1, ?, ?, ?)",
                (gid, club_id, f"M{club_id}", gid, coach, NOW, NOW),
            )
            if creator:
                c.execute(
                    "INSERT INTO audit_log (id, club_id, actor_id, action, entity_type,"
                    " entity_id, created_at) VALUES (?, ?, ?, 'create', 'training_group', ?, ?)",
                    (f"A{n}", club_id, creator, gid, NOW),
                )
        # A later update by someone else does not make him the creator.
        c.execute(
            "INSERT INTO audit_log (id, club_id, actor_id, action, entity_type, entity_id,"
            " created_at) VALUES ('B1', 'C1', 'U1', 'update', 'training_group', 'G2', ?)",
            (NOW,),
        )
        audit_before = c.execute("SELECT count(*) FROM audit_log").fetchone()[0]

    command.upgrade(cfg, "heads")

    def coaches() -> dict[str, str | None]:
        with sqlite3.connect(db) as c:
            return dict(c.execute("SELECT id, coach_user_id FROM training_group ORDER BY id"))

    expected = {
        "G1": "U1",
        "G2": None,
        "G3": None,
        "G4": None,
        "G5": None,
        "G6": "U1",
        "G7": "U5",
    }
    assert coaches() == expected
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM audit_log").fetchone()[0] == audit_before
    # A second run assigns nothing new.
    with engine.begin() as conn:
        assert _migration().assign_creators(conn) == (0, 4)
    assert coaches() == expected
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    command.downgrade(cfg, "groups@groups_0003")
    assert coaches() == expected  # the coaches it gave stay
    engine.dispose()
