"""Actions over many athletes at once: the confirmation, all or nothing, the journal, the
request of a coach as one package, places and queues of groups, who may do what."""

from __future__ import annotations

import html
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.models import AuditLog, ChangeRequest
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import AthleteService
from app.modules.groups.models import TrainingGroupMember
from tests.api.conftest_b import athlete, club, disable_module, set_level
from tests.api.test_group_waitlist import _add, _group, _members, _queue, _wait
from tests.conftest import Seed, page_csrf

BULK = "/api/v1/athletes/bulk"


def _preview(
    client: TestClient, action: str, ids: list[str] | None, expect: int = 200, **params: Any
) -> dict[str, Any]:
    r = client.post(f"{BULK}/{action}/preview", json={"params": params, "athlete_ids": ids})
    assert r.status_code == expect, r.text
    return dict(r.json())


def _execute(
    client: TestClient, action: str, ids: list[str] | None, mark: str, **params: Any
) -> Any:
    return client.post(
        f"{BULK}/{action}", json={"params": params, "athlete_ids": ids, "fingerprint": mark}
    )


def _do(
    client: TestClient, action: str, ids: list[str], expect: int = 200, **params: Any
) -> dict[str, Any]:
    """What a person does: look at the confirmation, then confirm it."""
    mark = _preview(client, action, ids, **params)["fingerprint"]
    r = _execute(client, action, ids, mark, **params)
    assert r.status_code == expect, r.text
    return dict(r.json())


def _team(client: TestClient, member_club: str, n: int) -> list[str]:
    return [athlete(client, f"Пакетний{i:02}", member_club) for i in range(n)]


def _entries(db: Session, action: str, entity: str) -> list[AuditLog]:
    db.expire_all()
    return list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.action == action, AuditLog.entity_type == entity)
            .order_by(AuditLog.created_at, AuditLog.id)
        )
    )


def _with(entries: list[AuditLog], column: str) -> list[AuditLog]:
    return [e for e in entries if column in (e.changes or {})]


def _statuses(db: Session, ids: list[str]) -> set[str]:
    db.expire_all()
    return set(db.scalars(select(Athlete.status).where(Athlete.id.in_(ids))))


# ---- acceptance ----------------------------------------------------------------------------


def test_group_of_twenty_is_one_package_and_twenty_entries(
    admin_client: TestClient, db: Session
) -> None:
    home = club(admin_client, "Пакет")
    old = _group(admin_client, home, "Молодша")
    new = _group(admin_client, home, "Старша")
    ids = _team(admin_client, home, 20)
    assert _add(admin_client, old, *ids).status_code in (200, 201)
    memberships = len(_entries(db, "create", "training_group_member"))

    seen = _preview(admin_client, "group", ids, group_id=new)
    assert seen["count"] == 20 and seen["target"] == "Старша" and seen["skipped"] == []
    assert {(c["before"], c["after"]) for c in seen["changes"]} == {("Молодша", "Старша")}
    done = _do(admin_client, "group", ids, group_id=new)
    assert done["changed"] == 20 and done["status"] == "done"

    assert set(_members(admin_client, new)) == set(ids)
    assert _members(admin_client, old) == {}
    packages = _entries(db, "bulk_update", "athlete_batch")
    assert [p.entity_id for p in packages] == [done["batch_id"]]
    assert packages[0].changes["batch_count"] == [None, 20]
    assert packages[0].changes["athletes"] == [None, ids]
    each = _with(_entries(db, "update", "athlete"), "groups")
    assert sorted(e.entity_id or "" for e in each) == sorted(ids)
    assert all(e.changes["groups"] == [["Молодша"], ["Старша"]] for e in each)
    assert all(e.summary == f"batch:athlete_batch:{done['batch_id']}" for e in each)
    # Not a second time, one per membership.
    assert len(_entries(db, "create", "training_group_member")) == memberships
    assert _entries(db, "update", "training_group_member") == []


def test_journal_shows_the_package_and_its_athletes_in_words(admin_client: TestClient) -> None:
    home = club(admin_client, "Журнал")
    ids = _team(admin_client, home, 2)
    done = _do(admin_client, "status", ids, status="paused")
    page = html.unescape(
        admin_client.get(
            f"/admin/audit?entity_type=athlete_batch&entity_id={done['batch_id']}"
        ).text
    )
    assert "Змінити статус: На паузі" in page
    assert "2 спортсмени" in page and "athletes.bulk" not in page and "batch_" not in page
    own = html.unescape(
        admin_client.get(f"/admin/audit?entity_type=athlete&entity_id={ids[0]}").text
    )
    assert f"entity_id={done['batch_id']}" in own and "дія над кількома" in own


def test_a_coach_proposes_one_package_and_the_approval_does_all_of_it(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Тренерський", [seed.coach.id])
    target = _group(admin_client, home, "Ціль")
    ids = _team(admin_client, home, 5)
    set_level(admin_client, seed, "training.group", "propose")
    set_level(admin_client, seed, "athlete.core", "read")

    assert _preview(coach_client, "group", ids, group_id=target)["decision"] == "propose"
    sent = _do(coach_client, "group", ids, 202, group_id=target)
    assert sent["status"] == "pending" and sent["changed"] == 5
    assert db.scalar(select(func.count(ChangeRequest.id))) == 1
    assert _members(admin_client, target) == {}
    # The coach cannot decide it.
    r = coach_client.post(f"/api/v1/changes/{sent['change_id']}/approve", json={})
    assert r.status_code in (403, 404)

    page = html.unescape(admin_client.get(f"/changes/{sent['change_id']}").text)
    assert "Змінити групу: Ціль" in page and page.count("Пакетний0") >= 5
    r = admin_client.post(f"/api/v1/changes/{sent['change_id']}/approve", json={})
    assert r.status_code == 200, r.text
    assert set(_members(admin_client, target)) == set(ids)
    each = _with(_entries(db, "update", "athlete"), "groups")
    assert len(each) == 5
    assert {e.summary for e in each} == {f"batch:athlete_batch:{sent['change_id']}"}
    assert _entries(db, "bulk_update", "athlete_batch") == []  # the approval is that entry
    page = html.unescape(admin_client.get("/admin/audit?entity_type=athlete_batch").text)
    assert page.count("Змінити групу: Ціль (5 спортсменів)") >= 2  # proposed, approved


def test_a_rejected_package_changes_nobody(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Відмова", [seed.coach.id])
    ids = _team(admin_client, home, 3)
    set_level(admin_client, seed, "athlete.core", "propose")
    sent = _do(coach_client, "status", ids, 202, status="left")
    address = f"/changes/{sent['change_id']}"
    assert html.unescape(admin_client.get(address).text).count('<th scope="col">') == 4
    r = admin_client.post(f"/api/v1/changes/{sent['change_id']}/reject", json={"note": "Ні"})
    assert r.status_code == 200, r.text
    # Decided: nothing "now" to compare with, so one column of what was, not two.
    page = html.unescape(admin_client.get(address).text)
    assert page.count('<th scope="col">Було</th>') == 1
    assert page.count('<th scope="col">') == 3
    assert _statuses(db, ids) == {"active"}


# ---- all or nothing -------------------------------------------------------------------------


def test_an_error_in_the_middle_undoes_everything(
    admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = club(admin_client, "Атомарний")
    ids = _team(admin_client, home, 4)
    mark = _preview(admin_client, "status", ids, status="left")["fingerprint"]
    real, calls = AthleteService.update_from, []

    def failing(self: AthleteService, a: Athlete, values: Any) -> Any:
        calls.append(a.id)
        if len(calls) == 3:
            raise RuntimeError("the disk is full")
        return real(self, a, values)

    monkeypatch.setattr(AthleteService, "update_from", failing)
    with pytest.raises(RuntimeError):
        _execute(admin_client, "status", ids, mark, status="left")
    assert len(calls) == 3
    assert _statuses(db, ids) == {"active"}
    assert _entries(db, "bulk_update", "athlete_batch") == []
    assert _with(_entries(db, "update", "athlete"), "status") == []


def test_what_changed_since_the_confirmation_stops_the_action(
    admin_client: TestClient, db: Session
) -> None:
    home = club(admin_client, "Застарілий")
    ids = _team(admin_client, home, 3)
    mark = _preview(admin_client, "status", ids, status="left")["fingerprint"]
    r = admin_client.patch(f"/api/v1/athletes/{ids[0]}", json={"status": "paused"})
    assert r.status_code == 200, r.text
    r = _execute(admin_client, "status", ids, mark, status="left")
    assert r.status_code == 409 and r.json()["detail"] == "state_changed"
    assert _statuses(db, ids) == {"active", "paused"}
    # The mark of one action is not good for another one.
    fresh = _preview(admin_client, "status", ids, status="left")["fingerprint"]
    assert _execute(admin_client, "status", ids, fresh, status="paused").status_code == 409
    assert _execute(admin_client, "status", ids, fresh, status="left").status_code == 200
    assert _statuses(db, ids) == {"left"}


def test_a_package_with_a_deleted_athlete_is_refused_whole_and_waits(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Зниклий", [seed.coach.id])
    ids = _team(admin_client, home, 3)
    set_level(admin_client, seed, "athlete.core", "propose")
    sent = _do(coach_client, "status", ids, 202, status="paused")
    assert admin_client.delete(f"/api/v1/athletes/{ids[1]}").status_code in (200, 204)

    page = html.unescape(admin_client.get(f"/changes/{sent['change_id']}").text)
    assert page.count("data-change-problem") == 1 and "Спортсмена видалено" in page
    r = admin_client.post(f"/api/v1/changes/{sent['change_id']}/approve", json={})
    assert r.status_code == 422, r.text
    token = page_csrf(admin_client, "/athletes")
    r = admin_client.post(
        f"/changes/{sent['change_id']}/approve", data={"csrf_token": token}, follow_redirects=True
    )
    assert "Когось зі спортсменів видалено" in html.unescape(r.text)
    assert _statuses(db, ids) == {"active"}
    assert admin_client.get(f"/api/v1/changes/{sent['change_id']}").json()["status"] == "pending"


def test_a_message_to_the_chosen(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    """«Написати» opens a new broadcast with the chosen athletes, only those in reach."""
    home, other = club(admin_client, "Листи", [seed.coach.id]), club(admin_client, "Чужі листи")
    ids = _team(admin_client, home, 3)
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "broadcast", "read")
    assert "/broadcasts/selected" not in coach_client.get("/athletes").text
    token = {"csrf_token": page_csrf(coach_client, "/athletes")}
    assert coach_client.post("/broadcasts/selected", data=token).status_code == 403

    set_level(admin_client, seed, "broadcast", "write")
    r = coach_client.post("/broadcasts/selected", data=token)  # nobody is chosen
    assert r.url.path == "/athletes" and "Спортсменів не вибрано" in html.unescape(r.text)
    _pick(coach_client, ids[:2])
    assert 'action="/broadcasts/selected"' in coach_client.get("/athletes").text
    # Out of reach since: not in the message.
    moved = admin_client.patch(f"/api/v1/athletes/{ids[1]}", json={"member_club": other})
    assert moved.status_code == 200, moved.text
    r = coach_client.post("/broadcasts/selected", data=token, follow_redirects=False)
    assert r.status_code == 303 and not any(i in r.headers["location"] for i in ids)
    page = coach_client.get(r.headers["location"]).text
    assert [f'value="{i}" checked' in page for i in ids] == [True, False, False]
    # The choice stays for the next action.
    assert coach_client.get("/api/v1/athletes/selection").json()["count"] == 1

    disable_module(admin_client, "broadcast")
    assert "/broadcasts/selected" not in admin_client.get("/athletes").text
    assert coach_client.post("/broadcasts/selected", data=token).status_code == 404


def test_a_message_leaves_out_whoever_left_and_says_so(
    admin_client: TestClient, db: Session
) -> None:
    ids = _team(admin_client, club(admin_client, "Вибулі"), 2)
    token = {"csrf_token": _pick(admin_client, ids)}
    admin_client.patch(f"/api/v1/athletes/{ids[0]}", json={"status": "left"})
    assert _statuses(db, [ids[0]]) == {"left"}
    r = admin_client.post("/broadcasts/selected", data=token)
    assert r.url.path.endswith("/edit") and "до одержувачів не додано" in html.unescape(r.text)
    assert [f'value="{i}" checked' in r.text for i in ids] == [False, True]
    drafts = admin_client.get("/api/v1/broadcasts").json()["total"]
    admin_client.patch(f"/api/v1/athletes/{ids[1]}", json={"status": "left"})
    r = admin_client.post("/broadcasts/selected", data=token)
    assert r.url.path == "/athletes" and "вибули з клубу" in html.unescape(r.text)
    assert admin_client.get("/api/v1/broadcasts").json()["total"] == drafts


def test_the_help_has_no_dead_links_when_functions_are_off(admin_client: TestClient) -> None:
    for module in ("broadcast", "tags"):
        disable_module(admin_client, module)
    page = admin_client.get("/help/athletes-bulk").text
    article = page[page.index("<article") : page.index("</article>")]
    links = set(re.findall(r'href="(/help/[\w-]+)', article))
    assert links  # the walk sees the links of the text
    for link in links:
        assert admin_client.get(link).status_code == 200, link


def test_the_help_about_bulk_actions_opens_the_list(admin_client: TestClient) -> None:
    assert 'href="/athletes/bulk"' in admin_client.get("/help/athletes-bulk").text
    r = admin_client.get("/athletes/bulk")
    assert r.status_code == 200 and r.url.path == "/athletes"


def test_a_request_decided_in_another_tab_says_so(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Дві вкладки", [seed.coach.id])
    ids = _team(admin_client, home, 2)
    set_level(admin_client, seed, "athlete.core", "propose")
    sent = _do(coach_client, "status", ids, 202, status="paused")
    address = f"/changes/{sent['change_id']}"
    assert admin_client.post(f"/api/v1{address}/reject", json={}).status_code == 200
    data = {"csrf_token": page_csrf(admin_client, "/athletes")}
    for decision in ("approve", "reject"):
        r = admin_client.post(f"{address}/{decision}", data=data, follow_redirects=True)
        assert r.status_code == 200 and r.url.path == address
        assert "вже ухвалено або його скасовано" in html.unescape(r.text)
        assert admin_client.post(f"/api/v1{address}/{decision}", json={}).status_code == 404
    data = {"csrf_token": page_csrf(coach_client, "/athletes")}
    r = coach_client.post(f"{address}/withdraw", data=data, follow_redirects=True)
    assert "вже ухвалено або його скасовано" in html.unescape(r.text)
    assert _statuses(db, ids) == {"active"}


def test_a_package_that_somebody_did_in_part_is_still_applied(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Частковий", [seed.coach.id])
    ids = _team(admin_client, home, 3)
    set_level(admin_client, seed, "athlete.core", "propose")
    sent = _do(coach_client, "status", ids, 202, status="paused")
    admin_client.patch(f"/api/v1/athletes/{ids[0]}", json={"status": "paused"})
    r = admin_client.post(f"/api/v1/changes/{sent['change_id']}/approve", json={})
    assert r.status_code == 200, r.text
    assert _statuses(db, ids) == {"paused"}


def test_a_package_for_a_group_that_filled_up_is_refused_whole(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Повний", [seed.coach.id])
    target = _group(admin_client, home, "Двоє", capacity=2)
    a, b, other = _team(admin_client, home, 3)
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "training.group", "propose")
    sent = _do(coach_client, "group", [a, b], 202, group_id=target)
    assert _add(admin_client, target, other).status_code in (200, 201)
    r = admin_client.post(f"/api/v1/changes/{sent['change_id']}/approve", json={})
    assert r.status_code == 422, r.text
    assert set(_members(admin_client, target)) == {other}


# ---- groups: places and queues -----------------------------------------------------------


def test_who_does_not_fit_is_left_alone_or_waits(admin_client: TestClient) -> None:
    home = club(admin_client, "Місця")
    old = _group(admin_client, home, "Стара")
    new = _group(admin_client, home, "Мала", capacity=2)
    ids = _team(admin_client, home, 4)
    _add(admin_client, old, *ids)
    seen = _preview(admin_client, "group", ids, group_id=new)
    assert seen["count"] == 2
    assert {s["reason"] for s in seen["skipped"]} == {"groups.bulk.skip.no_place"}
    _do(admin_client, "group", ids, group_id=new, overflow="queue")
    assert set(_members(admin_client, new)) == set(ids[:2])
    # Whoever waits keeps the group he has.
    assert set(_members(admin_client, old)) == set(ids[2:])
    assert _queue(admin_client, new) == ids[2:]


def test_a_freed_place_goes_to_the_queue_of_the_old_group(admin_client: TestClient) -> None:
    home = club(admin_client, "Черга")
    old = _group(admin_client, home, "Повна", capacity=2)
    new = _group(admin_client, home, "Нова")
    a, b, c, d = _team(admin_client, home, 4)
    _add(admin_client, old, a, b)
    _wait(admin_client, old, c, d)
    _do(admin_client, "group", [a, b], group_id=new)
    assert set(_members(admin_client, old)) == {c, d}
    assert _queue(admin_client, old) == []


def test_whoever_moves_leaves_the_other_queues_too(admin_client: TestClient, db: Session) -> None:
    """The place freed by one of the chosen does not bring another of them back."""
    home = club(admin_client, "Дві черги")
    kids = _group(admin_client, home, "Діти", capacity=1)
    beginners = _group(admin_client, home, "Початківці")
    teens = _group(admin_client, home, "Підлітки")
    member, waiting, next_one = _team(admin_client, home, 3)
    _add(admin_client, kids, member)
    _add(admin_client, beginners, waiting)
    _wait(admin_client, kids, waiting, next_one)
    seen = _preview(admin_client, "group", [member, waiting], group_id=teens)
    shown = {c["athlete_id"]: (c["before"], c["after"]) for c in seen["changes"]}
    assert shown[waiting] == ("Початківці; у черзі: Діти", "Підлітки")
    _do(admin_client, "group", [member, waiting], group_id=teens)
    assert set(_members(admin_client, teens)) == {member, waiting}
    assert set(_members(admin_client, kids)) == {next_one}
    assert _queue(admin_client, kids) == []
    entry = next(
        e for e in _with(_entries(db, "update", "athlete"), "groups") if e.entity_id == waiting
    )
    assert entry.changes["group_queue"] == [["Діти"], []]


def test_the_journal_keeps_what_happens_to_people_outside_the_package(
    admin_client: TestClient, db: Session
) -> None:
    """Somebody who left the club holds a place unnoticed; the action ends it."""
    home = club(admin_client, "Журнал інших")
    target = _group(admin_client, home, "Обмежена", capacity=2)
    gone, chosen = _team(admin_client, home, 2)
    _add(admin_client, target, gone)
    # Past the service, as when the reaction to the change failed.
    db.execute(update(Athlete).where(Athlete.id == gone).values(status="left"))
    db.commit()
    _do(admin_client, "group", [chosen], group_id=target)
    ended = [
        e for e in _entries(db, "update", "training_group_member") if "left_on" in (e.changes or {})
    ]
    assert len(ended) == 1


def test_a_place_taken_since_the_confirmation_stops_the_action(admin_client: TestClient) -> None:
    home = club(admin_client, "Зайняте місце")
    target = _group(admin_client, home, "Тісна", capacity=1)
    a, other = _team(admin_client, home, 2)
    mark = _preview(admin_client, "group", [a], group_id=target)["fingerprint"]
    _add(admin_client, target, other)
    assert _execute(admin_client, "group", [a], mark, group_id=target).status_code == 409
    assert set(_members(admin_client, target)) == {other}


def test_add_keeps_the_other_groups_and_skips_who_cannot_join(admin_client: TestClient) -> None:
    home = club(admin_client, "Додавання")
    other = club(admin_client, "Інший")
    one = _group(admin_client, home, "Перша")
    two = _group(admin_client, home, "Друга")
    a, b, paused = _team(admin_client, home, 3)
    foreign = athlete(admin_client, "Сторонній", other)
    _add(admin_client, one, a)
    _add(admin_client, two, b)
    admin_client.patch(f"/api/v1/athletes/{paused}", json={"status": "paused"})
    ids = [a, b, paused, foreign]
    seen = _preview(admin_client, "group", ids, group_id=two, mode="add")
    assert [c["athlete_id"] for c in seen["changes"]] == [a]
    assert {s["athlete_id"]: s["reason"] for s in seen["skipped"]} == {
        b: "groups.bulk.skip.already",
        paused: "groups.bulk.skip.not_active",
        foreign: "groups.bulk.skip.club",
    }
    _do(admin_client, "group", ids, group_id=two, mode="add")
    assert set(_members(admin_client, one)) == {a}
    assert set(_members(admin_client, two)) == {a, b}


def test_a_day_of_leaving_and_coming_back_leaves_one_membership(
    admin_client: TestClient, db: Session
) -> None:
    home = club(admin_client, "Туди й назад")
    one = _group(admin_client, home, "Одна")
    two = _group(admin_client, home, "Дві")
    (a,) = _team(admin_client, home, 1)
    for gid in (one, two, one):
        _do(admin_client, "group", [a], group_id=gid)
    db.expire_all()
    current = db.scalars(
        select(TrainingGroupMember.group_id).where(
            TrainingGroupMember.athlete_id == a,
            TrainingGroupMember.left_on.is_(None),
            TrainingGroupMember.deleted_at.is_(None),
        )
    ).all()
    assert current == [one]


# ---- who may -----------------------------------------------------------------------------


def test_a_coach_sees_only_the_actions_of_their_level(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    home = club(admin_client, "Рівні", [seed.coach.id])
    target = _group(admin_client, home, "Рівнева")
    ids = _team(admin_client, home, 2)
    for resource in ("athlete.core", "training.group", "athlete.tag"):
        set_level(admin_client, seed, resource, "read")
    assert coach_client.get(BULK).json() == []
    assert _preview(coach_client, "status", ids, 403, status="left")
    assert _execute(coach_client, "status", ids, "x", status="left").status_code == 403
    assert _execute(coach_client, "group", ids, "x", group_id=target).status_code == 403
    assert coach_client.get("/athletes/bulk/status").status_code == 403
    assert "data-select-athlete" not in coach_client.get("/athletes").text

    set_level(admin_client, seed, "training.group", "write")
    set_level(admin_client, seed, "athlete.core", "propose")
    assert {a["key"]: a["decision"] for a in coach_client.get(BULK).json()} == {
        "group": "allow",
        "status": "propose",
    }
    assert "data-select-athlete" in coach_client.get("/athletes").text
    # A module that is switched off takes its action away.
    disable_module(admin_client, "groups")
    assert [a["key"] for a in coach_client.get(BULK).json()] == ["status"]
    assert _preview(coach_client, "group", ids, 404, group_id=target)
    assert _statuses(db, ids) == {"active"}


def test_athletes_out_of_reach_are_counted_not_named_nor_changed(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    mine = club(admin_client, "Свій", [seed.coach.id])
    foreign = club(admin_client, "Далекий")
    own = athlete(admin_client, "Свій", mine)
    secret = athlete(admin_client, "Таємничий", foreign)
    hidden_group = _group(admin_client, foreign, "Закрита")
    set_level(admin_client, seed, "athlete.core", "write")
    set_level(admin_client, seed, "training.group", "write")
    seen = _preview(coach_client, "status", [own, secret], status="left")
    assert seen["count"] == 1 and seen["unavailable"] == 1 and "Таємничий" not in str(seen)
    _do(coach_client, "status", [own, secret], status="left")
    assert _statuses(db, [secret]) == {"active"} and _statuses(db, [own]) == {"left"}
    # Only strangers: nothing to do; and their group cannot be a target.
    assert _preview(coach_client, "status", [secret], 422, status="left")
    assert _preview(coach_client, "group", [own], 422, group_id=hidden_group)


def test_bad_input(admin_client: TestClient) -> None:
    home = club(admin_client, "Помилки")
    ids = _team(admin_client, home, 1)
    assert "status" in _preview(admin_client, "status", ids, 422, status="deleted")["errors"]
    assert "group_id" in _preview(admin_client, "group", ids, 422)["errors"]
    assert _preview(admin_client, "delete", ids, 404)
    assert _preview(admin_client, "status", [], 422, status="left")
    assert _preview(admin_client, "status", ["x"] * 501, 422, status="left")
    # Nothing to change is an answer of the confirmation, not an action.
    seen = _preview(admin_client, "status", ids, status="active")
    assert seen["count"] == 0
    r = _execute(admin_client, "status", ids, seen["fingerprint"], status="active")
    assert r.status_code == 422


# ---- the pages ---------------------------------------------------------------------------


def _pick(client: TestClient, ids: list[str]) -> str:
    token = page_csrf(client, "/athletes")
    r = client.post("/athletes/csv/select", data={"csrf_token": token, "a": ids, "on": "1"})
    assert r.status_code == 200, r.text
    return token


def test_back_from_the_confirmation_keeps_the_choices(admin_client: TestClient) -> None:
    home = club(admin_client, "Назад")
    gid = _group(admin_client, home, "Обрана")
    token = _pick(admin_client, _team(admin_client, home, 1))
    r = admin_client.post(
        "/athletes/bulk/group/preview",
        data={"csrf_token": token, "group_id": gid, "mode": "add", "overflow": "queue"},
    )
    back = re.search(r'href="(/athletes/bulk/group\?[^"]+)"', r.text)
    assert back
    form = admin_client.get(html.unescape(back[1])).text
    assert f'<option value="{gid}" selected>' in form
    assert re.search(r'value="add" checked', form) and re.search(r'value="queue" checked', form)


def _hidden(page: str, name: str) -> str:
    found = re.search(rf'name="{name}" value="([^"]*)"', page)
    assert found, name
    return found[1]


def test_the_pages_confirm_and_then_do(admin_client: TestClient, db: Session) -> None:
    home = club(admin_client, "Сторінки")
    ids = _team(admin_client, home, 3)
    admin_client.patch(f"/api/v1/athletes/{ids[2]}", json={"status": "left"})
    assert "Спортсменів не вибрано" in admin_client.get("/athletes/bulk/status").text
    token = _pick(admin_client, ids)
    bar = admin_client.get("/athletes").text
    assert "Вибрано: 3" in bar and "/athletes/bulk/group" in bar and "/athletes/bulk/tag" in bar
    assert "/athletes/bulk/delete" not in bar  # no bulk deletion

    r = admin_client.post("/athletes/bulk/status/preview", data={"csrf_token": token})
    assert r.status_code == 422 and "Оберіть статус" in r.text
    r = admin_client.post(
        "/athletes/bulk/status/preview", data={"csrf_token": token, "status": "left"}
    )
    page = html.unescape(r.text)
    assert "Буде змінено: 2 спортсмени." in page and "Буде пропущено: 1 спортсмен." in page
    assert "Уже мають цей статус" in page and _statuses(db, ids) == {"active", "left"}
    body = {"csrf_token": token, "status": "left", "fingerprint": _hidden(page, "fingerprint")}

    # Somebody changes one of them while the page is open.
    admin_client.patch(f"/api/v1/athletes/{ids[0]}", json={"status": "paused"})
    r = admin_client.post("/athletes/bulk/status", data=body, follow_redirects=False)
    assert r.status_code == 409 and "Нічого не змінено" in r.text
    assert _statuses(db, ids) == {"active", "paused", "left"}
    body["fingerprint"] = _hidden(r.text, "fingerprint")
    r = admin_client.post("/athletes/bulk/status", data=body, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/athletes"
    assert _statuses(db, ids) == {"left"}
    # The selection stays for the next action, until it is cleared.
    assert "Вибрано: 3" in admin_client.get("/athletes").text
    r = admin_client.post(
        "/athletes/csv/clear", data={"csrf_token": token, "next": "list"}, follow_redirects=False
    )
    assert r.headers["location"] == "/athletes"
    assert "data-bulk-bar" not in admin_client.get("/athletes").text


def test_a_coach_without_export_selects_for_the_actions_only(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    home = club(admin_client, "Без експорту", [seed.coach.id])
    ids = _team(admin_client, home, 2)
    set_level(admin_client, seed, "athlete.core", "propose")
    _pick(coach_client, ids)
    page = coach_client.get("/athletes").text
    assert "Вибрано: 2" in page and 'data-bulk-action="status"' in page
    assert 'data-bulk-action="export"' not in page and 'id="csv-selection-link"' not in page
    assert coach_client.get("/athletes/csv").status_code == 403
    assert coach_client.get("/api/v1/athletes/selection/columns").status_code == 403
    token = page_csrf(coach_client, "/athletes")
    r = coach_client.post(
        "/athletes/bulk/status/preview", data={"csrf_token": token, "status": "paused"}
    )
    assert "Надіслати на схвалення (2)" in r.text
