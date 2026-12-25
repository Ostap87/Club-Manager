"""«Потребує уваги»: the sources (a condition gives an item, a removed condition takes it
away), who sees what, what "postponed" and "solved" mean, the block of the home page."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text
from sqlalchemy.orm import Session

from app.core import clock
from app.core.attention import (
    ATTENTION_EXTENSION_POINT,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.context import Actor
from app.core.db import get_db
from app.core.models import AuditLog, ClubRole, Role, UserClub
from app.core.modules.registry import ModuleAccess
from app.core.rbac.service import PermissionService
from app.core.ui import hidden_ui
from app.modules.attention.models import AttentionMark
from app.modules.attention.service import has_sources, sweep
from tests.api.conftest_b import athlete, club, disable_module, set_level, without_ids
from tests.api.test_medical import _cert
from tests.api.test_membership import _membership, _plan
from tests.api.test_ui_config import ui_set
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, club_day, page_csrf, web_login

TODAY = club_day()
API = "/api/v1/attention"
TOMORROW = TODAY + timedelta(days=1)


def _all(client: TestClient, state: str = "open") -> list[dict[str, Any]]:
    r = client.get(API, params={"state": state})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["failed"] == [] and body["counts"][state] == len(body["items"])
    return list(body["items"])


def _of(client: TestClient, source: str, state: str = "open") -> list[dict[str, Any]]:
    return [i for i in _all(client, state) if i["source"] == source]


def _decide(client: TestClient, action: str, item: dict[str, Any], **extra: Any) -> Any:
    body = {"source": item["source"], "key": item["key"], **extra}
    return client.post(f"{API}/{action}", json=body)


def _pay(client: TestClient, membership_id: str, amount: str) -> str:
    r = client.post(f"/api/v1/membership/{membership_id}/payments", json={"amount": amount})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _shift(monkeypatch: pytest.MonkeyPatch, days: int) -> None:
    """The club's clock ``days`` later than the run."""
    now = clock._utcnow()
    monkeypatch.setattr(clock, "_utcnow", lambda: now + timedelta(days=days))


@pytest.fixture(autouse=True)
def healthy_installation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither the backups nor the disk of the machine the tests run on is an item here."""
    disk = SimpleNamespace(low=False)
    monkeypatch.setattr("app.modules.attention.sources.current_health", lambda: None)
    monkeypatch.setattr("app.modules.storage_monitor.attention.space_status", lambda _s: disk)


# ---- a source of the tests: what the page does with any item -----------------------------


class Causes:
    """A module's records: what waits now."""

    def __init__(self) -> None:
        self.items: list[AttentionItem] = []
        self.broken = False
        self.asked = 0

    def __call__(self, q: AttentionQuery) -> Iterator[AttentionItem]:
        self.asked += 1
        if self.broken:
            raise RuntimeError("password=hunter2 at 10.0.0.1")
        return iter(list(self.items))

    def put(self, key: str = "1", occurrence: str = "a", **extra: Any) -> None:
        extra = {"title": "Зламалося", "subject": "Насос", "href": "/club", **extra}
        self.items = [AttentionItem(key, occurrence, **extra)]


@pytest.fixture
def source(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Causes]:
    from app.core.modules.registry import registry

    spec = registry.get("sample")
    assert spec is not None

    def add(**limits: Any) -> Causes:
        causes = Causes()
        items = [AttentionSource("sample.thing", "module.sample", causes, **limits)]
        monkeypatch.setitem(spec.extensions, ATTENTION_EXTENSION_POINT, items)
        return causes

    return add


# ---- the sources: a condition, an item, no condition, no item -----------------------------


def test_debt_until_it_is_paid(admin_client: TestClient) -> None:
    aid = athlete(admin_client, "Боржник", club(admin_client, "Дім"))
    m = _membership(admin_client, aid, _plan(admin_client, price="1200"))
    [item] = _of(admin_client, "membership.debt")
    assert item["subject"] == "Боржник Тест" and "1" in item["detail"]
    assert (item["tone"], item["href"]) == ("danger", f"/membership/{m['id']}")
    assert item["since"] == TODAY.isoformat() and item["action"] == "Внести оплату"
    _pay(admin_client, m["id"], "700")
    [item] = _of(admin_client, "membership.debt")
    assert "500" in item["detail"]
    _pay(admin_client, m["id"], "500")
    assert _of(admin_client, "membership.debt") == []


def test_membership_term_until_it_is_renewed(admin_client: TestClient) -> None:
    aid = athlete(admin_client, "Строковий", club(admin_client, "Дім"))
    plan = _plan(admin_client, price="0")
    dates = {
        "start_date": (TODAY - timedelta(days=20)).isoformat(),
        "end_date": (TODAY + timedelta(days=3)).isoformat(),
    }
    m = _membership(admin_client, aid, plan, **dates)
    [item] = _of(admin_client, "membership.term")
    assert (item["title"], item["tone"]) == ("Абонемент закінчується", "warning")
    assert item["due"] == dates["end_date"] and item["href"] == f"/membership/new?renew={m['id']}"
    assert admin_client.get(item["href"]).status_code == 200
    # The next membership is there: the old one's end is nobody's concern.
    _membership(admin_client, aid, plan, start_date=(TODAY + timedelta(days=4)).isoformat())
    assert _of(admin_client, "membership.term") == []


def test_membership_that_ended_or_is_used_up(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client, price="0")
    ended = {
        "start_date": (TODAY - timedelta(days=60)).isoformat(),
        "end_date": (TODAY - timedelta(days=1)).isoformat(),
    }
    _membership(admin_client, athlete(admin_client, "Минулий", home), plan, **ended)
    used = athlete(admin_client, "Вичерпаний", home)
    m = _membership(admin_client, used, plan, sessions_total=4, sessions_before=4)
    items = {i["subject"].split()[0]: i for i in _of(admin_client, "membership.term")}
    assert items["Минулий"]["title"] == "Абонемент закінчився"
    assert items["Вичерпаний"]["title"] == "Тренування за абонементом використано"
    assert {i["tone"] for i in items.values()} == {"danger"}
    assert items["Вичерпаний"]["due"] == m["end_date"]
    r = admin_client.patch(f"/api/v1/membership/{m['id']}", json={"sessions_before": 0})
    assert r.status_code == 200, r.text
    assert [i["subject"] for i in _of(admin_client, "membership.term")] == ["Минулий Тест"]


def test_medical_certificate_until_a_new_one(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    soon, late, never = (athlete(admin_client, n, home) for n in ("Скоро", "Пізно", "Жодної"))
    _cert(admin_client, soon, TODAY + timedelta(days=5))
    _cert(admin_client, late, TODAY - timedelta(days=5))
    items = _of(admin_client, "medical.certificate")
    # The overdue one first; an athlete without a certificate is not an event.
    assert [(i["title"], i["tone"]) for i in items] == [
        ("Медична довідка прострочена", "danger"),
        ("Медична довідка закінчується", "warning"),
    ]
    assert items[1]["href"] == f"/medical/new?athlete={soon}" and never
    _cert(admin_client, late, TODAY + timedelta(days=300))
    _cert(admin_client, soon, TODAY + timedelta(days=300))
    assert _of(admin_client, "medical.certificate") == []


def test_insurance_until_a_new_policy(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    ids = [athlete(admin_client, n, home) for n in ("Полісний", "Безполісний")]

    def policy(aid: str, until: int) -> None:
        days = {"valid_from": TODAY - timedelta(days=100), "valid_until": TODAY}
        days["valid_until"] += timedelta(days=until)
        body = {"provider": "ARX", **{k: v.isoformat() for k, v in days.items()}}
        r = admin_client.post(f"/api/v1/athletes/{aid}/insurance", json=body)
        assert r.status_code == 201, r.text

    policy(ids[0], 10)
    policy(ids[1], -10)
    items = _of(admin_client, "insurance.policy")
    assert [i["title"] for i in items] == ["Страховка прострочена", "Страховка закінчується"]
    assert items[0]["href"] == f"/athletes/{ids[1]}#insurance"
    for aid in ids:
        policy(aid, 200)
    assert _of(admin_client, "insurance.policy") == []


# ---- who sees what ------------------------------------------------------------------------


def _everything(admin: TestClient, seed: Seed) -> tuple[str, str]:
    """One item of every kind for an athlete of the coach's club and for another's."""
    mine = club(admin, "Мій", [seed.coach.id])
    other = club(admin, "Чужий")
    plan = _plan(admin, price="900")
    days = {
        "start_date": (TODAY - timedelta(days=20)).isoformat(),
        "end_date": (TODAY + timedelta(days=2)).isoformat(),
    }
    ids = []
    for name, home in (("Свій", mine), ("Чужий", other)):
        aid = athlete(admin, name, home)
        ids.append(aid)
        _membership(admin, aid, plan, **days)
        _cert(admin, aid, TODAY + timedelta(days=5))
        body = {"provider": "ARX", "valid_until": (TODAY + timedelta(days=5)).isoformat()}
        assert admin.post(f"/api/v1/athletes/{aid}/insurance", json=body).status_code == 201
    return ids[0], ids[1]


def test_coach_with_attendance_only_sees_nothing_of_others(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _everything(admin_client, seed)
    assert set_level(admin_client, seed, "attendance", "read") == 204
    assert len(_all(admin_client)) == 8
    assert _all(coach_client) == []
    html = coach_client.get("/attention").text
    assert "data-attention-empty" in html and "Свій Тест" not in html and "₴" not in html
    assert "data-attention-widget" not in coach_client.get("/?home=1").text
    # What the coach does not see cannot be decided on either.
    for item in _all(admin_client):
        assert _decide(coach_client, "resolve", item).status_code == 404
        r = _decide(coach_client, "snooze", item, until=TOMORROW.isoformat())
        assert r.status_code == 404


def test_each_source_needs_its_own_right(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _everything(admin_client, seed)

    def seen() -> set[str]:
        items = _all(coach_client)
        assert {i["subject"] for i in items} <= {"Свій Тест"}  # never the other club's
        return {i["source"] for i in items}

    # The debts need the payments on top of the memberships.
    set_level(admin_client, seed, "membership", "read")
    assert seen() == {"membership.term"}
    [term] = _all(coach_client)
    assert "/membership/new" not in term["href"] and term["action"] == "Відкрити"
    assert "900" not in without_ids(term)
    set_level(admin_client, seed, "membership.payment", "read")
    assert seen() == {"membership.term", "membership.debt"}
    set_level(admin_client, seed, "membership", "none")
    assert seen() == set()
    set_level(admin_client, seed, "medical", "read")
    assert seen() == {"medical.certificate"}
    set_level(admin_client, seed, "athlete.insurance", "read")
    assert seen() == {"medical.certificate", "insurance.policy"}
    # Without the right to open a profile the button leads to the list of the policies.
    policy = next(i for i in _all(coach_client) if i["source"] == "insurance.policy")
    assert policy["href"] == "/insurance?status=expiring"
    assert coach_client.get(policy["href"]).status_code == 200


def test_switched_off_and_hidden_sections_give_no_items(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _everything(admin_client, seed)
    for resource in ("membership", "membership.payment", "medical"):
        set_level(admin_client, seed, resource, "read")
    ui_set(admin_client, "ui:membership.tab.debtors", False)
    assert {i["source"] for i in _all(coach_client)} == {"membership.term", "medical.certificate"}
    ui_set(admin_client, "nav:/membership", False)
    assert {i["source"] for i in _all(coach_client)} == {"medical.certificate"}
    disable_module(admin_client, "medical")
    assert _all(coach_client) == []
    assert "medical.certificate" not in {i["source"] for i in _all(admin_client)}
    # The page itself: off for the coaches, then hidden.
    disable_module(admin_client, "attention", "coach")
    assert coach_client.get("/attention").status_code == 404
    assert coach_client.get(API).status_code == 404
    assert 'href="/attention"' not in coach_client.get("/").text
    assert admin_client.get("/attention").status_code == 200


def test_insurance_leads_to_a_page_the_coach_has(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _everything(admin_client, seed)
    for resource in ("athlete.core", "athlete.insurance"):
        set_level(admin_client, seed, resource, "read")
    [item] = _of(coach_client, "insurance.policy")
    assert item["href"].startswith("/athletes/")
    ui_set(admin_client, "nav:/athletes", False)
    [item] = _of(coach_client, "insurance.policy")
    assert item["href"] == "/insurance?status=expiring"


def test_admin_and_superadmin_sources(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    source: Callable[..., Causes],
) -> None:
    add_user(db, seed.club, "manager", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as manager:
        web_login(manager, "manager", ADMIN_PASSWORD)
        source(admin_right="admin.trash").put()  # every administrator has it by default
        assert [len(_all(c)) for c in (admin_client, manager, coach_client)] == [1, 1, 0]
        source(admin_right="admin.options").put()  # given by the super-administrator only
        assert [len(_all(c)) for c in (admin_client, manager, coach_client)] == [1, 0, 0]
        causes = source(superadmin_only=True)
        causes.put()
        assert [len(_all(c)) for c in (manager, coach_client)] == [0, 0]
        assert causes.asked == 0  # refused before the source is asked
        assert len(_all(admin_client)) == 1


def test_strangers_are_refused(client: TestClient, seed: Seed) -> None:
    assert client.get(API).status_code == 401
    assert client.get("/attention", follow_redirects=False).status_code == 303


@pytest.mark.parametrize("club_role", [ClubRole.ATHLETE, ClubRole.PARENT])
def test_cabinets_are_refused(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    source: Callable[..., Causes],
    club_role: ClubRole,
) -> None:
    causes = source()
    causes.put()
    user = add_user(db, seed.club, "pupil", ADMIN_PASSWORD, Role.ATHLETE)
    db.scalars(select(UserClub).where(UserClub.user_id == user.id)).one().club_role = club_role
    db.commit()
    with TestClient(app) as cabinet:
        web_login(cabinet, "pupil", ADMIN_PASSWORD)
        assert cabinet.get(API).status_code == 403
        assert cabinet.get("/attention", follow_redirects=False).status_code in (303, 403)
        item = {"source": "sample.thing", "key": "1"}
        assert _decide(cabinet, "resolve", item).status_code == 403
        assert _decide(cabinet, "snooze", item, until=TOMORROW.isoformat()).status_code == 403
        assert _decide(cabinet, "reopen", item).status_code == 403
        assert 'href="/attention"' not in cabinet.get("/my").text
    assert causes.asked == 0 and db.scalar(select(AttentionMark)) is None


# ---- postponed and solved -----------------------------------------------------------------


def test_snooze_until_a_day(
    admin_client: TestClient,
    source: Callable[..., Causes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source().put()
    [item] = _all(admin_client)
    until = TODAY + timedelta(days=3)
    r = _decide(admin_client, "snooze", item, until=until.isoformat())
    assert r.status_code == 200 and r.json()["state"] == "snoozed"
    assert _all(admin_client) == []
    [aside] = _all(admin_client, "snoozed")
    assert aside["until"] == until.isoformat()
    _shift(monkeypatch, 2)
    assert _all(admin_client) == []
    _shift(monkeypatch, 1)  # the day itself
    assert len(_all(admin_client)) == 1 and _all(admin_client, "snoozed") == []


@pytest.mark.parametrize("days", [-1, 0, 366])
def test_snooze_refuses_a_wrong_day(
    admin_client: TestClient, source: Callable[..., Causes], days: int
) -> None:
    source().put()
    [item] = _all(admin_client)
    r = _decide(admin_client, "snooze", item, until=(TODAY + timedelta(days=days)).isoformat())
    assert r.status_code == 422 and r.json()["errors"] == {"until": "attention.error.until"}
    assert len(_all(admin_client)) == 1


@pytest.mark.parametrize("action", ["resolve", "snooze"])
def test_a_new_occurrence_is_shown_again(
    admin_client: TestClient, source: Callable[..., Causes], action: str
) -> None:
    causes = source()
    causes.put(occurrence="expiring")
    [item] = _all(admin_client)
    extra = {"until": (TODAY + timedelta(days=30)).isoformat()} if action == "snooze" else {}
    assert _decide(admin_client, action, item, **extra).status_code == 200
    # The cause persists: aside, and still to be found.
    assert _all(admin_client) == []
    assert len(_all(admin_client, "resolved" if action == "resolve" else "snoozed")) == 1
    causes.put(occurrence="expired")
    assert len(_all(admin_client)) == 1


def test_a_cause_that_went_away_and_came_back_is_news(
    admin_client: TestClient, db: Session, source: Callable[..., Causes]
) -> None:
    causes = source()
    causes.put()
    [item] = _all(admin_client)
    assert _decide(admin_client, "resolve", item).status_code == 200
    assert sweep(db) == 0  # the cause is still there: the mark stays in force
    assert _all(admin_client) == []
    causes.items = []
    assert _all(admin_client, "resolved") == []  # gone from every tab
    assert sweep(db) == 1
    causes.put()  # the very same cause
    assert len(_all(admin_client)) == 1
    # The clearing is the program's own act in the change log.
    log = db.scalars(select(AuditLog).where(AuditLog.entity_type == "attention_mark")).all()
    assert [(e.action, e.actor_id is None) for e in sorted(log, key=lambda e: e.created_at)] == [
        ("create", False),
        ("update", True),
    ]


def test_debt_paid_and_made_again(admin_client: TestClient, db: Session) -> None:
    aid = athlete(admin_client, "Боржник", club(admin_client, "Дім"))
    m = _membership(admin_client, aid, _plan(admin_client, price="500"))
    [item] = _of(admin_client, "membership.debt")
    assert _decide(admin_client, "resolve", item).status_code == 200
    payment = _pay(admin_client, m["id"], "500")
    assert sweep(db) == 1
    r = admin_client.delete(f"/api/v1/membership/payments/{payment}")
    assert r.status_code == 204, r.text
    assert len(_of(admin_client, "membership.debt")) == 1


def test_sweep_leaves_what_it_cannot_judge(
    admin_client: TestClient, db: Session, source: Callable[..., Causes]
) -> None:
    causes = source()
    causes.put()
    [item] = _all(admin_client)
    assert _decide(admin_client, "resolve", item).status_code == 200
    causes.broken = True
    assert sweep(db) == 0
    causes.broken = False
    disable_module(admin_client, "sample")
    db.expire_all()
    causes.items = []
    assert sweep(db) == 0


def test_sweep_keeps_a_decision_made_meanwhile(
    admin_client: TestClient,
    db: Session,
    source: Callable[..., Causes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    causes = source()
    causes.put()
    [item] = _all(admin_client)
    assert _decide(admin_client, "resolve", item).status_code == 200

    def meanwhile(_self: Causes, _q: AttentionQuery) -> Iterator[AttentionItem]:
        with get_db().session() as other:
            mark = other.scalars(select(AttentionMark)).one()
            mark.state, mark.until = "snoozed", TOMORROW
            other.commit()
        return iter(())  # the old cause looks gone to the job

    monkeypatch.setattr(Causes, "__call__", meanwhile)
    assert sweep(db) == 0
    db.expire_all()
    assert db.scalars(select(AttentionMark)).one().state == "snoozed"


def test_sweep_goes_on_after_a_person_it_failed_for(
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    source: Callable[..., Causes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.attention import service

    causes = source()
    causes.put()
    for who in (admin_client, coach_client):
        assert _decide(who, "resolve", _all(who)[0]).status_code == 200
    causes.items = []
    real, calls = service._sweep_person, []

    def flaky(*args: Any) -> int:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("x")
        return real(*args)

    monkeypatch.setattr(service, "_sweep_person", flaky)
    assert sweep(db) == 1 and len(calls) == 2


def test_used_up_under_an_open_freeze_stays_solved(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    aid = athlete(admin_client, "Травмований", club(admin_client, "Дім"))
    plan = _plan(admin_client, price="0")
    m = _membership(admin_client, aid, plan, sessions_total=4, sessions_before=4)
    r = admin_client.post(
        f"/api/v1/membership/{m['id']}/freezes", json={"start_date": TODAY.isoformat()}
    )
    assert r.status_code == 201, r.text
    [item] = _of(admin_client, "membership.term")
    assert item["due"] is None
    assert _decide(admin_client, "resolve", item).status_code == 200
    _shift(monkeypatch, 3)  # the end moves with the freeze, the matter does not change
    assert _of(admin_client, "membership.term") == []
    assert len(_of(admin_client, "membership.term", "resolved")) == 1


def test_few_trainings_and_little_time_are_two_matters(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    aid = athlete(admin_client, "Подвійний", club(admin_client, "Дім"))
    days = {
        "start_date": (TODAY - timedelta(days=5)).isoformat(),
        "end_date": (TODAY + timedelta(days=20)).isoformat(),
    }
    m = _membership(
        admin_client,
        aid,
        _plan(admin_client, price="0"),
        sessions_total=8,
        sessions_before=6,
        **days,
    )
    [item] = _of(admin_client, "membership.term")
    assert item["key"] == m["id"] and "2" in item["detail"]
    assert _decide(admin_client, "resolve", item).status_code == 200
    _shift(monkeypatch, 5)
    assert _of(admin_client, "membership.term") == []
    _shift(monkeypatch, 10)  # five days left now
    assert len(_of(admin_client, "membership.term")) == 1


def test_the_change_log_names_the_record(
    admin_client: TestClient, source: Callable[..., Causes]
) -> None:
    source().put(key="01RECORD")
    assert _decide(admin_client, "resolve", _all(admin_client)[0]).status_code == 200
    r = admin_client.get("/api/v1/admin/audit", params={"entity_type": "attention_mark"})
    assert r.status_code == 200 and "01RECORD" in r.text


def test_empty_kind_does_not_say_that_nothing_waits(
    admin_client: TestClient, source: Callable[..., Causes]
) -> None:
    source().put()
    page = admin_client.get("/attention?source=medical.certificate").text
    assert "Пунктів цього виду немає" in page and "Нічого не потребує уваги" not in page


def test_marks_are_personal_and_can_be_taken_back(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    source: Callable[..., Causes],
) -> None:
    source().put()
    [item] = _all(admin_client)
    assert _decide(admin_client, "resolve", item).status_code == 200
    assert len(_all(coach_client)) == 1
    assert _decide(coach_client, "snooze", item, until=TOMORROW.isoformat()).status_code == 200
    r = _decide(admin_client, "reopen", item)
    assert r.status_code == 200 and r.json()["state"] == "open"
    assert len(_all(admin_client)) == 1 and _all(coach_client) == []
    # Decided again: the same row, whatever the number of decisions.
    assert _decide(admin_client, "resolve", item).status_code == 200
    db.expire_all()
    rows = db.scalars(select(AttentionMark)).all()
    assert sorted(m.state for m in rows) == ["resolved", "snoozed"]
    assert all(m.deleted_at is None for m in rows)


def test_an_item_that_changed_meanwhile_is_not_decided_blindly(
    admin_client: TestClient, source: Callable[..., Causes]
) -> None:
    causes = source()
    causes.put(occurrence="debt 100")
    [item] = _all(admin_client)
    causes.put(occurrence="debt 9000")
    r = _decide(admin_client, "resolve", item, occurrence=item["occurrence"])
    assert r.status_code == 422 and len(_all(admin_client)) == 1
    causes.items = []
    assert _decide(admin_client, "resolve", item).status_code == 404


# ---- the page -----------------------------------------------------------------------------


def _form(client: TestClient, action: str, item: dict[str, Any], **extra: str) -> Any:
    data = {k: item[k] for k in ("source", "key", "occurrence")}
    data |= {"csrf_token": page_csrf(client, "/attention"), "back": "/attention", **extra}
    return client.post(f"/attention/{action}", data=data, follow_redirects=False)


def test_page_decides_and_returns(admin_client: TestClient, source: Callable[..., Causes]) -> None:
    source().put(subject="<b>Насос</b>", due=TODAY - timedelta(days=1))
    html = admin_client.get("/attention").text
    assert "&lt;b&gt;Насос&lt;/b&gt;" in html and "<b>Насос" not in html
    assert "строк минув" in html and "data-attention-snooze" in html
    [item] = _all(admin_client)
    r = _form(admin_client, "snooze", item, until=TOMORROW.isoformat(), back="//evil.example")
    assert r.status_code == 303 and r.headers["location"] == "/attention"
    html = admin_client.get("/attention?state=snoozed").text
    assert "data-attention-reopen" in html and "Відкладено до" in html
    assert _form(admin_client, "reopen", item).status_code == 303
    r = _form(admin_client, "snooze", item, until="колись")
    assert "attention.error.until" in r.headers["set-cookie"]
    assert _form(admin_client, "resolve", item).status_code == 303
    assert "data-attention-reopen" in admin_client.get("/attention?state=resolved").text
    assert "Нічого не потребує уваги" in admin_client.get("/attention").text
    assert _form(admin_client, "explode", item).status_code == 404


def test_page_without_csrf_is_refused(
    admin_client: TestClient, source: Callable[..., Causes]
) -> None:
    source().put()
    [item] = _all(admin_client)
    del admin_client.headers["X-CSRF-Token"]
    r = admin_client.post("/attention/resolve", data={k: item[k] for k in ("source", "key")})
    assert r.status_code == 403
    assert len(_all(admin_client)) == 1


def test_long_groups_are_cut_and_paged(
    admin_client: TestClient, source: Callable[..., Causes]
) -> None:
    causes = source()
    causes.items = [
        AttentionItem(str(n), "x", title="Т", subject=f"№{n:03}", due=TODAY) for n in range(120)
    ]

    def shown(address: str) -> list[str]:
        return re.findall(r"№(\d{3})</span>", admin_client.get(address).text)

    # One kind only: its first page at once, no list of one line before it.
    assert len(shown("/attention")) == 15
    assert "data-attention-kinds" not in admin_client.get("/attention").text
    pages = [shown(f"/attention?source=sample.thing&page={n}") for n in range(1, 9)]
    assert {len(p) for p in pages} == {15} and len({n for p in pages for n in p}) == 120
    for bad in ("0", "99", "x", "²"):
        assert shown(f"/attention?source=sample.thing&page={bad}")
    # An unknown filter is no filter.
    assert len(shown("/attention?source=nope&state=nope")) == 15


def test_many_items_start_with_the_kinds(
    admin_client: TestClient, seed: Seed, source: Callable[..., Causes]
) -> None:
    """Over ten items: a line per kind with its number, what is overdue first."""
    causes = source()
    _everything(admin_client, seed)
    few = admin_client.get("/attention").text
    assert "data-attention-kinds" not in few and "data-attention-item" in few
    causes.items = [
        AttentionItem(str(n), "x", title="Т", subject=f"№{n}", tone="danger") for n in range(12)
    ]
    html = admin_client.get("/attention").text
    assert "data-attention-kinds" in html and "data-attention-item" not in html
    kinds = re.findall(r'href="([^"]+)" data-attention-filter="([^"]+)"', html)
    assert {k for _href, k in kinds} == {i["source"] for i in _all(admin_client)}
    urgent = {i["source"] for i in _all(admin_client) if i["tone"] == "danger"}
    assert {k for _href, k in kinds[: len(urgent)]} == urgent
    href = next(h for h, k in kinds if k == "sample.thing")
    page = admin_client.get(href).text
    assert "data-attention-kinds-back" in page and page.count("data-attention-item=") == 12


def test_the_same_person_is_named_once_with_the_rest(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, source: Callable[..., Causes]
) -> None:
    """An item says what else waits about the same athlete, only of what the viewer sees."""
    causes = source()
    _everything(admin_client, seed)
    debt = _of(admin_client, "membership.debt")[0]
    assert debt["athlete_id"]
    causes.put(athlete_id=debt["athlete_id"])
    page = admin_client.get("/attention?source=sample.thing").text
    also = page[page.index("data-attention-also") :]
    assert debt["title"] in also[: also.index("</p>")]
    assert f'href="{debt["href"]}"' in also[: also.index("</p>")]
    # A coach without the right to the payments: the item is there, the debt is not named.
    page = coach_client.get("/attention?source=sample.thing").text
    assert "data-attention-item" in page and "data-attention-also" not in page


def test_the_menu_has_the_page_only_for_who_can_have_items(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    assert set_level(admin_client, seed, "attendance", "read") == 204
    for resource in ("membership", "medical", "insurance", "equipment.issue", "messages"):
        set_level(admin_client, seed, resource, "none")
    if not coach_client.get("/attention").text.count("data-attention-tab"):
        assert 'href="/attention"' not in coach_client.get("/").text
    assert coach_client.get("/attention").status_code == 200  # an old link still answers
    set_level(admin_client, seed, "medical", "read")
    assert 'href="/attention"' in coach_client.get("/").text


def test_the_menu_entry_costs_no_queries(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    """The entry is on every page: it is decided by the rights and switches already read."""
    for resource in ("membership", "medical", "insurance", "equipment.issue", "messages"):
        set_level(admin_client, seed, resource, "none")
    seen: list[str] = []

    def watch(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
        seen.append(statement)

    for user, role in ((seed.coach, Role.COACH), (seed.admin, Role.ADMIN)):
        actor = Actor(user.id, user.display_name, seed.club.id, role)
        perms, access = PermissionService(db, actor), ModuleAccess(db, seed.club.id)
        perms.can_read("medical")
        access.is_enabled("medical", role)
        hidden_ui(db, actor)
        event.listen(get_db().engine, "before_cursor_execute", watch)
        try:
            has_sources(db, actor, perms, access)
        finally:
            event.remove(get_db().engine, "before_cursor_execute", watch)
        assert seen == [], role


def test_a_broken_source_takes_no_one_with_it(
    admin_client: TestClient,
    source: Callable[..., Causes],
    caplog: pytest.LogCaptureFixture,
) -> None:
    aid = athlete(admin_client, "Пацієнт", club(admin_client, "Дім"))
    _cert(admin_client, aid, TODAY + timedelta(days=5))
    causes = source()
    causes.broken = True
    body = admin_client.get(API).json()
    assert body["failed"] == ["sample.thing"] and len(body["items"]) == 1
    for path in ("/attention", "/"):
        html = admin_client.get(path).text
        assert "Пацієнт" in html and "data-attention-failed" in html
        assert "hunter2" not in html and "10.0.0.1" not in html
    assert "sample.thing failed: RuntimeError" in caplog.text and "hunter2" not in caplog.text


def test_a_failed_query_leaves_the_session_usable(
    admin_client: TestClient, source: Callable[..., Causes], monkeypatch: pytest.MonkeyPatch
) -> None:
    aid = athlete(admin_client, "Пацієнт", club(admin_client, "Дім"))
    _cert(admin_client, aid, TODAY + timedelta(days=5))
    [item] = _all(admin_client)
    assert _decide(admin_client, "resolve", item).status_code == 200
    rolled_back: list[object] = []

    def broken(self: Causes, q: AttentionQuery) -> Iterator[AttentionItem]:
        event.listen(q.session, "after_soft_rollback", lambda *_a: rolled_back.append(1))
        q.session.execute(text("SELECT secret FROM no_such_table"))
        return iter(())

    monkeypatch.setattr(Causes, "__call__", broken)
    source(order=1)  # before the others
    body = admin_client.get(API, params={"state": "resolved"}).json()
    assert body["failed"] == ["sample.thing"] and len(body["items"]) == 1
    assert rolled_back  # PostgreSQL answers nothing after a failed query without this
    assert "Пацієнт" in admin_client.get("/attention?state=resolved").text


def test_a_long_page_number_is_the_first_page(
    admin_client: TestClient, source: Callable[..., Causes]
) -> None:
    source().put()
    r = admin_client.get("/attention", params={"source": "sample.thing", "page": "9" * 5000})
    assert r.status_code == 200


# ---- the home page --------------------------------------------------------------------------


def test_home_block_names_the_most_urgent(
    admin_client: TestClient, source: Callable[..., Causes]
) -> None:
    causes = source()
    assert "data-attention-widget" not in admin_client.get("/").text
    causes.items = [
        AttentionItem(str(n), "x", title="Т", subject=f"№{n}", due=TODAY + timedelta(days=n))
        for n in range(1, 8)
    ]
    causes.items.append(AttentionItem("late", "x", title="Т", subject="№0", tone="danger"))
    html = admin_client.get("/").text
    block = html[html.index("data-attention-widget") :]
    assert re.findall(r"№\d", block[: block.index("</ul>")]) == ["№0", "№1", "№2"]
    assert "Усі пункти: 8" in html


def _queries(client: TestClient) -> int:
    seen: list[str] = []

    def watch(_c: Any, _cur: Any, statement: str, *_a: Any) -> None:
        seen.append(statement)

    engine = get_db().engine
    event.listen(engine, "before_cursor_execute", watch)
    try:
        assert client.get(API).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", watch)
    return len(seen)


def test_the_number_of_queries_does_not_grow_with_the_club(admin_client: TestClient) -> None:
    home = club(admin_client, "Дім")
    plan = _plan(admin_client, price="900")

    def grow(names: str) -> None:
        days = {"end_date": (TODAY + timedelta(days=2)).isoformat()}
        for letter in names:
            aid = athlete(admin_client, f"Учень{letter}", home)
            _membership(admin_client, aid, plan, **days)
            _cert(admin_client, aid, TODAY + timedelta(days=5))

    grow("аб")
    few = _queries(admin_client)
    grow("вгдеєжз")
    assert len(_all(admin_client)) == 27
    assert _queries(admin_client) == few
    # One query for each kind of request from the cabinets, four for the coach's own reminder
    # about the number for families (role, groups, private trainings, profile), one for old
    # entries of the log, one for unusually many opened cards, one for the days an
    # administrator has to set two-step sign-in up, one for attendance sheets doubled
    # before one training could have only one, one for goods that should have arrived, two for
    # relations of families (those that wait, those that a corrected card no longer allows).
    assert few <= 63


def test_the_entry_leaves_the_bar_of_a_phone_alone(admin_client: TestClient) -> None:
    html = admin_client.get("/").text
    nav = html[html.index("<nav ") :]
    assert 'href="/attention"' in nav[: nav.index("</nav>")]
    bar = html[html.index("data-bottom-nav") : html.index("data-bottom-menu")]
    assert "/attention" not in bar
