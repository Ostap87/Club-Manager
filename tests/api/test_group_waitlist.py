"""Places in a group and its waiting list: the limit, the refusal with the offer of the
queue, «Понад ліміт» for an administrator, moving in when a place frees up, who drops
out of a queue, what another club and the cabinet may see."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import clock, options
from app.core.events.bus import DomainEvent, bus
from app.core.models import AuditLog, Club, Role
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.groups.models import TrainingGroup, TrainingGroupMember, WaitlistEntry
from app.modules.groups.waitlist import GroupPlaceFreed, WaitlistPromoted
from tests.api.conftest_b import athlete, club
from tests.api.test_admin import set_level
from tests.api.test_groups import _led, _me
from tests.api.test_portal import _athlete as cabinet_athlete
from tests.api.test_portal import _born, _invite, _join
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, club_day, page_csrf, web_login

TODAY = club_day()
API = "/api/v1/groups"


def _group(client: TestClient, member_club: str, name: str = "Діти 7–10", **over: Any) -> str:
    body = {"name": name, "member_club_id": member_club, **_led(client, over)}
    r = client.post(API, json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _get(client: TestClient, gid: str) -> dict[str, Any]:
    r = client.get(f"{API}/{gid}")
    assert r.status_code == 200, r.text
    return dict(r.json())


def _add(client: TestClient, gid: str, *ids: str, **body: Any) -> Any:
    return client.post(f"{API}/{gid}/members", json={"athlete_ids": list(ids), **body})


def _members(client: TestClient, gid: str) -> dict[str, str]:
    """athlete id -> the day the athlete joined."""
    r = client.get(f"{API}/{gid}/members")
    assert r.status_code == 200, r.text
    return {m["athlete_id"]: m["joined_on"] for m in r.json()}


def _wait(client: TestClient, gid: str, *ids: str, expect: int = 201, **body: Any) -> Any:
    r = client.post(f"{API}/{gid}/waitlist", json={"athlete_ids": list(ids), **body})
    assert r.status_code == expect, r.text
    return r.json()


def _queue(client: TestClient, gid: str) -> list[str]:
    r = client.get(f"{API}/{gid}/waitlist")
    assert r.status_code == 200, r.text
    rows = r.json()
    assert [row["position"] for row in rows] == list(range(1, len(rows) + 1))
    return [row["athlete_id"] for row in rows]


def _entry(client: TestClient, gid: str, athlete_id: str) -> str:
    rows = client.get(f"{API}/{gid}/waitlist").json()
    return next(str(row["id"]) for row in rows if row["athlete_id"] == athlete_id)


def _full_group(client: TestClient, capacity: int = 2) -> tuple[str, str, list[str]]:
    """A member club, a group with ``capacity`` places and as many members."""
    home = club(client, "Північ")
    gid = _group(client, home, capacity=capacity)
    members = [athlete(client, f"Учасник{i}", home) for i in range(capacity)]
    assert _add(client, gid, *members).status_code == 200
    return home, gid, members


Listen = Callable[[type[DomainEvent]], list[Any]]


@pytest.fixture
def listen() -> Iterator[Listen]:
    """``listen(Kind)``: the list the events of that kind are collected in. The
    subscriptions end with the test, whatever the application does with the bus."""
    added: list[tuple[type[DomainEvent], Callable[[Any], None]]] = []

    def start(kind: type[DomainEvent]) -> list[Any]:
        seen: list[Any] = []
        bus.subscribe(kind, seen.append)
        added.append((kind, seen.append))
        return seen

    yield start
    for kind, handler in added:
        handlers = bus._handlers.get(kind, [])
        if handler in handlers:
            handlers.remove(handler)


# ---- the limit ------------------------------------------------------------------------


def test_a_group_without_a_limit_is_as_before(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home)
    got = _get(admin_client, gid)
    assert got["capacity"] is None and got["places_free"] is None and got["is_full"] is False
    people = [athlete(admin_client, f"Спортсмен{i}", home) for i in range(4)]
    assert _add(admin_client, gid, *people).status_code == 200
    got = _get(admin_client, gid)
    assert got["members"] == 4 and got["places_taken"] == 4 and got["waiting"] == 0
    # No limit, no queue.
    extra = athlete(admin_client, "Зайвий", home)
    r = admin_client.post(f"{API}/{gid}/waitlist", json={"athlete_ids": [extra]})
    assert r.status_code == 422 and r.json()["errors"] == {"athlete_ids": "groups.error.no_limit"}
    html = admin_client.get(f"/schedule/groups/{gid}").text
    assert "data-waitlist" not in html and "data-places" not in html
    assert "Немає місць" not in admin_client.get("/schedule/groups").text


def test_the_limit_is_validated_shown_and_cleared(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    for bad in (0, -1, 1001):
        r = admin_client.post(API, json={"name": "Х", "member_club_id": home, "capacity": bad})
        assert r.status_code == 422, r.text
    gid = _group(admin_client, home, capacity=15)
    people = [athlete(admin_client, f"Спортсмен{i}", home) for i in range(12)]
    assert _add(admin_client, gid, *people).status_code == 200
    got = _get(admin_client, gid)
    assert (got["capacity"], got["places_taken"], got["places_free"]) == (15, 12, 3)
    assert "12 / 15" in admin_client.get("/schedule/groups").text
    page = admin_client.get(f"/schedule/groups/{gid}").text
    assert "12 / 15" in page and "data-full" not in page
    # The web form: a wrong number comes back, an empty field takes the limit off.
    token = page_csrf(admin_client, f"/schedule/groups/{gid}/edit")
    form = {
        "csrf_token": token,
        "name": "Діти 7–10",
        "member_club_id": home,
        "color": "sky",
        "coach_user_id": _me(admin_client),
    }
    wrong = admin_client.post(
        f"/schedule/groups/{gid}/edit", data={**form, "capacity": "0", "is_active": "1"}
    )
    assert wrong.status_code == 422 and "від 1 до 1000" in wrong.text
    r = admin_client.post(
        f"/schedule/groups/{gid}/edit",
        data={**form, "capacity": "", "is_active": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert _get(admin_client, gid)["capacity"] is None
    # A field that is not sent keeps the limit; null clears it.
    assert admin_client.patch(f"{API}/{gid}", json={"capacity": 20}).json()["capacity"] == 20
    assert admin_client.patch(f"{API}/{gid}", json={"note": "х"}).json()["capacity"] == 20
    assert admin_client.patch(f"{API}/{gid}", json={"capacity": None}).json()["capacity"] is None


# ---- a full group ---------------------------------------------------------------------


def test_the_third_is_refused_and_offered_the_queue(admin_client: TestClient) -> None:
    home, gid, members = _full_group(admin_client)
    third = athlete(admin_client, "Третій", home)
    got = _get(admin_client, gid)
    assert got["is_full"] is True and got["places_free"] == 0

    r = _add(admin_client, gid, third)
    assert r.status_code == 422 and r.json()["errors"] == {"athlete_ids": "groups.error.full"}
    assert set(_members(admin_client, gid)) == set(members)

    assert "Немає місць" in admin_client.get("/schedule/groups").text
    token = page_csrf(admin_client, f"/schedule/groups/{gid}")
    page = admin_client.post(
        f"/schedule/groups/{gid}/members", data={"csrf_token": token, "athlete_id": [third]}
    )
    # The refusal names the reason and offers the queue, with the choice kept.
    assert page.status_code == 422
    assert "Немає місць" in page.text and "data-error-summary" in page.text
    assert "data-add-to-waitlist" in page.text and "Додати в чергу" in page.text
    assert re.search(rf'value="{third}" checked', page.text)

    r = admin_client.post(
        f"/schedule/groups/{gid}/waitlist",
        data={"csrf_token": token, "athlete_id": [third], "waitlist_note": "просили вечір"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"].endswith("#waitlist")
    rows = admin_client.get(f"{API}/{gid}/waitlist").json()
    assert [(x["athlete_id"], x["position"], x["note"]) for x in rows] == [
        (third, 1, "просили вечір")
    ]
    assert rows[0]["added_on"] == TODAY.isoformat() and rows[0]["added_by"]
    page = admin_client.get(f"/schedule/groups/{gid}").text
    assert f'data-waiting="{third}"' in page and "просили вечір" in page
    assert _get(admin_client, gid)["waiting"] == 1
    # Whoever waits is not offered once more.
    assert f'name="athlete_id" value="{third}"' not in page


def test_not_enough_places_for_everybody_picked(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home, capacity=2)
    a, b, c = (athlete(admin_client, name, home) for name in ("Перший", "Другий", "Третій"))
    assert _add(admin_client, gid, a).status_code == 200
    r = _add(admin_client, gid, b, c)
    assert r.status_code == 422
    assert r.json()["errors"] == {"athlete_ids": "groups.error.not_enough_places"}
    assert set(_members(admin_client, gid)) == {a}  # nobody of the two was added
    # A group with a free place has no queue: the athlete is simply added.
    r = admin_client.post(f"{API}/{gid}/waitlist", json={"athlete_ids": [b]})
    assert r.status_code == 422 and r.json()["errors"] == {"athlete_ids": "groups.error.has_places"}
    assert _add(admin_client, gid, a, b).status_code == 200  # "a" is in it already


def test_over_the_limit_is_for_an_administrator_and_audited(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Північ", [seed.coach.id])
    gid = _group(admin_client, home, capacity=2)
    members = [athlete(admin_client, f"Учасник{i}", home) for i in range(2)]
    assert _add(admin_client, gid, *members).status_code == 200
    third = athlete(admin_client, "Третій", home)
    assert set_level(admin_client, seed, "training.group", "write") == 204
    assert set_level(admin_client, seed, "athlete.core", "read") == 204

    # A coach with the write level is refused like everybody, and has no override.
    assert _add(coach_client, gid, third).status_code == 422
    r = _add(coach_client, gid, third, over_limit=True)
    assert r.status_code == 403 and r.json()["permission"] == "training.group.over_limit"
    page = coach_client.get(f"/schedule/groups/{gid}").text
    assert 'name="over_limit"' not in page and "data-add-to-waitlist" in page
    token = page_csrf(coach_client, f"/schedule/groups/{gid}")
    web = coach_client.post(
        f"/schedule/groups/{gid}/members",
        data={"csrf_token": token, "athlete_id": [third], "over_limit": "1"},
    )
    assert web.status_code == 403
    assert set(_members(admin_client, gid)) == set(members)
    # The administrator has the checkbox.
    assert 'name="over_limit"' in admin_client.get(f"/schedule/groups/{gid}").text
    # The coach may use the queue.
    _wait(coach_client, gid, third)
    assert _queue(admin_client, gid) == [third]

    # Added over the limit, the athlete leaves the queue for the group.
    r = _add(admin_client, gid, third, over_limit=True)
    assert r.status_code == 200 and third in [m["athlete_id"] for m in r.json()]
    got = _get(admin_client, gid)
    assert (got["places_taken"], got["capacity"], got["waiting"]) == (3, 2, 0)
    assert got["is_full"] is True and got["places_free"] == 0
    db.expire_all()
    row = db.scalars(select(AuditLog).where(AuditLog.action == "group_over_limit")).one()
    assert row.entity_type == "training_group" and row.entity_id == gid
    assert row.actor_id == seed.admin.id
    assert row.changes["added_athlete_ids"] == [None, [third]]
    assert row.changes["places_taken"] == [2, 3]
    assert row.changes["added_athletes"] == [None, "Третій Тест"]
    entry = db.scalars(select(WaitlistEntry)).one()
    assert entry.outcome == "joined" and entry.ended_on == TODAY


# ---- the queue ------------------------------------------------------------------------


def test_queue_order_moving_and_removing(admin_client: TestClient, db: Session) -> None:
    home, gid, members = _full_group(admin_client)
    a, b, c = (athlete(admin_client, name, home) for name in ("Анна", "Борис", "Віра"))
    _wait(admin_client, gid, a)
    assert [x["athlete_id"] for x in _wait(admin_client, gid, a, b, c)] == [a, b, c]  # once
    # A member never waits for the own group; a stranger is refused.
    r = admin_client.post(f"{API}/{gid}/waitlist", json={"athlete_ids": [members[0]]})
    assert r.status_code == 422
    assert r.json()["errors"] == {"athlete_ids": "groups.error.already_member"}
    other_home = club(admin_client, "Південь")
    stranger = athlete(admin_client, "Чужий", other_home)
    r = admin_client.post(f"{API}/{gid}/waitlist", json={"athlete_ids": [stranger]})
    assert r.status_code == 422 and r.json()["errors"] == {"athlete_ids": "groups.error.athlete"}
    r = admin_client.post(f"{API}/{gid}/waitlist", json={"athlete_ids": []})
    assert r.status_code == 422
    r = admin_client.post(
        f"{API}/{gid}/waitlist", json={"athlete_ids": [stranger], "note": "x" * 501}
    )
    assert r.status_code == 422

    move = f"{API}/{gid}/waitlist/{_entry(admin_client, gid, c)}/move"
    r = admin_client.post(move, json={"position": 1})
    assert r.status_code == 200 and [x["athlete_id"] for x in r.json()] == [c, a, b]
    assert admin_client.post(move, json={"direction": "down"}).status_code == 200
    assert _queue(admin_client, gid) == [a, c, b]
    assert admin_client.post(move, json={"position": 99}).status_code == 200  # the last
    assert _queue(admin_client, gid) == [a, b, c]
    assert admin_client.post(move, json={"direction": "up"}).status_code == 200
    assert _queue(admin_client, gid) == [a, c, b]
    assert admin_client.post(move, json={}).status_code == 422
    assert admin_client.post(move, json={"position": 0}).status_code == 422
    assert (
        admin_client.post(f"{API}/{gid}/waitlist/nothing/move", json={"position": 1}).status_code
        == 404
    )

    # The page: the buttons of the queue work, and the confirm names its button.
    page = admin_client.get(f"/schedule/groups/{gid}").text
    assert page.index(f'data-waiting="{a}"') < page.index(f'data-waiting="{c}"')
    assert 'data-confirm-label="Прибрати з черги"' in page
    token = page_csrf(admin_client, f"/schedule/groups/{gid}")
    entry_b = _entry(admin_client, gid, b)
    r = admin_client.post(
        f"/schedule/groups/{gid}/waitlist/{entry_b}/move",
        data={"csrf_token": token, "direction": "up"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and _queue(admin_client, gid) == [a, b, c]
    r = admin_client.post(
        f"/schedule/groups/{gid}/waitlist/{entry_b}/remove",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303 and _queue(admin_client, gid) == [a, c]
    # Removing through the API; an entry that ended is not there any more.
    entry_a = _entry(admin_client, gid, a)
    assert admin_client.delete(f"{API}/{gid}/waitlist/{entry_a}").status_code == 204
    assert admin_client.delete(f"{API}/{gid}/waitlist/{entry_a}").status_code == 404
    assert _queue(admin_client, gid) == [c]
    # Nothing is deleted: the rows stay with the way they ended, and b may wait again.
    db.expire_all()
    ended = db.scalars(select(WaitlistEntry).where(WaitlistEntry.ended_on.is_not(None))).all()
    assert {e.outcome for e in ended} == {"removed"} and all(e.deleted_at is None for e in ended)
    _wait(admin_client, gid, b)
    assert _queue(admin_client, gid) == [c, b]


def test_an_athlete_in_two_queues(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    first, second = (_group(admin_client, home, name, capacity=1) for name in ("Ранок", "Вечір"))
    m1, m2, other, both = (
        athlete(admin_client, name, home) for name in ("Один", "Два", "Інший", "Обидві")
    )
    assert _add(admin_client, first, m1).status_code == 200
    assert _add(admin_client, second, m2).status_code == 200
    _wait(admin_client, first, both)
    _wait(admin_client, second, other, both)
    assert _queue(admin_client, first) == [both] and _queue(admin_client, second) == [other, both]
    profile = admin_client.get(f"/athletes/{both}").text
    assert "data-profile-waitlist" in profile
    assert "Місце в черзі: 1" in profile and "Місце в черзі: 2" in profile
    # A place in one group does not take the athlete out of the queue of the other.
    assert admin_client.delete(f"{API}/{first}/members/{m1}").status_code == 204
    assert set(_members(admin_client, first)) == {both}
    assert _queue(admin_client, first) == [] and _queue(admin_client, second) == [other, both]


# ---- moving in ------------------------------------------------------------------------


def test_a_member_leaves_and_the_first_of_the_queue_moves_in(
    admin_client: TestClient, seed: Seed, db: Session, listen: Listen
) -> None:
    home, gid, members = _full_group(admin_client)
    a, b = athlete(admin_client, "Анна", home), athlete(admin_client, "Борис", home)
    _wait(admin_client, gid, a, b)
    freed, promoted = listen(GroupPlaceFreed), listen(WaitlistPromoted)

    assert admin_client.delete(f"{API}/{gid}/members/{members[0]}").status_code == 204
    now = _members(admin_client, gid)
    assert set(now) == {members[1], a} and now[a] == TODAY.isoformat()
    assert _queue(admin_client, gid) == [b]  # renumbered: b is the first now
    got = _get(admin_client, gid)
    assert (got["places_taken"], got["waiting"], got["is_full"]) == (2, 1, True)

    # Told to the subscribers after the commit, with ids only.
    assert [(e.group_id, e.free, e.club_id) for e in freed] == [(gid, 1, seed.club.id)]
    assert [(e.group_id, e.athlete_id) for e in promoted] == [(gid, a)]
    # In the audit log as automatic, next to the row of the new member.
    db.expire_all()
    member = db.scalars(
        select(TrainingGroupMember).where(TrainingGroupMember.athlete_id == a)
    ).one()
    assert member.joined_on == TODAY and member.left_on is None
    row = db.scalars(select(AuditLog).where(AuditLog.action == "waitlist_promoted")).one()
    assert row.entity_type == "training_group_member" and row.entity_id == member.id
    assert row.changes["automatic"] == [None, True]
    assert row.changes["promoted_athlete_id"] == [None, a]
    assert row.changes["promoted_group_id"] == [None, gid]
    assert row.club_id == seed.club.id
    entry = db.scalars(select(WaitlistEntry).where(WaitlistEntry.athlete_id == a)).one()
    assert entry.outcome == "promoted" and entry.ended_on == TODAY

    # The same from the page of the group.
    token = page_csrf(admin_client, f"/schedule/groups/{gid}")
    r = admin_client.post(
        f"/schedule/groups/{gid}/members/{members[1]}/remove",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert set(_members(admin_client, gid)) == {a, b} and _queue(admin_client, gid) == []
    assert [e.athlete_id for e in promoted] == [a, b]


def test_raising_the_limit_by_two_takes_two(admin_client: TestClient, listen: Listen) -> None:
    home, gid, members = _full_group(admin_client)
    a, b, c = (athlete(admin_client, name, home) for name in ("Анна", "Борис", "Віра"))
    _wait(admin_client, gid, a, b, c)
    promoted = listen(WaitlistPromoted)
    # Lowering the limit moves nobody (and nobody is put out of the group).
    assert admin_client.patch(f"{API}/{gid}", json={"capacity": 1}).status_code == 200
    assert set(_members(admin_client, gid)) == set(members) and promoted == []

    got = admin_client.patch(f"{API}/{gid}", json={"capacity": 4}).json()
    assert (got["places_taken"], got["capacity"], got["waiting"]) == (4, 4, 1)
    now = _members(admin_client, gid)
    assert set(now) == {*members, a, b} and now[a] == now[b] == TODAY.isoformat()
    assert _queue(admin_client, gid) == [c]
    assert [e.athlete_id for e in promoted] == [a, b]
    # The limit is not taken off while somebody waits: the whole queue would move in
    # at once and its order would be lost.
    r = admin_client.patch(f"{API}/{gid}", json={"capacity": None})
    assert r.status_code == 422
    assert r.json()["errors"] == {"capacity": "groups.error.capacity_has_queue"}
    assert _queue(admin_client, gid) == [c] and _get(admin_client, gid)["capacity"] == 4
    # With the queue empty it is.
    assert (
        admin_client.delete(f"{API}/{gid}/waitlist/{_entry(admin_client, gid, c)}").status_code
        == 204
    )
    got = admin_client.patch(f"{API}/{gid}", json={"capacity": None}).json()
    assert got["capacity"] is None and got["members"] == 4


def test_a_failed_change_moves_nobody(admin_client: TestClient) -> None:
    """The move is part of the change that freed the place: no change, no move."""
    home, gid, members = _full_group(admin_client)
    a = athlete(admin_client, "Анна", home)
    _wait(admin_client, gid, a)
    r = admin_client.patch(f"{API}/{gid}", json={"capacity": 5, "color": "no-such-colour"})
    assert r.status_code == 422
    assert set(_members(admin_client, gid)) == set(members) and _queue(admin_client, gid) == [a]


# ---- athletes who leave the club ------------------------------------------------------


def test_an_athlete_who_left_or_was_deleted_leaves_the_queue(
    admin_client: TestClient, db: Session
) -> None:
    home, gid, _m = _full_group(admin_client)
    a, b, c, d = (athlete(admin_client, name, home) for name in ("Анна", "Борис", "Віра", "Гліб"))
    _wait(admin_client, gid, a, b, c, d)

    assert admin_client.delete(f"/api/v1/athletes/{a}").status_code == 204  # «Видалені»
    assert _queue(admin_client, gid) == [b, c, d]
    r = admin_client.patch(f"/api/v1/athletes/{b}", json={"status": "left"})  # «Вибув»
    assert r.status_code == 200, r.text
    assert _queue(admin_client, gid) == [c, d]
    # A pause keeps the place in the queue.
    r = admin_client.patch(f"/api/v1/athletes/{c}", json={"status": "paused"})
    assert r.status_code == 200, r.text
    assert _queue(admin_client, gid) == [c, d]
    # Another member club is another queue.
    south = club(admin_client, "Південь")
    r = admin_client.patch(f"/api/v1/athletes/{d}", json={"member_club": south})
    assert r.status_code == 200, r.text
    assert _queue(admin_client, gid) == [c]
    assert _get(admin_client, gid)["waiting"] == 1

    db.expire_all()
    dropped = db.scalars(select(WaitlistEntry).where(WaitlistEntry.outcome == "dropped")).all()
    assert {e.athlete_id for e in dropped} == {a, b, d}
    assert all(e.ended_on == TODAY for e in dropped)
    # Coming back does not return the place in the queue.
    assert admin_client.post(f"/api/v1/athletes/{a}/restore").status_code == 200
    assert _queue(admin_client, gid) == [c]


def test_a_member_who_left_the_club_frees_the_place(
    admin_client: TestClient, listen: Listen
) -> None:
    home, gid, members = _full_group(admin_client)
    a, b = athlete(admin_client, "Анна", home), athlete(admin_client, "Борис", home)
    _wait(admin_client, gid, a, b)
    promoted = listen(WaitlistPromoted)

    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": "left"})
    assert r.status_code == 200, r.text
    assert _members(admin_client, gid).get(a) == TODAY.isoformat()
    assert _queue(admin_client, gid) == [b]
    assert admin_client.delete(f"/api/v1/athletes/{members[1]}").status_code == 204
    assert _members(admin_client, gid).get(b) == TODAY.isoformat()
    assert _queue(admin_client, gid) == [] and [e.athlete_id for e in promoted] == [a, b]
    assert _get(admin_client, gid)["places_taken"] == 2


# ---- who may see and change the queue -------------------------------------------------


def test_coach_levels(admin_client: TestClient, coach_client: TestClient, seed: Seed) -> None:
    mine = club(admin_client, "Мій", [seed.coach.id])
    foreign = club(admin_client, "Чужий")
    gid = _group(admin_client, mine, capacity=1)
    hidden = _group(admin_client, foreign, "Чужі діти", capacity=1)
    member, waits = athlete(admin_client, "Учасник", mine), athlete(admin_client, "Чекає", mine)
    assert _add(admin_client, gid, member).status_code == 200
    _wait(admin_client, gid, waits)
    entry = _entry(admin_client, gid, waits)
    base = f"{API}/{gid}/waitlist"

    def refused(expect: int, group: str = gid) -> None:
        url = f"{API}/{group}/waitlist"
        assert coach_client.post(url, json={"athlete_ids": [waits]}).status_code == expect
        assert coach_client.post(f"{url}/{entry}/move", json={"position": 1}).status_code == expect
        assert coach_client.delete(f"{url}/{entry}").status_code == expect

    # No access to groups: nothing of the queue.
    assert coach_client.get(base).status_code == 403
    refused(403)
    # Read: sees the queue, changes nothing.
    assert set_level(admin_client, seed, "training.group", "read") == 204
    # The schedule alone does not say who is in the group; the athletes or attendance do.
    assert coach_client.get(base).status_code == 403
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    assert _queue(coach_client, gid) == [waits]
    refused(403)
    page = coach_client.get(f"/schedule/groups/{gid}").text
    assert "data-waitlist" in page and f"/waitlist/{entry}/remove" not in page
    token = page_csrf(coach_client, f"/schedule/groups/{gid}")
    for path in ("", f"/{entry}/move", f"/{entry}/remove"):
        r = coach_client.post(f"/schedule/groups/{gid}/waitlist{path}", data={"csrf_token": token})
        assert r.status_code == 403
    # Write: the own member clubs only.
    assert set_level(admin_client, seed, "training.group", "write") == 204
    assert coach_client.get(f"{API}/{hidden}/waitlist").status_code == 404
    refused(404, hidden)
    assert coach_client.post(f"{base}/{entry}/move", json={"position": 1}).status_code == 200
    assert coach_client.delete(f"{base}/{entry}").status_code == 204
    assert _queue(admin_client, gid) == []


def test_an_anonymous_visitor_gets_nothing(client: TestClient, admin_client: TestClient) -> None:
    _home, gid, _m = _full_group(admin_client)
    assert client.get(f"{API}/{gid}/waitlist").status_code == 401
    assert client.post(f"{API}/{gid}/waitlist", json={"athlete_ids": ["x"]}).status_code in (
        401,
        403,
    )
    r = client.get(f"/schedule/groups/{gid}", follow_redirects=False)
    assert r.status_code == 303 and "/login" in r.headers["location"]


def test_another_club_neither_sees_nor_changes_the_queue(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    home, gid, members = _full_group(admin_client)
    waits = athlete(admin_client, "Чекає", home)
    _wait(admin_client, gid, waits)
    entry = _entry(admin_client, gid, waits)

    other = Club(name="Other Club", slug="other-club")
    db.add(other)
    db.flush()
    their_home = MemberClub(club_id=other.id, name="Їхній клуб")
    db.add(their_home)
    db.flush()
    their_group = TrainingGroup(
        club_id=other.id, member_club_id=their_home.id, name="Їхня група", capacity=1
    )
    db.add(their_group)
    add_user(db, other, "admin2", ADMIN_PASSWORD, Role.ADMIN)
    with TestClient(app) as second:
        web_login(second, "admin2", ADMIN_PASSWORD)
        base = f"{API}/{gid}/waitlist"
        assert second.get(base).status_code == 404
        assert second.post(base, json={"athlete_ids": [waits]}).status_code == 404
        assert second.post(f"{base}/{entry}/move", json={"position": 1}).status_code == 404
        assert second.delete(f"{base}/{entry}").status_code == 404
        assert second.get(f"{API}/{gid}").status_code == 404
        assert second.patch(f"{API}/{gid}", json={"capacity": 9}).status_code == 404
        assert second.delete(f"{API}/{gid}/members/{members[0]}").status_code == 404
        assert second.get(f"/schedule/groups/{gid}").status_code == 404
        # Their own group takes nobody of the first club, not even into the queue: the
        # entry of the first club cannot be reached through it either.
        theirs = f"{API}/{their_group.id}"
        assert [g["id"] for g in second.get(API).json()] == [their_group.id]
        assert second.post(f"{theirs}/members", json={"athlete_ids": [waits]}).status_code == 422
        assert (
            second.post(f"{theirs}/waitlist/{entry}/move", json={"position": 1}).status_code == 404
        )
        assert second.delete(f"{theirs}/waitlist/{entry}").status_code == 404
        assert second.get(f"{theirs}/waitlist").json() == []
    assert _queue(admin_client, gid) == [waits] and _get(admin_client, gid)["capacity"] == 2


# ---- the cabinet ----------------------------------------------------------------------


def test_the_cabinet_shows_only_the_own_position(app: FastAPI, admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home, "Дорослі вечір", capacity=1)
    member = athlete(admin_client, "Учасник", home)
    ahead = athlete(admin_client, "Попереду", home, first="Назар")
    me = cabinet_athlete(admin_client, "Кабінетний", _born(20), home)
    assert _add(admin_client, gid, member).status_code == 200
    _wait(admin_client, gid, ahead, me)
    c = _join(app, _invite(admin_client, me, "self")["url"], "waiting")

    page = c.get("/my/training").text
    assert "data-portal-waitlist" in page and f'data-portal-waiting="{gid}"' in page
    assert "Дорослі вечір" in page and "Місце в черзі: 2" in page
    # Nobody else of the queue or of the group is named, and no staff page is linked.
    assert "Попереду" not in page and "Назар" not in page and "Учасник" not in page
    assert "/schedule/groups" not in page
    # The staff side stays closed to the cabinet.
    assert c.get(f"{API}/{gid}/waitlist").status_code == 403
    assert c.post(f"{API}/{gid}/waitlist", json={"athlete_ids": [me]}).status_code == 403
    assert c.get(f"/schedule/groups/{gid}", follow_redirects=False).status_code in (303, 403)

    # The one ahead moves in: the position becomes the first; then the own turn comes.
    assert admin_client.delete(f"{API}/{gid}/members/{member}").status_code == 204
    assert "Місце в черзі: 1" in c.get("/my/training").text
    assert admin_client.delete(f"{API}/{gid}/members/{ahead}").status_code == 204
    page = c.get("/my/training").text
    assert "data-portal-waitlist" not in page and "data-portal-groups" in page
    assert "Дорослі вечір" in page


# ---- the API description --------------------------------------------------------------


def test_openapi_describes_the_limit_and_the_queue(admin_client: TestClient) -> None:
    spec = admin_client.get("/api/v1/openapi.json").json()
    paths = spec["paths"]
    assert set(paths["/api/v1/groups/{group_id}/waitlist"]) == {"get", "post"}
    assert set(paths["/api/v1/groups/{group_id}/waitlist/{entry_id}"]) == {"delete"}
    assert set(paths["/api/v1/groups/{group_id}/waitlist/{entry_id}/move"]) == {"post"}
    schemas = spec["components"]["schemas"]
    assert "capacity" in schemas["GroupIn"]["properties"]
    assert {"capacity", "places_taken", "places_free", "is_full", "waiting"} <= set(
        schemas["GroupOut"]["properties"]
    )
    body = paths["/api/v1/groups/{group_id}/members"]["post"]["requestBody"]
    ref = body["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
    assert "over_limit" in schemas[ref]["properties"]


# ---- added by the independent check ---------------------------------------------------


def test_a_parent_sees_the_position_of_the_child_only(
    app: FastAPI, admin_client: TestClient
) -> None:
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home, "Діти ранок", capacity=1)
    member = athlete(admin_client, "Учасник", home)
    ahead = athlete(admin_client, "Попереду", home, first="Назар")
    child = cabinet_athlete(admin_client, "Малий", _born(9), home)
    assert _add(admin_client, gid, member).status_code == 200
    _wait(admin_client, gid, ahead, child, note="таємна нотатка тренера")
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "mama_cherha")

    page = parent.get("/my/training").text
    assert f'data-portal-waiting="{gid}"' in page and "Місце в черзі: 2" in page
    # Neither the others nor the note of the staff.
    assert "Попереду" not in page and "Назар" not in page and "Учасник" not in page
    assert "таємна нотатка" not in page
    assert parent.get(f"{API}/{gid}/waitlist").status_code == 403
    entry = _entry(admin_client, gid, child)
    assert parent.delete(f"{API}/{gid}/waitlist/{entry}").status_code == 403
    assert (
        parent.post(f"{API}/{gid}/waitlist/{entry}/move", json={"position": 1}).status_code == 403
    )
    assert parent.post(f"{API}/{gid}/members", json={"athlete_ids": [child]}).status_code == 403
    assert parent.patch(f"{API}/{gid}", json={"capacity": 5}).status_code == 403
    assert _queue(admin_client, gid) == [ahead, child]


def test_a_repeated_request_changes_nothing_twice(admin_client: TestClient, listen: Listen) -> None:
    """Double submits: the second identical request moves nobody and adds nothing."""
    home, gid, members = _full_group(admin_client)
    a, b = athlete(admin_client, "Анна", home), athlete(admin_client, "Борис", home)
    _wait(admin_client, gid, a, b)
    _wait(admin_client, gid, a, b)
    assert _queue(admin_client, gid) == [a, b]
    promoted = listen(WaitlistPromoted)
    gone = f"{API}/{gid}/members/{members[0]}"
    assert admin_client.delete(gone).status_code == 204
    assert admin_client.delete(gone).status_code == 404
    assert [e.athlete_id for e in promoted] == [a]
    assert set(_members(admin_client, gid)) == {members[1], a} and _queue(admin_client, gid) == [b]
    # The same limit sent again frees nothing.
    assert admin_client.patch(f"{API}/{gid}", json={"capacity": 2}).status_code == 200
    assert _queue(admin_client, gid) == [b] and len(promoted) == 1
    # The page: an entry taken out twice is not found the second time (no error 500).
    token = page_csrf(admin_client, f"/schedule/groups/{gid}")
    url = f"/schedule/groups/{gid}/waitlist/{_entry(admin_client, gid, b)}"
    first = admin_client.post(f"{url}/remove", data={"csrf_token": token}, follow_redirects=False)
    assert first.status_code == 303
    again = admin_client.post(f"{url}/remove", data={"csrf_token": token}, follow_redirects=False)
    assert again.status_code == 404
    moved = admin_client.post(
        f"{url}/move", data={"csrf_token": token, "direction": "up"}, follow_redirects=False
    )
    assert moved.status_code == 404
    # Nothing picked for the queue: back to the page with a message, nothing added.
    r = admin_client.post(
        f"/schedule/groups/{gid}/waitlist", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303 and _queue(admin_client, gid) == []


def test_an_entry_is_reached_only_through_its_own_group(admin_client: TestClient) -> None:
    home = club(admin_client, "Північ")
    first, second = (_group(admin_client, home, name, capacity=1) for name in ("Ранок", "Вечір"))
    m1, m2, waits = (athlete(admin_client, name, home) for name in ("Один", "Два", "Чекає"))
    assert _add(admin_client, first, m1).status_code == 200
    assert _add(admin_client, second, m2).status_code == 200
    _wait(admin_client, first, waits)
    entry = _entry(admin_client, first, waits)
    assert admin_client.delete(f"{API}/{second}/waitlist/{entry}").status_code == 404
    r = admin_client.post(f"{API}/{second}/waitlist/{entry}/move", json={"position": 1})
    assert r.status_code == 404
    assert _queue(admin_client, first) == [waits]


def test_a_pause_keeps_the_place_and_leaving_frees_it(admin_client: TestClient) -> None:
    home, gid, members = _full_group(admin_client)
    a = athlete(admin_client, "Анна", home)
    _wait(admin_client, gid, a)
    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": "paused"})
    assert r.status_code == 200, r.text
    got = _get(admin_client, gid)
    assert (got["places_taken"], got["is_full"], got["waiting"]) == (2, True, 1)
    assert a not in _members(admin_client, gid)
    # A change that has nothing to do with places moves nobody.
    r = admin_client.patch(f"/api/v1/athletes/{members[1]}", json={"first_name": "Інше"})
    assert r.status_code == 200, r.text
    assert _queue(admin_client, gid) == [a]
    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": "left"})
    assert r.status_code == 200, r.text
    assert _members(admin_client, gid).get(a) == TODAY.isoformat()
    assert _queue(admin_client, gid) == []


def test_a_group_with_members_keeps_its_club_and_its_queue(
    admin_client: TestClient, listen: Listen
) -> None:
    home, gid, members = _full_group(admin_client)
    south = club(admin_client, "Південь")
    a = athlete(admin_client, "Анна", home)
    _wait(admin_client, gid, a)
    promoted = listen(WaitlistPromoted)
    # Raising the limit in a request that is refused for another reason moves nobody.
    r = admin_client.patch(f"{API}/{gid}", json={"member_club_id": south, "capacity": 9})
    assert r.status_code == 422, r.text
    assert set(_members(admin_client, gid)) == set(members)
    assert _queue(admin_client, gid) == [a] and promoted == []
    assert _get(admin_client, gid)["capacity"] == 2


def test_a_coach_cannot_queue_an_athlete_of_a_club_he_does_not_see(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Мій", [seed.coach.id])
    foreign = club(admin_client, "Чужий")
    gid = _group(admin_client, mine, capacity=1)
    member = athlete(admin_client, "Учасник", mine)
    stranger = athlete(admin_client, "Сторонній", foreign)
    assert _add(admin_client, gid, member).status_code == 200
    assert set_level(admin_client, seed, "training.group", "write") == 204
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    r = coach_client.post(f"{API}/{gid}/waitlist", json={"athlete_ids": [stranger]})
    assert r.status_code == 422 and r.json()["errors"] == {"athlete_ids": "groups.error.athlete"}
    assert (
        coach_client.post(f"{API}/{gid}/waitlist", json={"athlete_ids": ["nobody"]}).status_code
        == 422
    )
    assert _queue(admin_client, gid) == []
    # The names of the queue are those of the coach's own member club only.
    names = [row["athlete_name"] for row in coach_client.get(f"{API}/{gid}/waitlist").json()]
    assert names == []


# ---- after the independent check: coming back, repeated events, the journal -----------


def test_coming_back_never_takes_a_group_over_its_limit(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Північ", [seed.coach.id])
    south = club(admin_client, "Південь")
    gid = _group(admin_client, home, capacity=3)
    members = [athlete(admin_client, f"Учасник{i}", home) for i in range(3)]
    assert _add(admin_client, gid, *members).status_code == 200
    a, b, c = (athlete(admin_client, name, home) for name in ("Анна", "Борис", "Віра"))
    _wait(admin_client, gid, a, b, c)
    assert set_level(admin_client, seed, "athlete.core", "write") == 204

    def state() -> tuple[int, int, set[str]]:
        got = _get(admin_client, gid)
        return got["places_taken"], got["capacity"], set(_members(admin_client, gid))

    # «Вибув» and back, by a coach who may edit the athlete: the place went to the queue.
    for status in ("left", "active"):
        r = coach_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": status})
        assert r.status_code == 200, r.text
    assert state() == (3, 3, {members[1], members[2], a})
    # «Видалені» and restored.
    assert admin_client.delete(f"/api/v1/athletes/{members[1]}").status_code == 204
    assert admin_client.post(f"/api/v1/athletes/{members[1]}/restore").status_code == 200
    assert state() == (3, 3, {members[2], a, b})
    # Another member club and back.
    for where in (south, home):
        r = admin_client.patch(f"/api/v1/athletes/{members[2]}", json={"member_club": where})
        assert r.status_code == 200, r.text
    assert state() == (3, 3, {a, b, c})
    assert _queue(admin_client, gid) == []

    # The membership ended the day the athlete left; nothing is deleted.
    db.expire_all()
    rows = db.scalars(
        select(TrainingGroupMember).where(TrainingGroupMember.athlete_id.in_(members))
    ).all()
    assert len(rows) == 3 and all(m.left_on == TODAY and m.deleted_at is None for m in rows)
    assert db.scalars(select(AuditLog).where(AuditLog.action == "group_over_limit")).all() == []
    # Who came back is refused like anybody and may wait.
    r = _add(admin_client, gid, members[0])
    assert r.status_code == 422 and r.json()["errors"] == {"athlete_ids": "groups.error.full"}
    _wait(admin_client, gid, members[0])
    assert _queue(admin_client, gid) == [members[0]]


def test_a_group_without_a_limit_keeps_whoever_left(admin_client: TestClient, db: Session) -> None:
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home)
    stays, leaves = athlete(admin_client, "Лишається", home), athlete(admin_client, "Іде", home)
    assert _add(admin_client, gid, stays, leaves).status_code == 200
    r = admin_client.patch(f"/api/v1/athletes/{leaves}", json={"status": "left"})
    assert r.status_code == 200, r.text
    # As before the limit existed: the row of the membership stays.
    assert set(_members(admin_client, gid)) == {stays, leaves}

    # A limit from now on: who left gives the place up, and does not come back over it.
    assert admin_client.patch(f"{API}/{gid}", json={"capacity": 1}).status_code == 200
    assert set(_members(admin_client, gid)) == {stays}
    r = admin_client.patch(f"/api/v1/athletes/{leaves}", json={"status": "active"})
    assert r.status_code == 200, r.text
    got = _get(admin_client, gid)
    assert (got["places_taken"], got["capacity"]) == (1, 1)
    db.expire_all()
    row = db.scalars(
        select(TrainingGroupMember).where(TrainingGroupMember.athlete_id == leaves)
    ).one()
    assert row.left_on == TODAY


def test_a_place_is_told_as_freed_once(admin_client: TestClient, listen: Listen) -> None:
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home, capacity=3)
    members = [athlete(admin_client, f"Учасник{i}", home) for i in range(2)]
    other = athlete(admin_client, "Сторонній", home)
    assert _add(admin_client, gid, *members).status_code == 200
    freed = listen(GroupPlaceFreed)

    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": "left"})
    assert r.status_code == 200, r.text
    assert [(e.group_id, e.free) for e in freed] == [(gid, 2)]
    # The card is saved again with every field, as the web form sends it; somebody who
    # is in no group leaves; the one who left comes back: no place was freed by that.
    for body in ({"status": "left", "first_name": "Інше"}, {"status": "active"}):
        r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json=body)
        assert r.status_code == 200, r.text
    r = admin_client.patch(f"/api/v1/athletes/{other}", json={"status": "left"})
    assert r.status_code == 200, r.text
    assert len(freed) == 1


def test_the_journal_names_the_fields_and_the_people(admin_client: TestClient) -> None:
    home, gid, members = _full_group(admin_client)
    a = athlete(admin_client, "Черговий", home, first="Назар")
    extra = athlete(admin_client, "Понадлімітний", home, first="Остап")
    _wait(admin_client, gid, a)
    assert admin_client.delete(f"{API}/{gid}/members/{members[0]}").status_code == 204
    assert _add(admin_client, gid, extra, over_limit=True).status_code == 200

    page = admin_client.get("/admin/audit").text
    # The technical note of the detail is the stored summary, as it was written.
    page = re.sub(r"<dd[^>]*data-audit-note>.*?</dd>", "", page)
    for raw in (
        "automatic",
        "promoted_",
        "places_taken",
        "added_athlete",
        "joined_on",
        "left_on",
        ">members<",
    ):
        assert raw not in re.sub(r'title="[^"]*"', "", page), raw
    for text in (
        "Автоматично",
        "Черговий Назар",
        "Понадлімітний Остап",
        "Зайнято місць",
        "Додані спортсмени",
        "У групі з",
    ):
        assert text in page, text


def test_the_journal_names_the_fields_of_a_queue_entry(admin_client: TestClient) -> None:
    """The queue's own rows: no column names, and never the label another module gives
    a field of the same name («position» of the helpers)."""
    home, gid, _members = _full_group(admin_client)
    a = athlete(admin_client, "Перший", home, first="Іван")
    b = athlete(admin_client, "Другий", home, first="Петро")
    _wait(admin_client, gid, a, b, note="Просили вечірню групу")
    entry_b = _entry(admin_client, gid, b)
    r = admin_client.post(f"{API}/{gid}/waitlist/{entry_b}/move", json={"position": 1})
    assert r.status_code == 200, r.text
    assert admin_client.delete(f"{API}/{gid}/waitlist/{entry_b}").status_code == 204

    page = re.sub(r'title="[^"]*"', "", admin_client.get("/admin/audit").text)
    assert "Посада або за що відповідає" not in page
    # ... nor in the rows of the group (created by _full_group) and of its members.
    for raw in (
        "position",
        "added_on",
        "ended_on",
        "outcome",
        "group_id",
        "athlete_id",
        "note",
        "name",
        "color",
        "is_active",
    ):
        assert f"<span>{raw}</span>" not in page, raw
    for text in (
        "Черга групи",
        "Місце в черзі",
        "У черзі з",
        "Вийшов із черги",
        "Як вийшов із черги",
        "Нотатка до черги",
    ):
        assert text in page, text


# ---- second independent check: the club's day, a lowered limit, the page's override ---


@pytest.fixture
def fresh_options() -> Iterator[None]:
    """The zone a test gives the club is forgotten after it."""
    options.reset_cache()
    yield
    options.reset_cache()


@pytest.mark.parametrize(
    ("zone", "moment", "club_today"),
    [
        ("Europe/Kyiv", datetime(2025, 6, 30, 22, 30, tzinfo=UTC), date(2025, 7, 1)),
        ("America/New_York", datetime(2025, 7, 1, 2, 30, tzinfo=UTC), date(2025, 6, 30)),
    ],
    ids=["kyiv-past-midnight", "new-york-before-midnight"],
)
def test_moving_in_takes_the_day_of_the_club(
    admin_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    fresh_options: None,
    zone: str,
    moment: datetime,
    club_today: date,
) -> None:
    """Late in the evening the day of the club is not the day of UTC: the one who moves
    in, by a request or by the athletes' event, joins on the club's day."""
    r = admin_client.put("/api/v1/admin/options", json={"key": options.TIMEZONE, "value": zone})
    assert r.status_code == 200, r.text
    monkeypatch.setattr(clock, "_utcnow", lambda: moment)
    home, gid, members = _full_group(admin_client)
    a, b = athlete(admin_client, "Анна", home), athlete(admin_client, "Борис", home)
    _wait(admin_client, gid, a, b)
    rows = admin_client.get(f"{API}/{gid}/waitlist").json()
    assert {row["added_on"] for row in rows} == {club_today.isoformat()}

    assert admin_client.delete(f"{API}/{gid}/members/{members[0]}").status_code == 204
    assert _members(admin_client, gid)[a] == club_today.isoformat()
    r = admin_client.patch(f"/api/v1/athletes/{members[1]}", json={"status": "left"})
    assert r.status_code == 200, r.text
    assert _members(admin_client, gid)[b] == club_today.isoformat()
    assert _queue(admin_client, gid) == []


def test_a_lowered_limit_frees_a_place_only_below_it(
    admin_client: TestClient, listen: Listen
) -> None:
    home, gid, members = _full_group(admin_client, capacity=3)
    a = athlete(admin_client, "Анна", home)
    _wait(admin_client, gid, a)
    assert admin_client.patch(f"{API}/{gid}", json={"capacity": 2}).status_code == 200
    freed, promoted = listen(GroupPlaceFreed), listen(WaitlistPromoted)
    # 3 members, 2 places: the first who leaves frees no place for the queue.
    assert admin_client.delete(f"{API}/{gid}/members/{members[0]}").status_code == 204
    assert a not in _members(admin_client, gid) and _queue(admin_client, gid) == [a]
    assert freed == [] and promoted == []
    got = _get(admin_client, gid)
    assert (got["places_taken"], got["capacity"], got["is_full"]) == (2, 2, True)
    # The second one does.
    assert admin_client.delete(f"{API}/{gid}/members/{members[1]}").status_code == 204
    assert _members(admin_client, gid).get(a) == TODAY.isoformat()
    assert [(e.group_id, e.free) for e in freed] == [(gid, 1)]
    assert [e.athlete_id for e in promoted] == [a]


def test_the_administrator_adds_over_the_limit_from_the_page(
    admin_client: TestClient, db: Session
) -> None:
    home, gid, members = _full_group(admin_client)
    third = athlete(admin_client, "Третій", home)
    token = page_csrf(admin_client, f"/schedule/groups/{gid}")
    # Without the checkbox the administrator is refused like everybody.
    page = admin_client.post(
        f"/schedule/groups/{gid}/members", data={"csrf_token": token, "athlete_id": [third]}
    )
    assert page.status_code == 422 and "data-add-to-waitlist" in page.text
    assert third not in _members(admin_client, gid)
    db.expire_all()
    assert db.scalars(select(AuditLog).where(AuditLog.action == "group_over_limit")).all() == []
    # With «Понад ліміт» the athlete is in, and the journal has it.
    r = admin_client.post(
        f"/schedule/groups/{gid}/members",
        data={"csrf_token": token, "athlete_id": [third], "over_limit": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert set(_members(admin_client, gid)) == {*members, third}
    db.expire_all()
    row = db.scalars(select(AuditLog).where(AuditLog.action == "group_over_limit")).one()
    assert row.entity_id == gid and row.changes["added_athlete_ids"] == [None, [third]]
    # «Понад ліміт» on a group without a limit changes nothing and is not written down.
    free = _group(admin_client, home, "Без ліміту")
    assert _add(admin_client, free, third, over_limit=True).status_code == 200
    db.expire_all()
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "group_over_limit")).all()) == 1


def test_a_long_note_from_the_page_adds_nobody(admin_client: TestClient) -> None:
    home, gid, _m = _full_group(admin_client)
    a = athlete(admin_client, "Анна", home)
    token = page_csrf(admin_client, f"/schedule/groups/{gid}")
    r = admin_client.post(
        f"/schedule/groups/{gid}/waitlist",
        data={"csrf_token": token, "athlete_id": [a], "waitlist_note": "x" * 501},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"].endswith("#waitlist")
    assert _queue(admin_client, gid) == []
    # A cabinet of somebody who waits nowhere says nothing about queues.
    assert "data-waitlist" not in admin_client.get(f"/athletes/{a}").text


# ---- after the independent review -----------------------------------------------------


def test_the_limit_is_not_taken_off_from_the_page_while_people_wait(
    admin_client: TestClient,
) -> None:
    home, gid, members = _full_group(admin_client)
    a = athlete(admin_client, "Анна", home)
    _wait(admin_client, gid, a)
    token = page_csrf(admin_client, f"/schedule/groups/{gid}/edit")
    r = admin_client.post(
        f"/schedule/groups/{gid}/edit",
        data={
            "csrf_token": token,
            "name": "Діти 7–10",
            "member_club_id": home,
            "coach_user_id": _me(admin_client),
            "capacity": "",
            "is_active": "1",
        },
    )
    assert r.status_code == 422 and "спершу приберіть їх із черги" in r.text
    assert _get(admin_client, gid)["capacity"] == 2
    assert set(_members(admin_client, gid)) == set(members) and _queue(admin_client, gid) == [a]


def test_a_place_freed_unnoticed_goes_to_the_queue_first(
    admin_client: TestClient, db: Session, listen: Listen
) -> None:
    """The reaction to an athlete who left the club did not run (it failed, or the
    application stopped): the free place still goes to the queue, never past it."""
    home, gid, members = _full_group(admin_client)
    a, b, c = (athlete(admin_client, name, home) for name in ("Анна", "Борис", "Віра"))
    _wait(admin_client, gid, a, b)
    gone = db.get(Athlete, members[0])
    assert gone is not None
    gone.status = "left"  # straight in the database: no event, nobody moves in
    db.commit()
    assert _get(admin_client, gid)["places_free"] == 1 and _queue(admin_client, gid) == [a, b]
    promoted = listen(WaitlistPromoted)

    # Adding somebody else is refused: the place belongs to the first of the queue, who
    # has moved in, and stays in although the refused change was rolled back.
    r = _add(admin_client, gid, c)
    assert r.status_code == 422 and r.json()["errors"] == {"athlete_ids": "groups.error.full"}
    assert _get(admin_client, gid)["places_free"] == 0 and a in _members(admin_client, gid)
    # Adding the first of the queue by hand: the athlete is in, once.
    assert _add(admin_client, gid, a).status_code == 200
    assert _members(admin_client, gid).get(a) == TODAY.isoformat()
    assert _queue(admin_client, gid) == [b] and [e.athlete_id for e in promoted] == [a]
    # The one who came after waits; the queue is not refused with "there are places".
    gone2 = db.get(Athlete, members[1])
    assert gone2 is not None
    gone2.status = "left"
    db.commit()
    _wait(admin_client, gid, c)
    assert _queue(admin_client, gid) == [c] and b in _members(admin_client, gid)


def test_a_group_that_does_not_train_moves_nobody_in(
    admin_client: TestClient, listen: Listen
) -> None:
    home, gid, members = _full_group(admin_client)
    a, b = athlete(admin_client, "Анна", home), athlete(admin_client, "Борис", home)
    _wait(admin_client, gid, a)
    assert admin_client.patch(f"{API}/{gid}", json={"is_active": False}).status_code == 200
    promoted = listen(WaitlistPromoted)

    # A place frees up, the limit is raised: the queue waits while the group does not train.
    r = admin_client.delete(f"{API}/{gid}/members/{members[0]}")
    assert r.status_code in (200, 204), r.text
    assert admin_client.patch(f"{API}/{gid}", json={"capacity": 3}).status_code == 200
    assert a not in _members(admin_client, gid) and _queue(admin_client, gid) == [a]
    assert promoted == []
    # Nobody is put in the queue of such a group.
    got = _wait(admin_client, gid, b, expect=422)
    assert got["errors"] == {"athlete_ids": "groups.error.waitlist_inactive"}
    page = admin_client.get(f"/schedule/groups/{gid}").text
    assert "data-add-to-waitlist" not in page

    # The group trains again: those who wait move in at once.
    assert admin_client.patch(f"{API}/{gid}", json={"is_active": True}).status_code == 200
    assert _members(admin_client, gid).get(a) == TODAY.isoformat()
    assert _queue(admin_client, gid) == [] and [e.athlete_id for e in promoted] == [a]


def test_a_refusal_from_the_page_agrees_with_the_counter(
    admin_client: TestClient, db: Session, listen: Listen
) -> None:
    """A place freed up unnoticed, and the page asks to add somebody past the queue: the
    refusal says «Немає місць», and the group really has no free place afterwards."""
    home, gid, members = _full_group(admin_client)
    a, c = athlete(admin_client, "Анна", home), athlete(admin_client, "Віра", home)
    _wait(admin_client, gid, a)
    gone = db.get(Athlete, members[0])
    assert gone is not None
    gone.status = "left"  # straight in the database: no event, nobody moves in
    db.commit()
    assert _get(admin_client, gid)["places_free"] == 1
    promoted = listen(WaitlistPromoted)

    token = page_csrf(admin_client, f"/schedule/groups/{gid}")
    page = admin_client.post(
        f"/schedule/groups/{gid}/members", data={"csrf_token": token, "athlete_id": [c]}
    )
    assert page.status_code == 422 and "data-add-to-waitlist" in page.text
    group = _get(admin_client, gid)
    assert group["places_free"] == 0 and group["places_taken"] == 2
    assert _members(admin_client, gid).get(a) == TODAY.isoformat()
    assert c not in _members(admin_client, gid) and _queue(admin_client, gid) == []
    assert [e.athlete_id for e in promoted] == [a]
