"""The reminder scan catches up the day before today only when the club's calendar
jumped over it (its time zone moved east across midnight) or a short outage took its
send time, never after a pause of exactly one day: a rule switched off, the module off,
the server down."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import options
from app.core.context import Actor
from app.core.models import AuditLog, Role
from app.core.options import ClubOptions
from app.modules.athletes.models import Athlete
from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery, ReminderRule
from tests.api.conftest_b import athlete, disable_module
from tests.conftest import Seed

KYIV = "Europe/Kyiv"  # UTC+2 in December
LOS_ANGELES = "America/Los_Angeles"  # UTC-8 in December
BORN = {"Пʼятнадцятий": 15, "Шістнадцятий": 16, "Сімнадцятий": 17}


def _utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)


def _set_zone(db: Session, seed: Seed, zone: str) -> None:
    ClubOptions(db, seed.club.id).set(
        options.TIMEZONE, zone, Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN)
    )
    db.commit()


def _setup(
    client: TestClient, db: Session, seed: Seed, zone: str = KYIV, send_time: str = "09:00"
) -> ReminderRule:
    _set_zone(db, seed, zone)
    for last, day in BORN.items():
        a = db.get(Athlete, athlete(client, last, None))
        assert a is not None
        a.birth_date = date(2010, 12, day)
        db.commit()
    rule = ReminderRule(
        club_id=seed.club.id,
        name="Rule",
        kind="birthday",
        days_before=0,
        send_time=send_time,
        enabled=True,
        destination_ids=[],
        user_ids=[seed.admin.id],
        emails=[],
    )
    db.add(rule)
    db.commit()
    return rule


def _scan(db: Session, *moment: int) -> int:
    return delivery.daily_scan(db, now=_utc(2026, 12, *moment))


def _told(db: Session) -> list[str]:
    db.expire_all()
    sent = db.scalars(select(Delivery).order_by(Delivery.created_at, Delivery.id)).all()
    return [last for d in sent for last in BORN if last in f"{d.title} {d.body}"]


def _set_enabled(db: Session, rule: ReminderRule, enabled: bool) -> None:
    rule.enabled = enabled
    db.commit()


def _day_15_done(db: Session) -> None:
    assert _scan(db, 15, 7, 0) == 1  # 09:00 in Kyiv on the 15th
    assert _scan(db, 15, 21, 45) == 0  # 23:45, the last scan of the 15th
    assert _told(db) == ["Пʼятнадцятий"]


def _day_17_runs_alone(db: Session) -> None:
    """The 17th: no catch-up of the 16th at its first scan, the 17th at its send time."""
    assert _scan(db, 16, 22, 0) == 0  # 00:00 on the 17th in Kyiv
    assert _scan(db, 16, 22, 15) == 0
    assert _scan(db, 17, 6, 45) == 0  # 08:45
    assert _scan(db, 17, 7, 0) == 1  # 09:00
    assert _told(db) == ["Пʼятнадцятий", "Сімнадцятий"]


def test_a_day_the_zone_change_jumped_over_is_still_caught_up(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    _setup(admin_client, db, seed, LOS_ANGELES, "20:00")
    assert _scan(db, 16, 4, 0) == 1  # 20:00 on the 15th in Los Angeles
    assert _scan(db, 17, 3, 0) == 0  # 19:00 on the 16th there: an hour before the time
    _set_zone(db, seed, KYIV)  # 05:05 on the 17th in Kyiv: the 16th never had its time
    assert _scan(db, 17, 3, 5) == 1 and _told(db) == ["Пʼятнадцятий", "Шістнадцятий"]
    assert _scan(db, 17, 3, 20) == 0  # once
    assert _scan(db, 17, 18, 0) == 1  # 20:00 in Kyiv
    assert _told(db) == ["Пʼятнадцятий", "Шістнадцятий", "Сімнадцятий"]


def test_a_jump_is_caught_up_even_when_the_last_scans_found_nothing_due(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """Only scans that found nothing due look at the rule on the 16th; they still keep
    the moment fresh, while the day mark stays on the 15th."""
    rule = _setup(admin_client, db, seed, LOS_ANGELES, "20:00")
    assert _scan(db, 16, 4, 0) == 1
    # 00:00-19:45 on the 16th in Los Angeles, every 15 minutes: nothing due.
    start = _utc(2026, 12, 16, 8, 0)
    for quarter in range(20 * 4):
        assert delivery.daily_scan(db, now=start + timedelta(minutes=15 * quarter)) == 0
    db.refresh(rule)
    assert rule.scanned_on == date(2026, 12, 15)
    assert delivery._aware(rule.scanned_at) == _utc(2026, 12, 17, 3, 45)
    _set_zone(db, seed, KYIV)  # 06:00 on the 17th in Kyiv
    assert _scan(db, 17, 4, 0) == 1 and _told(db)[-1] == "Шістнадцятий"


def test_a_rule_switched_off_for_exactly_one_day_does_not_catch_it_up(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    rule = _setup(admin_client, db, seed)
    _day_15_done(db)
    _set_enabled(db, rule, False)  # all of the 16th
    assert _scan(db, 16, 7, 0) == 0
    _set_enabled(db, rule, True)  # back just before the first scan of the 17th
    _day_17_runs_alone(db)


def test_the_module_switched_off_for_exactly_one_day_does_not_catch_it_up(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    _setup(admin_client, db, seed)
    _day_15_done(db)
    disable_module(admin_client, "notifications")
    assert _scan(db, 16, 7, 0) == 0
    r = admin_client.put(
        "/api/v1/admin/modules", json={"module": "notifications", "role": "*", "enabled": True}
    )
    assert r.status_code == 204, r.text
    _day_17_runs_alone(db)


def test_a_server_down_for_exactly_one_day_does_not_catch_it_up(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    _setup(admin_client, db, seed)
    _day_15_done(db)
    # No scan at all on the 16th.
    _day_17_runs_alone(db)


def test_a_short_outage_over_midnight_still_sends_the_day_before(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """Send time 23:00, the server down 22:00-00:30 (Kyiv): the 16th is still sent."""
    _setup(admin_client, db, seed, send_time="23:00")
    assert _scan(db, 15, 21, 0) == 1  # 23:00 on the 15th
    assert _scan(db, 16, 19, 45) == 0  # 21:45 on the 16th, the last scan before it
    assert _scan(db, 16, 22, 30) == 1  # 00:30 on the 17th
    assert _told(db) == ["Пʼятнадцятий", "Шістнадцятий"]
    assert _scan(db, 16, 22, 45) == 0  # once


def test_a_day_done_by_a_clock_that_was_ahead_does_not_stop_the_catch_up(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    rule = _setup(admin_client, db, seed, send_time="23:00")
    assert delivery.daily_scan(db, now=_utc(2027, 1, 20, 21, 0)) == 0
    assert rule.scanned_on == date(2027, 1, 20)
    # The clock is right again; the server is down 22:00-00:30, over the send time.
    assert _scan(db, 15, 21, 0) == 1
    assert _scan(db, 16, 19, 45) == 0
    assert _scan(db, 16, 22, 30) == 1
    assert _told(db) == ["Пʼятнадцятий", "Шістнадцятий"]


def test_a_scan_keeps_the_rules_last_change_and_skips_a_fresh_mark(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    rule = _setup(admin_client, db, seed)
    changed = delivery._aware(rule.updated_at)
    assert _scan(db, 15, 6, 0) == 0  # 08:00, nothing due
    db.expire_all()
    assert delivery._aware(rule.scanned_at) == _utc(2026, 12, 15, 6, 0)
    assert delivery._aware(rule.updated_at) == changed
    assert _scan(db, 15, 6, 10) == 0  # younger than one scan interval: not written
    db.expire_all()
    assert delivery._aware(rule.scanned_at) == _utc(2026, 12, 15, 6, 0)
    assert _scan(db, 15, 7, 0) == 1  # due: written
    db.expire_all()
    assert delivery._aware(rule.scanned_at) == _utc(2026, 12, 15, 7, 0)
    assert rule.scanned_on == date(2026, 12, 15) and delivery._aware(rule.updated_at) == changed
    rule.name = "Renamed"  # a later change of the loaded rule keeps the marks
    db.commit()
    db.expire_all()
    assert delivery._aware(rule.scanned_at) == _utc(2026, 12, 15, 7, 0)
    assert rule.scanned_on == date(2026, 12, 15)


def test_a_rule_never_looked_at_since_the_moment_is_kept_gets_no_catch_up(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """Data from before ``scanned_at``: the day mark alone does not bring old news."""
    rule = _setup(admin_client, db, seed)
    _day_15_done(db)
    rule.scanned_at = None
    db.commit()
    assert _scan(db, 16, 22, 15) == 0  # 00:15 on the 17th
    assert _told(db) == ["Пʼятнадцятий"]


def test_the_rule_kept_its_last_change_in_the_audit_log_only(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    """The moment of the scan is a mark of the scan: no audit row for it."""
    rule = _setup(admin_client, db, seed)
    before = _audit_rows(db, rule.id)
    assert _scan(db, 15, 6, 0) == 0  # before the send time: only the moment is written
    db.refresh(rule)
    assert rule.scanned_at is not None
    assert _audit_rows(db, rule.id) == before


def _audit_rows(db: Session, entity_id: str) -> int:
    return len(db.scalars(select(AuditLog).where(AuditLog.entity_id == entity_id)).all())
