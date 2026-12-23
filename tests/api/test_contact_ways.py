"""The ways a person likes to be reached: the forms of the staff and of the cabinet, what
happens when a number goes, the rights, the API and the change log."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.i18n import get_translator
from app.core.models import AuditLog
from app.modules.athletes.handlers import ways_text
from app.modules.athletes.models import Athlete, AthleteParent
from tests.api.conftest_b import club, disable_module, set_level
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.conftest import Seed, page_csrf

PHONE = "+380671112233"


def _patch(client: TestClient, aid: str, **body: Any) -> dict[str, Any]:
    r = client.patch(f"/api/v1/athletes/{aid}", json=body, params={"confirm_duplicate": "true"})
    assert r.status_code == 200, r.text
    return dict(client.get(f"/api/v1/athletes/{aid}").json())


def _parent(**more: Any) -> dict[str, Any]:
    return {"name": "Олена", "relation": "mother", "phone": PHONE, **more}


def test_an_athlete_and_the_parents_have_ways(admin_client: TestClient, db: Session) -> None:
    aid = _athlete(admin_client, "Способів", _born(12))
    out = _patch(
        admin_client,
        aid,
        contact_ways=["telegram", "email"],
        parents=[_parent(contact_ways=["viber", "email", "phone"])],
    )
    assert out["contact_ways"] == ["telegram", "email"]
    assert out["parents"][0]["contact_ways"] == ["viber", "phone"]  # there is no e-mail
    page = admin_client.get(f"/athletes/{aid}").text
    assert page.count("data-ways") == 2 and "Найзручніше: відкрити чат у Viber" in page
    quick = admin_client.get(f"/athletes/{aid}/quick", headers={"HX-Request": "true"}).text
    assert quick.count("data-ways") == 2
    assert "data-ways" in admin_client.get("/athletes?view=table").text

    # The e-mail goes: its way goes, the other one stays.
    assert _patch(admin_client, aid, email="")["contact_ways"] == ["telegram"]
    # A program that does not know the ways sends the parents without them: they stay.
    out = _patch(admin_client, aid, parents=[_parent(name="Олена Нова")])
    assert out["parents"][0]["contact_ways"] == ["viber", "phone"]
    # Another number is another person's as far as we know.
    out = _patch(admin_client, aid, parents=[_parent(phone="+380631112233")])
    assert out["parents"][0]["contact_ways"] is None

    bad = {"contact_ways": ["pigeon"]}
    r = admin_client.patch(f"/api/v1/athletes/{aid}", json=bad)
    assert r.status_code == 422 and r.json()["errors"] == {"contact_ways": "common.ways.error"}
    r = admin_client.patch(f"/api/v1/athletes/{aid}", json={"parents": [_parent(**bad)]})
    assert r.json()["errors"] == {"parent_0_contact_ways": "common.ways.error"}


def test_the_staff_form_keeps_the_order(admin_client: TestClient, db: Session) -> None:
    aid = _athlete(admin_client, "Формовий", _born(12))
    page = admin_client.get(f"/athletes/{aid}/edit").text
    assert page.count("data-ways-field") == 3 and "contact-ways.js" in page
    form = {
        "csrf_token": page_csrf(admin_client, f"/athletes/{aid}/edit"),
        "last_name": "Формовий",
        "first_name": "Тест",
        "birth_date": _born(12).isoformat(),
        "phone": PHONE,
        "emergency_name": "Олена",
        "emergency_phone": PHONE,
        "contact_way_1": "whatsapp",
        "contact_way_2": "",
        "contact_way_3": "phone",
        "parent_0_name": "Олена",
        "parent_0_phone": PHONE,
        "parent_0_contact_way_1": "phone",
        "parent_0_contact_way_2": "phone",
        "parent_0_contact_way_3": "in_app",
        "confirm_duplicate": "true",
    }
    r = admin_client.post(f"/athletes/{aid}/edit", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text
    athlete = db.get(Athlete, aid)
    assert athlete is not None and athlete.contact_ways == ["whatsapp", "phone"]
    assert athlete.parents[0].contact_ways == ["phone", "in_app"]


def test_a_family_asks_and_the_staff_decides(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    aid = _athlete(admin_client, "Сімейний", _born(10))
    mama = _join(app, _invite(admin_client, aid, "parent")["url"], "mama")
    page = mama.get(f"/my/edit?a={aid}&first=1").text
    assert "data-first-step" in page and "data-ways-field" in page
    ways = ["telegram", "phone"]
    r = mama.post(
        f"/api/v1/my/athletes/{aid}/changes", json={"parents": [_parent(contact_ways=ways)]}
    )
    assert r.status_code in (200, 201, 202), r.text
    parent = db.scalar(select(AthleteParent).where(AthleteParent.athlete_id == aid))
    assert parent is not None and parent.contact_ways is None  # it waits for a decision
    waiting = mama.get("/my/profile").text
    assert "1. Telegram, 2. Дзвінок" in waiting
    # Sent again: nothing new is asked.
    again = mama.post(
        f"/api/v1/my/athletes/{aid}/changes", json={"parents": [_parent(contact_ways=ways)]}
    )
    assert again.status_code in (200, 201, 202)
    pending = admin_client.get("/api/v1/changes", params={"status": "pending"}).json()
    rows = pending["items"] if isinstance(pending, dict) else pending
    assert len(rows) == 1
    r = admin_client.post(f"/api/v1/changes/{rows[0]['id']}/approve", json={})
    if r.status_code == 409:
        r = admin_client.post(f"/api/v1/changes/{rows[0]['id']}/approve", json={"confirm": True})
    assert r.status_code == 200, r.text
    db.expire_all()
    parent = db.scalar(select(AthleteParent).where(AthleteParent.athlete_id == aid))
    assert parent is not None and parent.contact_ways == ways
    assert "data-own-ways" in mama.get("/my/profile").text


def test_the_way_through_the_program_leads_to_the_chat(
    app: FastAPI, admin_client: TestClient
) -> None:
    aid = _athlete(admin_client, "Чатовий", _born(20))
    _patch(admin_client, aid, contact_ways=["in_app", "phone"])
    link = f'href="/messages/{aid}"'

    def shown() -> str:
        page = admin_client.get(f"/athletes/{aid}").text
        return page[page.index("data-ways") :].split("</dd>")[0]

    assert 'data-way="in_app"' in shown() and link not in shown()  # nobody reads there yet
    _join(app, _invite(admin_client, aid, "self")["url"], "chat_reader")
    assert link in shown()
    disable_module(admin_client, "messages")
    assert "in_app" not in shown() and "Найзручніше: зателефонувати" in shown()


def test_without_the_right_to_contacts_there_are_no_ways(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Свій", [seed.coach.id])
    aid = _athlete(admin_client, "Прихований", _born(20), home)
    _patch(admin_client, aid, contact_ways=["viber", "phone"])
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "athlete.contacts", "none")
    for url in (f"/athletes/{aid}", "/athletes?view=table"):
        page = coach_client.get(url)
        assert page.status_code == 200 and "data-ways" not in page.text, url
    assert coach_client.get(f"/api/v1/athletes/{aid}").json().get("contact_ways") is None


def test_own_profile_has_an_order_and_the_old_field_still_works(admin_client: TestClient) -> None:
    me = "/api/v1/profiles/me"
    r = admin_client.patch(me, json={"phone": PHONE, "contact_ways": ["viber", "phone"]})
    assert r.json()["contact_ways"] == ["viber", "phone"]
    assert r.json()["preferred_channel"] == "viber"
    r = admin_client.patch(me, json={"preferred_channel": "telegram"})
    assert r.json()["contact_ways"] == ["telegram", "viber", "phone"]
    assert admin_client.patch(me, json={"bio": "Про себе"}).json()["contact_ways"][0] == "telegram"
    r = admin_client.patch(me, json={"contact_ways": ["phone", "viber", "email", "telegram"]})
    assert r.status_code == 422 and r.json()["errors"] == {"contact_ways": "common.ways.error"}
    r = admin_client.patch(me, json={"phone": None})
    assert r.json()["contact_ways"] == [] and r.json()["preferred_channel"] is None


def test_the_change_log_names_the_ways_in_words(admin_client: TestClient, db: Session) -> None:
    aid = _athlete(admin_client, "Журнальний", _born(20))
    _patch(admin_client, aid, contact_ways=["viber", "phone"])
    entry = db.scalar(
        select(AuditLog).where(AuditLog.entity_id == aid, AuditLog.action == "update")
    )
    assert entry is not None and entry.changes == {"contact_ways": [None, ["viber", "phone"]]}
    page = admin_client.get(f"/athletes/{aid}?tab=history").text
    assert "Як зручно зв&#39;язатися" in page or "Як зручно зв'язатися" in page
    assert ways_text(["viber", "phone"], get_translator("uk")) == "1. Viber, 2. Дзвінок"


def test_new_people_begin_with_their_contacts(app: FastAPI, admin_client: TestClient) -> None:
    r = admin_client.post("/api/v1/admin/invitations", json={"role": "coach"})
    assert r.status_code == 201, r.text
    body = {
        "token": r.json()["token"],
        "username": "new_coach",
        "display_name": "Новий Тренер",
        "password": "New-Coach-Password-2026",
    }
    with TestClient(app) as c:
        r = c.post("/api/v1/invitations/accept", json=body)
        assert r.status_code == 201, r.text
        assert r.json()["next"] is None and r.json()["first_step"] == "/me?first=1#contacts-h"
        page = c.get("/me?first=1").text
        assert "data-first-step" in page and "data-families" in page
        assert "Пізніше" in page  # nobody is held there


def test_the_change_log_keeps_no_values_of_the_profile(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    values = {
        "phone": PHONE,
        "public_email": "secret.coach@example.test",
        "birth_date": "1987-06-05",
        "telegram_username": "secret_coach",
        "bio": "Таємна розповідь",
        "hobbies": "Таємне хобі",
    }
    me = "/api/v1/profiles/me"
    assert admin_client.patch(me, json={**values, "contact_ways": ["viber"]}).status_code == 200
    entry = db.scalar(select(AuditLog).where(AuditLog.entity_type == "user_profile"))
    assert entry is not None and entry.changes is not None
    assert set(entry.changes["_private"]) == set(values)
    for value in values.values():
        assert value not in str(entry.changes)
    assert entry.changes["contact_ways"] == [None, ["viber"]]  # a kind, not an address
    # An entry from before the update still holds the values; no page or API shows them.
    db.add(
        AuditLog(
            club_id=seed.club.id,
            actor_id=seed.admin.id,
            actor_name="old",
            action="update",
            entity_type="user_profile",
            entity_id=entry.entity_id,
            changes={k: [None, v] for k, v in values.items()},
        )
    )
    db.commit()
    log = admin_client.get("/admin/audit", params={"entity_type": "user_profile"})
    assert log.status_code == 200 and "data-audit-badge" in log.text
    api = admin_client.get("/api/v1/admin/audit", params={"entity_type": "user_profile"})
    assert api.status_code == 200, api.text
    for value in [*values.values(), "05.06.1987"]:
        assert value not in log.text and value not in api.text


def test_a_messenger_for_a_landline_is_said_to_be_left_out(
    app: FastAPI, admin_client: TestClient
) -> None:
    landline = "+380442345678"
    note = "потрібен мобільний номер"
    form = {
        "csrf_token": page_csrf(admin_client, "/me"),
        "phone": landline,
        "contact_way_1": "viber",
        "contact_way_2": "phone",
        "contact_way_3": "",
    }
    page = admin_client.post("/me", data=form).text
    assert note in page
    assert admin_client.get("/api/v1/profiles/me").json()["contact_ways"] == ["phone"]
    page = admin_client.post("/me", data={**form, "phone": PHONE}).text
    assert note not in page

    aid = _athlete(admin_client, "Стаціонарний", _born(10))
    parent = {
        "parent_0_name": "Олена",
        "parent_0_phone": landline,
        "parent_0_contact_way_1": "whatsapp",
        "parent_0_contact_way_2": "",
        "parent_0_contact_way_3": "",
    }
    staff = {
        **parent,
        "csrf_token": page_csrf(admin_client, f"/athletes/{aid}/edit"),
        "last_name": "Стаціонарний",
        "first_name": "Тест",
        "birth_date": _born(10).isoformat(),
        "emergency_name": "Олена",
        "emergency_phone": PHONE,
        "confirm_duplicate": "true",
    }
    mama = _join(app, _invite(admin_client, aid, "parent")["url"], "mama")
    mine = {**parent, "csrf_token": page_csrf(mama, f"/my/edit?a={aid}")}
    assert note in mama.post(f"/my/edit?a={aid}", data=mine).text
    assert note in admin_client.post(f"/athletes/{aid}/edit", data=staff).text
