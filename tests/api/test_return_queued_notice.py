"""Notifications: an athlete who came back to a full group waits in its queue, and every
administrator of the club is told in the application (``ReturnQueued`` of the groups
module), once per event, following the module switch and the choice of in-app."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.events.bus import bus
from app.core.models import Role
from app.modules.groups.waitlist import ReturnQueued
from app.modules.notifications.models import NotificationPref
from app.modules.notifications.return_notice import KIND
from tests.api.conftest_b import disable_module
from tests.api.test_group_return_limit import _lowered_full
from tests.api.test_notifications import _deliveries
from tests.api.test_notifications_send_checks import _dispatch, _inbox
from tests.conftest import Seed, add_user


def _back(admin: TestClient, db: Session) -> tuple[str, str]:
    """An athlete back from «Вибув» to a full group: queued (the groups module's path)."""
    _home, gid, members = _lowered_full(admin, db, status="left")
    r = admin.patch(f"/api/v1/athletes/{members[0]}", json={"status": "active"})
    assert r.status_code == 200, r.text
    return gid, members[0]


def test_administrators_are_told_in_the_app_once_per_event(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    other = add_user(db, seed.club, "admin2", "Admin2-pass-123", Role.ADMIN)
    db.commit()
    gid, _who = _back(admin_client, db)

    queued = _deliveries(db, kind=KIND)
    assert sorted(d.recipient_user_id or "" for d in queued) == sorted([seed.admin.id, other.id])
    assert {d.channel for d in queued} == {"in_app"}
    assert {d.link for d in queued} == {f"/schedule/groups/{gid}#waitlist"}

    assert _dispatch(db)["sent"] == 2
    (notice,) = _inbox(db, seed.admin.id, KIND)
    assert notice.title == "Повернення до заповненої групи"
    assert "Учасник0" in notice.body and "під номером 1" in notice.body
    assert notice.link == f"/schedule/groups/{gid}#waitlist"
    assert len(_inbox(db, other.id, KIND)) == 1
    # A coach is never told.
    assert _inbox(db, seed.coach.id, KIND) == []
    assert _deliveries(db, recipient_user_id=seed.coach.id) == []


def test_one_event_delivered_twice_gives_one_notice(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    gid, who = _back(admin_client, db)
    assert len(_deliveries(db, kind=KIND)) == 1
    evt = ReturnQueued(club_id=seed.club.id, group_id=gid, athlete_id=who, position=1)
    for _ in range(2):
        bus.publish(db, evt)
        db.commit()
    # The same event delivered twice (a second subscription, a second worker) is told
    # once; another event about the same athlete is told again.
    assert len(_deliveries(db, kind=KIND)) == 2


def test_the_notice_follows_the_choice_of_in_app_and_the_module_switch(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    db.add(NotificationPref(user_id=seed.admin.id, club_id=seed.club.id, channels=["email"]))
    db.commit()
    gid, who = _back(admin_client, db)
    assert _deliveries(db, kind=KIND) == []  # in-app switched off by the administrator

    db.execute(
        update(NotificationPref)
        .where(NotificationPref.user_id == seed.admin.id)
        .values(channels=["in_app"])
    )
    db.commit()
    disable_module(admin_client, "notifications")
    bus.publish(db, ReturnQueued(club_id=seed.club.id, group_id=gid, athlete_id=who, position=1))
    db.commit()
    assert _deliveries(db, kind=KIND) == []  # the module is off for the club


def test_a_notice_waiting_for_an_admin_who_is_one_no_more_is_not_shown(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    from tests.api.test_notifications_send_checks import _demote

    other = add_user(db, seed.club, "admin2", "Admin2-pass-123", Role.ADMIN)
    db.commit()
    _back(admin_client, db)
    _demote(db, other.id, seed.club.id)
    stats = _dispatch(db)
    assert (stats["sent"], stats["cancelled"]) == (1, 1)
    assert _inbox(db, other.id, KIND) == []
