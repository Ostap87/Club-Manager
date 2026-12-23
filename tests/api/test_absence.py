""" "Will not come": an athlete or a parent says it beforehand, from the cabinet. The coach
reads it by the name on the marking sheet; it marks nobody."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from app.core.start_page import DASHBOARD_HREF
from app.modules.absence.models import Absence
from app.modules.absence.service import DAILY_LIMIT, reasons
from app.modules.athletes.models import member_club_coach
from app.modules.attendance.models import AttendanceMark
from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery
from tests.api.conftest_b import club, disable_module
from tests.api.test_admin import set_level
from tests.api.test_attendance_qr import _at
from tests.api.test_groups import TODAY, _group, _members, _slot
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.api.test_session_changes import _cancel, _change
from tests.conftest import Seed

WEEK = timedelta(days=7)


class Family:
    """A club with a group that trains today at 18:00, a child in it and the parent."""

    def __init__(self, app: FastAPI, admin: TestClient, seed: Seed) -> None:
        for resource in ("training.group", "attendance"):
            assert set_level(admin, seed, resource, "write") == 204
        self.club = club(admin, "Клуб А", [seed.coach.id])
        self.child = _athlete(admin, "Перша", _born(9), self.club)
        self.group = _group(admin, self.club, coach_user_id=seed.coach.id)["id"]
        self.slot = _slot(admin, self.group)["id"]
        _members(admin, self.group, self.child)
        self.parent = _join(app, _invite(admin, self.child, "parent")["url"], "mama", "Олена")
        self.club_id = seed.club.id

    @property
    def api(self) -> str:
        return f"/api/v1/my/athletes/{self.child}"

    def key(self, day: date = TODAY) -> str:
        return f"{self.slot}:{day.isoformat()}"

    def skip(self, day: date = TODAY, expect: int = 201, **over: Any) -> dict[str, Any]:
        body = {"training": self.key(day), "reason": "illness", "note": "застуда", **over}
        r = self.parent.post(f"{self.api}/absences", json=body)
        assert r.status_code == expect, r.text
        return dict(r.json())

    def said(self, db: Session, day: date = TODAY, start: str = "18:00") -> dict[str, str]:
        db.expire_all()
        return reasons(db, self.club_id, f"group:{self.group}", day, start, [self.child])


@pytest.fixture
def family(
    app: FastAPI, admin_client: TestClient, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> Family:
    _at(monkeypatch, "12:00")
    return Family(app, admin_client, seed)


def test_the_parent_says_it_and_the_coach_reads_it(
    family: Family, coach_client: TestClient, db: Session
) -> None:
    rows = family.parent.get(f"{family.api}/trainings").json()
    assert [r["day"] for r in rows] == [(TODAY + i * WEEK).isoformat() for i in range(3)]
    assert "Не прийду" in family.parent.get("/my").text

    notice = family.skip()
    assert notice["author_name"] == "Олена"
    assert family.said(db) == {family.child: "Хвороба: застуда"}
    assert family.said(db, TODAY + WEEK) == {}
    assert db.scalar(select(AttendanceMark.id)) is None  # nobody is marked

    listed = coach_client.get("/api/v1/absences").json()
    assert [(r["id"], r["groups"]) for r in listed] == [(notice["id"], ["Діти 7–10"])]
    for path in ("/absences", f"/absences/{notice['id']}"):
        html = coach_client.get(path).text
        assert "Хвороба: застуда" in html
    # The change log keeps no reason: it is about somebody's health.
    entries = db.scalars(select(AuditLog).where(AuditLog.entity_type == "absence_notice")).all()
    assert entries
    assert all("illness" not in str(e.changes) and "застуда" not in str(e.changes) for e in entries)


def test_the_pages_of_the_cabinet(family: Family, db: Session) -> None:
    c, a = family.parent, family.child
    form = f"/my/absence/new?a={a}&t={family.key()}"
    assert "Своїми словами" in c.get(form).text
    token = {"csrf_token": c.headers["X-CSRF-Token"]}
    r = c.post(form, data={**token, "note": "x"})
    assert r.status_code == 422 and "Оберіть причину" in r.text
    r = c.post(form, data={**token, "reason": "other", "note": "Їдемо до бабусі"})
    assert r.status_code == 200 and r.url.path == "/my/absence"
    assert "Їдемо до бабусі" in r.text and "Усе-таки прийду" in r.text
    assert family.said(db) == {a: "Їдемо до бабусі"}
    # The same training again: it is said already.
    assert "Про це вже попередили" in c.get(form).text
    notice = db.scalars(select(Absence)).one()
    r = c.post(f"/my/absence/{notice.id}/withdraw?a={a}", data=token)
    assert r.status_code == 200 and family.said(db) == {}


def test_taking_back_is_possible_until_the_training_begins(
    family: Family, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = family.skip()
    withdraw = f"{family.api}/absences/{first['id']}/withdraw"
    assert family.parent.post(withdraw).status_code == 200
    assert family.said(db) == {}
    second = family.skip(reason="family", note="")
    _at(monkeypatch, "18:01")
    r = family.parent.post(f"{family.api}/absences/{second['id']}/withdraw")
    assert r.status_code == 422 and "absence.error.late" in r.text
    assert family.said(db) == {family.child: "Сімейні справи"}
    # And nothing can be said about a training that has begun.
    family.skip(expect=422)
    assert family.parent.get(f"{family.api}/absences").json() == []


def test_several_days_at_once_and_coming_back_early(
    family: Family, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"last_on": (TODAY + 2 * WEEK).isoformat(), "reason": "illness"}
    r = family.parent.post(f"{family.api}/absences", json=body)
    assert r.status_code == 201, r.text
    assert family.parent.post(f"{family.api}/absences", json=body).status_code == 422
    for day in (TODAY, TODAY + WEEK, TODAY + 2 * WEEK):
        assert family.said(db, day) == {family.child: "Хвороба"}
    assert family.said(db, TODAY + 3 * WEEK) == {}
    family.skip(TODAY + WEEK, expect=422)  # covered already
    _at(monkeypatch, "20:00")  # today's training is over: it keeps the notice
    path = f"{family.api}/absences/{r.json()['id']}/withdraw"
    assert family.parent.post(path).status_code == 200
    assert family.said(db) == {family.child: "Хвороба"}
    assert family.said(db, TODAY + WEEK) == {}


@pytest.mark.parametrize(
    "body",
    [
        {"last_on": (TODAY - timedelta(days=1)).isoformat()},
        {"first_on": (TODAY - WEEK).isoformat(), "last_on": TODAY.isoformat()},
        {"last_on": (TODAY + timedelta(days=61)).isoformat()},
        {},
        {"training": "nothing:here"},
        {"last_on": TODAY.isoformat(), "reason": "bored"},
        {"last_on": TODAY.isoformat(), "note": "я" * 301},
    ],
)
def test_what_is_refused(family: Family, body: dict[str, Any]) -> None:
    r = family.parent.post(f"{family.api}/absences", json={"reason": "study", **body})
    assert r.status_code == 422, r.text


def test_the_changes_of_the_schedule_are_respected(
    family: Family, admin_client: TestClient, db: Session
) -> None:
    _cancel(admin_client, family.group, family.slot)
    family.skip(expect=422)
    moved = TODAY + WEEK + timedelta(days=1)
    _change(
        admin_client,
        family.group,
        family.slot,
        TODAY + WEEK,
        kind="moved",
        new_date=moved.isoformat(),
        new_starts_at="10:00",
        new_ends_at="11:00",
        reason="Зал зайнято",
    )
    days = [r["day"] for r in family.parent.get(f"{family.api}/trainings").json()]
    assert days == [moved.isoformat(), (TODAY + 2 * WEEK).isoformat()]
    family.skip(moved)
    assert family.said(db, moved, "10:00") == {family.child: "Хвороба: застуда"}


def test_another_family_and_an_outsider_are_refused(
    app: FastAPI, family: Family, admin_client: TestClient
) -> None:
    notice = family.skip()
    other = _athlete(admin_client, "Чужа", _born(10), family.club)
    stranger = _join(app, _invite(admin_client, other, "parent")["url"], "tato")
    assert stranger.get(f"{family.api}/trainings").status_code == 404
    assert stranger.get(f"{family.api}/absences").status_code == 404
    body = {"training": family.key(), "reason": "illness"}
    assert stranger.post(f"{family.api}/absences", json=body).status_code == 404
    for athlete in (family.child, other):
        path = f"/api/v1/my/athletes/{athlete}/absences/{notice['id']}/withdraw"
        assert stranger.post(path).status_code == 404
    # A cabinet does not open the staff's side.
    assert stranger.get("/api/v1/absences").status_code in (403, 404)
    assert family.parent.get(f"/api/v1/absences/{notice['id']}").status_code in (403, 404)


def test_only_whoever_opens_the_sheet_reads_the_reason(
    family: Family, admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    notice = family.skip()
    path = f"/api/v1/absences/{notice['id']}"
    assert coach_client.get(path).status_code == 200
    assert "сьогодні не прийдуть" in coach_client.get(DASHBOARD_HREF).text
    assert set_level(admin_client, seed, "attendance", "none") == 204
    assert coach_client.get(path).status_code == 403
    assert coach_client.get("/absences").status_code == 403
    assert "сьогодні не прийдуть" not in coach_client.get(DASHBOARD_HREF).text
    assert set_level(admin_client, seed, "attendance", "write") == 204
    # A coach of another club has the right, but not to this group.
    db.execute(delete(member_club_coach))
    db.commit()
    assert coach_client.get(path).status_code == 404
    assert coach_client.get("/api/v1/absences").json() == []


def test_switched_off_nobody_says_or_reads_anything(
    family: Family, admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    notice = family.skip()
    disable_module(admin_client, "absence")
    assert family.said(db) == {}
    assert family.parent.get(f"{family.api}/absences").status_code == 404
    assert family.parent.get("/my/absence").status_code == 404
    assert "Не прийду" not in family.parent.get("/my").text
    assert coach_client.get(f"/absences/{notice['id']}").status_code == 404


def test_the_coach_is_told_once_and_without_the_reason(
    family: Family, db: Session, seed: Seed
) -> None:
    notice = family.skip()
    db.query(Delivery).delete()
    db.commit()
    assert delivery.on_absence(db, seed.club.id, notice["id"]) == 1
    assert delivery.on_absence(db, seed.club.id, notice["id"]) == 0
    row = db.scalars(select(Delivery).where(Delivery.kind == delivery.ABSENCE_KIND)).one()
    assert row.recipient_user_id == seed.coach.id and row.link == f"/absences/{notice['id']}"
    assert "застуда" not in row.title + row.body and "Хвороба" not in row.title + row.body
    assert delivery.still_allowed(db, row, {})
    # Taken back while it waited: it is not sent.
    path = f"{family.api}/absences/{notice['id']}/withdraw"
    assert family.parent.post(path).status_code == 200
    db.expire_all()
    assert not delivery.still_allowed(db, row, {})


def test_without_a_group_there_is_nobody_to_tell(
    app: FastAPI, family: Family, admin_client: TestClient
) -> None:
    lone = _athlete(admin_client, "Сама", _born(10), family.club)
    parent = _join(app, _invite(admin_client, lone, "parent")["url"], "tato")
    body = {"last_on": TODAY.isoformat(), "reason": "illness"}
    r = parent.post(f"/api/v1/my/athletes/{lone}/absences", json=body)
    assert r.status_code == 422 and "absence.error.group" in r.text
    html = parent.get("/my/absence").text
    assert "ще не додано до групи" in html and "/my/absence/new" not in html


def test_a_day_has_a_limit(family: Family) -> None:
    for i in range(DAILY_LIMIT):
        body = {"last_on": (TODAY + timedelta(days=i)).isoformat(), "reason": "personal"}
        assert family.parent.post(f"{family.api}/absences", json=body).status_code == 201
    body = {"last_on": (TODAY + timedelta(days=50)).isoformat(), "reason": "personal"}
    r = family.parent.post(f"{family.api}/absences", json=body)
    assert r.status_code == 422 and "absence.error.limit" in r.text
