"""The club's equipment (requirement C1): the list of things, giving and taking back, one
thing with one athlete at a time (also past the service, in the database), who sees and
does what, the profile block, the cabinet card, the reminders and the module switched off."""

from __future__ import annotations

import re
import threading
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.models import AuditLog, Club, ClubRole
from app.core.rbac.defaults import built_in_level
from app.core.rbac.permissions import Level, resources
from app.core.trash import AUDIT_HOLD, AUDIT_NOTICE, NOTICE_DAYS, TrashService
from app.modules.athletes.models import Athlete
from app.modules.equipment.files import documents
from app.modules.equipment.models import EquipmentIssue, EquipmentItem
from app.modules.notifications.models import NotificationPref
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_cabinet_reminders import TODAY, _mine, _rule, _scan, _user
from tests.api.test_portal import _athlete, _born, _invite, _join
from tests.api.test_trash_retention import _audit, _backdate, _job, _on_day
from tests.conftest import ADMIN_PASSWORD, Seed, page_csrf, web_login

ITEMS, ISSUES = "/api/v1/equipment/items", "/api/v1/equipment/issues"
BOTH = ("equipment.item", "equipment.issue")


def _day(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


def _thing(client: TestClient, name: str = "Кімоно", expect: int = 201, **kw: Any) -> Any:
    r = client.post(ITEMS, json={"name": name, **kw})
    assert r.status_code == expect, r.text
    return r.json()["id"] if expect == 201 else r.json()


def _give(client: TestClient, item: str, who: str, expect: int = 201, **kw: Any) -> Any:
    body = {"item_id": item, "athlete_id": who, "due_on": _day(10), **kw}
    r = client.post(ISSUES, json=body)
    assert r.status_code == expect, r.text
    return r.json()["id"] if expect == 201 else r.json()


def _return(client: TestClient, issue: str, expect: int = 200, **kw: Any) -> Any:
    r = client.post(f"{ISSUES}/{issue}/return", json={"condition": "good", **kw})
    assert r.status_code == expect, r.text
    return r.json()


def _overdue(client: TestClient, item: str, who: str, days: int = 5) -> str:
    return str(_give(client, item, who, issued_on=_day(-30), due_on=_day(-days)))


# ---- the list of things --------------------------------------------------------------------


def test_the_list_of_things(admin_client: TestClient) -> None:
    kimono = _thing(
        admin_client,
        "Кімоно біле",
        kind="kimono",
        size="A2",
        inventory_number=" к-01 ",
        condition="new",
    )
    _thing(admin_client, "Рукавиці", kind="gloves")
    got = admin_client.get(f"{ITEMS}/{kimono}").json()
    assert got == {
        "id": kimono,
        "name": "Кімоно біле",
        "kind": "kimono",
        "size": "A2",
        "inventory_number": "К-01",
        "condition": "new",
        "status": "free",
        "due_on": None,
    }

    def names(query: str) -> list[str]:
        return [i["name"] for i in admin_client.get(f"{ITEMS}?{query}").json()]

    assert names("") == ["Кімоно біле", "Рукавиці"]
    assert names("q=к-01") == names("q=a2 біле") == names("kind=kimono") == ["Кімоно біле"]
    assert names("status=issued") == []
    # A partial change keeps what is not sent; an empty text clears.
    r = admin_client.patch(f"{ITEMS}/{kimono}", json={"size": "", "condition": "worn"})
    assert r.status_code == 200, r.text
    assert (r.json()["size"], r.json()["condition"]) == (None, "worn")
    assert (r.json()["name"], r.json()["inventory_number"]) == ("Кімоно біле", "К-01")
    for bad in ({"name": ""}, {"name": "x", "kind": "tank"}, {"name": "x", "condition": "eaten"}):
        assert admin_client.post(ITEMS, json=bad).status_code == 422


def test_an_inventory_number_is_unique_in_the_club(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    first = _thing(admin_client, inventory_number="K-1")
    assert "number_taken" in str(_thing(admin_client, inventory_number="k-1", expect=422))
    second = _thing(admin_client, inventory_number="K-2")
    r = admin_client.patch(f"{ITEMS}/{second}", json={"inventory_number": "K-1"})
    assert r.status_code == 422
    # Things without a number do not collide, a deleted thing frees its number, and
    # another club has numbers of its own.
    _thing(admin_client)
    _thing(admin_client)
    assert admin_client.delete(f"{ITEMS}/{first}").status_code == 204
    _thing(admin_client, inventory_number="K-1")
    # Restoring would make two things with one number.
    r = admin_client.post(f"/api/v1/admin/trash/equipment_item/{first}/restore")
    assert r.status_code in (409, 422), r.text
    other = Club(name="Other", slug="other")
    db.add(other)
    db.flush()
    db.add(EquipmentItem(club_id=other.id, name="Кімоно", kind="kimono", inventory_number="K-1"))
    db.commit()
    db.add(EquipmentItem(club_id=seed.club.id, name="Х", kind="other", inventory_number="K-2"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---- giving and taking back ----------------------------------------------------------------


def test_give_extend_and_take_back(admin_client: TestClient) -> None:
    who, item = athlete(admin_client, "Ковальчук", None), _thing(admin_client, condition="new")
    issue = _give(admin_client, item, who, deposit="500,50", note="Без пояса")
    got = admin_client.get(f"{ISSUES}/{issue}").json()
    assert (got["issued_on"], got["due_on"]) == (_day(0), _day(10))
    assert (float(got["deposit"]), got["currency"], got["note"]) == (500.5, "UAH", "Без пояса")
    assert (got["status"], got["athlete_name"]) == ("open", "Ковальчук Тест")
    thing = admin_client.get(f"{ITEMS}/{item}").json()
    assert (thing["status"], thing["due_on"]) == ("issued", _day(10))
    r = admin_client.patch(f"{ISSUES}/{issue}", json={"due_on": _day(20)})
    assert r.status_code == 200 and r.json()["due_on"] == _day(20) and r.json()["note"]

    back = _return(admin_client, issue, condition="worn")
    assert (back["returned_on"], back["returned_condition"]) == (_day(0), "worn")
    assert back["status"] == "returned"
    thing = admin_client.get(f"{ITEMS}/{item}").json()
    assert (thing["status"], thing["condition"]) == ("free", "worn")
    assert "already_returned" in str(_return(admin_client, issue, 422))
    assert admin_client.patch(f"{ISSUES}/{issue}", json={"note": "x"}).status_code == 422


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"due_on": ""}, "due_on"),
        ({"due_on": _day(-1)}, "due_on"),
        ({"issued_on": _day(1)}, "issued_on"),
        ({"deposit": "багато"}, "deposit"),
        ({"deposit": "-5"}, "deposit"),
        ({"currency": "XXX"}, "currency"),
        ({"note": "x" * 501}, "note"),
        ({"athlete_id": "0" * 26}, "athlete_id"),
        ({"item_id": "0" * 26}, "item_id"),
    ],
)
def test_a_wrong_issue_is_refused(
    admin_client: TestClient, change: dict[str, str], field: str
) -> None:
    who, item = athlete(admin_client, "Ковальчук", None), _thing(admin_client)
    r = admin_client.post(
        ISSUES, json={"item_id": item, "athlete_id": who, "due_on": _day(3), **change}
    )
    assert r.status_code == 422 and field in r.text, r.text
    assert admin_client.get(ISSUES).json() == []


def test_a_return_before_the_issue_or_in_the_future_is_refused(admin_client: TestClient) -> None:
    who, item = athlete(admin_client, "Ковальчук", None), _thing(admin_client)
    issue = _give(admin_client, item, who, issued_on=_day(-3))
    _return(admin_client, issue, 422, returned_on=_day(-4))
    _return(admin_client, issue, 422, returned_on=_day(1))
    _return(admin_client, issue, 422, condition="eaten")
    assert admin_client.get(f"{ISSUES}/{issue}").json()["status"] == "open"


def test_an_emptied_date_is_asked_for_not_guessed(admin_client: TestClient) -> None:
    who, item = athlete(admin_client, "Ковальчук", None), _thing(admin_client)
    token = page_csrf(admin_client, "/equipment")
    data = {"csrf_token": token, "item_id": item, "athlete_id": who, "due_on": _day(3)}
    r = admin_client.post("/equipment/issues/new", data={**data, "issued_on": ""})
    assert r.status_code == 422 and admin_client.get(ISSUES).json() == []
    issue = _give(admin_client, item, who)
    data = {"csrf_token": token, "returned_on": "", "condition": "good"}
    assert admin_client.post(f"/equipment/issues/{issue}/return", data=data).status_code == 422
    assert admin_client.get(f"{ISSUES}/{issue}").json()["status"] == "open"


def test_cancel_leads_back_where_the_form_was_opened(admin_client: TestClient) -> None:
    who, item = athlete(admin_client, "Ковальчук", None), _thing(admin_client)
    free = _thing(admin_client, "Шолом")
    issue = _give(admin_client, item, who)
    for path, back in (
        (f"/equipment/issues/{issue}/return?back=item", f"/equipment/items/{item}"),
        (f"/equipment/issues/{issue}/edit?back=athlete", f"/athletes/{who}#equipment"),
        (f"/equipment/issues/new?item={free}&back=items", "/equipment"),
        (f"/equipment/issues/{issue}/edit?back=https://example.com", "/equipment/issues"),
        (f"/equipment/issues/new?item={free}&back=item", f"/equipment/items/{free}"),
        ("/equipment/issues/new?athlete=//example.com&back=athlete", "/equipment/issues"),
    ):
        page = admin_client.get(path).text
        assert re.search(rf'btn-ghost" href="{re.escape(back)}"', page), path


# ---- one thing, one athlete ----------------------------------------------------------------


def test_one_thing_is_not_given_twice(admin_client: TestClient) -> None:
    first, second = athlete(admin_client, "Перший", None), athlete(admin_client, "Другий", None)
    item = _thing(admin_client)
    issue = _give(admin_client, item, first, issued_on=_day(-10))
    assert "already_issued" in str(_give(admin_client, item, second, 422))
    assert "already_issued" in str(_give(admin_client, item, first, 422))
    assert len(admin_client.get(ISSUES).json()) == 1
    # The form does not offer it and refuses a sent one.
    assert "Вільних речей немає" in admin_client.get("/equipment/issues/new").text
    data = {
        "csrf_token": page_csrf(admin_client, "/equipment"),
        "item_id": item,
        "athlete_id": second,
        "issued_on": _day(0),
        "due_on": _day(3),
    }
    r = admin_client.post("/equipment/issues/new", data=data, follow_redirects=False)
    assert r.status_code == 422 and "Цю річ уже видано" in r.text
    assert len(admin_client.get(ISSUES).json()) == 1
    # Back today: somebody else may take it today, but not from a day it was still away.
    _return(admin_client, issue)
    _give(admin_client, item, second, 422, issued_on=_day(-1))
    _give(admin_client, item, second)


def test_the_database_refuses_a_second_open_issue(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    who, item = athlete(admin_client, "Ковальчук", None), _thing(admin_client)
    issue = _give(admin_client, item, who)

    def row(**kw: Any) -> EquipmentIssue:
        values = {"issued_on": TODAY, "due_on": TODAY, "currency": "UAH", **kw}
        return EquipmentIssue(club_id=seed.club.id, item_id=item, athlete_id=who, **values)

    db.add(row())
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    # Returned issues do not count.
    db.add(row(returned_on=TODAY, returned_condition="good"))
    db.commit()
    assert issue


def test_two_requests_at_once_give_the_thing_once(app: FastAPI, admin_client: TestClient) -> None:
    people = [athlete(admin_client, name, None) for name in ("Перший", "Другий")]
    item = _thing(admin_client)
    start, answers = threading.Barrier(2, timeout=20), []

    def ask(who: str) -> None:
        with TestClient(app) as c:
            web_login(c, "admin", ADMIN_PASSWORD)
            start.wait()
            r = c.post(ISSUES, json={"item_id": item, "athlete_id": who, "due_on": _day(3)})
            answers.append(r.status_code)

    workers = [threading.Thread(target=ask, args=(who,)) for who in people]
    for w in workers:
        w.start()
    for w in workers:
        w.join(30)
    assert sorted(answers) == [201, 422]
    assert len(admin_client.get(f"{ISSUES}?status=open").json()) == 1


# ---- deleting, restoring, the change log ---------------------------------------------------


def test_deleting_and_restoring(admin_client: TestClient) -> None:
    trash = "/api/v1/admin/trash"
    first, second = athlete(admin_client, "Перший", None), athlete(admin_client, "Другий", None)
    item = _thing(admin_client)
    issue = _give(admin_client, item, first)
    assert admin_client.delete(f"{ITEMS}/{item}").status_code == 422  # it is with an athlete
    assert admin_client.delete(f"{ISSUES}/{issue}").status_code == 204
    assert admin_client.get(f"{ITEMS}/{item}").json()["status"] == "free"
    again = _give(admin_client, item, second)
    # The deleted issue cannot come back while the thing is with somebody else.
    r = admin_client.post(f"{trash}/equipment_issue/{issue}/restore")
    assert r.status_code in (409, 422), r.text
    assert admin_client.delete(f"{ISSUES}/{again}").status_code == 204
    assert admin_client.post(f"{trash}/equipment_issue/{issue}/restore").status_code == 204
    assert admin_client.get(f"{ITEMS}/{item}").json()["status"] == "issued"
    _return(admin_client, issue)
    assert admin_client.delete(f"{ITEMS}/{item}").status_code == 204
    assert admin_client.get(f"{ITEMS}/{item}").status_code == 404
    page = admin_client.get("/equipment/issues?status=returned")
    assert page.status_code == 200 and "Кімоно" in page.text  # the history stays
    assert admin_client.post(f"{trash}/equipment_item/{item}/restore").status_code == 204
    assert admin_client.get(f"{ITEMS}/{item}").status_code == 200


def test_a_returned_issue_is_not_restored_over_another(admin_client: TestClient) -> None:
    trash = "/api/v1/admin/trash/equipment_issue"
    first, second = athlete(admin_client, "Перший", None), athlete(admin_client, "Другий", None)
    item = _thing(admin_client)
    old = _give(admin_client, item, first, issued_on=_day(-10))
    _return(admin_client, old, returned_on=_day(-5))
    assert admin_client.delete(f"{ISSUES}/{old}").status_code == 204
    other = _give(admin_client, item, second, issued_on=_day(-7))
    _return(admin_client, other, returned_on=_day(-6))
    r = admin_client.post(f"{trash}/{old}/restore")
    assert r.status_code in (409, 422) and "restore_overlap" in r.text
    assert admin_client.delete(f"{ISSUES}/{other}").status_code == 204
    assert admin_client.post(f"{trash}/{old}/restore").status_code == 204


def test_purging_a_thing_takes_its_history(admin_client: TestClient, db: Session) -> None:
    who, item = athlete(admin_client, "Ковальчук", None), _thing(admin_client)
    _return(admin_client, _give(admin_client, item, who))
    assert admin_client.delete(f"{ITEMS}/{item}").status_code == 204
    r = admin_client.delete(f"/api/v1/admin/trash/equipment_item/{item}")
    assert r.status_code in (200, 204), r.text
    assert db.scalars(select(EquipmentItem)).all() == []
    assert db.scalars(select(EquipmentIssue)).all() == []


def _holding(client: TestClient, db: Session, days_ago: int = 0) -> tuple[str, str]:
    """A deleted athlete who has not returned a thing, and the issue."""
    who = athlete(client, "Ковальчук", None)
    issue = _give(client, _thing(client, "Кімоно", inventory_number="К-07"), who)
    # Into the trash they go all the same.
    assert client.delete(f"/api/v1/athletes/{who}").status_code == 204
    _backdate(db, who, days_ago)
    return who, issue


def _purge_page(client: TestClient, who: str) -> Any:
    data = {"csrf_token": page_csrf(client, f"/athletes/{who}"), "confirm_name": "Ковальчук"}
    return client.post(f"/athletes/{who}/purge", data=data)


def test_an_athlete_with_a_thing_is_not_deleted_for_good(
    admin_client: TestClient, db: Session
) -> None:
    who, issue = _holding(admin_client, db)
    trash = "/api/v1/admin/trash"
    page = admin_client.get(f"/athletes/{who}").text
    assert "data-purge-refusal" in page and "Кімоно (К-07)" in page
    assert f'action="/athletes/{who}/purge"' not in page
    listed = admin_client.get("/admin/trash").text
    assert "Кімоно (К-07)" in listed and f"/{who}/purge" not in listed
    [item] = admin_client.get(trash).json()["items"]
    assert item["purge_on"] is None and item["days_left"] is None
    assert item["purgeable"] is False and "Кімоно (К-07)" in item["purge_refusal"]
    # Past the pages: the profile, the trash and "clear all" refuse as well.
    assert "Запишіть повернення" in _purge_page(admin_client, who).text
    r = admin_client.delete(f"{trash}/athlete/{who}")
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"_": "equipment.error.held"}
    until = admin_client.get(trash).json()["purge_until"]
    r = admin_client.post(f"{trash}/purge-all", params={"until": until})
    assert r.json() == {"purged": {}, "failed": 0, "kept": 1}
    db.expire_all()
    assert db.get(Athlete, who) is not None and db.get(EquipmentIssue, issue) is not None
    # The thing is written off: nothing holds the athlete any more.
    _return(admin_client, issue, condition="lost")
    page = admin_client.get(f"/athletes/{who}").text
    assert "data-purge-refusal" not in page and "видачі спорядження: 1" in page
    assert admin_client.delete(f"{trash}/athlete/{who}").status_code == 204
    db.expire_all()
    assert db.get(Athlete, who) is None and db.get(EquipmentIssue, issue) is None


def test_the_daily_clean_up_leaves_the_athlete_and_tries_again(
    admin_client: TestClient, db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(TrashService, "_unannounced", lambda self, today: False)
    monkeypatch.setattr(TrashService, "hold_until", lambda self, *a, **kw: TODAY)
    who, issue = _holding(admin_client, db, 200)
    other = athlete(admin_client, "Іваненко", None)
    assert admin_client.delete(f"/api/v1/athletes/{other}").status_code == 204
    _backdate(db, other, 200)
    [report] = _job(db, settings).values()
    assert (report.counts, report.failed, report.kept) == ({"athlete": 1}, 0, 1)
    assert db.get(Athlete, who) is not None and db.get(Athlete, other) is None
    [report] = _job(db, settings).values()  # the next day: the same, and no error
    assert (report.counts, report.failed, report.kept) == ({}, 0, 1)
    assert not [e for e in _audit(db, action="purge") if "failed, " in (e.summary or "")]
    _return(admin_client, issue)
    [report] = _job(db, settings).values()
    assert (report.counts, report.kept) == ({"athlete": 1}, 0)
    assert db.get(Athlete, who) is None


def test_the_kept_athlete_starts_no_new_wait_and_no_new_notices(
    admin_client: TestClient, db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real daily job, day after day: the week of the first run, then the other
    athlete goes and the one with the thing stays, without a new hold or notice."""
    who, issue = _holding(admin_client, db, 200)
    other = athlete(admin_client, "Іваненко", None)
    assert admin_client.delete(f"/api/v1/athletes/{other}").status_code == 204
    _backdate(db, other, 200)
    said = []
    for day in range(11):
        _on_day(monkeypatch, day)
        [report] = _job(db, settings).values()
        expected = (0, 0) if day < NOTICE_DAYS else (1 if day == NOTICE_DAYS else 0, 1)
        assert (report.total, report.kept, report.failed) == (*expected, 0), day
        said.append(len(_audit(db, action=AUDIT_HOLD)) + len(_audit(db, action=AUDIT_NOTICE)))
    assert said[0] >= 2 and set(said) == {said[0]}
    assert db.get(Athlete, who) is not None and db.get(Athlete, other) is None
    db.get_one(EquipmentIssue, issue).returned_on = TODAY
    db.commit()
    # The thing is back. No notice ever counted the card (it was not going anywhere), so
    # it is announced first and goes a week later (``tests/api/test_trash_kept.py``).
    _on_day(monkeypatch, 11)
    [report] = _job(db, settings).values()
    assert (report.counts, report.kept) == ({}, 0)
    assert len(_audit(db, action=AUDIT_HOLD)) + len(_audit(db, action=AUDIT_NOTICE)) > said[0]
    _on_day(monkeypatch, 11 + NOTICE_DAYS)
    [report] = _job(db, settings).values()
    assert (report.counts, report.kept) == ({"athlete": 1}, 0)


def test_a_lost_thing_is_not_given_out(admin_client: TestClient) -> None:
    who, item = athlete(admin_client, "Ковальчук", None), _thing(admin_client)
    _return(admin_client, _give(admin_client, item, who), condition="lost")
    assert admin_client.get(f"{ITEMS}/{item}").json()["status"] == "lost"
    assert _give(admin_client, item, who, 422)["errors"] == {"item_id": "equipment.error.lost"}
    assert admin_client.get(ITEMS, params={"status": "free"}).json() == []
    assert [i["id"] for i in admin_client.get(ITEMS, params={"status": "lost"}).json()] == [item]
    page = admin_client.get(f"/equipment/items/{item}").text
    assert "втрачено або списано" in page and "/equipment/issues/new" not in page
    assert "/equipment/issues/new?item=" not in admin_client.get("/equipment").text
    # An issue deleted by mistake does not put the lost thing back with the athlete.
    assert admin_client.patch(f"{ITEMS}/{item}", json={"condition": "good"}).status_code == 200
    open_issue = _give(admin_client, item, who)
    # While the thing is out, "lost" is recorded by the return only.
    r = admin_client.patch(f"{ITEMS}/{item}", json={"condition": "lost"})
    assert r.status_code == 422
    assert r.json()["errors"] == {"condition": "equipment.error.lost_issued"}
    assert admin_client.delete(f"{ISSUES}/{open_issue}").status_code == 204
    assert admin_client.patch(f"{ITEMS}/{item}", json={"condition": "lost"}).status_code == 200
    r = admin_client.post(f"/api/v1/admin/trash/equipment_issue/{open_issue}/restore")
    assert r.status_code == 422 and "equipment.error.lost" in r.text
    # It was found.
    assert admin_client.patch(f"{ITEMS}/{item}", json={"condition": "worn"}).status_code == 200
    _give(admin_client, item, who)


def test_every_change_is_in_the_change_log_without_the_note(
    admin_client: TestClient, db: Session
) -> None:
    who, item = athlete(admin_client, "Ковальчук", None), _thing(admin_client)
    issue = _give(admin_client, item, who, note="Таємна примітка")
    admin_client.patch(f"{ISSUES}/{issue}", json={"due_on": _day(12), "note": "Інша таємниця"})
    _return(admin_client, issue, condition="damaged")
    admin_client.delete(f"{ISSUES}/{issue}")
    rows = db.scalars(
        select(AuditLog).where(AuditLog.entity_type.in_(("equipment_item", "equipment_issue")))
    ).all()
    by_type = {t: [r for r in rows if r.entity_type == t] for t in {r.entity_type for r in rows}}
    assert len(by_type["equipment_issue"]) == 4  # given, extended, returned, deleted
    assert len(by_type["equipment_item"]) == 2  # added, its condition after the return
    text = " ".join(str(r.changes) for r in rows)
    assert "Таємна" not in text and "таємниця" not in text
    page = admin_client.get("/admin/audit").text
    assert "Видача спорядження" in page and "Таємна" not in page


# ---- rights --------------------------------------------------------------------------------


def test_a_coach_without_the_right_sees_nothing(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    who, item = athlete(admin_client, "Південний", south), _thing(admin_client)
    issue = _give(admin_client, item, who)
    set_level(admin_client, seed, "athlete.core", "read")
    for r in BOTH:
        set_level(admin_client, seed, r, "none")
    for url in (
        "/equipment",
        f"/equipment/items/{item}",
        "/equipment/issues",
        "/equipment/issues/new",
        f"/equipment/issues/{issue}/return",
        ITEMS,
        ISSUES,
        f"{ISSUES}/{issue}",
    ):
        assert coach_client.get(url).status_code in (403, 404), url
    profile = coach_client.get(f"/athletes/{who}").text
    assert "Видане спорядження" not in profile and "/equipment" not in profile
    # The issues alone are not enough: they are a part of the list of things.
    set_level(admin_client, seed, "equipment.issue", "write")
    assert coach_client.get(ISSUES).status_code == 403
    _give(coach_client, item, who, 403)


def test_a_coach_sees_no_issues_until_the_right_is_granted() -> None:
    """The roles' defaults: the list of things yes, who has them no."""
    item, issue = (resources.get(key) for key in BOTH)
    assert built_in_level(ClubRole.COACH, item) == Level.READ
    assert built_in_level(ClubRole.COACH, issue) == Level.NONE
    assert built_in_level(ClubRole.ASSISTANT, issue) == Level.NONE


def test_a_coach_who_only_reads_changes_nothing(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    who, item = athlete(admin_client, "Південний", south), _thing(admin_client)
    free, issue = _thing(admin_client, "Шолом"), _give(admin_client, item, who)
    for r in ("athlete.core", *BOTH):
        set_level(admin_client, seed, r, "read")
    assert coach_client.get(ISSUES).json()[0]["athlete_name"] == "Південний Тест"
    page = coach_client.get("/equipment").text
    assert "Кімоно" in page and "Додати річ" not in page and "Видати" not in page
    assert "/return" not in coach_client.get("/equipment/issues").text
    _thing(coach_client, expect=403)
    assert coach_client.patch(f"{ITEMS}/{free}", json={"name": "Х"}).status_code == 403
    _give(coach_client, free, who, 403)
    assert coach_client.patch(f"{ISSUES}/{issue}", json={"note": "x"}).status_code == 403
    _return(coach_client, issue, 403)
    token = page_csrf(coach_client, "/equipment")
    for url in (
        "/equipment/items/new",
        f"/equipment/items/{free}/edit",
        "/equipment/issues/new",
        f"/equipment/issues/{issue}/edit",
        f"/equipment/issues/{issue}/return",
        f"/equipment/issues/{issue}/delete",
        f"/equipment/items/{free}/delete",
    ):
        r = coach_client.post(url, data={"csrf_token": token}, follow_redirects=False)
        assert r.status_code == 403, url


def test_a_coach_works_with_the_own_athletes_only(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south, north = club(admin_client, "Південь", [seed.coach.id]), club(admin_client, "Північ")
    mine, foreign = athlete(admin_client, "Свій", south), athlete(admin_client, "Чужий", north)
    item, taken = _thing(admin_client), _thing(admin_client, "Шолом")
    hidden = _give(admin_client, taken, foreign, note="Чужа нотатка")
    for r in ("athlete.core", *BOTH):
        set_level(admin_client, seed, r, "write")
    # The thing is seen as issued, without saying to whom.
    assert coach_client.get(f"{ITEMS}/{taken}").json()["status"] == "issued"
    for url in ("/equipment", f"/equipment/items/{taken}", "/equipment/issues?status=all"):
        page = coach_client.get(url)
        assert page.status_code == 200
        assert "Чужий" not in page.text and "Чужа нотатка" not in page.text, url
    assert coach_client.get(ISSUES).json() == []
    assert coach_client.get(f"{ISSUES}/{hidden}").status_code == 404
    _return(coach_client, hidden, 404)
    assert coach_client.patch(f"{ISSUES}/{hidden}", json={"note": "x"}).status_code == 404
    assert "Чужий" not in coach_client.get("/equipment/issues/new").text
    _give(coach_client, item, foreign, 422)
    issue = _give(coach_client, item, mine)
    _return(coach_client, issue)
    # Deleting is for administrators.
    assert coach_client.delete(f"{ISSUES}/{issue}").status_code == 403
    assert coach_client.delete(f"{ITEMS}/{item}").status_code == 403


def test_things_of_another_club_are_not_found(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    other = Club(name="Other", slug="other")
    db.add(other)
    db.flush()
    foreign = EquipmentItem(club_id=other.id, name="Чуже кімоно", kind="kimono")
    db.add(foreign)
    db.commit()
    assert admin_client.get(ITEMS).json() == []
    assert admin_client.get(f"{ITEMS}/{foreign.id}").status_code == 404
    _give(admin_client, foreign.id, athlete(admin_client, "Ковальчук", None), 422)
    person = Athlete(
        club_id=other.id, last_name="Чужий", first_name="Клуб", birth_date=TODAY.replace(year=2000)
    )
    db.add(person)
    db.flush()
    issue = EquipmentIssue(
        club_id=other.id,
        item_id=foreign.id,
        athlete_id=person.id,
        issued_on=TODAY,
        due_on=TODAY,
        currency="UAH",
    )
    db.add(issue)
    db.commit()
    assert admin_client.get(ISSUES).json() == []
    url = f"{ISSUES}/{issue.id}"
    assert admin_client.get(url).status_code == 404
    assert admin_client.patch(url, json={"note": "x"}).status_code == 404
    _return(admin_client, issue.id, 404)
    assert admin_client.delete(url).status_code == 404


def test_the_super_administrator_is_not_named_to_a_coach(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """Who gave the thing out is shown, except the hidden first administrator."""
    south = club(admin_client, "Південь", [seed.coach.id])
    who = athlete(admin_client, "Південний", south)
    for r in ("athlete.core", *BOTH):
        set_level(admin_client, seed, r, "write")
    _give(admin_client, _thing(admin_client), who)
    assert "видача:" not in coach_client.get("/equipment/issues").text
    _give(coach_client, _thing(admin_client, "Шолом"), who)
    assert "видача: Coach" in coach_client.get("/equipment/issues").text


# ---- pages, the profile block, the cabinet -------------------------------------------------


def test_the_pages_lead_through_an_issue_and_a_return(admin_client: TestClient) -> None:
    empty = admin_client.get("/equipment").text
    assert "Речей ще немає" in empty and 'href="/equipment/items/new"' in empty
    who = athlete(admin_client, "Ковальчук", None)
    token = page_csrf(admin_client, "/equipment")
    data = {"csrf_token": token, "name": "Кімоно", "kind": "kimono", "condition": "good"}
    r = admin_client.post("/equipment/items/new", data=data, follow_redirects=False)
    assert r.status_code == 303
    item = r.headers["location"].rsplit("/", 1)[1].split("?")[0]
    data = {
        "csrf_token": token,
        "item_id": item,
        "athlete_id": who,
        "issued_on": _day(-20),
        "due_on": _day(-2),
        "deposit": "500",
        "currency": "UAH",
        "back": "athlete",
    }
    wrong = admin_client.post("/equipment/issues/new", data={**data, "due_on": ""})
    assert wrong.status_code == 422 and 'value="500"' in wrong.text
    r = admin_client.post("/equipment/issues/new", data=data, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/athletes/{who}")
    profile = admin_client.get(f"/athletes/{who}").text
    assert "Видане спорядження" in profile and "Прострочено" in profile
    late = admin_client.get("/equipment/issues?status=overdue").text
    assert "Ковальчук" in late and "Прострочено" in late
    issue = admin_client.get(ISSUES).json()[0]["id"]
    form = admin_client.get(f"/equipment/issues/{issue}/return").text
    assert re.search(r"Застава за цю річ: 500", form)
    data = {"csrf_token": token, "returned_on": _day(0), "condition": "worn"}
    r = admin_client.post(f"/equipment/issues/{issue}/return", data=data, follow_redirects=False)
    assert r.status_code == 303
    assert "Ковальчук" not in admin_client.get("/equipment/issues").text
    page = admin_client.get(f"/equipment/items/{item}").text
    assert "Попередні видачі" in page and "Ковальчук" in page


def test_the_cabinet_says_what_to_return_without_the_note(
    app: FastAPI, admin_client: TestClient
) -> None:
    kid = _athlete(admin_client, "Малий", _born(10))
    other = _athlete(admin_client, "Сусід", _born(11))
    parent = _join(app, _invite(admin_client, kid, "parent")["url"], "parent1")
    card = 'data-portal-card="equipment"'
    assert card not in parent.get("/my/training").text
    issue = _give(admin_client, _thing(admin_client), kid, note="Лише для тренерів")
    _overdue(admin_client, _thing(admin_client, "Шолом"), kid)
    _give(admin_client, _thing(admin_client, "Рукавиці"), other)
    page = parent.get("/my/training").text
    assert card in page and "Кімоно" in page and "Шолом" in page and "Прострочено" in page
    assert "Лише для тренерів" not in page and "Рукавиці" not in page
    for url in ("/equipment", "/equipment/issues", ITEMS, ISSUES, f"{ISSUES}/{issue}"):
        assert parent.get(url, follow_redirects=False).status_code in (303, 403, 404), url
    _return(admin_client, issue)
    assert "Кімоно" not in parent.get("/my/training").text


# ---- the module switched off ---------------------------------------------------------------


def test_the_module_switched_off_leaves_no_trace(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    kid = _athlete(admin_client, "Малий", _born(10))
    parent = _join(app, _invite(admin_client, kid, "parent")["url"], "parent1")
    item = _thing(admin_client)
    issue = _overdue(admin_client, item, kid)
    _rule(db, seed, kind="equipment_return", days_before=3, user_ids=[seed.admin.id])
    assert 'href="/equipment"' in admin_client.get("/").text
    rules = "/notifications/rules/new"
    assert "Повернення спорядження" in admin_client.get(rules).text
    disable_module(admin_client, "equipment")
    assert "Повернення спорядження" not in admin_client.get(rules).text
    for url in ("/", f"/athletes/{kid}", "/athletes"):
        page = admin_client.get(url).text
        assert "/equipment" not in page and "порядження" not in page, url
    for url in ("/equipment", f"/equipment/items/{item}", "/equipment/issues", ITEMS, ISSUES):
        assert admin_client.get(url).status_code == 404, url
    _return(admin_client, issue, 404)
    assert "порядження" not in parent.get("/my/training").text
    held = documents(db, seed.club.id, [kid])[kid]
    assert held is not None and held.refusal_key == "equipment.error.held_off"
    assert _scan(db) == 0
    # The settings of the notices do not offer the kind, and saving them does not lose it.
    for person, url in ((admin_client, "/me/notifications"), (parent, "/my/notifications")):
        kind = 'value="equipment_return"'
        assert kind not in person.get(url).text, url
        data = {"csrf_token": page_csrf(person, url), "kinds": ["custom"], "channels": ["in_app"]}
        assert person.post(url, data=data, follow_redirects=False).status_code == 303
    r = admin_client.put(
        "/api/v1/admin/modules", json={"module": "equipment", "role": "*", "enabled": True}
    )
    assert r.status_code == 204, r.text
    for person, url in ((admin_client, "/me/notifications"), (parent, "/my/notifications")):
        assert re.search(r'value="equipment_return" checked', person.get(url).text), url
        assert not re.search(r'value="membership_debt" checked', person.get(url).text), url


# ---- reminders -----------------------------------------------------------------------------


def _told(db: Session, seed: Seed) -> list[str]:
    return [f"{d.title}\n{d.body}" for d in _mine(db, seed.admin)]


def test_a_reminder_before_the_day_and_once_when_overdue(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    who = athlete(admin_client, "Ковальчук", None)
    soon, far, late = (_thing(admin_client, n) for n in ("Шолом", "Лапи", "Кімоно"))
    _give(admin_client, soon, who, due_on=_day(3))
    _give(admin_client, far, who, due_on=_day(4))
    issue = _overdue(admin_client, late, who)
    for _ in range(2):  # two rules of the kind tell about the overdue return once
        _rule(db, seed, kind="equipment_return", days_before=3, user_ids=[seed.admin.id])
    _scan(db)
    told = _told(db, seed)
    assert sum("не повернено вчасно" in t and "Кімоно" in t for t in told) == 1
    assert any("Шолом" in t and "через 3 дні" in t for t in told)
    assert not any("Лапи" in t for t in told)
    count = len(told)
    _scan(db)
    assert len(_told(db, seed)) == count
    # Put off and missed again: a new occasion.
    r = admin_client.patch(f"{ISSUES}/{issue}", json={"due_on": _day(-1)})
    assert r.status_code == 200, r.text
    _scan(db)
    assert sum("не повернено вчасно" in t for t in _told(db, seed)) == 2


def test_no_reminder_of_a_returned_or_deleted_issue(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    who = athlete(admin_client, "Ковальчук", None)
    back = _overdue(admin_client, _thing(admin_client, "Шолом"), who)
    gone = _overdue(admin_client, _thing(admin_client, "Лапи"), who)
    _return(admin_client, back)
    assert admin_client.delete(f"{ISSUES}/{gone}").status_code == 204
    _rule(db, seed, kind="equipment_return", days_before=0, user_ids=[seed.admin.id])
    assert _scan(db) == 0


def test_an_athlete_who_left_is_still_to_return_the_thing(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    who = athlete(admin_client, "Ковальчук", None)
    _overdue(admin_client, _thing(admin_client), who)
    db.execute(update(Athlete).where(Athlete.id == who).values(status="left"))
    db.commit()
    _rule(db, seed, kind="equipment_return", days_before=0, user_ids=[seed.admin.id])
    _scan(db)
    assert len(_told(db, seed)) == 1
    # Nothing new is given to them.
    _give(admin_client, _thing(admin_client, "Шолом"), who, 422)


def test_a_coach_is_reminded_only_with_the_rights(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    who = athlete(admin_client, "Південний", south)
    _overdue(admin_client, _thing(admin_client), who)
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "equipment.item", "read")
    set_level(admin_client, seed, "equipment.issue", "none")
    _rule(db, seed, kind="equipment_return", days_before=0, user_ids=[seed.coach.id])
    _scan(db)
    assert _mine(db, seed.coach) == []
    set_level(admin_client, seed, "equipment.issue", "read")
    _scan(db)
    assert len(_mine(db, seed.coach)) == 1


def test_the_family_is_reminded_in_the_cabinet(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    kid = _athlete(admin_client, "Малий", _born(10))
    _join(app, _invite(admin_client, kid, "parent")["url"], "parent1")
    _overdue(admin_client, _thing(admin_client), kid)
    _rule(db, seed, kind="equipment_return", days_before=0, to_cabinets=True)
    _scan(db)
    mine = _mine(db, _user(db, "parent1"))
    assert len(mine) == 1 and "Спорядження клубу не повернено вчасно" in mine[0].title
    assert (mine[0].link or "").startswith("/my")


def test_the_cabinet_settings_are_saved_with_a_staff_kind_in_the_row(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """A row that holds a kind the cabinet does not offer, whose module is off."""
    kid = _athlete(admin_client, "Малий", _born(10))
    parent = _join(app, _invite(admin_client, kid, "parent")["url"], "parent1")
    url = "/my/notifications"
    data = {"csrf_token": page_csrf(parent, url), "kinds": ["custom"], "channels": ["in_app"]}
    assert parent.post(url, data=data, follow_redirects=False).status_code == 303
    pref = db.scalars(select(NotificationPref)).one()
    pref.kinds = ["custom", "team_departure"]
    db.commit()
    disable_module(admin_client, "teams")
    assert parent.post(url, data=data, follow_redirects=False).status_code == 303
    db.expire_all()
    assert db.scalars(select(NotificationPref)).one().kinds == ["custom"]


# ---- «Потребує уваги» ----------------------------------------------------------------------


def _waiting(client: TestClient) -> list[dict[str, Any]]:
    r = client.get("/api/v1/attention")
    assert r.status_code == 200, r.text
    assert r.json()["failed"] == []
    return [i for i in r.json()["items"] if i["source"] == "equipment.return"]


def test_an_overdue_return_needs_attention_until_it_is_back(admin_client: TestClient) -> None:
    """A condition gives an item, a removed condition takes it away."""
    who = athlete(admin_client, "Ковальчук", None)
    item = _thing(admin_client, "Кімоно", size="A2")
    issue = _give(admin_client, item, who, issued_on=_day(-9), due_on=_day(0))
    assert _waiting(admin_client) == []  # today is still in time
    r = admin_client.patch(f"{ISSUES}/{issue}", json={"due_on": _day(-1)})
    assert r.status_code == 200, r.text
    [waiting] = _waiting(admin_client)
    assert waiting["subject"] == "Ковальчук Тест" and "Кімоно" in waiting["detail"]
    assert (waiting["tone"], waiting["due"]) == ("danger", _day(-1))
    assert waiting["href"] == f"/equipment/issues/{issue}/return"
    assert "Ковальчук" in admin_client.get("/attention").text
    # Put off: in time again. Missed again and brought back: gone for good.
    admin_client.patch(f"{ISSUES}/{issue}", json={"due_on": _day(3)})
    assert _waiting(admin_client) == []
    admin_client.patch(f"{ISSUES}/{issue}", json={"due_on": _day(-2)})
    [waiting] = _waiting(admin_client)
    assert waiting["action"] == "Записати повернення"
    # Solved is about this date only: another missed one is a new matter.
    body = {"source": waiting["source"], "key": waiting["key"]}
    assert admin_client.post("/api/v1/attention/resolve", json=body).status_code < 300
    assert _waiting(admin_client) == []
    admin_client.patch(f"{ISSUES}/{issue}", json={"due_on": _day(-1)})
    assert len(_waiting(admin_client)) == 1
    # The club still wants the thing back from a deleted athlete, and every page says so.
    assert admin_client.delete(f"/api/v1/athletes/{who}").status_code == 204
    assert _waiting(admin_client)[0]["subject"] == "Ковальчук Тест (видалено)"
    for page in ("/equipment/issues", f"/equipment/items/{item}", waiting["href"]):
        assert "(видалено)" in admin_client.get(page).text, page
    _return(admin_client, issue)
    assert _waiting(admin_client) == []


def test_who_sees_the_overdue_return_that_needs_attention(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south, north = club(admin_client, "Південь", [seed.coach.id]), club(admin_client, "Північ")
    mine, foreign = athlete(admin_client, "Свій", south), athlete(admin_client, "Чужий", north)
    issue = _overdue(admin_client, _thing(admin_client), mine)
    _overdue(admin_client, _thing(admin_client, "Шолом"), foreign)
    set_level(admin_client, seed, "athlete.core", "read")
    for item, issues in (("none", "read"), ("read", "none")):
        set_level(admin_client, seed, "equipment.item", item)
        set_level(admin_client, seed, "equipment.issue", issues)
        assert _waiting(coach_client) == []
    set_level(admin_client, seed, "equipment.issue", "read")
    [waiting] = _waiting(coach_client)
    assert waiting["subject"] == "Свій Тест"
    assert coach_client.get(waiting["href"]).status_code == 200  # no return form without the right
    set_level(admin_client, seed, "equipment.issue", "write")
    assert _waiting(coach_client)[0]["href"] == f"/equipment/issues/{issue}/return"
    disable_module(admin_client, "equipment")
    assert _waiting(admin_client) == _waiting(coach_client) == []
