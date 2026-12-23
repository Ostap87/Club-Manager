"""The personal cabinet: an athlete or a parent asks to change their own data, a coach
or an administrator decides."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.changes.service import ChangeRequestService
from app.core.context import Actor, ClubContext
from app.core.models import AuditLog, ChangeRequest, Role, User
from app.modules.athletes.models import Athlete, AthleteParent
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import club
from tests.api.test_admin import set_level
from tests.api.test_portal import _account, _athlete, _born, _invite, _join
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, add_user

NEW_PHONE = "+380 67 555 44 33"


SAME = {"first_name": "Тест"}  # sent by the form every time, never changed here


def _edit(c: TestClient, athlete_id: str, **fields: str) -> Any:
    data = {**SAME, **fields}
    return c.post(f"/my/edit?a={athlete_id}", data=data, follow_redirects=False)


def _requests(db: Session, athlete_id: str) -> list[ChangeRequest]:
    db.expire_all()
    return list(
        db.scalars(
            select(ChangeRequest)
            .where(ChangeRequest.entity_id == athlete_id)
            .order_by(ChangeRequest.requested_at, ChangeRequest.id)
        )
    )


def _parent(db: Session, athlete_id: str) -> AthleteParent:
    return _row(db, athlete_id).parents[0]


def _row(db: Session, athlete_id: str) -> Athlete:
    db.expire_all()
    row = db.get(Athlete, athlete_id)
    assert row is not None
    return row


def test_athlete_asks_and_the_administrator_approves(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    aid = _athlete(admin_client, "Старе", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "editor")
    page = c.get("/my/profile")
    assert "data-portal-edit" in page.text and "data-portal-requests" not in page.text
    form = c.get(f"/my/edit?a={aid}")
    assert form.status_code == 200 and 'value="Старе"' in form.text

    r = _edit(c, aid, last_name="Нове", phone=NEW_PHONE, email="new@example.com")
    assert r.status_code == 303 and r.headers["location"] == f"/my/profile?a={aid}"
    # Nothing has changed in the record: two requests wait, one per group of fields.
    assert _row(db, aid).last_name == "Старе" and _row(db, aid).phone == "+380501112233"
    waiting = _requests(db, aid)
    assert {(w.decide_permission, tuple(sorted(w.payload))) for w in waiting} == {
        ("athlete.core.update", ("last_name",)),
        ("athlete.contacts.update", ("email", "phone")),
    }
    assert all(w.status == "pending" and w.requested_by_name for w in waiting)
    shown = c.get("/my/profile").text
    assert shown.count('data-portal-request="pending"') == 2
    assert "Нове" in shown and "new@example.com" in shown
    # The form now starts with what was asked for.
    assert 'value="Нове"' in c.get(f"/my/edit?a={aid}").text

    # The administrator sees both among the requests and decides.
    listed = admin_client.get("/admin/changes").text
    for w in waiting:
        assert f"/changes/{w.id}" in listed
    contacts = next(w for w in waiting if "phone" in w.payload)
    name = next(w for w in waiting if "last_name" in w.payload)
    detail = admin_client.get(f"/changes/{contacts.id}")
    assert detail.status_code == 200 and "data-change-decide" in detail.text
    r = admin_client.post(f"/api/v1/changes/{contacts.id}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    r = admin_client.post(f"/api/v1/changes/{name.id}/reject", json={"note": "Потрібен паспорт"})
    assert r.status_code == 200, r.text
    row = _row(db, aid)
    assert (row.phone, row.email, row.last_name) == ("+380675554433", "new@example.com", "Старе")

    shown = c.get("/my/profile").text
    assert 'data-portal-request="approved"' in shown and 'data-portal-request="rejected"' in shown
    assert "Потрібен паспорт" in shown and 'data-portal-request="pending"' not in shown
    api = c.get(f"/api/v1/my/athletes/{aid}/changes").json()
    assert sorted(x["status"] for x in api) == ["approved", "rejected"]
    # The trail names who asked and who decided.
    actions = {
        a.action
        for a in db.scalars(select(AuditLog).where(AuditLog.entity_id == aid))
        if (a.summary or "").startswith("change_request:")
    }
    assert actions == {"propose", "approve", "reject"}


def test_a_parents_new_phone_voids_the_confirmed_contact(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    child = _athlete(admin_client, "Мала", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "mama")
    (entry,) = admin_client.get(f"/api/v1/athletes/{child}").json()["parents"]
    r = admin_client.post(f"/api/v1/athletes/{child}/parents/{entry['id']}/verify")
    assert r.status_code == 200 and _parent(db, child).verified_at is not None
    form = parent.get(f"/my/edit?a={child}").text
    assert 'name="parent_0_phone"' in form and 'name="parent_1_name"' in form

    # The parent's own data cannot carry the mark.
    marked = {"name": "Олена", "phone": NEW_PHONE, "verified_at": "2026-01-01T00:00:00Z"}
    r = parent.post(f"/api/v1/my/athletes/{child}/changes", json={"parents": [marked]})
    assert r.status_code == 422

    r = _edit(
        parent,
        child,
        last_name="Мала",
        parent_0_name="Олена",
        parent_0_relation="mother",
        parent_0_phone=NEW_PHONE,
        parent_0_telegram="@olena_mama",
        parent_0_verified_at="2026-01-01",
    )
    assert r.status_code == 303
    asked = next(w for w in _requests(db, child) if "parents" in w.payload)
    assert "verified_at" not in str(asked.payload)
    assert _parent(db, child).verified_at is not None  # only asked so far
    r = admin_client.post(f"/api/v1/changes/{asked.id}/approve", json={"note": ""})
    assert r.status_code == 200, r.text
    row = _parent(db, child)
    assert (row.phone, row.relation, row.telegram) == ("+380675554433", "mother", "olena_mama")
    assert row.verified_at is None and row.verified_by is None
    cabinet = parent.get(f"/my/profile?a={child}").text
    assert "data-cabinet-parent" in cabinet
    assert 'data-copy="+380675554433"' in cabinet
    assert 'data-copy="@olena_mama"' in cabinet


def test_what_is_asked_is_checked_and_can_be_taken_back(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    child = _athlete(admin_client, "Мала", _born(10))
    other = _athlete(admin_client, "Чужа", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "mama")

    bad = _edit(parent, child, last_name="Мала", phone="12")
    assert bad.status_code == 422 and "field-error" in bad.text and 'value="12"' in bad.text
    # A minor keeps an emergency contact, and a name cannot be emptied.
    bad = _edit(parent, child, last_name="", emergency_name="")
    assert bad.status_code == 422 and bad.text.count("field-error") == 2
    assert _requests(db, child) == []
    # Fields the cabinet does not offer are ignored, whatever is sent.
    r = _edit(parent, child, last_name="Мала", birth_date="1990-01-01", notes="x")
    assert r.status_code == 303 and _requests(db, child) == []

    # Somebody else's athlete cannot be edited or even opened for editing.
    assert parent.get(f"/my/edit?a={other}").status_code == 404
    assert _edit(parent, other, last_name="Зламана").status_code == 404
    r = parent.post(f"/api/v1/my/athletes/{other}/changes", json={"last_name": "Зламана"})
    assert r.status_code == 404 and _requests(db, other) == []

    # A second wish replaces the first; the earlier request is marked as taken back.
    assert _edit(parent, child, last_name="Мала", address="Перша, 1").status_code == 303
    r = parent.post(f"/api/v1/my/athletes/{child}/changes", json={"address": "Друга, 2"})
    assert r.status_code == 200 and [x["fields"] for x in r.json()] == [{"address": "Друга, 2"}]
    rows = _requests(db, child)
    assert [(x.status, x.payload["address"]) for x in rows] == [
        ("withdrawn", "Перша, 1"),
        ("pending", "Друга, 2"),
    ]
    assert r.json()[0]["id"] == rows[1].id
    # Unknown fields are refused by the API.
    r = parent.post(f"/api/v1/my/athletes/{child}/changes", json={"birth_date": "1990-01-01"})
    assert r.status_code == 422

    # Taking back: the own waiting request only.
    stranger = _join(app, _invite(admin_client, other, "parent")["url"], "tato")
    assert stranger.delete(f"/api/v1/my/changes/{rows[1].id}").status_code == 404
    r = parent.post(f"/my/changes/{rows[1].id}/withdraw", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/my/profile?a={child}"
    assert [x.status for x in _requests(db, child)] == ["withdrawn", "withdrawn"]
    assert parent.delete(f"/api/v1/my/changes/{rows[1].id}").status_code == 404  # not pending
    assert "data-portal-requests" not in parent.get("/my/profile").text
    assert _row(db, child).address is None
    # The administrator cannot approve what was taken back.
    r = admin_client.post(f"/api/v1/changes/{rows[1].id}/approve", json={"note": ""})
    assert r.status_code == 404


def test_a_coach_deciding_an_edit_is_not_told_who_the_hidden_match_is(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    """The new phone is that of an athlete of another member club: the athlete who asks
    learns nothing at all, the coach that there is somebody, the administrator who."""
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    mine = _athlete(admin_client, "Свій", _born(20), south)
    other = _athlete(admin_client, "Таємний", _born(21), north)
    r = admin_client.patch(f"/api/v1/athletes/{other}", json={"phone": NEW_PHONE})
    assert r.status_code == 200, r.text
    c = _join(app, _invite(admin_client, mine, "self")["url"], "sviy")
    r = _edit(c, mine, phone=NEW_PHONE)
    assert r.status_code == 303 and "data-duplicate" not in c.get(f"/my/profile?a={mine}").text
    assert set_level(admin_client, seed, "athlete.contacts", "write") == 204
    [wanted] = _requests(db, mine)
    page = coach_client.get(f"/changes/{wanted.id}").text
    assert "data-duplicate-hidden" in page and other not in page and "Таємний" not in page
    url = f"/api/v1/changes/{wanted.id}/approve"
    r = coach_client.post(url, json={})
    assert r.status_code == 409 and r.json()["duplicates"] == [] and r.json()["hidden_match"]
    assert "Таємний" in admin_client.get(f"/changes/{wanted.id}").text
    assert coach_client.post(url, json={"confirm": True}).status_code == 200


def test_coach_decides_what_the_coach_could_edit(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    mine = _athlete(admin_client, "Свій", _born(20), south)
    foreign = _athlete(admin_client, "Чужий", _born(20), north)
    a = _join(app, _invite(admin_client, mine, "self")["url"], "sviy")
    b = _join(app, _invite(admin_client, foreign, "self")["url"], "chuzhyi")
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert set_level(admin_client, seed, "athlete.contacts", "read") == 204

    assert _edit(a, mine, last_name="Інший", phone=NEW_PHONE).status_code == 303
    assert _edit(b, foreign, last_name="Чужий", phone=NEW_PHONE).status_code == 303
    contacts = next(w for w in _requests(db, mine) if "phone" in w.payload)
    name = next(w for w in _requests(db, mine) if "last_name" in w.payload)
    elsewhere = _requests(db, foreign)[0]

    # Reading contacts is not enough: nothing to decide, nothing in the menu.
    assert coach_client.get("/api/v1/changes").json() == []
    assert coach_client.get(f"/changes/{contacts.id}").status_code == 404
    r = coach_client.post(f"/api/v1/changes/{contacts.id}/approve", json={"note": ""})
    assert r.status_code == 404
    assert 'href="/changes"' not in coach_client.get("/").text

    # With the right to edit contacts the coach decides contact changes of the own
    # athletes: not names (core data), not athletes of other member clubs.
    assert set_level(admin_client, seed, "athlete.contacts", "write") == 204
    assert [x["id"] for x in coach_client.get("/api/v1/changes").json()] == [contacts.id]
    home = coach_client.get("/").text
    assert 'href="/changes"' in home and "Запити на зміни" in home
    listing = coach_client.get("/changes")
    assert listing.status_code == 200 and f"/changes/{contacts.id}" in listing.text
    assert f"/changes/{name.id}" not in listing.text
    detail = coach_client.get(f"/changes/{contacts.id}")
    assert detail.status_code == 200 and "data-change-decide" in detail.text
    for hidden in (name, elsewhere):
        assert coach_client.get(f"/changes/{hidden.id}").status_code == 404
        r = coach_client.post(f"/api/v1/changes/{hidden.id}/approve", json={"note": ""})
        assert r.status_code == 404
    r = coach_client.post(
        f"/changes/{contacts.id}/approve", data={"note": "Дякую"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/changes"
    assert _row(db, mine).phone == "+380675554433" and _row(db, mine).last_name == "Свій"
    decided = next(w for w in _requests(db, mine) if w.id == contacts.id)
    assert (decided.status, decided.decided_by) == ("approved", seed.coach.id)
    assert "Дякую" in a.get("/my/profile").text

    # A coach's own proposal is still the administrator's to decide.
    assert set_level(admin_client, seed, "athlete.core", "propose") == 204
    r = coach_client.patch(f"/api/v1/athletes/{mine}", json={"nickname": "Швидкий"})
    assert r.status_code in (200, 202), r.text
    own = next(w for w in _requests(db, mine) if w.payload.get("nickname") == "Швидкий")
    assert own.decide_permission is None
    r = coach_client.post(f"/api/v1/changes/{own.id}/approve", json={"note": ""})
    assert r.status_code == 403
    # ...and the coach takes it back like anybody else.
    assert coach_client.post(f"/api/v1/changes/{own.id}/withdraw").json()["status"] == "withdrawn"

    # The athlete's account decides nothing, its own requests included.
    r = a.post(f"/api/v1/changes/{name.id}/approve", json={"note": ""})
    assert r.status_code == 403


def test_those_who_decide_are_told(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    aid = _athlete(admin_client, "Сповіщений", _born(20), south)
    c = _join(app, _invite(admin_client, aid, "self")["url"], "notify")
    assert set_level(admin_client, seed, "athlete.contacts", "write") == 204
    other_coach = add_user(db, seed.club, "coach2", "Coach2-Pass-2026!", Role.COACH)
    assert other_coach.id

    assert _edit(c, aid, last_name="Сповіщений", phone=NEW_PHONE).status_code == 303
    assert _edit(c, aid, last_name="Перейменований", phone=NEW_PHONE).status_code == 303
    db.expire_all()
    rows = db.scalars(select(Delivery).where(Delivery.kind == "change_request")).all()
    by_request: dict[str, set[str | None]] = {}
    for d in rows:
        by_request.setdefault(d.link or "", set()).add(d.recipient_user_id)
        assert "Сповіщений" in d.title and d.channel == "in_app"
    live = {w.status: w for w in _requests(db, aid) if "last_name" in w.payload}
    contacts = [w for w in _requests(db, aid) if "phone" in w.payload]
    # Contacts: the administrator and the coach who may edit contacts of this athlete;
    # the name: the administrator only. The second coach has no right and is not told.
    for w in contacts:
        assert by_request[f"/changes/{w.id}"] == {seed.admin.id, seed.coach.id}
    assert by_request[f"/changes/{live['pending'].id}"] == {seed.admin.id}
    assert other_coach.id not in {u for users in by_request.values() for u in users}
    # The athlete is not told about their own request, and nobody twice.
    author = db.scalar(select(User).where(User.username == "notify"))
    assert author is not None
    assert all(d.recipient_user_id != author.id for d in rows)
    assert len(rows) == len({(d.link, d.recipient_user_id) for d in rows})


def _told(db: Session) -> list[tuple[str | None, str | None]]:
    db.expire_all()
    rows = db.scalars(select(Delivery).where(Delivery.kind == "change_request")).all()
    return sorted((d.link, d.recipient_user_id) for d in rows)


def test_sending_the_same_again_changes_nothing(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    aid = _athlete(admin_client, "Повторний", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "again")
    assert _edit(c, aid, last_name="Інший", phone=NEW_PHONE).status_code == 303
    first = {w.id for w in _requests(db, aid)}
    told = _told(db)
    assert len(first) == 2 and len(told) == 2

    # The form comes back filled with the wish: sending it as it is files nothing new,
    # tells nobody again, and says so.
    for _ in range(3):
        assert _edit(c, aid, last_name="Інший", phone=NEW_PHONE).status_code == 303
    assert {w.id for w in _requests(db, aid)} == first and _told(db) == told
    assert "уже чекає підтвердження" in c.get("/my/profile").text

    # Through the API a field left out keeps its wish; an empty body keeps everything.
    r = c.post(f"/api/v1/my/athletes/{aid}/changes", json={"address": "Нова, 5"})
    assert r.status_code == 200, r.text
    assert sorted(tuple(sorted(x["fields"])) for x in r.json()) == [
        ("address", "phone"),
        ("last_name",),
    ]
    by_status = [(w.status, tuple(sorted(w.payload))) for w in _requests(db, aid)]
    assert sorted(by_status) == [
        ("pending", ("address", "phone")),
        ("pending", ("last_name",)),
        ("withdrawn", ("phone",)),
    ]
    assert len(c.post(f"/api/v1/my/athletes/{aid}/changes", json={}).json()) == 2
    assert [w.status for w in _requests(db, aid)].count("pending") == 2

    # Putting the record's own value back takes the wish back, and the page says that.
    assert (
        _edit(c, aid, last_name="Повторний", phone=NEW_PHONE, address="Нова, 5").status_code == 303
    )
    assert [tuple(sorted(w.payload)) for w in _requests(db, aid) if w.status == "pending"] == [
        ("address", "phone")
    ]
    assert "Запит скасовано" in c.get("/my/profile").text
    # The trail has a readable name for it on the athlete's page of the staff.
    history = admin_client.get(f"/athletes/{aid}?tab=history").text
    assert "audit.action." not in history


def test_an_account_cannot_bury_the_staff_in_requests(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    aid = _athlete(admin_client, "Наполегливий", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "flood")
    for n in range(20):
        assert _edit(c, aid, last_name="Наполегливий", address=f"Вулиця, {n}").status_code == 303
    r = _edit(c, aid, last_name="Наполегливий", address="Вулиця, 99")
    assert r.status_code == 422 and "забагато запитів" in r.text
    rows = _requests(db, aid)
    assert len(rows) == 20 and [w.status for w in rows].count("pending") == 1
    r = c.post(f"/api/v1/my/athletes/{aid}/changes", json={"address": "Вулиця, 100"})
    assert r.status_code == 422


def test_a_coach_shut_out_of_the_athletes_decides_nothing(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    aid = _athlete(admin_client, "Закритий", _born(20), south)
    c = _join(app, _invite(admin_client, aid, "self")["url"], "closed")
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert set_level(admin_client, seed, "athlete.contacts", "write") == 204
    assert _edit(c, aid, last_name="Закритий", phone=NEW_PHONE).status_code == 303
    change = _requests(db, aid)[0]
    assert coach_client.get(f"/changes/{change.id}").status_code == 200
    assert (f"/changes/{change.id}", seed.coach.id) in _told(db)

    def shut_out() -> None:
        assert coach_client.get("/api/v1/changes").json() == []
        assert coach_client.get(f"/changes/{change.id}").status_code == 404
        r = coach_client.post(f"/api/v1/changes/{change.id}/approve", json={"note": ""})
        assert r.status_code == 404
        assert 'href="/changes"' not in coach_client.get("/").text

    # The administrator hid the athletes section from this coach.
    ui_set(admin_client, "nav:/athletes", False, seed.coach.id)
    shut_out()
    ui_set(admin_client, "nav:/athletes", True, seed.coach.id)
    assert coach_client.get(f"/changes/{change.id}").status_code == 200
    # The athlete moved to a member club the coach does not work with.
    north = club(admin_client, "Північ")
    r = admin_client.patch(f"/api/v1/athletes/{aid}", json={"member_club": north})
    assert r.status_code == 200, r.text
    shut_out()
    # A new request of that athlete is not announced to the coach either.
    before = _told(db)
    assert (
        _edit(c, aid, last_name="Закритий", phone=NEW_PHONE, address="Нова, 1").status_code == 303
    )
    assert {user for _link, user in set(_told(db)) - set(before)} == {seed.admin.id}
    assert db.get(Athlete, aid).phone == "+380501112233"  # type: ignore[union-attr]


def test_a_stored_athletes_switch_for_coaches_is_ignored(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    """«Спортсмени» is a base function: a stored «off for coaches» row (from before it
    was one) takes nothing away."""
    from app.core.models import ModuleSetting

    south = club(admin_client, "Південь", [seed.coach.id])
    aid = _athlete(admin_client, "Вимкнений", _born(20), south)
    c = _join(app, _invite(admin_client, aid, "self")["url"], "modoff")
    assert set_level(admin_client, seed, "athlete.contacts", "write") == 204
    db.add(ModuleSetting(club_id=seed.club.id, module="athletes", role="coach", enabled=False))
    db.commit()
    assert _edit(c, aid, last_name="Вимкнений", phone=NEW_PHONE).status_code == 303
    change = _requests(db, aid)[0]
    assert [r["id"] for r in coach_client.get("/api/v1/changes").json()] == [change.id]


def test_requests_end_with_the_access(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    aid = _athlete(admin_client, "Колишній", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "former")
    assert _edit(c, aid, last_name="Колишній", phone=NEW_PHONE).status_code == 303
    change = _requests(db, aid)[0]
    link = _account(admin_client, aid)["links"][0]
    r = admin_client.delete(f"/api/v1/athletes/{aid}/account/links/{link['id']}")
    assert r.status_code == 204
    closed = _requests(db, aid)[0]
    assert (closed.status, closed.decision_note) == ("withdrawn", "Доступ до кабінету закрито.")
    r = admin_client.post(f"/api/v1/changes/{change.id}/approve", json={"note": ""})
    assert r.status_code == 404
    assert c.delete(f"/api/v1/my/changes/{change.id}").status_code == 404


def test_only_staff_decide_and_admins_hear_of_coach_proposals(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    aid = _athlete(admin_client, "Пропозиція", _born(20), south)
    assert set_level(admin_client, seed, "athlete.core", "propose") == 204
    r = coach_client.patch(f"/api/v1/athletes/{aid}", json={"nickname": "Тихий"})
    assert r.status_code == 202, r.text
    change_id = r.json()["change_id"]
    assert _told(db) == [(f"/changes/{change_id}", seed.admin.id)]

    # The service itself refuses an athlete's account, wall or no wall.
    athlete_user = add_user(db, seed.club, "plain", "Plain-Pass-2026!!", Role.ATHLETE)
    actor = Actor(athlete_user.id, "Plain", seed.club.id, Role.ATHLETE)
    svc = ChangeRequestService(db, ClubContext(seed.club.id, actor))
    change = db.get(ChangeRequest, change_id)
    assert change is not None
    change.decide_permission = "athlete.core.update"  # even if a request named one
    db.flush()
    assert svc.can_decide(change) is False and svc.waiting() == (0, 0)
    db.rollback()


def test_the_summary_names_the_parent_fields_and_links_to_them(
    app: FastAPI, admin_client: TestClient
) -> None:
    child = _athlete(admin_client, "Мала", _born(10))
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "mama")
    bad = _edit(
        parent,
        child,
        last_name="Мала",
        parent_0_name="Олена",
        parent_0_phone="12",
        parent_1_email="not-an-email",
    )
    assert bad.status_code == 422
    assert 'href="#f-parent_0_phone"' in bad.text and 'href="#f-parent_1_email"' in bad.text
    assert "Батьки / опікун 1 · Телефон:" in bad.text
    assert "Батьки / опікун 2 · Електронна пошта:" in bad.text
    assert "Батьки / опікун 2 · Ім&#39;я:" in bad.text
    # No entry and no emergency phone: the error of the block links to its message.
    bad = _edit(parent, child, last_name="Мала", emergency_phone="", parent_0_name="")
    assert bad.status_code == 422
    assert 'href="#parents-error"' in bad.text and 'id="parents-error"' in bad.text
