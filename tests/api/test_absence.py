""" "Will not come": an athlete or a parent says it beforehand, from the cabinet. The coach
reads it by the name on the marking sheet; it marks nobody."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.core.models import AuditLog
from app.core.start_page import DASHBOARD_HREF
from app.modules.absence.models import Absence
from app.modules.absence.service import DAILY_LIMIT, reasons
from app.modules.athletes.models import member_club_coach
from app.modules.attendance.models import AttendanceMark
from app.modules.groups.models import TrainingGroupMember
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


def test_the_marking_sheet_shows_it_and_the_rest_leaves_them(
    family: Family, admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    other = _athlete(admin_client, "Друга", _born(9), family.club)
    _members(admin_client, family.group, other)
    where = {"source": f"group:{family.group}", "time": "18:00"}
    pages = (
        ("/today/training", where),
        ("/attendance", {**where, "date": TODAY.isoformat()}),
    )

    def chips() -> list[int]:
        found = []
        for path, params in pages:
            page = coach_client.get(path, params=params)
            assert page.status_code == 200, path
            found.append(page.text.count("data-absence-notice"))
        return found

    def rest(status: str) -> dict[str, str]:
        body = {**where, "day": TODAY.isoformat(), "status": status}
        r = coach_client.post("/api/v1/attendance/rest", json=body)
        assert r.status_code == 200, r.text
        db.expire_all()
        return {m.athlete_id: m.status for m in db.scalars(select(AttendanceMark))}

    assert chips() == [0, 0]
    notice = family.skip()
    assert chips() == [1, 1]
    assert "Хвороба: застуда" in coach_client.get("/today/training", params=where).text
    assert rest("present") == {other: "present"}
    assert rest("absent") == {other: "present"}  # nobody is marked by their own word
    # Taken back in time, it holds nobody any more.
    r = family.parent.post(f"{family.api}/absences/{notice['id']}/withdraw")
    assert r.status_code == 200, r.text
    assert chips() == [0, 0]
    assert rest("present") == {other: "present", family.child: "present"}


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
    for path in ("/my", "/my/training"):
        assert "Не прийду" not in family.parent.get(path).text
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


def _queue(db: Session, seed: Seed, notice: str) -> list[Delivery]:
    db.expire_all()
    delivery.on_absence_withdrawn(db, seed.club.id, notice)
    kind = delivery.ABSENCE_BACK_KIND
    return list(db.scalars(select(Delivery).where(Delivery.kind == kind)))


def test_the_coach_hears_of_a_withdrawal_only_after_the_first_notice(
    family: Family, db: Session, seed: Seed
) -> None:
    first = family.skip()
    withdraw = f"{family.api}/absences/{first['id']}/withdraw"
    db.query(Delivery).delete()
    db.commit()
    assert delivery.on_absence(db, seed.club.id, first["id"]) == 1
    assert family.parent.post(withdraw).status_code == 200
    assert _queue(db, seed, first["id"]) == []  # the first one still waited
    second = family.skip()
    delivery.on_absence(db, seed.club.id, second["id"])
    for d in db.scalars(select(Delivery).where(Delivery.kind == delivery.ABSENCE_KIND)):
        d.status = "sent"
    db.commit()
    path = f"{family.api}/absences/{second['id']}/withdraw"
    assert family.parent.post(path).status_code == 200
    told = _queue(db, seed, second["id"])
    assert [(d.recipient_user_id, d.link) for d in told] == [
        (seed.coach.id, f"/absences/{second['id']}")
    ]
    assert "застуда" not in told[0].title + told[0].body and "прийде" in told[0].title
    assert delivery.still_allowed(db, told[0], {})
    assert len(_queue(db, seed, second["id"])) == 1  # once


def test_withdrawn_it_tells_the_staff_no_reason(family: Family, coach_client: TestClient) -> None:
    notice = family.skip()
    path = f"{family.api}/absences/{notice['id']}/withdraw"
    assert family.parent.post(path).status_code == 200
    seen = coach_client.get(f"/api/v1/absences/{notice['id']}").json()
    assert (seen["reason"], seen["note"]) == (None, None) and seen["withdrawn_at"]
    html = coach_client.get(f"/absences/{notice['id']}").text
    assert "усе-таки прийде" in html and "застуда" not in html and "Хвороба" not in html


def test_the_notice_follows_a_moved_training(
    family: Family, admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    day, moved = TODAY + WEEK, TODAY + WEEK + timedelta(days=1)
    notice = family.skip(day)
    move = {"kind": "moved", "new_starts_at": "10:00", "new_ends_at": "11:00", "reason": "Зал"}
    _change(admin_client, family.group, family.slot, day, new_date=moved.isoformat(), **move)
    assert family.said(db, moved, "10:00") == {family.child: "Хвороба: застуда"}
    assert family.said(db, day) == {}
    listed = coach_client.get("/api/v1/absences").json()
    assert [(r["first_on"], r["starts_at"]) for r in listed] == [(moved.isoformat(), "10:00")]
    mine = family.parent.get(f"{family.api}/absences").json()
    assert [(r["first_on"], r["starts_at"]) for r in mine] == [(moved.isoformat(), "10:00")]
    rows = family.parent.get(f"{family.api}/trainings").json()
    assert [r["notice_id"] for r in rows if r["day"] == moved.isoformat()] == [notice["id"]]
    # Far away, it is still the same training; back in its place, the notice is back too.
    far = TODAY + timedelta(days=40)
    _change(admin_client, family.group, family.slot, day, new_date=far.isoformat(), **move)
    assert family.said(db, far, "10:00") == {family.child: "Хвороба: застуда"}
    assert coach_client.get("/api/v1/absences").json() == []


def test_the_staff_list_only_a_training_that_is_held_with_the_athlete_in_the_group(
    family: Family, admin_client: TestClient, coach_client: TestClient, db: Session
) -> None:
    notice = family.skip()
    path = f"/api/v1/absences/{notice['id']}"
    _cancel(admin_client, family.group, family.slot)
    assert coach_client.get("/api/v1/absences").json() == []
    assert family.parent.get(f"{family.api}/absences").json() == []
    assert coach_client.get(path).json()["held"] is False
    assert "Це тренування скасовано" in coach_client.get(f"/absences/{notice['id']}").text
    other = family.skip(TODAY + WEEK)
    assert [r["id"] for r in coach_client.get("/api/v1/absences").json()] == [other["id"]]
    for m in db.scalars(select(TrainingGroupMember)):
        m.left_on = TODAY
    db.commit()
    assert coach_client.get("/api/v1/absences").json() == []
    assert coach_client.get(f"/api/v1/absences/{other['id']}").status_code == 404


def test_a_word_said_after_the_training_began(
    family: Family, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _at(monkeypatch, "18:01")
    body = {"last_on": TODAY.isoformat(), "reason": "illness"}
    r = family.parent.post(f"{family.api}/absences", json=body)
    assert r.status_code == 422 and "absence.error.begun" in r.text
    body["last_on"] = (TODAY + WEEK).isoformat()
    assert family.parent.post(f"{family.api}/absences", json=body).status_code == 201
    assert family.said(db) == {}  # today's had begun before
    assert family.said(db, TODAY + WEEK) == {family.child: "Хвороба"}


def test_the_notices_go_with_the_athlete(
    family: Family, admin_client: TestClient, db: Session
) -> None:
    family.skip()
    assert admin_client.delete(f"/api/v1/athletes/{family.child}").status_code == 204
    r = admin_client.delete(f"/api/v1/admin/trash/athlete/{family.child}")
    assert r.status_code == 204, r.text
    db.expire_all()
    assert db.scalar(select(Absence.id)) is None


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


def test_a_day_has_a_limit(family: Family, db: Session) -> None:
    for i in range(DAILY_LIMIT):
        body = {"last_on": (TODAY + timedelta(days=i)).isoformat(), "reason": "personal"}
        assert family.parent.post(f"{family.api}/absences", json=body).status_code == 201
    body = {"last_on": (TODAY + timedelta(days=50)).isoformat(), "reason": "personal"}
    r = family.parent.post(f"{family.api}/absences", json=body)
    assert r.status_code == 422 and "absence.error.limit" in r.text
    # The rows were written by a clock that was ahead: they block nothing now.
    db.execute(update(Absence).values(created_at=utcnow() + timedelta(days=30)))
    db.commit()
    r = family.parent.post(f"{family.api}/absences", json=body)
    assert r.status_code == 201, r.text


def test_the_first_page_offers_it_beside_the_next_training(
    family: Family, admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, a = family.parent, family.child

    def action() -> dict[str, Any] | None:
        found = c.get(f"{family.api}/summary").json()["trainings"][-1]
        assert found["key"] == family.key()
        return dict(found["action"]) if found["action"] else None

    offered = action()
    assert offered is not None and not offered["done"]
    assert offered["href"] == f"/my/absence/new?t={family.key()}&a={a}"
    assert 'data-portal-action="open"' in c.get("/my").text
    assert "Своїми словами" in c.get(offered["href"]).text  # one tap from the first page

    family.skip()
    told = action()
    assert told is not None and told["done"] and told["href"] == f"/my/absence?a={a}"
    page = c.get("/my").text
    assert 'data-portal-action="done"' in page and "Усе-таки прийду" in page

    _at(monkeypatch, "18:30")  # it is going on: too late to say
    assert action() is None
    _at(monkeypatch, "12:00")
    disable_module(admin_client, "absence", "athlete")
    assert action() is None and "data-portal-action" not in c.get("/my").text


def test_a_cancelled_training_has_no_button(family: Family, coach_client: TestClient) -> None:
    _cancel(coach_client, family.group, family.slot)
    rows = family.parent.get(f"{family.api}/summary").json()["trainings"]
    assert [(x["off"], x["action"] is None) for x in rows] == [(True, True), (False, False)]


def test_the_absences_are_found_by_name_group_and_day(
    family: Family, app: FastAPI, admin_client: TestClient, coach_client: TestClient
) -> None:
    other = _athlete(admin_client, "Мар'яненко", _born(9), family.club)
    second = _group(admin_client, family.club, "Друга група")["id"]
    slot = _slot(admin_client, second)["id"]
    _members(admin_client, second, other)
    parent = _join(app, _invite(admin_client, other, "parent")["url"], "tato", "Петро")
    first = family.skip()["id"]
    r = parent.post(
        f"/api/v1/my/athletes/{other}/absences",
        json={"training": f"{slot}:{(TODAY + WEEK).isoformat()}", "reason": "family"},
    )
    assert r.status_code == 201, r.text
    later = r.json()["id"]

    def shown(client: TestClient = coach_client, **params: str) -> list[str]:
        page = client.get("/absences", params=params)
        assert page.status_code == 200
        return [i for i in (first, later) if f'href="/absences/{i}"' in page.text]

    assert shown() == [first, later]
    assert shown(q="мар\u2019ян") == shown(group=second) == [later]
    assert shown(day=TODAY.isoformat()) == [first]
    assert shown(day=(TODAY + WEEK).isoformat(), group=second) == [later]
    nobody = coach_client.get("/absences", params={"q": "немає"}).text
    assert 'href="/absences" data-filter-reset' in nobody
