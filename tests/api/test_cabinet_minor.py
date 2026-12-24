"""The own account of an athlete under 18: what it may not ask for, what the parents are
told about, how the staff sees its requests, and who sees the money."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core.models import User
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import club
from tests.api.test_admin import set_level
from tests.api.test_attendance_qr import _at
from tests.api.test_cabinet_reminders import _membership, _plan
from tests.api.test_groups import _group, _members, _slot
from tests.api.test_medical_uploads import _photo
from tests.api.test_portal import TODAY, _athlete, _born, _invite, _join
from tests.conftest import Seed, page_csrf

KIND = "my.minor_action"
MARK = "Надіслав сам спортсмен, якому немає 18"
REFUSED = "це можуть змінити батьки або тренер"


def _user(db: Session, username: str) -> User:
    user = db.scalar(select(User).where(User.username == username))
    assert user is not None
    return user


def _told(db: Session, username: str, kind: str = KIND) -> list[Delivery]:
    db.expire_all()
    return list(
        db.scalars(
            select(Delivery)
            .where(Delivery.recipient_user_id == _user(db, username).id, Delivery.kind == kind)
            .order_by(Delivery.created_at, Delivery.id)
        )
    )


class Teen:
    """A 16-year-old with an account of their own, in a group that trains today at 18:00;
    ``mum`` joins on demand."""

    def __init__(self, app: FastAPI, admin: TestClient, seed: Seed, tag: str = "") -> None:
        self.app, self.admin = app, admin
        for resource in ("training.group", "attendance"):
            assert set_level(admin, seed, resource, "write") == 204
        self.club = club(admin, f"Клуб {tag or 'А'}", [seed.coach.id])
        self.id = _athlete(admin, f"Підліток{tag}", _born(16), self.club)
        self.group = _group(admin, self.club, coach_user_id=seed.coach.id)["id"]
        self.slot = _slot(admin, self.group)["id"]
        _members(admin, self.group, self.id)
        self.me = _join(app, _invite(admin, self.id, "self")["url"], f"teen{tag}", "Тарас Сам")
        self.api = f"/api/v1/my/athletes/{self.id}"

    def parent(self, username: str = "mum") -> TestClient:
        return _join(self.app, _invite(self.admin, self.id, "parent")["url"], username, "Мама")

    # ---- what a cabinet can do ----

    def change(self, c: TestClient, expect: int = 200, **fields: Any) -> Any:
        r = c.post(f"{self.api}/changes", json=fields or {"phone": "+380931112233"})
        assert r.status_code == expect, r.text
        return r.json()

    def absence(self, c: TestClient) -> str:
        body = {"training": f"{self.slot}:{TODAY.isoformat()}", "reason": "illness", "note": "грип"}
        r = c.post(f"{self.api}/absences", json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def tournament(self, c: TestClient, name: str = "Кубок") -> str:
        body = {"name": name, "starts_on": (TODAY + timedelta(days=20)).isoformat()}
        r = self.admin.post("/api/v1/tournaments", json=body)
        assert r.status_code == 201, r.text
        tid = str(r.json()["id"])
        r = c.post(f"{self.api}/tournaments/{tid}/request", json={"note": ""})
        assert r.status_code == 201, r.text
        return tid

    def order(self, c: TestClient) -> str:
        item = {"name": "Рашгард", "category": "rashguard", "price": "950", "sizes": ["S", "M"]}
        r = self.admin.post("/api/v1/shop/items", json=item)
        assert r.status_code == 201, r.text
        body = {"item_id": r.json()["id"], "athlete_id": self.id, "size": "M"}
        r = c.post("/api/v1/my/shop/orders", json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def photo(self, c: TestClient, what: str) -> str:
        r = c.post(f"{self.api}/{what}/upload", files={"file": ("a.jpg", _photo(), "image/jpeg")})
        assert r.status_code == 201, r.text
        return str(r.json()["id"])


@pytest.fixture
def teen(
    app: FastAPI, admin_client: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> Teen:
    _at(monkeypatch, "12:00")
    return Teen(app, admin_client, seed)


# ---- A1: the parents and the emergency contact are not the minor's to change -------------


def test_a_minor_cannot_ask_to_change_the_parents_or_the_emergency_contact(
    teen: Teen, admin_client: TestClient, app: FastAPI
) -> None:
    mum = teen.parent()
    form = teen.me.get(f"/my/edit?a={teen.id}").text
    assert 'name="phone"' in form and 'name="last_name"' in form
    assert 'name="emergency_name"' not in form and 'name="parent_0_name"' not in form
    assert "data-minor-fields" in form and REFUSED in form
    # The parent's form, and the form of an adult's own account, are whole.
    adult = _adult(app, admin_client)
    own = adult.get("/api/v1/my/athletes").json()[0]["id"]
    for whole in (
        mum.get(f"/my/edit?a={teen.id}").text,
        adult.get(f"/my/edit?a={own}").text,
    ):
        assert 'name="emergency_name"' in whole and 'name="parent_0_name"' in whole
        assert "data-minor-fields" not in whole

    # The server refuses each of them, in words; nothing is filed.
    for body in (
        {"emergency_phone": "+380661234567"},
        {"emergency_name": "Друг"},
        {"emergency_relationship": "друг"},
        {"parents": []},
        {"phone": "+380931112233", "emergency_name": "Друг"},
    ):
        out = teen.change(teen.me, expect=422, **body)
        assert set(out["errors"].values()) == {"portal.error.minor_field"}, out
        assert "phone" not in out["errors"]
    assert teen.me.get(f"{teen.api}/changes").json() == []
    data = {"csrf_token": page_csrf(teen.me), "phone": "+380931112233", "emergency_name": "Друг"}
    r = teen.me.post(f"/my/edit?a={teen.id}", data=data)
    assert r.status_code == 422 and REFUSED in r.text.lower()

    # The other fields are asked for as before; the parent asks for anything.
    assert len(teen.change(teen.me, phone="+380931112233", address="Нова")) >= 1
    assert teen.change(mum, emergency_name="Бабуся", emergency_phone="+380661234567")


def _adult(app: FastAPI, admin: TestClient) -> TestClient:
    aid = _athlete(admin, "Дорослий", _born(25))
    return _join(app, _invite(admin, aid, "self")["url"], "adult_own")


# ---- A2: the parents are told what the minor did ------------------------------------------


def test_each_action_of_a_minor_is_told_to_the_parents_once(teen: Teen, db: Session) -> None:
    teen.parent()
    steps = (
        ("change", lambda: teen.change(teen.me), "просить змінити"),
        ("absence", lambda: teen.absence(teen.me), "не прийде"),
        ("tournament", lambda: teen.tournament(teen.me), "хоче взяти участь"),
        ("order", lambda: teen.order(teen.me), "магазин"),
        ("certificate", lambda: teen.photo(teen.me, "medical"), "медичної довідки"),
        ("policy", lambda: teen.photo(teen.me, "insurance"), "страхового поліса"),
    )
    for n, (what, act, words) in enumerate(steps, start=1):
        act()
        told = _told(db, "mum")
        assert len(told) == n, what
        last = told[-1]
        assert words in last.title and "Тест" in last.title, (what, last.title)
        assert last.athlete_id == teen.id and last.channel == "in_app"
        assert (last.link or "").startswith("/my"), last.link
        # No medical detail, no file, none of what was written.
        text = f"{last.title}\n{last.body}"
        assert "грип" not in text and "illness" not in text and "+380" not in text
    # The minor's own account hears nothing about its own actions.
    assert _told(db, "teen") == []


def test_what_parents_and_adults_do_tells_nobody(
    teen: Teen, app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    mum = teen.parent()
    teen.parent("dad")
    teen.change(mum)
    teen.absence(mum)
    assert _told(db, "mum") == [] and _told(db, "dad") == [] and _told(db, "teen") == []
    # Both parents hear of what the minor did.
    teen.tournament(teen.me)
    assert len(_told(db, "mum")) == 1 and len(_told(db, "dad")) == 1
    # An adult's own account: nobody to tell, nothing told.
    adult = _adult(app, admin_client)
    own = adult.get("/api/v1/my/athletes").json()[0]["id"]
    r = adult.post(f"/api/v1/my/athletes/{own}/changes", json={"phone": "+380931112299"})
    assert r.status_code == 200 and r.json(), r.text
    assert len(db.scalars(select(Delivery).where(Delivery.kind == KIND)).all()) == 2


def test_without_a_parents_cabinet_nothing_is_sent_and_nothing_is_blocked(
    teen: Teen, db: Session
) -> None:
    assert teen.change(teen.me)
    teen.absence(teen.me)
    teen.tournament(teen.me)
    teen.order(teen.me)
    teen.photo(teen.me, "medical")
    assert db.scalars(select(Delivery).where(Delivery.kind == KIND)).all() == []


def test_a_parent_without_the_cabinet_any_more_is_not_told(teen: Teen, db: Session) -> None:
    teen.parent()
    account = teen.admin.get(f"/api/v1/athletes/{teen.id}/account").json()
    link = next(x for x in account["links"] if x["relation"] == "parent")
    r = teen.admin.delete(f"/api/v1/athletes/{teen.id}/account/links/{link['id']}")
    assert r.status_code == 204
    teen.tournament(teen.me)
    assert _told(db, "mum") == []


# ---- A3: the staff sees who sent it --------------------------------------------------------


def test_the_staff_pages_mark_what_a_minor_sent(teen: Teen, admin_client: TestClient) -> None:
    mum = teen.parent()
    changes = teen.change(teen.me)
    absence = teen.absence(teen.me)
    cup = teen.tournament(teen.me)
    teen.order(teen.me)
    certificate = teen.photo(teen.me, "medical")
    policy = teen.photo(teen.me, "insurance")
    marked = (
        "/admin/changes",
        f"/changes/{changes[0]['id']}",
        "/absences",
        f"/absences/{absence}",
        f"/tournaments/{cup}",
        "/shop/orders",
        "/medical",
        f"/medical/uploads/{certificate}",
        "/insurance",
        f"/insurance/uploads/{policy}",
    )
    for path in marked:
        page = admin_client.get(path)
        assert page.status_code == 200, path
        assert page.text.count(MARK) == 1, path
    del mum


def test_what_a_parent_sent_is_not_marked(
    app: FastAPI, admin_client: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at(monkeypatch, "12:00")
    teen = Teen(app, admin_client, seed)
    mum = teen.parent()
    changes = teen.change(mum)
    absence = teen.absence(mum)
    cup = teen.tournament(mum)
    teen.order(mum)
    certificate = teen.photo(mum, "medical")
    for path in (
        "/admin/changes",
        f"/changes/{changes[0]['id']}",
        "/absences",
        f"/absences/{absence}",
        f"/tournaments/{cup}",
        "/shop/orders",
        "/medical",
        f"/medical/uploads/{certificate}",
    ):
        page = admin_client.get(path)
        assert page.status_code == 200 and MARK not in page.text, path


def test_the_marks_of_a_list_are_one_query(
    teen: Teen, app: FastAPI, admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """However many rows a list has, the links of the cabinets are read once for the mark."""
    others = [Teen(app, admin_client, seed, tag) for tag in ("2", "3")]
    cup = teen.tournament(teen.me)
    for t in (teen, *others):
        t.change(t.me)
        t.absence(t.me)
        t.order(t.me)
        t.photo(t.me, "medical")
        t.photo(t.me, "insurance")
        if t is not teen:
            r = t.me.post(f"{t.api}/tournaments/{cup}/request", json={"note": ""})
            assert r.status_code == 201, r.text
    engine = db.get_bind()
    for path in (
        "/admin/changes",
        "/absences",
        f"/tournaments/{cup}",
        "/shop/orders",
        "/medical",
        "/insurance",
    ):
        seen: list[str] = []

        def watch(*args: Any, seen: list[str] = seen) -> None:
            seen.append(args[2])

        event.listen(engine, "before_cursor_execute", watch)
        try:
            page = admin_client.get(path)
        finally:
            event.remove(engine, "before_cursor_execute", watch)
        assert page.status_code == 200 and page.text.count(MARK) == 3, path
        marks = [
            q
            for q in seen
            if "SELECT portal_link.user_id, portal_link.athlete_id, athlete.birth_date" in q
        ]
        assert len(marks) == 1, (path, marks)


# ---- A4: the money -----------------------------------------------------------------------


def _debt(teen: Teen) -> None:
    _membership(teen.admin, _plan(teen.admin), teen.id, TODAY, TODAY + timedelta(days=30))
    r = teen.admin.put(
        "/api/v1/membership/payment-details",
        json={"recipient": "ГО Клуб", "iban": "UA213223130000026007233566001"},
    )
    assert r.status_code == 200, r.text


def _money(text: str) -> bool:
    plain = text.replace("\xa0", " ")
    return "1 200" in plain or "UA21" in plain or "ГО Клуб" in plain


def test_with_a_parents_cabinet_the_minor_does_not_see_the_money(teen: Teen) -> None:
    _debt(teen)
    # Nobody else in the family has a cabinet: the minor sees it, so that somebody does.
    payment, home = teen.me.get(f"/my/payment?a={teen.id}"), teen.me.get(f"/my?a={teen.id}")
    assert payment.status_code == 200 and _money(payment.text) and _money(home.text)
    assert "data-parents-pay" not in payment.text

    mum = teen.parent()
    payment, home = teen.me.get(f"/my/payment?a={teen.id}"), teen.me.get(f"/my?a={teen.id}")
    assert payment.status_code == 200 and not _money(payment.text) and not _money(home.text)
    assert payment.text.count("data-parents-pay") >= 1
    assert "Оплату бачать батьки" in payment.text
    # The membership itself (the plan, the period) is still there.
    assert "data-portal-membership" in payment.text and "Місячний" in payment.text
    cards = teen.me.get(f"{teen.api}/cards/payment").json()
    assert cards and not _money(str(cards))
    lines = teen.me.get(f"{teen.api}/summary").json()["lines"]
    assert not _money(str(lines))

    # The parent sees all of it.
    payment, home = mum.get(f"/my/payment?a={teen.id}"), mum.get(f"/my?a={teen.id}")
    assert _money(payment.text) and _money(home.text) and "data-parents-pay" not in payment.text
    assert _money(str(mum.get(f"{teen.api}/cards/payment").json()))


def test_an_adult_with_a_parents_account_left_over_sees_the_money(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    from app.modules.athletes.models import Athlete

    aid = _athlete(admin_client, "Майже", _born(17))
    me = _join(app, _invite(admin_client, aid, "self")["url"], "almost")
    _join(app, _invite(admin_client, aid, "parent")["url"], "mum17")
    _membership(admin_client, _plan(admin_client), aid, TODAY, TODAY + timedelta(days=30))
    assert not _money(me.get(f"/my/payment?a={aid}").text)
    athlete = db.get(Athlete, aid)
    assert athlete is not None
    athlete.birth_date = _born(18)
    db.commit()
    assert _money(me.get(f"/my/payment?a={aid}").text)
