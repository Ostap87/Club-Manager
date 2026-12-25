"""Broadcasts: who may write to whom, the age rules, the window, the check, the history
and the ways other modules open the window."""

from __future__ import annotations

import html
import re
from collections.abc import Iterator, Mapping
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import Actor
from app.core.i18n import get_translator
from app.core.models import Role
from app.core.modules.registry import registry
from app.core.rbac.service import PermissionService
from app.modules.athletes.models import Athlete
from app.modules.broadcast import service, texts
from app.modules.broadcast.message_types import MESSAGE_TYPE, MessageType
from app.modules.broadcast.models import Broadcast
from app.modules.medical.models import MedicalCertificate
from app.modules.membership.models import Membership, MembershipPlan
from tests.api.broadcast_helpers import (
    API,
    Post,
    account,
    at,
    body,
    confirm,
    deliveries,
    draft,
    later,
    person,
    preview,
    recipients,
    send,
    stored,
)
from tests.api.conftest_b import club, disable_module, menu_with_tabs, set_level
from tests.api.test_competitions import _discipline, _tournament
from tests.api.test_groups import _group, _members
from tests.conftest import Seed, club_day

TODAY = club_day()


def _debt(db: Session, seed: Seed, athlete_id: str) -> None:
    plan = MembershipPlan(
        club_id=seed.club.id, name="Місячний", price=Decimal("1200"), duration_months=1
    )
    db.add(plan)
    db.flush()
    db.add(
        Membership(
            club_id=seed.club.id,
            athlete_id=athlete_id,
            plan_id=plan.id,
            start_date=TODAY - timedelta(days=3),
            end_date=TODAY + timedelta(days=27),
            price=Decimal("1200"),
        )
    )
    db.commit()


def _expiring(db: Session, seed: Seed, athlete_id: str) -> None:
    db.add(
        MedicalCertificate(
            club_id=seed.club.id,
            athlete_id=athlete_id,
            issued_on=TODAY - timedelta(days=300),
            valid_until=TODAY + timedelta(days=10),
        )
    )
    db.commit()


@pytest.fixture
def home(admin_client: TestClient, seed: Seed) -> str:
    """The coach's own member club; the coach may send."""
    club_id = club(admin_client, "Клуб тренера", [seed.coach.id])
    for resource in ("athlete.core", "training.group", "tournament"):
        assert set_level(admin_client, seed, resource, "read") < 300
    assert set_level(admin_client, seed, "broadcast", "write") < 300
    return club_id


def _form(client: TestClient, **over: Any) -> dict[str, Any]:
    return {
        "csrf_token": client.headers["X-CSRF-Token"],
        "title": "Збори",
        "text": "Чекаємо.",
        "message_type": "text",
        "audience": "family",
        "channel_1": "telegram",
        "channel_2": "email",
        "channel_3": "in_app",
        "when": "now",
        "action": "review",
        **over,
    }


# ---- rights ----------------------------------------------------------


def test_reading_messages_gives_no_right_to_send(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Клуб тренера", [seed.coach.id])
    a = person(db, seed, "Мій", email="mine@example.com", member_club=home)
    set_level(admin_client, seed, "message", "write")
    set_level(admin_client, seed, "broadcast", "read")
    assert coach_client.get("/broadcasts").status_code == 200
    assert "data-new-broadcast" not in coach_client.get("/broadcasts").text
    assert coach_client.get("/broadcasts/new").status_code == 403
    assert coach_client.post(API, json=body([a])).status_code == 403
    assert coach_client.get(f"{API}/options").status_code == 403
    form = _form(coach_client, athletes=[a])
    assert coach_client.post("/broadcasts", data=form).status_code == 403
    assert coach_client.post("/broadcasts/start", data=form).status_code == 403

    set_level(admin_client, seed, "broadcast", "none")
    assert coach_client.get("/broadcasts").status_code == 403
    assert coach_client.get(API).status_code == 403
    assert 'href="/broadcasts"' not in menu_with_tabs(coach_client)
    # The other way round: the right to send opens no conversations.
    set_level(admin_client, seed, "broadcast", "write")
    set_level(admin_client, seed, "message", "none")
    assert coach_client.get("/broadcasts/new").status_code == 200
    assert coach_client.get("/messages").status_code == 403


def test_a_coach_without_finance_cannot_pick_debtors_or_learn_who_they_are(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, home: str
) -> None:
    a = person(db, seed, "Боржник", email="debt@example.com", member_club=home)
    _debt(db, seed, a)
    for resource in ("membership", "membership.payment"):
        set_level(admin_client, seed, resource, "none")
    assert "debtors" not in [s["id"] for s in coach_client.get(f"{API}/options").json()["segments"]]
    assert "Боржники" not in coach_client.get("/broadcasts/new?segment=debtors").text
    refused = coach_client.post(API, json=body(selection={"segments": ["debtors"]}))
    assert refused.status_code == 403 and "Боржник" not in refused.text
    form = _form(coach_client, segments=["debtors"])
    assert coach_client.post("/broadcasts", data=form).status_code == 403
    assert coach_client.post("/broadcasts/start", data=form).status_code == 403

    # With the right to the memberships but not to the payments it stays closed.
    set_level(admin_client, seed, "membership", "read")
    r = coach_client.post(API, json=body(selection={"segments": ["debtors"]}))
    assert r.status_code == 403
    set_level(admin_client, seed, "membership.payment", "read")
    b = send(coach_client, [], selection={"segments": ["debtors"]})
    assert "Боржник" in coach_client.get(f"/broadcasts/{b}").text

    # The right is taken away: the old list closes too, and nothing can be repeated.
    set_level(admin_client, seed, "membership.payment", "none")
    page = coach_client.get(f"/broadcasts/{b}").text
    assert "data-people-hidden" in page and "Боржник Т" not in page
    assert "Боржники" not in page and "Боржники" not in coach_client.get("/broadcasts").text
    got = coach_client.get(f"{API}/{b}/recipients").json()
    assert got == {"visible": False, "hidden": 0, "items": []}
    assert coach_client.post(f"{API}/{b}/retry", json={}).status_code in (403, 409)
    # The text may be about the debt: without the right there is no copy to send on.
    assert coach_client.post(f"{API}/{b}/copy").status_code == 403
    assert "data-copy-broadcast" not in coach_client.get(f"/broadcasts/{b}").text


def test_a_coach_without_medical_rights_cannot_pick_certificates(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, home: str
) -> None:
    a = person(db, seed, "Довідка", email="med@example.com", member_club=home)
    _expiring(db, seed, a)
    set_level(admin_client, seed, "medical", "none")
    assert "medical" not in coach_client.get(f"{API}/options").text
    assert "Довідка закінчується" not in coach_client.get("/broadcasts/new").text
    r = coach_client.post(API, json=body(selection={"segments": ["medical"]}))
    assert r.status_code == 403
    set_level(admin_client, seed, "medical", "read")
    b = send(coach_client, [], selection={"segments": ["medical"]})
    assert [r.athlete_ids for r in recipients(db, b)] == [[a]]


def test_a_coach_writes_only_to_own_athletes_and_sees_only_own_broadcasts(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, home: str
) -> None:
    mine = person(db, seed, "Мій", email="mine@example.com", member_club=home)
    alien = person(
        db, seed, "Чужий", email="alien@example.com", member_club=club(admin_client, "Інший")
    )
    options = coach_client.get("/broadcasts/new").text
    assert "Мій" in options and "Чужий" not in options
    assert coach_client.post(API, json=body([alien])).status_code == 422
    b = send(coach_client, [], selection={"segments": ["all"]})
    assert [r.athlete_ids for r in recipients(db, b)] == [[mine]]

    other = send(admin_client, [mine, alien])
    for path in ("", "/recipients", "/preview"):
        assert coach_client.get(f"{API}/{other}{path}").status_code == 404
    assert coach_client.get(f"/broadcasts/{other}").status_code == 404
    for action in ("cancel", "retry", "copy", "reopen"):
        assert coach_client.post(f"{API}/{other}/{action}", json={}).status_code == 404
    assert [i["id"] for i in coach_client.get(API).json()["items"]] == [b]
    assert {i["id"] for i in admin_client.get(API).json()["items"]} == {b, other}


def test_another_module_asks_by_the_same_rules(
    admin_client: TestClient, db: Session, seed: Seed, home: str
) -> None:
    from app.core.clock import club_context
    from app.core.rbac.service import PermissionDenied
    from app.core.tenancy import NotFound

    a = person(db, seed, "Мій", email="mine@example.com", member_club=home)
    b = send(admin_client, [a])

    def ask(user_id: str, role: Role, **kw: Any) -> Broadcast:
        actor = Actor(user_id, "X", seed.club.id, role)
        ctx = club_context(db, seed.club.id, actor)
        return service.readable(db, ctx, PermissionService(db, actor), b, **kw)

    assert ask(seed.admin.id, Role.ADMIN, write=True).id == b
    with pytest.raises(NotFound):  # somebody else's
        ask(seed.coach.id, Role.COACH)
    set_level(admin_client, seed, "broadcast", "read")
    with pytest.raises(PermissionDenied):
        ask(seed.coach.id, Role.COACH, write=True)


def test_only_an_administrator_deletes(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, home: str
) -> None:
    a = person(db, seed, "Мій", email="mine@example.com", member_club=home)
    b = send(coach_client, [a])
    assert coach_client.delete(f"{API}/{b}").status_code == 403
    form = {"csrf_token": coach_client.headers["X-CSRF-Token"]}
    assert coach_client.post(f"/broadcasts/{b}/delete", data=form).status_code == 403
    assert admin_client.delete(f"{API}/{b}").status_code == 409  # still being sent
    Post(db).run()
    assert admin_client.delete(f"{API}/{b}").status_code == 204
    assert admin_client.get(f"{API}/{b}").status_code == 404
    assert stored(db, b).deleted_at is not None  # kept


def test_a_cabinet_has_no_broadcasts(
    app: Any, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from tests.conftest import web_login

    a = person(db, seed, "Кабінетний")
    account(db, seed, "cabinet", a)
    with TestClient(app) as c:
        web_login(c, "cabinet", "Long-Enough-Pass-2026")
        assert c.get("/broadcasts").status_code in (403, 404)
        assert c.get(API).status_code in (403, 404)


# ---- the age rules ----------------------------------------------------------


def test_minors_and_their_parents(admin_client: TestClient, db: Session, seed: Seed) -> None:
    parents = (("Мама", "mama@example.com"),)
    kid = person(db, seed, "Дитина", years=10, email="kid@example.com", parents=parents)
    teen = person(
        db,
        seed,
        "Підліток",
        years=16,
        email="teen@example.com",
        parents=(("Т", "tato@example.com"),),
    )
    adult = person(
        db, seed, "Дорослий", email="adult@example.com", parents=(("Б", "baba@example.com"),)
    )
    ids = [kid, teen, adult]

    def told(**over: Any) -> list[str]:
        for d in deliveries(db):
            db.delete(d)
        db.commit()
        send(admin_client, ids, **over)
        return sorted(d.recipient for d in deliveries(db))

    assert told(audience="family") == [
        "adult@example.com",
        "mama@example.com",
        "tato@example.com",
        "teen@example.com",
    ]
    # Under 15 the parents are told whatever was chosen.
    assert told(audience="athletes") == [
        "adult@example.com",
        "mama@example.com",
        "teen@example.com",
    ]
    # About money: a minor is not told.
    assert told(audience="athletes", about_money=True) == [
        "adult@example.com",
        "mama@example.com",
        "tato@example.com",
    ]


def test_debtors_are_always_about_money(admin_client: TestClient, db: Session, seed: Seed) -> None:
    a = person(
        db, seed, "Боржник", years=16, email="teen@example.com", parents=(("М", "m@example.com"),)
    )
    _debt(db, seed, a)
    b = draft(admin_client, [], selection={"segments": ["debtors"]}, audience="athletes")
    assert admin_client.get(f"{API}/{b}").json()["about_money"] is True
    confirm(admin_client, b)
    assert [d.recipient for d in deliveries(db)] == ["m@example.com"]
    # The change log of the athlete does not tell why the athlete was chosen.
    from sqlalchemy import select

    from app.core.models import AuditLog

    entry = db.scalar(
        select(AuditLog).where(AuditLog.entity_id == a, AuditLog.entity_type == "athlete")
    )
    rows = db.scalars(select(AuditLog).where(AuditLog.action == "broadcast_sent")).all()
    each = [e for e in rows if e.entity_type == "athlete"]
    assert entry is not None and len(each) == 1 and "оржник" not in str(each[0].changes)


def test_an_account_is_told_the_way_the_person_chose(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The e-mail of the card is the account's own: the person did not switch letters on."""
    a = person(db, seed, "Кабінетний", email="me@example.com")
    account(db, seed, "me", a, email="me@example.com")
    b = draft(admin_client, [a], channels=["email", "in_app"])
    assert preview(admin_client, b)["by_channel"] == {"in_app": 1}
    only_mail = draft(admin_client, [a], channels=["email"])
    seen = preview(admin_client, only_mail)
    assert seen["reachable"] == 0 and [p["relation"] for p in seen["missing"]] == ["self"]


# ---- the sources ----------------------------------------------------------


def test_groups_and_tournaments(
    admin_client: TestClient, db: Session, seed: Seed, home: str
) -> None:
    a = person(db, seed, "Груповий", email="g@example.com", member_club=home)
    c = person(db, seed, "Турнірний", email="t@example.com", member_club=home)
    person(db, seed, "Зайвий", email="x@example.com", member_club=home)
    g = _group(admin_client, home)
    _members(admin_client, g["id"], a)
    t = _tournament(admin_client)
    r = admin_client.post(
        f"/api/v1/athletes/{c}/registrations",
        json={
            "tournament_id": t["id"],
            "discipline_id": _discipline(admin_client, "bjj_gi"),
            "weight_class": "-76",
        },
    )
    assert r.status_code == 201, r.text
    b = send(
        admin_client,
        [],
        selection={"groups": [g["id"]], "tournaments": [t["id"]]},
        text="{ім'я}, група «{група}», {дата}",
        text_date="2026-12-31",
    )
    assert {i for r in recipients(db, b) for i in r.athlete_ids} == {a, c}
    texts_sent = {d.recipient: d.body for d in deliveries(db)}
    assert texts_sent["g@example.com"].startswith("Тест, група «Діти 7–10», 31.12.2026")
    assert texts_sent["t@example.com"].startswith("Тест, група «», 31.12.2026")
    page = admin_client.get("/broadcasts").text
    assert "Група «Діти 7–10»" in page and "Kyiv Open" in page


def test_a_module_switched_off_takes_its_source_away(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Боржник", email="debt@example.com")
    _debt(db, seed, a)
    assert "debtors" in admin_client.get(f"{API}/options").text
    disable_module(admin_client, "membership")
    assert "debtors" not in admin_client.get(f"{API}/options").text
    r = admin_client.post(API, json=body(selection={"segments": ["debtors"]}))
    assert r.status_code == 403


# ---- the window ----------------------------------------------------------


def test_the_window_step_by_step(admin_client: TestClient, db: Session, seed: Seed) -> None:
    a = person(db, seed, "Віконна", email="w@example.com")
    none = person(db, seed, "Безканалу")
    form = _form(admin_client, athletes=[a, none], text="Вітаємо, {ім'я}!")
    r = admin_client.post("/broadcasts", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/review")
    page = admin_client.get(r.headers["location"]).text
    assert 'data-reachable="1"' in page and 'data-missing="1"' in page
    assert "Вітаємо, Тест!" in page and "w@example.com" not in page
    fingerprint = re.search(r'name="fingerprint" value="([0-9a-f]+)"', page)
    assert fingerprint
    b = r.headers["location"].split("/")[2]
    r = admin_client.post(
        f"/broadcasts/{b}/confirm",
        data={
            "csrf_token": admin_client.headers["X-CSRF-Token"],
            "fingerprint": fingerprint.group(1),
        },
        follow_redirects=False,
    )
    assert r.headers["location"] == f"/broadcasts/{b}"
    page = admin_client.get(f"/broadcasts/{b}").text
    assert "У черзі" in page and "Немає каналу" in page and "w@example.com" not in page
    page = admin_client.get(f"/broadcasts/{b}?status=no_channel").text
    assert "Безканалу" in page and "Віконна" not in page


def test_the_list_changed_between_the_check_and_the_confirmation(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    person(db, seed, "Перша", email="one@example.com")
    b = draft(admin_client, [], selection={"segments": ["all"]})
    seen = preview(admin_client, b)["fingerprint"]
    person(db, seed, "Друга", email="two@example.com")
    r = admin_client.post(f"{API}/{b}/confirm", json={"fingerprint": seen})
    assert r.status_code == 409 and deliveries(db) == []
    assert stored(db, b).status == "draft"
    confirm(admin_client, b)
    assert len(deliveries(db)) == 2


def test_errors_of_the_window(admin_client: TestClient, db: Session, seed: Seed) -> None:
    a = person(db, seed, "Віконна", email="w@example.com")
    cases: list[tuple[dict[str, Any], str]] = [
        ({"title": " "}, "title"),
        ({"text": ""}, "text"),
        ({"text": "Привіт, {імя}!"}, "text"),
        ({"text": "я" * 3501}, "text"),
        ({"channels": []}, "channels"),
        ({"channels": ["pigeon"]}, "channels"),
        ({"audience": "all"}, "audience"),
        ({"scheduled_at": "2020-01-01T10:00"}, "scheduled_at"),
        ({"scheduled_at": "tomorrow"}, "scheduled_at"),
        ({"scheduled_at": "2090-01-01T10:00"}, "scheduled_at"),
        ({"message_type": "pigeon"}, "message_type"),
        ({"selection": {}}, "selection"),
        ({"selection": {"segments": ["rich"]}}, "selection"),
        ({"selection": {"groups": ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]}}, "selection"),
    ]
    for over, name in cases:
        r = admin_client.post(API, json=body([a], **over))
        assert r.status_code == 422, (over, r.text)
        assert name in r.json()["errors"], (over, r.text)
    page = admin_client.post("/broadcasts", data=_form(admin_client, athletes=[a], text=""))
    assert page.status_code == 422 and f'value="{a}" checked' in page.text
    page = admin_client.post("/broadcasts", data=_form(admin_client, athletes=[a], when="later"))
    assert page.status_code == 422 and "Вкажіть дату й час" in page.text


def test_ready_texts(admin_client: TestClient, db: Session, seed: Seed) -> None:
    a = person(db, seed, "Віконна", email="w@example.com")
    t = get_translator("uk")
    for key in texts.TEMPLATES:
        ready = texts.template(t, key)
        assert ready is not None
        assert not texts.unknown(t, ready[0]) and not texts.unknown(t, ready[1])
        page = admin_client.post(
            "/broadcasts", data=_form(admin_client, athletes=[a], template=key)
        ).text
        assert ready[0].replace("'", "&#39;") in page and f'value="{a}" checked' in page
    page = admin_client.post("/broadcasts", data=_form(admin_client, template="payment")).text
    assert 'name="about_money" value="1" checked' in page
    assert admin_client.get(API).json()["total"] == 0  # nothing was saved


def test_no_brackets_of_values_are_filled_twice(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """A name that looks like a placeholder stays a name."""
    a = person(db, seed, "Дужкова", email="b@example.com")
    row = db.get(Athlete, a)
    assert row is not None
    row.first_name = "{дата}"
    db.commit()
    b = draft(admin_client, [a], text="Вітаємо, {ім'я}!")
    assert preview(admin_client, b)["sample_text"] == "Вітаємо, {дата}!"


# ---- other modules ----------------------------------------------------------


def test_the_address_accepts_a_group(
    admin_client: TestClient, db: Session, seed: Seed, home: str
) -> None:
    g = _group(admin_client, home)
    page = admin_client.get(f"/broadcasts/new?group={g['id']}").text
    assert f'name="groups" value="{g["id"]}" checked' in page
    page = admin_client.get("/broadcasts/new?segment=debtors").text
    assert 'name="segments" value="debtors" checked' in page
    assert "data-dropped" not in page
    # What is not there (or not the person's) is left out, and the page says so.
    r = admin_client.get("/broadcasts/new?group=%27%3Cx&segment=zzz")
    assert r.status_code == 200 and "data-dropped" in r.text


def test_chosen_athletes_come_without_ids_in_the_address(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    ids = [person(db, seed, f"Обрана{n}", email=f"c{n}@example.com") for n in range(3)]
    r = admin_client.post(
        "/broadcasts/start",
        data={"csrf_token": admin_client.headers["X-CSRF-Token"], "athletes": ids[:2]},
        follow_redirects=False,
    )
    assert r.status_code == 303 and re.fullmatch(
        r"/broadcasts/[0-9A-Z]{26}/edit", r.headers["location"]
    )
    page = admin_client.get(r.headers["location"]).text
    assert [f'value="{i}" checked' in page for i in ids] == [True, True, False]
    # Not finished yet: the check says what is missing.
    review = r.headers["location"].replace("/edit", "/review")
    assert "Вкажіть тему" in admin_client.get(review).text


def test_who_left_the_club_is_not_taken_into_a_new_draft(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    here, left = (person(db, seed, n, email=f"{n}@example.com") for n in ("Наявна", "Вибула"))
    gone = admin_client.patch(f"/api/v1/athletes/{left}", json={"status": "left"})
    assert gone.status_code == 200, gone.text
    token = {"csrf_token": admin_client.headers["X-CSRF-Token"]}
    r = admin_client.post("/broadcasts/start", data={**token, "athletes": [here, left]})
    assert r.url.path.endswith("/edit") and "до одержувачів не додано" in html.unescape(r.text)
    drafts = db.scalars(select(Broadcast)).all()
    assert [b.selection["athletes"] for b in drafts] == [[here]]
    r = admin_client.post("/broadcasts/start", data={**token, "athletes": [left]})
    assert r.url.path == "/broadcasts" and "вибули з клубу" in html.unescape(r.text)
    db.expire_all()
    assert len(db.scalars(select(Broadcast)).all()) == 1


def test_start_draft_from_code(admin_client: TestClient, db: Session, seed: Seed) -> None:
    from app.core.clock import club_context

    a = person(db, seed, "Обрана", email="c@example.com")
    actor = Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN)
    ctx = club_context(db, seed.club.id, actor)
    url = service.start_draft(
        db, ctx, PermissionService(db, actor), athletes=[a], title="Тема", text="Текст"
    )
    db.commit()
    page = admin_client.get(url).text
    assert 'value="Тема"' in page and f'value="{a}" checked' in page


def _clean_poll(_s: Session, _ctx: Any, raw: Mapping[str, Any]) -> dict[str, Any]:
    from app.core.errors import ValidationFailed

    if not raw.get("question"):
        raise ValidationFailed({"question": "error.required"})
    return {"question": str(raw["question"])}


def _poll_body(_s: Session, b: Broadcast, _r: Any, text: str) -> str:
    return f"{text}\n\n{(b.payload or {})['question']}"


@pytest.fixture
def poll(app: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[MessageType]:
    kind = MessageType(
        "poll",
        "broadcast.type.text",
        clean=_clean_poll,
        body=_poll_body,
        link=lambda _s, _b, r: f"/my/polls/{r.id}",
        check=lambda _s, _ctx, b: {"question": "error.required"} if b.scheduled_at else {},
        result_url=lambda _s, b: f"/polls/{b.id}",
    )
    monkeypatch.setitem(registry.get("sample").extensions, MESSAGE_TYPE, [kind])
    yield kind


def test_another_module_adds_a_kind_of_message(
    poll: MessageType, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Опитана")
    account(db, seed, "polled", a)
    page = admin_client.get("/broadcasts/new").text
    assert '<option value="poll"' in page
    r = admin_client.post(API, json=body([a], message_type="poll"))
    assert r.status_code == 422 and "question" in r.json()["errors"]
    b = draft(admin_client, [a], message_type="poll", payload={"question": "Хто їде?"})
    assert preview(admin_client, b)["sample_text"].endswith("Хто їде?")
    confirm(admin_client, b)
    d = deliveries(db)[0]
    assert f'href="/polls/{b}"' in admin_client.get(f"/broadcasts/{b}").text
    # The kind's own check sees the time of sending.
    late = draft(
        admin_client,
        [a],
        message_type="poll",
        payload={"question": "Хто їде?"},
        scheduled_at=at(later(5)),
    )
    r = admin_client.get(f"{API}/{late}/preview")
    assert r.status_code == 422 and "question" in r.json()["errors"]
    assert d.body.endswith("Хто їде?") and d.link == f"/my/polls/{recipients(db, b)[0].id}"


# ---- the API and the pages ----------------------------------------------------------


def test_the_api_is_documented(app: Any) -> None:
    paths = app.openapi()["paths"]
    for path in ("", "/options", "/{broadcast_id}/confirm", "/{broadcast_id}/recipients"):
        assert f"{API}{path}" in paths


def test_a_repeat_from_the_page_and_a_copy(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Безканалу")
    c = person(db, seed, "Зканалом", email="yes@example.com")
    b = send(admin_client, [a, c])
    Post(db).run()
    token = {"csrf_token": admin_client.headers["X-CSRF-Token"]}
    page = admin_client.get(f"/broadcasts/{b}").text
    assert "Повторити недоставлені" in page
    page = admin_client.post(f"/broadcasts/{b}/retry", data=token).text
    assert "Немає кому повторити" in page and len(deliveries(db)) == 1
    r = admin_client.post(f"/broadcasts/{b}/copy", data=token, follow_redirects=False)
    assert r.headers["location"].endswith("/edit") and r.headers["location"].split("/")[2] != b
    assert admin_client.post(f"/broadcasts/{b}/explode", data=token).status_code == 404


def test_a_scheduled_page(admin_client: TestClient, db: Session, seed: Seed) -> None:
    a = person(db, seed, "Планова", email="p@example.com")
    b = send(admin_client, [a], scheduled_at=at(later(5)))
    page = admin_client.get(f"/broadcasts/{b}").text
    assert "data-reopen" in page and "data-cancel" in page and "Заплановано" in page
    token = {"csrf_token": admin_client.headers["X-CSRF-Token"]}
    r = admin_client.post(f"/broadcasts/{b}/reopen", data=token, follow_redirects=False)
    assert r.headers["location"] == f"/broadcasts/{b}/edit"
    assert 'name="when" value="later"' in admin_client.get(r.headers["location"]).text


def test_the_super_administrator_is_not_named(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed, home: str
) -> None:
    """Nobody else's page names the owner of the installation."""
    svc_names = service.BroadcastService.names
    assert svc_names is not None
    a = person(db, seed, "Мій", email="mine@example.com", member_club=home)
    b = send(admin_client, [a])
    boss = seed.admin.is_superadmin
    if boss:
        row = db.get(Broadcast, b)
        assert row is not None
        row.created_by = seed.coach.id
        db.commit()
        page = coach_client.get(f"/broadcasts/{b}").text
        assert "Адміністрація клубу" in page
        assert coach_client.get(f"{API}/{b}").json()["sender"] is None


def test_seed_sends_nothing(admin_client: TestClient, db: Session, seed: Seed) -> None:
    from app.core.clock import club_context
    from app.modules.broadcast.seed import seed as demo

    for n in range(6):
        person(db, seed, f"Демо{n}", born=date(2000, 1, 1 + n))
    demo(db, club_context(db, seed.club.id, Actor(None, "seed", seed.club.id, None)), 6)
    db.commit()
    assert admin_client.get(API).json()["total"] == 2 and deliveries(db) == []
    assert admin_client.get("/broadcasts").status_code == 200
