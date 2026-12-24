"""How long the change log is kept (``app/core/audit/retention.py``, owner's decision of
23.12.2026): two terms, the hold of seven days before anything goes, the one path by which
an entry leaves, and the entries the program itself still reads."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import Session

from app.core import timezones, trash
from app.core.admin.audit import WEB_PAGE_SIZE
from app.core.audit import retention
from app.core.audit.retention import AuditRetention, run_retention
from app.core.context import Actor, ClubContext
from app.core.ids import new_id
from app.core.jobs import find_job
from app.core.models import (
    AuditLog,
    AuditRemoval,
    AuditRetentionRun,
    Club,
    ClubOptionValue,
    Role,
    TrashRetentionRun,
)
from app.core.modules.registry import registry
from app.core.trash import TrashService
from app.modules.dashboard.widgets import recent_changes
from tests.api.conftest_b import athlete
from tests.api.test_admin_rights import RIGHTS, _routes
from tests.conftest import ADMIN_PASSWORD, Seed, add_user, club_day, web_login

OPTIONS = "/api/v1/admin/options"
DAYS = "core.audit_days"
IMPORTANT = "core.audit_important_days"


def _moment(days: int, at: time = time(12)) -> datetime:
    """``at`` o'clock in the club, ``days`` days ago."""
    day = club_day() - timedelta(days=days)
    return datetime.combine(day, at, tzinfo=timezones.installation_zone()).astimezone(UTC)


def _entry(db: Session, club_id: str | None, days: int, *, at: time = time(12), **kw: Any) -> str:
    values: dict[str, Any] = {
        "action": "update",
        "entity_type": "tournament",
        "entity_id": "T",
        "changes": {"name": ["a", "b"]},
        **kw,
    }
    row = AuditLog(id=new_id(), club_id=club_id, created_at=_moment(days, at), **values)
    db.add(row)
    db.commit()
    return str(row.id)


def _settle(db: Session, club_id: str | None, days: int = 90, important: int = 365) -> None:
    """The job saw these terms ten days ago: the hold is over."""
    _entry(
        db,
        club_id,
        10,
        action=retention.HOLD,
        entity_type=retention.ENTITY,
        entity_id=(club_day() - timedelta(days=10)).isoformat(),
        changes={"retention_days": [None, days], "important_days": [None, important]},
        important=True,
    )
    _ran(db, club_id, club_day())


def _ran(db: Session, club_id: str | None, day: date) -> None:
    """The job's last run was on ``day``."""
    db.merge(AuditRetentionRun(scope=club_id or "", last_day=day))
    db.commit()


def _there(db: Session, *ids: str) -> list[bool]:
    db.expire_all()
    found = set(db.scalars(select(AuditLog.id).where(AuditLog.id.in_(ids))))
    return [i in found for i in ids]


def _removals(db: Session) -> list[AuditLog]:
    return list(
        db.scalars(
            select(AuditLog)
            .where(AuditLog.entity_type == "audit_log", AuditLog.action == "purge")
            .order_by(AuditLog.created_at, AuditLog.id)
        )
    )


def _put(client: TestClient, key: str, value: int) -> Any:
    return client.put(OPTIONS, json={"key": key, "value": str(value)})


# ---- the terms ------------------------------------------------------------------------------


def test_an_entry_goes_on_the_day_its_term_is_over(db: Session, seed: Seed) -> None:
    club = seed.club.id
    _settle(db, club)
    # The day is the club's: from midnight to midnight there.
    gone = _entry(db, club, 90, at=time(23, 59))
    kept = _entry(db, club, 89, at=time(0, 0))
    important_gone = _entry(db, club, 365, important=True)
    important_kept = _entry(db, club, 364, important=True)
    assert run_retention(db)[club] == 2
    assert _there(db, gone, kept, important_gone, important_kept) == [False, True, False, True]
    [told] = _removals(db)
    day = club_day()
    assert told.changes == {
        "removed": [None, 1],
        "removed_until": [None, (day - timedelta(days=90)).isoformat()],
        "removed_important": [None, 1],
        "removed_important_until": [None, (day - timedelta(days=365)).isoformat()],
    }
    assert told.club_id == club and told.actor_id is None and told.important is True
    # The list of what goes is empty again, and the same day has nothing more to do.
    assert db.scalar(select(func.count()).select_from(AuditRemoval)) == 0
    assert run_retention(db)[club] == 0
    assert len(_removals(db)) == 1


def test_the_terms_are_the_clubs(admin_client: TestClient, db: Session, seed: Seed) -> None:
    club = seed.club.id
    assert _put(admin_client, IMPORTANT, 1825).status_code == 200
    assert _put(admin_client, DAYS, 730).status_code == 200
    _settle(db, club, 730, 1825)
    ids = [
        _entry(db, club, 729),
        _entry(db, club, 730),
        _entry(db, club, 1824, important=True),
        _entry(db, club, 1825, important=True),
    ]
    run_retention(db)
    assert _there(db, *ids) == [True, False, True, False]


def test_a_large_log_goes_in_parts(
    db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retention, "CHUNK", 2)
    _settle(db, seed.club.id)
    ids = [_entry(db, seed.club.id, 100 + i) for i in range(5)]
    assert run_retention(db)[seed.club.id] == 5
    assert not any(_there(db, *ids))
    assert [(r.changes or {})["removed"][1] for r in _removals(db)] == [2, 2, 1]


def test_clubs_stand_alone(db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    other = Club(name="Other", slug="other")
    db.add(other)
    db.commit()
    _settle(db, seed.club.id)
    mine, theirs = _entry(db, seed.club.id, 200), _entry(db, other.id, 200)
    run_retention(db)
    assert _there(db, mine, theirs) == [False, True]  # the other club is in its first week

    third = Club(name="Third", slug="third")
    db.add(third)
    db.commit()
    _settle(db, third.id)
    last = _entry(db, third.id, 200)
    real = AuditRetention.remove_expired

    def failing(self: AuditRetention, today: date | None = None) -> int:
        if self.club_id == seed.club.id:
            raise RuntimeError("broken")
        return real(self, today)

    monkeypatch.setattr(AuditRetention, "remove_expired", failing)
    done = run_retention(db)
    assert seed.club.id not in done and done[third.id] == 1
    assert _there(db, last) == [False]


def test_entries_of_no_club_go_by_the_longest_terms(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    assert _put(admin_client, DAYS, 120).status_code == 200
    _settle(db, None, 120)
    old, young = _entry(db, None, 120), _entry(db, None, 119)
    assert run_retention(db)[None] == 1
    assert _there(db, old, young) == [False, True]


# ---- the hold -------------------------------------------------------------------------------


def test_the_first_week_removes_nothing(db: Session, seed: Seed) -> None:
    old = _entry(db, seed.club.id, 400)
    day = club_day()
    svc = AuditRetention(db, seed.club.id)
    assert svc.remove_expired(day) == 0
    marks = select(AuditLog).where(
        AuditLog.entity_type == "audit_log", AuditLog.action == retention.HOLD
    )
    [mark] = db.scalars(marks)
    assert mark.entity_id == day.isoformat() and mark.important is True
    assert mark.changes == {"retention_days": [None, 90], "important_days": [None, 365]}
    pending = svc.pending(day)
    assert pending is not None and pending.on == day + timedelta(days=7) and pending.count == 1
    for i in range(1, 7):  # the job runs every day
        assert svc.remove_expired(day + timedelta(days=i)) == 0
    assert _there(db, old) == [True]
    assert len(list(db.scalars(marks))) == 1  # one mark, not one a day
    assert svc.remove_expired(day + timedelta(days=7)) == 1
    assert _there(db, old) == [False]
    assert svc.pending(day + timedelta(days=7)) is None


def test_a_lowered_term_waits_and_can_be_put_back(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    club = seed.club.id
    assert _put(admin_client, DAYS, 200).status_code == 200
    _settle(db, club, 200)
    old = _entry(db, club, 150)
    run_retention(db)
    assert _there(db, old) == [True]

    r = _put(admin_client, DAYS, 90)
    on = (club_day() + timedelta(days=7)).strftime("%d.%m.%Y")
    assert r.status_code == 200 and on in r.json()["note"] and "1 старий" in r.json()["note"]
    run_retention(db)  # sees the new term: a hold, nothing goes
    assert _there(db, old) == [True]

    assert _put(admin_client, DAYS, 200).status_code == 200
    svc = AuditRetention(db, club)
    assert svc.pending() is None
    assert svc.remove_expired(club_day() + timedelta(days=7)) == 0
    assert _there(db, old) == [True]


def _marks(db: Session) -> list[str | None]:
    marks = select(AuditLog.entity_id).where(
        AuditLog.entity_type == "audit_log", AuditLog.action == retention.HOLD
    )
    return list(db.scalars(marks.order_by(AuditLog.created_at, AuditLog.id)))


@pytest.mark.parametrize(
    ("days", "held"), [(3, False), (4, True), (7, True), (8, True), (200, True), (-1, True)]
)
def test_a_job_that_did_not_run_begins_a_new_hold(
    db: Session, seed: Seed, days: int, held: bool
) -> None:
    """The server was off, an old copy came back, or the clock was ahead: nobody could
    read the notice, so the old mark does not count."""
    club = seed.club.id
    _settle(db, club)
    old = _entry(db, club, 100)
    _ran(db, club, club_day() - timedelta(days=days))
    svc = AuditRetention(db, club)
    pending = svc.pending()
    assert (pending is not None) is held
    if pending is not None:  # the page says so before the job comes
        assert pending.on == club_day() + timedelta(days=7)
    assert run_retention(db)[club] == (0 if held else 1)
    assert _there(db, old) == [held]
    if held:
        assert _marks(db)[-1] == club_day().isoformat()
        for i in range(1, 7):
            assert svc.remove_expired(club_day() + timedelta(days=i)) == 0
        assert svc.remove_expired(club_day() + timedelta(days=7)) == 1


def test_a_server_off_for_the_week_of_the_notice_removes_nothing(
    db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The term was lowered, the job began its hold, and the server was switched off the
    same morning for exactly the week: nobody has seen the notice on any page."""
    club = seed.club.id
    _settle(db, club, 730, 1825)  # the club kept its log for two years
    old = [_entry(db, club, d) for d in (100, 300, 600)]
    monkeypatch.setattr(retention, "terms", lambda _s, _c: retention.Terms(90, 365))
    svc = AuditRetention(db, club)
    day0 = club_day()
    assert svc.remove_expired(day0) == 0  # the new terms: the hold begins
    assert svc.hold_until(day0) == day0 + timedelta(days=7)
    back = day0 + timedelta(days=7)
    assert svc.remove_expired(back) == 0
    assert _there(db, *old) == [True, True, True]
    assert svc.hold_until(back) == back + timedelta(days=7)  # announced anew
    # From then on the job runs, with a weekend off in between: the week is kept.
    for i in (1, 2, 5, 6):
        assert svc.remove_expired(back + timedelta(days=i)) == 0
    assert svc.remove_expired(back + timedelta(days=7)) == 3


def test_the_trusted_gap_is_shorter_than_the_hold() -> None:
    assert 0 < retention.MAX_GAP_DAYS < retention.HOLD_DAYS


def test_a_restored_copy_begins_a_new_hold(db: Session, seed: Seed) -> None:
    """Even a copy of yesterday: the terms and the entries of then came back unannounced."""
    club = seed.club.id
    _settle(db, club)
    old = _entry(db, club, 100)
    restore = {"action": "backup", "entity_type": "backup", "summary": "restored"}
    _entry(db, None, 11, **restore)  # before the mark: told already
    assert AuditRetention(db, club).pending() is None
    _entry(db, None, 1, **restore)
    pending = AuditRetention(db, club).pending()
    assert pending is not None and pending.count == 1
    assert run_retention(db)[club] == 0
    assert _there(db, old) == [True]
    count = len(_marks(db))
    run_retention(db)
    assert len(_marks(db)) == count  # one new hold, not one a day


def test_a_clock_that_jumped_ahead_removes_nothing(db: Session, seed: Seed) -> None:
    club = seed.club.id
    _settle(db, club)
    young, important = _entry(db, club, 1), _entry(db, club, 1, important=True)
    svc = AuditRetention(db, club)
    ahead = club_day() + timedelta(days=400)
    assert svc.remove_expired(ahead) == 0
    assert _there(db, young, important) == [True, True]
    # The clock is right again: the mark of the day that has not come is not looked at.
    old = _entry(db, club, 100)
    pending = svc.pending()
    assert pending is not None and pending.on == club_day() + timedelta(days=7)
    removed = [svc.remove_expired(club_day() + timedelta(days=i)) for i in range(8)]
    assert removed[:7] == [0] * 7 and removed[7] >= 1
    assert _there(db, old, young, important) == [False, True, True]


def test_a_term_changed_during_the_run_stops_it(
    db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changed by another process between two parts: the cached value does not count."""
    club = seed.club.id
    monkeypatch.setattr(retention, "CHUNK", 2)
    _settle(db, club)
    ids = [_entry(db, club, 100 + i) for i in range(6)]
    real, calls = AuditRetention._remove_chunk, []

    def chunk(self: AuditRetention, today: date) -> int:
        calls.append(real(self, today))
        if len(calls) == 1:
            row = {"id": new_id(), "club_id": club, "key": DAYS, "value": 300}
            self.session.execute(insert(ClubOptionValue.__table__).values(row))
            self.session.commit()
        return calls[-1]

    monkeypatch.setattr(AuditRetention, "_remove_chunk", chunk)
    assert run_retention(db)[club] == 2
    assert calls == [2, 0]
    assert sum(_there(db, *ids)) == 4
    assert _marks(db)[-1] == club_day().isoformat()


def test_what_is_told_is_what_really_went(
    db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    club = seed.club.id
    _settle(db, club)
    old = _entry(db, club, 100)
    monkeypatch.setattr(AuditRetention, "_delete_named", lambda _self, _important: 0)
    assert run_retention(db)[club] == 0
    assert _there(db, old) == [True] and _removals(db) == []
    assert db.scalar(select(func.count()).select_from(AuditRemoval)) == 0


# ---- one path only --------------------------------------------------------------------------


def _delete(db: Session, entry_id: str, *, named: bool) -> None:
    if named:
        db.add(AuditRemoval(entry_id=entry_id))
        db.flush()
    db.execute(text("DELETE FROM audit_log WHERE id = :id"), {"id": entry_id})


def test_the_database_keeps_every_entry_but_the_expired_ones_named(db: Session, seed: Seed) -> None:
    young, old = _entry(db, seed.club.id, 80), _entry(db, seed.club.id, 300)
    for entry_id, named in ((young, False), (young, True), (old, False)):
        with pytest.raises(DatabaseError, match="append-only"):
            _delete(db, entry_id, named=named)
        db.rollback()
    with pytest.raises(DatabaseError, match="append-only"):
        db.execute(text("UPDATE audit_log SET action = 'x' WHERE id = :id"), {"id": old})
    db.rollback()
    assert _there(db, young, old) == [True, True]
    _delete(db, old, named=True)
    assert _there(db, young, old) == [True, False]
    db.rollback()


def test_no_address_removes_entries(app: FastAPI) -> None:
    found = {(m, p) for p, methods, _ in _routes(app) if "/admin/audit" in p for m in methods}
    assert found and {m for m, _ in found} <= {"GET", "HEAD"}
    assert find_job(registry, retention.JOB_ID) is not None


# ---- what the program reads from the log ------------------------------------------------------


def test_the_marks_of_the_trash_stay(admin_client: TestClient, db: Session, seed: Seed) -> None:
    """``trash_days`` 365 with entries kept 90 (and the important ones 365) days: the hold
    of the trash is older than both, and it does not begin again."""
    club = seed.club.id
    assert _put(admin_client, "core.trash_days", 365).status_code == 200
    _settle(db, club)

    def hold(days: int, value: int) -> str:
        return _entry(
            db,
            club,
            days,
            action=trash.AUDIT_HOLD,
            entity_type=trash.AUDIT_ENTITY,
            entity_id=(club_day() - timedelta(days=days)).isoformat(),
            changes={"days": [None, value]},
            important=True,
        )

    def notice(days: int) -> str:
        return _entry(
            db,
            club,
            days,
            action=trash.AUDIT_NOTICE,
            entity_type=trash.AUDIT_ENTITY,
            entity_id=(club_day() - timedelta(days=days)).isoformat(),
            changes={"channel": [None, "event"], "count": [None, 1]},
            important=True,
        )

    superseded, present = hold(500, 90), hold(400, 365)
    # A clock was ahead once: what it wrote does not take the place of the real marks.
    for day in range(60):
        notice(-100 - day)
    db.merge(TrashRetentionRun(scope=club, last_day=club_day()))
    db.commit()
    last_notice = notice(380)
    ctx = ClubContext(actor=_actor(seed), club_id=club)
    before = TrashService(db, ctx).hold_until()
    told = TrashService(db, ctx)._last_notice("event", club_day())
    assert before == club_day() - timedelta(days=393)
    run_retention(db)
    assert _there(db, superseded, present, last_notice) == [False, True, True]
    assert TrashService(db, ctx).hold_until() == before
    assert (
        TrashService(db, ctx)._last_notice("event", club_day())
        == told
        == club_day() - timedelta(days=380)
    )


def _actor(seed: Seed) -> Actor:
    return Actor(seed.admin.id, "Admin", seed.club.id, Role.ADMIN, is_superadmin=True)


def test_the_figures_of_the_summary_do_not_change(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The summary offers the 24 months before and reads who was active then from the
    changes of status in the log."""
    club = seed.club.id
    aid = athlete(admin_client, "Бойко", None)
    db.execute(
        text("UPDATE athlete SET created_at = :at WHERE id = :id"),
        {"at": _moment(700).strftime("%Y-%m-%d %H:%M:%S.%f"), "id": aid},
    )
    db.commit()
    left = _entry(
        db, club, 300, entity_type="athlete", entity_id=aid, changes={"status": ["active", "left"]}
    )
    back = _entry(
        db, club, 200, entity_type="athlete", entity_id=aid, changes={"status": ["left", "active"]}
    )
    phone = _entry(
        db, club, 200, entity_type="athlete", entity_id=aid, changes={"phone": [None, "x"]}
    )
    stranger = _entry(
        db, club, 200, entity_type="athlete", entity_id="gone", changes={"status": ["a", "b"]}
    )
    forgotten = _entry(
        db, club, 900, entity_type="athlete", entity_id=aid, changes={"status": ["a", "active"]}
    )
    months = [(club_day() - timedelta(days=d)).strftime("%Y-%m") for d in (330, 250, 170)]
    before = [admin_client.get(f"/api/v1/summary?month={m}").json() for m in months]
    assert before[0] != before[1]
    _settle(db, club)
    run_retention(db)
    assert _there(db, left, back) == [True, True]
    assert _there(db, phone, stranger, forgotten) == [False, False, False]
    assert [admin_client.get(f"/api/v1/summary?month={m}").json() for m in months] == before


def test_what_is_read_for_days_is_younger_than_any_term(db: Session, seed: Seed) -> None:
    """The scan at the door and the claim of the summary's letter are read as a state
    without a keep of their own: the readers look back a day and a week, and an ordinary
    entry stays for the shortest term at least."""
    from app.modules.attendance.models import AttendanceDevice
    from app.modules.attendance.qr import MARKED, _overruled
    from app.modules.summary.delivery import AUTO, CATCH_UP_LAST_DAY, already_sent
    from app.modules.summary.delivery import ENTITY as SUMMARY

    club = seed.club.id
    _settle(db, club)

    def scan(days: int, athlete_id: str) -> str:
        return _entry(
            db,
            club,
            days,
            action="scan",
            entity_type=AttendanceDevice.__tablename__,
            summary=MARKED,
            changes={"athlete_id": [None, athlete_id], "session_id": [None, "S"]},
        )

    # Nothing between the day the reader stops at and the shortest term is ever read.
    scans = [scan(0, "A"), scan(2, "B"), scan(89, "C"), scan(90, "D")]
    month = date(2026, 1, 1)
    claim = {"action": AUTO, "entity_type": SUMMARY, "entity_id": month.strftime("%Y-%m")}
    claims = [_entry(db, club, days, **claim) for days in (CATCH_UP_LAST_DAY, 89)]
    ctx = ClubContext(actor=_actor(seed), club_id=club)
    before = [_overruled(db, ctx, a, "S") for a in "ABCD"]
    assert before[1:] == [False, False, False]
    assert run_retention(db)[club] == 1
    assert _there(db, *scans, *claims) == [True, True, True, False, True, True]
    assert [_overruled(db, ctx, a, "S") for a in "ABCD"] == before
    assert already_sent(db, club, month) is True


# ---- who sets the terms ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "value"), [(DAYS, 89), (DAYS, 731), (IMPORTANT, 364), (IMPORTANT, 1826)]
)
def test_a_term_outside_its_range_is_refused(
    admin_client: TestClient, key: str, value: int
) -> None:
    assert _put(admin_client, key, value).status_code == 422


def test_important_entries_are_never_kept_shorter(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    assert _put(admin_client, DAYS, 400).status_code == 422
    assert _put(admin_client, IMPORTANT, 500).status_code == 200
    assert _put(admin_client, DAYS, 400).status_code == 200
    assert _put(admin_client, IMPORTANT, 399).status_code == 422
    # «Скинути» would give 365, less than the 400 of the ordinary ones.
    r = admin_client.delete(f"{OPTIONS}/{IMPORTANT}")
    assert r.status_code == 422
    assert retention.terms(db, seed.club.id).state == [400, 500]
    assert admin_client.delete(f"{OPTIONS}/{DAYS}").status_code == 204
    assert admin_client.delete(f"{OPTIONS}/{IMPORTANT}").status_code == 204


def test_only_the_superadministrator_sees_and_sets_the_terms(
    app: FastAPI, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    helper = add_user(db, seed.club, "admin2", ADMIN_PASSWORD, Role.ADMIN)
    _entry(db, seed.club.id, 400)
    with TestClient(app) as head, TestClient(app) as c:
        web_login(head, "admin", ADMIN_PASSWORD)
        assert DAYS in head.get("/admin/options").text
        assert {DAYS, IMPORTANT} <= {o["key"] for o in head.get(OPTIONS).json()}
        right = {"user_id": helper.id, "right": "admin.options", "level": "write"}
        assert head.put(RIGHTS, json=right).status_code < 300
        web_login(c, "admin2", ADMIN_PASSWORD)
        assert c.get("/admin/options").status_code == 200
        assert "core.audit" not in c.get("/admin/options").text
        assert not {DAYS, IMPORTANT} & {o["key"] for o in c.get(OPTIONS).json()}
        assert _put(c, DAYS, 100).status_code == 403
        assert c.delete(f"{OPTIONS}/{DAYS}").status_code == 403
        form = {"key": DAYS, "value": "100", "csrf_token": c.headers["X-CSRF-Token"]}
        assert c.post("/admin/options", data=form).status_code == 403
        assert c.post("/admin/options/reset", data=form).status_code == 403
        # Nor does the notice of old entries reach them.
        assert "Старі записи журналу" in head.get("/attention").text
        assert "Старі записи журналу" not in c.get("/attention").text
    assert _put(coach_client, DAYS, 100).status_code == 403
    assert retention.terms(db, seed.club.id).state == [90, 365]


# ---- the pages ------------------------------------------------------------------------------


def test_the_page_says_how_long_and_shows_a_short_list(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    for i in range(WEB_PAGE_SIZE + 3):
        _entry(db, seed.club.id, i)
    _entry(db, seed.club.id, 400)
    page = admin_client.get("/admin/audit").text
    assert page.count("data-audit-row") == WEB_PAGE_SIZE
    assert "Звичайні записи зберігаються 90 днів, важливі — 365 днів." in page
    assert "/admin/options#option-core-audit_days" in page
    assert re.search(r"data-audit-pending>\s*\d\d\.\d\d\.\d{4} програма прибере", page)
    # The filters are folded, except when a date in them is refused.
    assert not re.search(r'<details id="audit-filters"[^>]* open', page)
    wrong = admin_client.get("/admin/audit?date_from=2026-02-02&date_to=2026-02-01").text
    assert re.search(r'<details id="audit-filters"[^>]* open', wrong)
    # The API gives as many as before.
    assert len(admin_client.get("/api/v1/admin/audit").json()) > WEB_PAGE_SIZE


def test_the_history_of_a_card_says_how_long(admin_client: TestClient) -> None:
    aid = athlete(admin_client, "Бойко", None)
    page = admin_client.get(f"/athletes/{aid}?tab=history").text
    assert re.search(r"data-history-kept>Звичайні записи зберігаються 90 днів", page)


def test_the_home_page_is_silent_about_the_log_itself(
    app: FastAPI, db: Session, seed: Seed
) -> None:
    """«Останні зміни»: no removal of old entries for anybody; the terms, which only the
    super-administrator sees, for nobody else, also after a reset."""
    club = seed.club.id
    add_user(db, seed.club, "admin2", ADMIN_PASSWORD, Role.ADMIN)
    _settle(db, club)
    _entry(db, club, 100)
    assert run_retention(db)[club] == 1
    with TestClient(app) as head:
        web_login(head, "admin", ADMIN_PASSWORD)
        assert _put(head, DAYS, 120).status_code == 200
        assert _put(head, DAYS, 130).status_code == 200
        assert head.delete(f"{OPTIONS}/{DAYS}").status_code == 204
        assert _put(head, "core.trash_days", 100).status_code == 200
        assert _put(head, IMPORTANT, 400).status_code == 200

    def told(superadmin: bool) -> list[tuple[str, str]]:
        db.expire_all()
        actor = Actor("U", "A", club, Role.ADMIN, is_superadmin=superadmin)
        rows = recent_changes(db, ClubContext(actor=actor, club_id=club))["rows"]
        return [(r.entity_type, r.action) for r in rows if r.entity_type != "tournament"]

    assert "audit_log" not in {t for t, _ in told(True)}
    assert len([t for t, _ in told(True) if t == "club_option"]) == 5
    assert [r for r in told(False) if r[0] == "club_option"] == [("club_option", "create")]
