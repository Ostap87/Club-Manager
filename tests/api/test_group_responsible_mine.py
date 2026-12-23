"""The responsible person's own groups and contacts (owner's decisions of 19.12.2026):
"Лише мої групи" also lists the groups a user answers for, not only those he coaches;
the group's page shows the responsible person's e-mail and phone to the club's staff and
nowhere else; a responsible person the viewer may not see (the super-administrator) is
named to nobody else, with his contacts. (The coach of the group is another matter: see
test_coach_contacts.)"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.context import Actor, ClubContext
from app.core.models import Role
from app.core.rbac.service import PermissionService
from app.modules.groups.service import GroupService
from app.modules.profiles.models import UserProfile
from tests.api.conftest_b import club
from tests.api.test_admin import set_level
from tests.api.test_admin_rights import _club_b, _signed_in
from tests.api.test_group_responsible import PASSWORD, _person, _post
from tests.api.test_groups import _slot
from tests.api.test_superadmin_pickers_groups_mail import _others
from tests.conftest import ADMIN_PASSWORD, Seed

EMAIL = "keeper@example.test"
PHONE = "+380509998877"


def _plan(client: TestClient, group_id: str, theme: str) -> None:
    r = client.put(f"/api/v1/groups/{group_id}/plan", json={"theme": theme})
    assert r.status_code == 200, r.text


def _names(client: TestClient, url: str, **params: str) -> set[str]:
    r = client.get(url, params=params)
    assert r.status_code == 200, r.text
    return {c["group_name"] for c in r.json()}


def _service(db: Session, seed: Seed, user_id: str, role: Role) -> GroupService:
    actor = Actor(user_id, None, seed.club.id, role)
    return GroupService(db, ClubContext(seed.club.id, actor), PermissionService(db, actor))


# ---- "Лише мої групи" -------------------------------------------------------------------


def test_my_groups_include_those_i_answer_for(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    keeper = _person(db, seed, "mine_keeper", email=EMAIL)
    home = club(admin_client, "Мої групи", [seed.coach.id, keeper.id])
    for resource in ("training.group", "training.plan"):
        body = {"user_id": keeper.id, "resource": resource, "level": "read"}
        assert admin_client.put("/api/v1/admin/permissions", json=body).status_code == 204
    rented = _post(admin_client, home, "Оренда Залу", responsible_user_id=keeper.id).json()
    _slot(admin_client, rented["id"])
    _plan(admin_client, rented["id"], "Тема оренди")
    c = _signed_in(app, "mine_keeper", PASSWORD)

    # Only a responsible person so far: he has own groups, the filter is offered.
    svc = _service(db, seed, keeper.id, Role.COACH)
    assert svc.leads_any() and [g.id for g in svc.groups(mine=True)] == [rented["id"]]
    assert 'name="mine"' in c.get("/schedule").text

    led = _post(admin_client, home, "Веде Сам", coach_user_id=keeper.id).json()
    foreign = _post(admin_client, home, "Чужа Група", coach_user_id=seed.coach.id).json()
    for g in (led, foreign):
        _slot(admin_client, g["id"])
        _plan(admin_client, g["id"], f"Тема {g['name']}")
    own = {"Оренда Залу", "Веде Сам"}

    # The API: the schedule and the plans of a week.
    assert _names(c, "/api/v1/schedule", mine="true") == own
    assert _names(c, "/api/v1/plans", mine="true") == own
    assert _names(c, "/api/v1/schedule") == own | {"Чужа Група"}
    # The pages.
    for url in ("/schedule?mine=1", "/schedule/plans?mine=1"):
        page = c.get(url).text
        assert all(n in page for n in own) and "Чужа Група" not in page, url
    for url in ("/schedule", "/schedule/plans"):
        assert "Чужа Група" in c.get(url).text, url
    # The home page's trainings of today and the attendance shortcuts: his own groups.
    home_page = c.get("/").text
    assert "Оренда Залу" in home_page and "Чужа Група" not in home_page
    assert svc.owns(svc.get(rented["id"])) and svc.owns(svc.get(led["id"]))
    assert not svc.owns(svc.get(foreign["id"]))

    # The coach of the other group still has his coached group only.
    coach = _service(db, seed, seed.coach.id, Role.COACH)
    assert [g.name for g in coach.groups(mine=True)] == ["Чужа Група"]


# ---- the responsible person's contacts --------------------------------------------------


def test_staff_see_the_contacts_on_the_group_page_only(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    keeper = _person(db, seed, "contact_keeper", email=EMAIL)
    db.add(UserProfile(club_id=seed.club.id, user_id=keeper.id, phone=PHONE))
    db.commit()
    home = club(admin_client, "Контакти", [seed.coach.id])
    set_level(admin_client, seed, "training.group", "read")
    set_level(admin_client, seed, "athlete.contacts", "read")
    g = _post(admin_client, home, "Гуртом", responsible_user_id=keeper.id).json()
    _slot(admin_client, g["id"])
    page = f"/schedule/groups/{g['id']}"
    for who, c in {"admin": admin_client, "coach": coach_client}.items():
        html = c.get(page).text
        assert f'href="mailto:{EMAIL}"' in html and f'href="tel:{PHONE}"' in html, who
    # Nowhere else: lists, the schedule, the plans, the API.
    for url in (
        "/schedule/groups",
        "/schedule",
        "/schedule/plans",
        "/api/v1/groups",
        page.replace("/schedule/groups", "/api/v1/groups"),
    ):
        text = admin_client.get(url).text
        assert EMAIL not in text and PHONE not in text, url

    # A personal cabinet is no staff: it never gets them.
    _person(db, seed, "cabinet_acc", Role.ATHLETE, email="cab@example.test")
    cabinet = _signed_in(app, "cabinet_acc", PASSWORD)
    r = cabinet.get(page)
    assert EMAIL not in r.text and PHONE not in r.text
    parent = _service(db, seed, keeper.id, Role.ATHLETE)
    assert not parent.sees_contacts()
    assert _service(db, seed, seed.coach.id, Role.COACH).sees_contacts()

    # Another club does not reach the group at all.
    _club_b(db)
    db.commit()
    other = _signed_in(app, "admin_b", ADMIN_PASSWORD)
    r = other.get(page)
    assert r.status_code == 404 and EMAIL not in r.text


def test_the_hidden_superadmin_is_never_shown_as_responsible(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    root = seed.admin  # the super-administrator
    root.email = "root@example.test"
    root.display_name = "Корінь Прихований"
    db.add(UserProfile(club_id=seed.club.id, user_id=root.id, phone="+380500000001"))
    db.commit()
    home = club(admin_client, "Корінь")
    g = _post(admin_client, home, "Його Зал", responsible_user_id=root.id).json()
    _slot(admin_client, g["id"])
    page = f"/schedule/groups/{g['id']}"
    # He sees himself.
    assert 'href="mailto:root@example.test"' in admin_client.get(page).text
    for who, c in _others(app, admin_client, db, seed).items():
        for url in (page, "/schedule/groups", "/schedule"):
            text = c.get(url).text
            assert "root@example.test" not in text and "+380500000001" not in text, (who, url)
            assert "Корінь Прихований" not in text, (who, url)


def test_coaching_one_group_does_not_name_him_for_another_he_answers_for(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The super-administrator coaching one listed group is named there (as #169 does),
    yet still not as the hidden responsible person of another, coachless group."""
    root = seed.admin
    root.email = "root@example.test"
    root.display_name = "Корінь Двічі"
    db.commit()
    home = club(admin_client, "Корінь двічі", [root.id])
    led = _post(admin_client, home, "Його Тренування", coach_user_id=root.id).json()
    rented = _post(admin_client, home, "Його Оренда", responsible_user_id=root.id).json()
    for g in (led, rented):
        _slot(admin_client, g["id"])
        _plan(admin_client, g["id"], "Тема " + g["name"])
    named = "Відповідальна особа: Корінь Двічі"
    assert named in admin_client.get("/schedule/groups").text  # he sees himself
    for who, c in _others(app, admin_client, db, seed).items():
        for url in ("/schedule/groups", "/schedule", "/schedule/plans"):
            text = c.get(url).text
            assert named not in text, (who, url)
