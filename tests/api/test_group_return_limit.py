"""A group with a limit never goes over it when somebody comes back: every way back into
a group (restored from «Видалені», by the athlete's API or the trash; «Вибув» and back;
another member club and back; added again) keeps the number of places. A membership
that was not ended when the athlete left (the reaction failed, the row was changed in
the database) ends on the return, and the athlete waits at the end of the queue."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog
from app.modules.athletes.models import Athlete
from app.modules.groups.models import TrainingGroupMember, WaitlistEntry
from app.modules.groups.waitlist import ReturnQueued
from tests.api.conftest_b import athlete, club
from tests.api.test_group_waitlist import (
    API,
    TODAY,
    Listen,
    _add,
    _get,
    _group,
    _members,
    _queue,
    _wait,
    listen,  # noqa: F401  (the fixture)
)

RETURN = "waitlist_return_queued"


def _left_unnoticed(db: Session, athlete_id: str, **values: object) -> None:
    """The athlete's row changes straight in the database: no event, the membership in
    the group is not ended (as when the reaction to the change failed)."""
    row = db.get(Athlete, athlete_id)
    assert row is not None
    for name, value in values.items():
        setattr(row, name, value)
    db.commit()


def _lowered_full(admin: TestClient, db: Session, **gone: object) -> tuple[str, str, list[str]]:
    """A group of three, one of whom leaves unnoticed; the limit is then lowered to the
    two who stay. The one who left still has the membership row."""
    home = club(admin, "Північ")
    gid = _group(admin, home, capacity=3)
    members = [athlete(admin, f"Учасник{i}", home) for i in range(3)]
    assert _add(admin, gid, *members).status_code == 200
    _left_unnoticed(db, members[0], **gone)
    assert admin.patch(f"{API}/{gid}", json={"capacity": 2}).status_code == 200
    got = _get(admin, gid)
    assert (got["places_taken"], got["capacity"]) == (2, 2)
    return home, gid, members


def _member_row(db: Session, gid: str, athlete_id: str) -> TrainingGroupMember:
    db.expire_all()
    return db.scalars(
        select(TrainingGroupMember).where(
            TrainingGroupMember.group_id == gid, TrainingGroupMember.athlete_id == athlete_id
        )
    ).one()


def _assert_queued(admin: TestClient, db: Session, gid: str, who: str, waits: list[str]) -> None:
    got = _get(admin, gid)
    assert (got["places_taken"], got["capacity"]) == (2, 2)
    assert who not in _members(admin, gid)
    assert _queue(admin, gid) == [*waits, who]
    row = _member_row(db, gid, who)
    assert row.left_on == TODAY and row.deleted_at is None
    entries = db.scalars(select(AuditLog).where(AuditLog.action == RETURN)).all()
    assert len(entries) == 1 and entries[0].entity_id == row.id
    changes = entries[0].changes or {}
    assert changes["automatic"] == [None, True]
    assert changes["promoted_athlete_id"] == [None, who]
    assert changes["queue_position"] == [None, len(waits) + 1]


def test_back_from_left_to_a_full_group_waits_at_the_end(
    admin_client: TestClient,
    db: Session,
    listen: Listen,  # noqa: F811
) -> None:
    home, gid, members = _lowered_full(admin_client, db, status="left")
    a = athlete(admin_client, "Анна", home)
    _wait(admin_client, gid, a)
    told = listen(ReturnQueued)

    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": "active"})
    assert r.status_code == 200, r.text
    _assert_queued(admin_client, db, gid, members[0], [a])
    assert [(e.group_id, e.athlete_id, e.position) for e in told] == [(gid, members[0], 2)]
    # Saving the card again changes nothing twice.
    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": "active"})
    assert r.status_code == 200
    assert _queue(admin_client, gid) == [a, members[0]] and len(told) == 1


def test_restored_from_the_deleted_to_a_full_group_waits(
    admin_client: TestClient, db: Session
) -> None:
    _home, gid, members = _lowered_full(admin_client, db, deleted_at=datetime.now(UTC))
    assert admin_client.post(f"/api/v1/athletes/{members[0]}/restore").status_code == 200
    _assert_queued(admin_client, db, gid, members[0], [])


def test_restored_from_the_trash_to_a_full_group_waits(
    admin_client: TestClient, db: Session
) -> None:
    _home, gid, members = _lowered_full(admin_client, db, deleted_at=datetime.now(UTC))
    r = admin_client.post(f"/api/v1/admin/trash/athlete/{members[0]}/restore")
    assert r.status_code == 204, r.text
    _assert_queued(admin_client, db, gid, members[0], [])


def test_back_in_the_member_club_of_a_full_group_waits(
    admin_client: TestClient, db: Session
) -> None:
    south = club(admin_client, "Південь")
    home, gid, members = _lowered_full(admin_client, db, member_club_id=south)
    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"member_club": home})
    assert r.status_code == 200, r.text
    _assert_queued(admin_client, db, gid, members[0], [])


def test_coming_back_where_there_is_a_place_keeps_it(admin_client: TestClient, db: Session) -> None:
    """Not over the limit: the athlete keeps the membership, nobody is queued."""
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home, capacity=3)
    members = [athlete(admin_client, f"Учасник{i}", home) for i in range(2)]
    assert _add(admin_client, gid, *members).status_code == 200
    _left_unnoticed(db, members[0], status="left")
    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": "active"})
    assert r.status_code == 200, r.text
    assert set(_members(admin_client, gid)) == set(members) and _queue(admin_client, gid) == []
    assert db.scalars(select(AuditLog).where(AuditLog.action == RETURN)).all() == []


def test_a_place_filled_while_somebody_was_gone_is_not_counted_twice(
    admin_client: TestClient, db: Session
) -> None:
    """The place of an athlete who left unnoticed was given to somebody else by hand:
    the row of the one who left ends then, and coming back takes the group over
    nothing."""
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home, capacity=2)
    members = [athlete(admin_client, f"Учасник{i}", home) for i in range(2)]
    assert _add(admin_client, gid, *members).status_code == 200
    _left_unnoticed(db, members[0], status="left")
    newcomer = athlete(admin_client, "Новенький", home)
    assert _add(admin_client, gid, newcomer).status_code == 200
    assert _member_row(db, gid, members[0]).left_on == TODAY

    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": "active"})
    assert r.status_code == 200, r.text
    got = _get(admin_client, gid)
    assert (got["places_taken"], got["capacity"]) == (2, 2)
    assert set(_members(admin_client, gid)) == {members[1], newcomer}
    # Added again: refused like anybody; may wait.
    r = _add(admin_client, gid, members[0])
    assert r.status_code == 422 and r.json()["errors"] == {"athlete_ids": "groups.error.full"}
    _wait(admin_client, gid, members[0])
    assert _queue(admin_client, gid) == [members[0]]


def test_the_queue_entry_of_a_return_is_one_and_in_order(
    admin_client: TestClient, db: Session
) -> None:
    home, gid, members = _lowered_full(admin_client, db, status="left")
    a, b = athlete(admin_client, "Анна", home), athlete(admin_client, "Борис", home)
    _wait(admin_client, gid, a, b)
    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": "paused"})
    assert r.status_code == 200, r.text  # back on a pause: still holds a place, so waits
    assert _queue(admin_client, gid) == [a, b, members[0]]
    db.expire_all()
    open_rows = db.scalars(
        select(WaitlistEntry).where(
            WaitlistEntry.athlete_id == members[0], WaitlistEntry.ended_on.is_(None)
        )
    ).all()
    assert len(open_rows) == 1 and open_rows[0].position == 3
    # A place frees up: the queue moves in in its order, the one who came back last.
    r = admin_client.delete(f"{API}/{gid}/members/{members[1]}")
    assert r.status_code in (200, 204), r.text
    assert a in _members(admin_client, gid) and _queue(admin_client, gid) == [b, members[0]]


def test_the_journal_names_the_return(admin_client: TestClient, db: Session) -> None:
    _home, _gid, members = _lowered_full(admin_client, db, status="left")
    r = admin_client.patch(f"/api/v1/athletes/{members[0]}", json={"status": "active"})
    assert r.status_code == 200, r.text
    html = admin_client.get("/admin/audit").text
    assert "Повернувся до заповненої групи: у черзі (автоматично)" in html


# ---- a pause is no return --------------------------------------------------------------


def _no_return(admin: TestClient, db: Session, gid: str, members: list[str]) -> None:
    assert set(_members(admin, gid)) == set(members) and _queue(admin, gid) == []
    for who in members:
        assert _member_row(db, gid, who).left_on is None
    assert db.scalars(select(AuditLog).where(AuditLog.action == RETURN)).all() == []


def test_a_pause_in_a_group_with_the_limit_lowered_keeps_the_place(
    admin_client: TestClient, db: Session
) -> None:
    """The limit was lowered below the members on purpose: a member who goes on a pause
    and comes off it never went anywhere and keeps the place."""
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home, capacity=3)
    members = [athlete(admin_client, f"Учасник{i}", home) for i in range(3)]
    assert _add(admin_client, gid, *members).status_code == 200
    assert admin_client.patch(f"{API}/{gid}", json={"capacity": 2}).status_code == 200
    for status in ("paused", "active"):
        r = admin_client.patch(f"/api/v1/athletes/{members[2]}", json={"status": status})
        assert r.status_code == 200, r.text
        _no_return(admin_client, db, gid, members)


def test_a_pause_in_a_group_over_the_limit_by_hand_keeps_the_place(
    admin_client: TestClient, db: Session
) -> None:
    """The administrator added B over the limit: A going on a pause (and back) stays
    in the group, and so does B."""
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home, capacity=1)
    a, b = athlete(admin_client, "Анна", home), athlete(admin_client, "Борис", home)
    assert _add(admin_client, gid, a).status_code == 200
    assert _add(admin_client, gid, b, over_limit=True).status_code == 200
    for status in ("paused", "active"):
        r = admin_client.patch(f"/api/v1/athletes/{a}", json={"status": status})
        assert r.status_code == 200, r.text
        _no_return(admin_client, db, gid, [a, b])


def test_saving_the_card_of_a_member_over_the_limit_keeps_the_place(
    admin_client: TestClient, db: Session
) -> None:
    """The same status and member club sent again (the card saved as it is) is no
    return either."""
    home = club(admin_client, "Північ")
    gid = _group(admin_client, home, capacity=1)
    a, b = athlete(admin_client, "Анна", home), athlete(admin_client, "Борис", home)
    assert _add(admin_client, gid, a).status_code == 200
    assert _add(admin_client, gid, b, over_limit=True).status_code == 200
    r = admin_client.patch(f"/api/v1/athletes/{b}", json={"status": "active", "member_club": home})
    assert r.status_code == 200, r.text
    _no_return(admin_client, db, gid, [a, b])
