"""Deleted records: the club's retention, the days left, removal for good of one record
and of all, the daily job and the notice seven days before.

Every module gives its kinds a ``purge`` (``tests/api/test_trash_purge_kinds.py`` proves
each one). These tests keep it to two kinds, so that what is purgeable and what is kept
can both be shown: the athlete (``AthleteService.purge``) and a member club (the plain
one); every other kind has its purge taken away for the test. The tests say the
scheduler has the daily job, except those about the page of an installation where it
has not.

The job holds its hand for seven days when it first sees a club or a new choice of the
club; ``settled`` puts the club past that, as a club is after its first week.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import clock, timezones, trash
from app.core.audit.service import bind_actor
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import get_db, utcnow
from app.core.events.bus import bus
from app.core.ids import new_id
from app.core.jobs import find_job
from app.core.models import AuditLog, Club, Role, TrashRetentionRun, User, UserClub
from app.core.modules.registry import registry
from app.core.rbac.permissions import resources
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import current_storage
from app.core.tenancy import NotFound
from app.core.trash import (
    JOB_ID,
    TRASH_EXTENSION_POINT,
    TrashPurgeSoon,
    TrashService,
    purge_row,
    run_retention,
)
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.service import AthleteService
from tests.api.conftest_b import athlete
from tests.api.test_athlete_purge_documents import _rows, _with_documents
from tests.api.test_competitions import _tournament
from tests.api.test_member_clubs import _club
from tests.conftest import SESSION_MOMENT, Seed, club_day, club_now

TRASH = "/api/v1/admin/trash"
OPTIONS = "/api/v1/admin/options"


def _athletes(session: Session, ctx: ClubContext) -> AthleteService:
    return AthleteService(session, ctx, PermissionService(session, ctx.actor), current_storage())


def _purge_athlete(session: Session, ctx: ClubContext, a: Athlete) -> None:
    _athletes(session, ctx).purge(a)


def _athlete_note(session: Session, ctx: ClubContext, a: Athlete, t: Any) -> str:
    items = [t.gettext(d.label_key, count=d.count) for d in _athletes(session, ctx).documents(a)]
    return t.gettext("athletes.purge_documents", items=", ".join(items)) if items else ""


@pytest.fixture(autouse=True)
def purgeable_kinds(app: object) -> Iterator[None]:
    """The athlete and the member club can be purged; every other kind cannot."""
    saved: list[tuple[list[Any], list[Any]]] = []
    for spec in registry.all():
        kinds = spec.extensions.get(TRASH_EXTENSION_POINT)
        if not kinds:
            continue
        saved.append((kinds, list(kinds)))
        for i, kind in enumerate(list(kinds)):
            if kind.key == "athlete":
                kinds[i] = replace(kind, purge=_purge_athlete, purge_note=_athlete_note)
            elif kind.key == "member_club":
                kinds[i] = replace(kind, purge=purge_row)
            else:
                kinds[i] = replace(kind, purge=None, purge_note=None)
    yield
    for kinds, before in saved:
        kinds[:] = before


@pytest.fixture(autouse=True)
def scheduled(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scheduler has the daily job (see the note at the top)."""
    monkeypatch.setattr(trash, "job_scheduled", lambda: True)


@pytest.fixture(autouse=True)
def receiver() -> Iterator[list[TrashPurgeSoon]]:
    """A module receives the notice (as notifications will): without one the event tells
    nobody and nothing goes. The subscriptions of a test end with it."""
    handlers = bus._handlers
    before = {etype: list(found) for etype, found in handlers.items()}
    received: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, received.append)
    yield received
    handlers.clear()
    handlers.update(before)


def _nobody_receives(monkeypatch: pytest.MonkeyPatch) -> None:
    """The notice reaches no administrator (no module tells them, or they switched it
    off): core asks ``notice_reach``."""
    monkeypatch.setattr(trash, "notice_reach", lambda *_a: 0)


# The kinds the tests of this file leave purgeable (``purgeable_kinds``).
KINDS = ["athlete", "member_club"]


def _settle(
    db: Session, club_id: str, days: int | None = 90, kinds: list[str] | None = None
) -> None:
    """The job saw this choice of the club a month ago: its hold is long over. ``kinds``:
    the kinds it could purge then, as the mark remembers them; None: a mark of the version
    that did not write them down."""
    changes: dict[str, Any] = {"days": [None, days]}
    if kinds is not None:
        changes |= {trash.MARK_KINDS: sorted(kinds), trash.MARK_KEPT: []}
    db.add(
        AuditLog(
            id=new_id(),
            club_id=club_id,
            action=trash.AUDIT_HOLD,
            entity_type=trash.AUDIT_ENTITY,
            entity_id=(club_day() - timedelta(days=30)).isoformat(),
            changes=changes,
            created_at=utcnow(),
        )
    )
    db.merge(TrashRetentionRun(scope=club_id, last_day=club_day()))
    db.commit()


def _announced(db: Session, club_id: str) -> None:
    """The job has run every day: the notice of a week ago was about everything that
    goes by today, so a record whose day has come today was announced in time (the
    letter has no mark)."""
    db.add(
        AuditLog(
            id=new_id(),
            club_id=club_id,
            action=trash.AUDIT_NOTICE,
            entity_type=trash.AUDIT_ENTITY,
            entity_id=(club_day() - timedelta(days=trash.NOTICE_DAYS)).isoformat(),
            changes={"channel": [None, trash.NOTICE_EVENT], "count": [None, 0]},
            created_at=utcnow(),
        )
    )
    db.commit()


@pytest.fixture(autouse=True)
def settled(request: pytest.FixtureRequest, db: Session, seed: Seed) -> None:
    # The audit log is append-only: the test of the very first run asks for no mark.
    if "first_run" not in request.node.name:
        _settle(db, seed.club.id, kinds=KINDS)


def _on_day(monkeypatch: pytest.MonkeyPatch, days: int) -> None:
    """It is ``days`` days later than the tests' moment, by the club's calendar (the same
    hour of the club's day, also across a change of daylight saving time)."""
    later = (club_now() + timedelta(days=days)).astimezone(UTC)
    monkeypatch.setattr(clock, "_utcnow", lambda: later)


def _auto_name(settings: Settings) -> str:
    return trash.auto_actor_name(settings)


def _ago(days: int) -> datetime:
    """The tests' moment ``days`` days earlier by the club's calendar, as it is stored
    (UTC). Counted on the club's wall clock, not in UTC: across a change of daylight
    saving time the same UTC hour may be another club day (23:43 in December is 00:43
    of the next day in September)."""
    return (club_now() - timedelta(days=days)).astimezone(UTC)


def _deleted_athlete(client: TestClient, db: Session, last: str, days_ago: int) -> str:
    """An athlete deleted ``days_ago`` days ago."""
    athlete_id = athlete(client, last, None)
    assert client.delete(f"/api/v1/athletes/{athlete_id}").status_code == 204
    _backdate(db, athlete_id, days_ago)
    return athlete_id


def _backdate(db: Session, athlete_id: str, days_ago: int) -> None:
    db.expire_all()
    row = db.get(Athlete, athlete_id)
    assert row is not None
    row.deleted_at = _ago(days_ago)
    db.commit()


def _club_of(db: Session, athlete_id: str) -> str:
    db.expire_all()
    row = db.get(Athlete, athlete_id)
    assert row is not None
    return str(row.club_id)


def _exists(db: Session, athlete_id: str) -> bool:
    db.expire_all()
    return db.get(Athlete, athlete_id) is not None


def _set(client: TestClient, key: str, value: object) -> int:
    return client.put(OPTIONS, json={"key": key, "value": value}).status_code


def _items(client: TestClient) -> dict[str, dict]:
    data = client.get(TRASH).json()
    return {i["id"]: i for i in data["items"]}


def _until(client: TestClient) -> str:
    """The moment «Очистити все» is good for, as the list gives it."""
    return str(client.get(TRASH).json()["purge_until"] or utcnow().isoformat())


def _purge_all(client: TestClient) -> Any:
    return client.post(f"{TRASH}/purge-all", params={"until": _until(client)})


UNTIL_RE = re.compile(r'name="until" value="([^"]*)"')


def _purge_all_on_page(client: TestClient) -> Any:
    """Press «Очистити все» on the page as it is shown now."""
    match = UNTIL_RE.search(client.get("/admin/trash").text)
    until = match.group(1) if match else ""
    return client.post("/admin/trash/purge-all", data={"until": until}, follow_redirects=False)


def _job(
    db: Session, settings: Settings, *, every_day: bool = True
) -> dict[str, trash.PurgeReport]:
    """The daily job runs now. ``every_day``: it has also run on each day since its last
    run in the test (a test moves the clock by several days at once); a hold does not
    survive a break of more than ``MAX_GAP_DAYS`` days. False: the program was off."""
    db.expire_all()
    with get_db().session() as session:
        if every_day:
            for run in session.scalars(select(TrashRetentionRun)):
                yesterday = clock.club_today(session, run.scope) - timedelta(days=1)
                if run.last_day < yesterday:
                    run.last_day = yesterday
            session.commit()
        reports = run_retention(session, settings)
    db.expire_all()
    return reports


def _audit(db: Session, **where: object) -> list[AuditLog]:
    db.expire_all()
    stmt = select(AuditLog).order_by(AuditLog.created_at)
    for column, value in where.items():
        stmt = stmt.where(getattr(AuditLog, column) == value)
    return list(db.scalars(stmt))


# ---- the option ---------------------------------------------------------------------------


def test_retention_is_on_for_90_days_and_only_an_administrator_changes_it(
    admin_client: TestClient, coach_client: TestClient, client: TestClient, db: Session
) -> None:
    assert admin_client.get(TRASH).json()["retention"] == {
        "enabled": True,
        "days": 90,
        "automatic": True,
    }
    options = {o["key"]: o for o in admin_client.get(OPTIONS).json()}
    assert options["core.trash_purge"]["value"] is True
    assert (options["core.trash_days"]["min"], options["core.trash_days"]["max"]) == (30, 365)

    assert _set(admin_client, "core.trash_days", 29) == 422
    assert _set(admin_client, "core.trash_days", 366) == 422
    assert _set(coach_client, "core.trash_days", 30) == 403
    assert _set(coach_client, "core.trash_purge", False) == 403
    assert client.put(OPTIONS, json={"key": "core.trash_purge", "value": False}).status_code in (
        401,
        403,
    )
    assert admin_client.get(TRASH).json()["retention"] == {
        "enabled": True,
        "days": 90,
        "automatic": True,
    }

    assert _set(admin_client, "core.trash_days", 30) == 200
    assert _set(admin_client, "core.trash_purge", False) == 200
    assert admin_client.get(TRASH).json()["retention"] == {
        "enabled": False,
        "days": 30,
        "automatic": False,
    }
    # Both changes are in the audit log.
    changed = [row for row in _audit(db, entity_type="club_option") if row.action == "create"]
    assert len(changed) == 2


# ---- the days left ------------------------------------------------------------------------


def test_every_row_says_when_it_goes_for_good(admin_client: TestClient, db: Session) -> None:
    gone = _deleted_athlete(admin_client, db, "Десять", 10)
    t = _tournament(admin_client, name="Кубок зими")
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204

    items = _items(admin_client)
    assert items[gone]["purgeable"] is True and items[gone]["days_left"] == 80
    assert items[gone]["purge_on"] == (club_day() + timedelta(days=80)).isoformat()
    # A kind whose module gave no purge is never removed automatically.
    assert items[t["id"]]["purgeable"] is False and items[t["id"]]["days_left"] is None

    page = admin_client.get("/admin/trash").text
    assert "буде видалено назавжди через 80 днів" in page
    assert "не видаляється автоматично" in page
    assert 'data-trash-retention="on"' in page
    assert page.count("data-trash-purge ") == 1  # the athlete only

    assert _set(admin_client, "core.trash_days", 31) == 200
    assert _items(admin_client)[gone]["days_left"] == 21
    assert "через 21 день" in admin_client.get("/admin/trash").text

    assert _set(admin_client, "core.trash_purge", False) == 200
    assert _items(admin_client)[gone]["days_left"] is None
    page = admin_client.get("/admin/trash").text
    assert 'data-trash-retention="off"' in page and "через 21 день" not in page


# ---- one record ---------------------------------------------------------------------------


def test_an_administrator_removes_one_record_for_good_with_its_scans(
    admin_client: TestClient, db: Session
) -> None:
    athlete_id, keys = _with_documents(admin_client)
    assert len(keys) == 3
    assert admin_client.delete(f"/api/v1/athletes/{athlete_id}").status_code == 204
    storage = current_storage()

    # The dialog names the record and what goes with it.
    page = admin_client.get("/admin/trash?kind=athlete").text
    assert 'data-confirm-title="Видалити запис назавжди?"' in page
    assert 'data-confirm-label="Видалити назавжди"' in page
    assert "Спортсмен: Документи" in page
    assert "медичні довідки: 2, страхові поліси: 1" in page
    assert _items(admin_client)[athlete_id]["purge_note"]

    assert admin_client.delete(f"{TRASH}/athlete/{athlete_id}").status_code == 204
    assert not _exists(db, athlete_id)
    assert _rows(db, athlete_id) == (0, 0)
    assert [storage.exists(k) for k in keys] == [False, False, False]
    assert athlete_id not in _items(admin_client)
    purged = _audit(db, action="purge", entity_type="athlete", entity_id=athlete_id)
    assert len(purged) == 1
    # Gone is gone.
    assert admin_client.delete(f"{TRASH}/athlete/{athlete_id}").status_code == 404


def test_the_page_removes_one_record_for_good(admin_client: TestClient, db: Session) -> None:
    athlete_id = _deleted_athlete(admin_client, db, "Сторінка", 1)
    r = admin_client.post(f"/admin/trash/athlete/{athlete_id}/purge", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/trash"
    assert not _exists(db, athlete_id)


def test_only_a_deleted_record_of_a_purgeable_kind_goes(
    admin_client: TestClient, db: Session
) -> None:
    live = athlete(admin_client, "Живий", None)
    assert admin_client.delete(f"{TRASH}/athlete/{live}").status_code == 404
    assert _exists(db, live)

    t = _tournament(admin_client, name="Кубок весни")
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204
    r = admin_client.delete(f"{TRASH}/tournament/{t['id']}")
    assert r.status_code == 422
    assert r.json()["detail"]["errors"] == {"_": "trash.error.not_purgeable"}
    assert t["id"] in _items(admin_client)
    assert admin_client.delete(f"{TRASH}/no_such_kind/{t['id']}").status_code == 404


def test_a_coach_cannot_purge_whatever_the_permissions_say(
    admin_client: TestClient,
    coach_client: TestClient,
    client: TestClient,
    db: Session,
    seed: Seed,
) -> None:
    athlete_id = _deleted_athlete(admin_client, db, "Тренерський", 100)
    # Every right a coach can have.
    for resource in resources.all():
        admin_client.put(
            "/api/v1/admin/permissions",
            json={"user_id": seed.coach.id, "resource": resource.key, "level": "write"},
        )
    assert coach_client.get(TRASH).status_code == 403
    assert coach_client.delete(f"{TRASH}/athlete/{athlete_id}").status_code == 403
    until = utcnow().isoformat()
    assert coach_client.post(f"{TRASH}/purge-all", params={"until": until}).status_code == 403
    web = coach_client.post(f"/admin/trash/athlete/{athlete_id}/purge", follow_redirects=False)
    assert web.status_code == 403
    r = coach_client.post("/admin/trash/purge-all", data={"until": until}, follow_redirects=False)
    assert r.status_code == 403
    # Nobody without a session either.
    assert client.delete(f"{TRASH}/athlete/{athlete_id}").status_code in (401, 403)
    assert client.post(f"{TRASH}/purge-all", params={"until": until}).status_code in (401, 403)
    assert _exists(db, athlete_id)

    # The service itself refuses a coach, also when a route forgot to.
    coach = Actor(seed.coach.id, "coach", seed.club.id, Role.COACH)
    with pytest.raises(PermissionDenied):
        TrashService(db, ClubContext(seed.club.id, coach))


# ---- all of them --------------------------------------------------------------------------


def test_purge_all_removes_what_can_go_and_says_how_much(
    admin_client: TestClient, db: Session
) -> None:
    first = _deleted_athlete(admin_client, db, "Перший", 3)
    second = _deleted_athlete(admin_client, db, "Другий", 2)
    hall = _club(admin_client, "Зал на Подолі")
    r = admin_client.post(f"/admin/member-clubs/{hall}/delete", follow_redirects=False)
    assert r.status_code == 303, r.text
    t = _tournament(admin_client, name="Кубок осені")
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204

    page = admin_client.get("/admin/trash").text
    assert "data-trash-purge-all" in page
    assert 'data-confirm-title="Очистити видалені записи?"' in page
    assert "Буде видалено назавжди 3 записи (Спортсмен: 2, Клуб: 1)." in page
    assert "data-trash-kept" in page  # the tournament cannot go from here

    r = _purge_all(admin_client)
    assert r.status_code == 200, r.text
    assert r.json() == {"purged": {"athlete": 2, "member_club": 1}, "failed": 0, "kept": 0}
    assert not _exists(db, first) and not _exists(db, second)
    assert db.get(MemberClub, hall) is None
    assert set(_items(admin_client)) == {t["id"]}

    # One entry with the counts, next to the entries of the records.
    (summary,) = _audit(db, action="purge", entity_type="trash")
    assert summary.summary == "manual, all: athlete=2, member_club=1; failed=0"
    assert summary.actor_id is not None
    assert len(_audit(db, action="purge", entity_type="athlete")) == 2

    # Nothing left that can go: nothing happens and nothing is written.
    assert _purge_all(admin_client).json() == {"purged": {}, "failed": 0, "kept": 0}
    assert len(_audit(db, action="purge", entity_type="trash")) == 1
    assert "data-trash-purge-all" not in admin_client.get("/admin/trash").text


# ---- the daily job ------------------------------------------------------------------------


def test_the_job_removes_after_90_days_and_not_before(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    athlete_id, keys = _with_documents(admin_client)
    assert admin_client.delete(f"/api/v1/athletes/{athlete_id}").status_code == 204
    _backdate(db, athlete_id, 91)
    young = _deleted_athlete(admin_client, db, "Молодий", 89)
    live = athlete(admin_client, "Живий", None)

    _announced(db, seed.club.id)
    reports = _job(db, settings)
    assert reports[seed.club.id].counts == {"athlete": 1} and reports[seed.club.id].failed == 0
    assert not _exists(db, athlete_id)
    assert _exists(db, young) and _exists(db, live)
    storage = current_storage()
    assert [storage.exists(k) for k in keys] == [False, False, False]

    # The audit log says it was automatic: nobody's name on the record, and one entry
    # with the counts.
    (row,) = _audit(db, action="purge", entity_type="athlete", entity_id=athlete_id)
    assert row.actor_id is None and row.actor_name == _auto_name(settings)
    (summary,) = _audit(db, action="purge", entity_type="trash")
    assert summary.summary == "automatic, 90 days: athlete=1; failed=0"
    assert summary.actor_name == _auto_name(settings)
    # The page "Журнал змін" prints that name as it is: it is in the club's language.
    assert _auto_name(settings) == "Програма (автоматичне видалення)"
    assert _auto_name(settings) in admin_client.get("/admin/audit?action=purge").text

    # A second run (a restart, another worker) removes nothing more and writes nothing.
    assert _job(db, settings)[seed.club.id].total == 0
    assert len(_audit(db, action="purge", entity_type="trash")) == 1
    assert _exists(db, young)


def test_the_job_follows_the_days_the_club_chose(
    admin_client: TestClient, db: Session, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    older = _deleted_athlete(admin_client, db, "Сорок", 40)
    assert _set(admin_client, "core.trash_days", 60) == 200
    _settle(db, _club_of(db, older), 60)
    _job(db, settings)
    assert _exists(db, older)
    # The notice a week before its day (the job runs every day).
    _on_day(monkeypatch, 13)
    _job(db, settings)
    _on_day(monkeypatch, 19)
    _job(db, settings)
    assert _exists(db, older)
    _on_day(monkeypatch, 20)
    _job(db, settings)
    assert not _exists(db, older)


def test_with_the_option_off_nothing_is_removed(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    old = _deleted_athlete(admin_client, db, "Давній", 400)
    assert _set(admin_client, "core.trash_purge", False) == 200
    assert seed.club.id not in _job(db, settings)
    assert _exists(db, old)
    assert _audit(db, action="purge") == []


def test_the_job_of_one_club_leaves_the_records_of_another(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    mine = _deleted_athlete(admin_client, db, "Наш", 91)
    other = Club(name="Other Club", slug="other-club")
    db.add(other)
    db.flush()
    theirs = Athlete(
        club_id=other.id,
        first_name="Their",
        last_name="Athlete",
        birth_date=date(2000, 1, 1),
        deleted_at=_ago(200),
    )
    db.add(theirs)
    db.commit()
    their_id = theirs.id

    # The other club keeps its deleted records: its option is off.
    admin = Actor(seed.admin.id, "admin", other.id, Role.ADMIN)
    bind_actor(db, admin)
    trash.ClubOptions(db, other.id).set("core.trash_purge", False, admin)
    db.commit()
    bind_actor(db, Actor(None, "test", None, None))

    _announced(db, seed.club.id)
    reports = _job(db, settings)
    assert set(reports) == {seed.club.id}
    assert not _exists(db, mine)
    assert _exists(db, their_id)

    # And an administrator of this club reaches neither the record nor its purge.
    assert their_id not in _items(admin_client)
    assert admin_client.delete(f"{TRASH}/athlete/{their_id}").status_code == 404
    _purge_all(admin_client)
    assert _exists(db, their_id)
    ours = Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN)
    with pytest.raises(NotFound):
        TrashService(db, ClubContext(seed.club.id, ours)).purge("athlete", their_id)

    # With its own option on, its own run takes its own record.
    bind_actor(db, admin)
    trash.ClubOptions(db, other.id).reset("core.trash_purge", admin)
    db.commit()
    bind_actor(db, Actor(None, "test", None, None))
    _settle(db, other.id)
    _announced(db, other.id)
    assert _job(db, settings)[other.id].counts == {"athlete": 1}
    assert not _exists(db, their_id)
    (row,) = _audit(db, action="purge", entity_type="athlete", entity_id=their_id)
    assert row.club_id == other.id


def test_one_record_that_fails_does_not_stop_the_others(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken = _deleted_athlete(admin_client, db, "Зламаний", 120)
    fine = _deleted_athlete(admin_client, db, "Справний", 100)
    spec = registry.get("athletes")
    assert spec is not None
    kinds = spec.extensions[TRASH_EXTENSION_POINT]
    index = next(i for i, k in enumerate(kinds) if k.key == "athlete")

    def purge(session: Session, ctx: ClubContext, a: Athlete) -> None:
        if a.id == broken:
            session.delete(a)
            session.flush()
            raise RuntimeError("a secret that must not reach the log")
        _purge_athlete(session, ctx, a)

    kinds[index] = replace(kinds[index], purge=purge)
    _announced(db, seed.club.id)
    report = _job(db, settings)[seed.club.id]
    assert report.counts == {"athlete": 1} and report.failed == 1
    # What the failed purge had already done is undone: the record is whole.
    assert _exists(db, broken) and not _exists(db, fine)
    assert "RuntimeError" in caplog.text and "a secret" not in caplog.text
    failed = [r for r in _audit(db, action="purge", entity_type="trash") if r.entity_id == broken]
    assert [r.summary for r in failed] == ["automatic, 90 days: failed, athlete, RuntimeError"]
    summaries = [r.summary for r in _audit(db, action="purge", entity_type="trash")]
    assert "automatic, 90 days: athlete=1; failed=1" in summaries


# ---- the notice ---------------------------------------------------------------------------


class _Mailer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def configured(self, session: Session, settings: Settings, club_id: str) -> bool:
        return True

    def send(
        self, session: Session, settings: Settings, club_id: str, to: str, subject: str, text: str
    ) -> bool:
        self.sent.append((to, subject, text))
        return True


def test_the_administrators_are_told_once_seven_days_before(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mailer = _Mailer()
    monkeypatch.setattr(trash, "mailer_for", lambda *_a: mailer)
    events: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, events.append)
    seed.admin.email = "admin@example.org"
    seed.coach.email = "coach@example.org"
    db.commit()

    for last in ("Сьомий", "Восьмий"):
        _deleted_athlete(admin_client, db, last, 83)  # 90 - 7
    _deleted_athlete(admin_client, db, "Рано", 82)  # goes in 8 days: tomorrow's notice
    # Goes in 6 days and nobody was told yet (the first notice of the club): counted.
    _deleted_athlete(admin_client, db, "Пізно", 84)
    t = _tournament(admin_client, name="Кубок літа")
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204

    _job(db, settings)
    (event,) = events
    assert (event.club_id, event.count, event.days) == (seed.club.id, 3, 7)
    assert event.purge_on == club_day() + timedelta(days=7)
    # A letter to the administrator only, never to a coach.
    ((to, subject, text),) = mailer.sent
    assert to == "admin@example.org"
    assert subject == "Видалені записи: скоро остаточне видалення"
    assert "3 записи буде видалено назавжди протягом 7 днів." in text
    assert "Видалені записи" in text

    # The same day again: nothing more is said.
    _job(db, settings)
    _job(db, settings)
    assert len(events) == 1 and len(mailer.sent) == 1
    # One mark of the day for each way it was said.
    marks = _audit(db, action="notice", entity_type="trash")
    assert sorted(m.changes["channel"][1] for m in marks) == ["event", "mail"]
    assert {m.entity_id for m in marks} == {club_day().isoformat()}


def test_no_notice_when_nothing_goes_or_the_option_is_off(
    admin_client: TestClient, db: Session, settings: Settings
) -> None:
    events: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, events.append)
    _deleted_athlete(admin_client, db, "Рано", 50)
    _job(db, settings)
    assert events == []
    _deleted_athlete(admin_client, db, "Сьомий", 83)
    assert _set(admin_client, "core.trash_purge", False) == 200
    _job(db, settings)
    assert events == []
    assert _audit(db, action="notice") == []


def test_the_job_is_declared_for_the_scheduler() -> None:
    (job,) = trash.JOBS
    assert job.id == JOB_ID == "core.trash_retention"
    assert job.cron == {"hour": 4, "minute": 10}


def test_the_scheduler_has_the_job() -> None:
    job = find_job(registry, JOB_ID)
    assert job is not None and job.cron == {"hour": 4, "minute": 10}


# ---- checks added by the independent review -----------------------------------------------


def _at_club_time(day: date, hour: int, minute: int) -> datetime:
    """A moment of the club's own day, as it is stored (UTC)."""
    zone = timezones.installation_zone()
    return datetime.combine(day, time(hour, minute), tzinfo=zone).astimezone(UTC)


def _set_deleted_at(db: Session, athlete_id: str, moment: datetime) -> None:
    db.expire_all()
    row = db.get(Athlete, athlete_id)
    assert row is not None
    row.deleted_at = moment
    db.commit()


def test_the_day_a_record_goes_is_the_clubs_day_not_the_utc_day(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    """The club is east of Greenwich, so half past midnight in the club is still the day
    before in UTC. A record deleted then, 89 days ago by the club's calendar, is 90 days
    old by the UTC calendar: it must stay, and the one deleted the evening before goes."""
    due_day = club_day() - timedelta(days=90)
    due = _deleted_athlete(admin_client, db, "Вчасний", 1)
    _set_deleted_at(db, due, _at_club_time(due_day, 23, 30))
    later = _deleted_athlete(admin_client, db, "Завтрашній", 1)
    _set_deleted_at(db, later, _at_club_time(due_day + timedelta(days=1), 0, 30))

    items = _items(admin_client)
    assert items[due]["days_left"] == 0 and items[due]["purge_on"] == club_day().isoformat()
    assert items[later]["days_left"] == 1
    page = admin_client.get("/admin/trash").text
    assert "буде видалено назавжди найближчим часом" in page

    # What the page promises is what the job does: "today" goes, "in 1 day" stays.
    _announced(db, seed.club.id)
    assert _job(db, settings)[seed.club.id].counts == {"athlete": 1}
    assert not _exists(db, due) and _exists(db, later)


def test_a_purge_that_fails_keeps_the_scans_of_the_record(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    """The module's purge asked for the files to be removed and then failed: the record
    comes back whole, so its files must still be on the disk after the commit."""
    athlete_id, keys = _with_documents(admin_client)
    assert admin_client.delete(f"/api/v1/athletes/{athlete_id}").status_code == 204
    _backdate(db, athlete_id, 100)
    fine = _deleted_athlete(admin_client, db, "Справний", 100)
    spec = registry.get("athletes")
    assert spec is not None
    kinds = spec.extensions[TRASH_EXTENSION_POINT]
    index = next(i for i, k in enumerate(kinds) if k.key == "athlete")

    def purge(session: Session, ctx: ClubContext, a: Athlete) -> None:
        _purge_athlete(session, ctx, a)
        session.flush()
        if a.id == athlete_id:
            raise RuntimeError("after the files were asked to go")

    kinds[index] = replace(kinds[index], purge=purge)
    _announced(db, seed.club.id)
    report = _job(db, settings)[seed.club.id]
    assert report.counts == {"athlete": 1} and report.failed == 1
    assert _exists(db, athlete_id) and not _exists(db, fine)
    assert _rows(db, athlete_id) == (2, 1)
    storage = current_storage()
    assert [storage.exists(k) for k in keys] == [True, True, True]


def test_the_notice_of_the_next_day_is_about_the_next_records_only(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once a day, not once for ever: tomorrow's notice counts tomorrow's records, and
    the record of today's notice is not announced again."""
    events: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, events.append)
    first = _deleted_athlete(admin_client, db, "Сьогоднішній", 83)
    _deleted_athlete(admin_client, db, "Завтрашній", 82)
    _deleted_athlete(admin_client, db, "Післязавтрашній", 82)

    _job(db, settings)
    assert [e.count for e in events] == [1]

    _on_day(monkeypatch, 1)
    _job(db, settings)
    _job(db, settings)
    assert [e.count for e in events] == [1, 2]
    assert events[1].purge_on == club_day() + timedelta(days=8)
    assert len(_audit(db, action="notice", entity_type="trash")) == 2
    assert _exists(db, first)

    # Seven days after its notice the first record goes, and not a day earlier.
    _on_day(monkeypatch, 6)
    _job(db, settings)
    assert _exists(db, first)
    _on_day(monkeypatch, 7)
    assert _job(db, settings)[seed.club.id].counts == {"athlete": 1}
    assert not _exists(db, first)


def test_the_page_is_closed_to_a_visitor_and_a_second_click_does_no_harm(
    admin_client: TestClient, client: TestClient, db: Session
) -> None:
    one = _deleted_athlete(admin_client, db, "Перший", 5)
    two = _deleted_athlete(admin_client, db, "Другий", 5)

    # Nobody without a session: neither the page nor its buttons.
    for method, path in (
        ("GET", "/admin/trash"),
        ("POST", f"/admin/trash/athlete/{one}/purge"),
        ("POST", "/admin/trash/purge-all"),
    ):
        r = client.request(method, path, follow_redirects=False)
        assert r.status_code in (303, 401, 403), f"{method} {path}: {r.status_code}"
        if r.status_code == 303:
            assert r.headers["location"].startswith("/login")
    assert _exists(db, one) and _exists(db, two)

    # The same button twice: the second click finds nothing and removes nothing else.
    url = f"/admin/trash/athlete/{one}/purge"
    assert admin_client.post(url, follow_redirects=False).status_code == 303
    assert admin_client.post(url, follow_redirects=False).status_code == 404
    assert not _exists(db, one) and _exists(db, two)
    assert len(_audit(db, action="purge", entity_type="athlete")) == 1

    # «Очистити все» twice: one summary entry, and the page says it is done both times.
    page = admin_client.get("/admin/trash").text
    match = UNTIL_RE.search(page)
    assert match and match.group(1)
    for _ in range(2):
        r = admin_client.post(
            "/admin/trash/purge-all", data={"until": match.group(1)}, follow_redirects=False
        )
        assert r.status_code == 303 and r.headers["location"] == "/admin/trash"
    assert not _exists(db, two)
    assert len(_audit(db, action="purge", entity_type="trash")) == 1


def test_a_record_restored_in_time_is_not_removed(
    admin_client: TestClient, db: Session, settings: Settings
) -> None:
    athlete_id = _deleted_athlete(admin_client, db, "Повернений", 200)
    assert admin_client.post(f"{TRASH}/athlete/{athlete_id}/restore").status_code == 204
    _job(db, settings)
    assert _exists(db, athlete_id)


# ---- after the second review: what is promised, the hold, missed days, failures -----------


def test_the_page_promises_no_automatic_removal_the_scheduler_does_not_do(
    admin_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The club's option is on, but the scheduler does not have the job: no row and no
    heading may say that records go by themselves."""
    monkeypatch.setattr(trash, "job_scheduled", lambda: False)
    gone = _deleted_athlete(admin_client, db, "Десять", 10)

    data = admin_client.get(TRASH).json()
    assert data["retention"] == {"enabled": True, "days": 90, "automatic": False}
    (item,) = data["items"]
    assert item["id"] == gone and item["purgeable"] is True
    assert item["days_left"] is None and item["purge_on"] is None

    page = admin_client.get("/admin/trash").text
    assert 'data-trash-retention="idle"' in page
    assert "Автоматичне видалення назавжди зараз не працює" in page
    assert "автоматично через 90 днів" not in page and "буде видалено назавжди" not in page
    assert "не видаляється автоматично" in page
    # By hand it still goes.
    assert page.count("data-trash-purge ") == 1


def test_the_page_promises_nothing_while_no_kind_can_be_purged(
    admin_client: TestClient, db: Session
) -> None:
    """As on an installation whose modules gave no purge: the option alone removes
    nothing, and the page says so instead of naming the 90 days."""
    gone = _deleted_athlete(admin_client, db, "Десять", 10)
    spec = registry.get("athletes")
    assert spec is not None
    kinds = spec.extensions[TRASH_EXTENSION_POINT]
    kinds[:] = [replace(k, purge=None, purge_note=None) for k in kinds]

    data = admin_client.get(TRASH).json()
    assert data["retention"]["automatic"] is False
    assert not any(k["purgeable"] for k in data["kinds"])
    assert _items(admin_client)[gone]["days_left"] is None
    page = admin_client.get("/admin/trash").text
    assert 'data-trash-retention="idle"' in page
    assert "автоматично через 90 днів" not in page
    assert "data-trash-purge" not in page


def test_the_first_run_announces_the_backlog_and_removes_it_a_week_later(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The job comes to a club with old deleted records (the day of the upgrade): they
    must not go that night, unannounced."""
    assert _audit(db, action=trash.AUDIT_HOLD) == []
    events: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, events.append)
    ancient = _deleted_athlete(admin_client, db, "Давній", 400)
    old = _deleted_athlete(admin_client, db, "Старий", 91)
    soon = _deleted_athlete(admin_client, db, "Скоро", 85)  # its own day: in 5 days
    later = _deleted_athlete(admin_client, db, "Згодом", 80)  # in 10 days

    # Before the job ever ran the page already counts from today: seven days at least.
    items = _items(admin_client)
    assert [items[i]["days_left"] for i in (ancient, old, soon, later)] == [7, 7, 7, 10]

    assert _job(db, settings)[seed.club.id].total == 0
    assert all(_exists(db, i) for i in (ancient, old, soon, later))
    assert [e.count for e in events] == [3]
    (mark,) = _audit(db, action=trash.AUDIT_HOLD, entity_type=trash.AUDIT_ENTITY)
    assert mark.entity_id == club_day().isoformat() and mark.changes["days"] == [None, 90]
    # What the job could purge that day, and what it kept on purpose: see ``hold_until``.
    assert (mark.changes[trash.MARK_KINDS], mark.changes[trash.MARK_KEPT]) == (KINDS, [])
    assert mark.actor_name == _auto_name(settings)
    assert _items(admin_client)[ancient]["days_left"] == 7

    # The following days: only what was not announced yet; nothing goes.
    _on_day(monkeypatch, 1)
    assert _job(db, settings)[seed.club.id].total == 0
    assert [e.count for e in events] == [3]
    _on_day(monkeypatch, 3)
    _job(db, settings)
    assert [e.count for e in events] == [3, 1]  # "later": in 7 days now
    _on_day(monkeypatch, 6)
    assert _job(db, settings)[seed.club.id].total == 0
    assert all(_exists(db, i) for i in (ancient, old, soon, later))

    # The hold ends: the backlog goes, with the record whose own day came meanwhile.
    _on_day(monkeypatch, 7)
    assert _job(db, settings)[seed.club.id].counts == {"athlete": 3}
    assert _exists(db, later)
    assert len(_audit(db, action=trash.AUDIT_HOLD, entity_type=trash.AUDIT_ENTITY)) == 1
    _on_day(monkeypatch, 10)
    assert _job(db, settings)[seed.club.id].counts == {"athlete": 1}


def test_a_shorter_period_gives_a_week_before_anything_goes(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, events.append)
    caught = _deleted_athlete(admin_client, db, "Спійманий", 50)
    young = _deleted_athlete(admin_client, db, "Молодий", 10)
    assert _job(db, settings)[seed.club.id].total == 0 and events == []

    assert _set(admin_client, "core.trash_days", 30) == 200
    # The page at once: not "today", a week.
    assert _items(admin_client)[caught]["days_left"] == 7
    assert _items(admin_client)[young]["days_left"] == 20
    assert _job(db, settings)[seed.club.id].total == 0
    assert _exists(db, caught)
    assert [e.count for e in events] == [1]
    marks = _audit(db, action=trash.AUDIT_HOLD, entity_type=trash.AUDIT_ENTITY)
    assert marks[-1].changes["days"] == [90, 30]

    _on_day(monkeypatch, 6)
    assert _job(db, settings)[seed.club.id].total == 0
    _on_day(monkeypatch, 7)
    assert _job(db, settings)[seed.club.id].counts == {"athlete": 1}
    assert not _exists(db, caught) and _exists(db, young)


def test_switching_the_removal_on_again_gives_a_week_too(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = _deleted_athlete(admin_client, db, "Давній", 200)
    assert _set(admin_client, "core.trash_purge", False) == 200
    assert seed.club.id not in _job(db, settings)
    _on_day(monkeypatch, 30)
    assert seed.club.id not in _job(db, settings)
    assert _set(admin_client, "core.trash_purge", True) == 200
    assert _job(db, settings)[seed.club.id].total == 0
    assert _exists(db, old)
    _on_day(monkeypatch, 36)
    assert _job(db, settings)[seed.club.id].total == 0
    _on_day(monkeypatch, 37)
    assert _job(db, settings)[seed.club.id].counts == {"athlete": 1}
    states = [
        m.changes["days"][1]
        for m in _audit(db, action=trash.AUDIT_HOLD, entity_type=trash.AUDIT_ENTITY)
    ]
    assert states == [90, None, 90]


def test_a_day_the_job_did_not_run_loses_no_notice(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, events.append)
    _deleted_athlete(admin_client, db, "Перший", 83)  # announced on day 0
    _deleted_athlete(admin_client, db, "Другий", 82)  # the notice of day 1: missed
    _deleted_athlete(admin_client, db, "Третій", 81)  # the notice of day 2
    _deleted_athlete(admin_client, db, "Далекий", 70)

    _job(db, settings)
    assert [e.count for e in events] == [1]
    # The machine was off on day 1.
    _on_day(monkeypatch, 2)
    _job(db, settings)
    _job(db, settings)
    assert [e.count for e in events] == [1, 2]
    _on_day(monkeypatch, 3)
    _job(db, settings)
    assert [e.count for e in events] == [1, 2]


def test_after_a_week_without_the_job_nothing_goes_unannounced(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The machine was off for twelve days: the records whose day came meanwhile were
    never announced. The job gives them a week first, and then they go."""
    events: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, events.append)
    told = _deleted_athlete(admin_client, db, "Названий", 83)  # its day: day 7
    missed = _deleted_athlete(admin_client, db, "Пропущений", 81)  # day 9
    late = _deleted_athlete(admin_client, db, "Пізній", 78)  # day 12

    _job(db, settings)
    assert [e.count for e in events] == [1]

    _on_day(monkeypatch, 12)
    assert _job(db, settings, every_day=False)[seed.club.id].total == 0
    assert all(_exists(db, i) for i in (told, missed, late))
    assert [e.count for e in events] == [1, 3]
    marks = _audit(db, action=trash.AUDIT_HOLD, entity_type=trash.AUDIT_ENTITY)
    assert marks[-1].changes["days"] == [90, 90]
    assert marks[-1].entity_id == (club_day() + timedelta(days=12)).isoformat()
    assert _items(admin_client)[missed]["days_left"] == 7

    _on_day(monkeypatch, 18)
    assert _job(db, settings)[seed.club.id].total == 0
    _on_day(monkeypatch, 19)
    assert _job(db, settings)[seed.club.id].counts == {"athlete": 3}
    # The next day is a usual one again: no new hold.
    _on_day(monkeypatch, 20)
    _job(db, settings)
    assert len(_audit(db, action=trash.AUDIT_HOLD, entity_type=trash.AUDIT_ENTITY)) == 2


def test_a_letter_that_was_not_sent_is_made_up_for_by_the_next_one(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Flaky(_Mailer):
        works = False

        def send(self, *args: Any) -> bool:
            return super().send(*args) if self.works else False

    mailer = Flaky()
    monkeypatch.setattr(trash, "mailer_for", lambda *_a: mailer)
    events: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, events.append)
    seed.admin.email = "admin@example.org"
    db.commit()
    _deleted_athlete(admin_client, db, "Перший", 83)
    _deleted_athlete(admin_client, db, "Другий", 82)

    # Day 0: the mail does not work. The event is out; no letter, and no mark of one.
    _job(db, settings)
    assert [e.count for e in events] == [1] and mailer.sent == []
    marks = _audit(db, action="notice", entity_type="trash")
    assert [m.changes["channel"][1] for m in marks] == ["event"]

    # Day 1: it works again. The event is about the new record only, the letter about both.
    mailer.works = True
    _on_day(monkeypatch, 1)
    _job(db, settings)
    _job(db, settings)
    assert [e.count for e in events] == [1, 1]
    ((_to, _subject, text),) = mailer.sent
    assert "2 записи буде видалено назавжди протягом 7 днів." in text


def test_a_purge_that_breaks_is_an_answer_not_a_server_error(
    admin_client: TestClient, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    athlete_id, keys = _with_documents(admin_client)
    assert admin_client.delete(f"/api/v1/athletes/{athlete_id}").status_code == 204
    spec = registry.get("athletes")
    assert spec is not None
    kinds = spec.extensions[TRASH_EXTENSION_POINT]
    index = next(i for i, k in enumerate(kinds) if k.key == "athlete")

    def purge(session: Session, ctx: ClubContext, a: Athlete) -> None:
        _purge_athlete(session, ctx, a)
        session.flush()
        raise RuntimeError("a secret that must not reach the log")

    kinds[index] = replace(kinds[index], purge=purge)
    r = admin_client.delete(f"{TRASH}/athlete/{athlete_id}")
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["errors"] == {"_": "trash.error.failed"}
    web = admin_client.post(f"/admin/trash/athlete/{athlete_id}/purge", follow_redirects=False)
    assert web.status_code == 303 and web.headers["location"] == "/admin/trash"
    assert "Запис залишився серед видалених без змін" in admin_client.get("/admin/trash").text
    # The record is whole, with its documents and their scans.
    assert _exists(db, athlete_id) and _rows(db, athlete_id) == (2, 1)
    storage = current_storage()
    assert [storage.exists(k) for k in keys] == [True, True, True]
    assert "RuntimeError" in caplog.text and "a secret" not in caplog.text


def test_purge_all_does_not_guess_why_a_record_stayed(
    admin_client: TestClient, db: Session
) -> None:
    broken = _deleted_athlete(admin_client, db, "Зламаний", 3)
    fine = _deleted_athlete(admin_client, db, "Справний", 2)
    spec = registry.get("athletes")
    assert spec is not None
    kinds = spec.extensions[TRASH_EXTENSION_POINT]
    index = next(i for i, k in enumerate(kinds) if k.key == "athlete")

    def purge(session: Session, ctx: ClubContext, a: Athlete) -> None:
        if a.id == broken:
            raise RuntimeError("not a reference from another record")
        _purge_athlete(session, ctx, a)

    kinds[index] = replace(kinds[index], purge=purge)
    r = _purge_all_on_page(admin_client)
    assert r.status_code == 303
    page = admin_client.get("/admin/trash").text
    assert "Частину записів видалити не вдалося" in page
    assert "посилаються інші записи" not in page
    assert _exists(db, broken) and not _exists(db, fine)
    failed = [r for r in _audit(db, action="purge", entity_type="trash") if r.entity_id == broken]
    assert [r.summary for r in failed] == ["manual, all: failed, athlete, RuntimeError"]


def test_the_marks_of_the_job_have_names_on_the_audit_page(
    admin_client: TestClient, db: Session, settings: Settings
) -> None:
    _deleted_athlete(admin_client, db, "Сьомий", 83)
    _job(db, settings)
    page = admin_client.get("/admin/audit?entity_type=trash").text
    assert "Нагадування" in page and "Відлік перед автоматичним видаленням" in page
    assert "Видалені записи" in page


# ---- after the independent review: what the confirm counted, notices that reach nobody ----


def test_purge_all_takes_only_what_the_confirm_counted(
    admin_client: TestClient, db: Session
) -> None:
    """The administrator saw «2 записи»; meanwhile somebody deleted another athlete,
    expecting to restore it within 90 days. The click removes the two, not the third."""
    first = _deleted_athlete(admin_client, db, "Перший", 3)
    second = _deleted_athlete(admin_client, db, "Другий", 2)
    page = admin_client.get("/admin/trash").text
    assert "Буде видалено назавжди 2 записи (Спортсмен: 2)." in page
    match = UNTIL_RE.search(page)
    assert match and match.group(1)

    newer = athlete(admin_client, "Щойно", None)
    assert admin_client.delete(f"/api/v1/athletes/{newer}").status_code == 204
    r = admin_client.post(
        "/admin/trash/purge-all", data={"until": match.group(1)}, follow_redirects=False
    )
    assert r.status_code == 303
    assert not _exists(db, first) and not _exists(db, second)
    assert _exists(db, newer)
    (summary,) = _audit(db, action="purge", entity_type="trash")
    assert summary.summary == "manual, all: athlete=2; failed=0"

    # The API in the same way: ``purge_until`` of the list the decision was made on.
    until = admin_client.get(TRASH).json()["purge_until"]
    assert until
    latest = athlete(admin_client, "Найновіший", None)
    assert admin_client.delete(f"/api/v1/athletes/{latest}").status_code == 204
    r = admin_client.post(f"{TRASH}/purge-all", params={"until": until})
    assert r.json() == {"purged": {"athlete": 1}, "failed": 0, "kept": 0}
    assert not _exists(db, newer) and _exists(db, latest)


def test_purge_all_without_the_moment_of_the_confirm_removes_nothing(
    admin_client: TestClient, db: Session
) -> None:
    gone = _deleted_athlete(admin_client, db, "Без часу", 3)
    for data in ({}, {"until": ""}, {"until": "not a moment"}):
        r = admin_client.post("/admin/trash/purge-all", data=data, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/admin/trash"
    assert "Список видалених записів змінився" in admin_client.get("/admin/trash").text
    assert admin_client.post(f"{TRASH}/purge-all").status_code == 422
    assert _exists(db, gone)
    assert _audit(db, action="purge") == []


def test_a_notice_that_reaches_nobody_does_not_count(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The notice reaches nobody and the club has no mail: nobody can be told, so
    nothing goes and the page promises nothing. When a letter finally reaches the
    administrators, the record goes seven days later."""
    _nobody_receives(monkeypatch)
    monkeypatch.setattr(trash, "mailer_for", lambda *_a: None)
    due = _deleted_athlete(admin_client, db, "Непопереджений", 91)

    data = admin_client.get(TRASH).json()
    assert data["retention"]["automatic"] is False
    assert _items(admin_client)[due]["days_left"] is None
    assert 'data-trash-retention="idle"' in admin_client.get("/admin/trash").text

    for day_ in (0, 8, 15):
        _on_day(monkeypatch, day_)
        assert _job(db, settings)[seed.club.id].total == 0
        assert _exists(db, due)
    assert _audit(db, action=trash.AUDIT_NOTICE) == []

    # The club gets mail: the letter is the notice, and the record goes a week later.
    mailer = _Mailer()
    monkeypatch.setattr(trash, "mailer_for", lambda *_a: mailer)
    seed.admin.email = "admin@example.org"
    db.commit()
    assert admin_client.get(TRASH).json()["retention"]["automatic"] is True
    _on_day(monkeypatch, 16)
    assert _job(db, settings)[seed.club.id].total == 0
    assert len(mailer.sent) == 1 and _exists(db, due)
    marks = _audit(db, action=trash.AUDIT_NOTICE)
    assert [m.changes["channel"][1] for m in marks] == [trash.NOTICE_MAIL]
    _on_day(monkeypatch, 22)
    assert _job(db, settings)[seed.club.id].total == 0
    _on_day(monkeypatch, 23)
    assert _job(db, settings)[seed.club.id].counts == {"athlete": 1}
    assert not _exists(db, due)


def test_the_event_is_marked_only_when_the_notice_reaches_somebody(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _nobody_receives(monkeypatch)
    _deleted_athlete(admin_client, db, "Сьомий", 83)
    _job(db, settings)
    assert _audit(db, action=trash.AUDIT_NOTICE) == []
    svc = TrashService(
        db, ClubContext(seed.club.id, Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN))
    )
    assert svc.notify_expiring() == 0
    assert svc.can_notify(settings) is False


# ---- checks added by the QA review ---------------------------------------------------------


def _deleted_on_club_day(client: TestClient, db: Session, last: str, days_ago: int) -> str:
    """An athlete deleted at noon of the club's day ``days_ago`` days before today: the
    day does not depend on the hour the suite runs at (daylight saving time)."""
    athlete_id = athlete(client, last, None)
    assert client.delete(f"/api/v1/athletes/{athlete_id}").status_code == 204
    _set_deleted_at(db, athlete_id, _at_club_time(club_day() - timedelta(days=days_ago), 12, 0))
    return athlete_id


def test_the_letter_goes_to_the_administrators_of_this_club_only_with_a_link(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mailer = _Mailer()
    monkeypatch.setattr(trash, "mailer_for", lambda *_a: mailer)
    seed.admin.email = "admin@example.org"
    seed.coach.email = "coach@example.org"
    # An administrator of another club, and a switched-off administrator of this one.
    other = Club(name="Other Club", slug="other-club-mail")
    db.add(other)
    db.flush()
    for username, email, club_id, active in (
        ("other-admin", "other-admin@example.org", other.id, True),
        ("gone-admin", "gone-admin@example.org", seed.club.id, False),
    ):
        user = User(
            username=username,
            display_name=username,
            email=email,
            password_hash="x",
            is_active=active,
        )
        db.add(user)
        db.flush()
        db.add(UserClub(user_id=user.id, club_id=club_id, role=Role.ADMIN.value))
    db.commit()
    _deleted_on_club_day(admin_client, db, "Сьомий", 83)

    with_link = settings.model_copy(update={"public_url": "https://club.example.test/"})
    _job(db, with_link)
    ((to, _subject, text),) = mailer.sent
    assert to == "admin@example.org"
    assert "https://club.example.test/admin/trash" in text
    assert "1 запис буде видалено назавжди протягом 7 днів." in text


def test_purge_all_reads_the_moment_in_any_offset_as_the_same_moment(
    admin_client: TestClient, db: Session
) -> None:
    """``until`` is an ISO moment: the same moment written with the club's offset
    (+03:00) must not take along a record deleted after it."""
    seen = _deleted_athlete(admin_client, db, "Побачений", 1)
    later = _deleted_athlete(admin_client, db, "Пізніший", 1)
    moment = SESSION_MOMENT - timedelta(hours=3)
    _set_deleted_at(db, seen, moment)
    _set_deleted_at(db, later, moment + timedelta(hours=1))

    until = moment.astimezone(timezone(timedelta(hours=3))).isoformat()
    r = admin_client.post(f"{TRASH}/purge-all", params={"until": until})
    assert r.status_code == 200
    assert r.json() == {"purged": {"athlete": 1}, "failed": 0, "kept": 0}
    assert not _exists(db, seen) and _exists(db, later)


# ---- when the notice of before counts for nothing --------------------------------------------


def _hold_marks(db: Session) -> list[AuditLog]:
    return _audit(db, action=trash.AUDIT_HOLD, entity_type=trash.AUDIT_ENTITY)


def test_a_restored_copy_gives_a_week_again(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The copy brought back records that were announced, and removed, before: somebody
    may have restored it for these very records."""
    events: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, events.append)
    back = _deleted_athlete(admin_client, db, "Повернений", 91)
    _announced(db, seed.club.id)
    db.add(
        AuditLog(
            id=new_id(),
            action="backup",
            entity_type="backup",
            summary="restored",
            created_at=utcnow(),
        )
    )
    db.commit()
    assert _items(admin_client)[back]["days_left"] == 7
    assert _job(db, settings)[seed.club.id].total == 0
    assert _exists(db, back) and [e.count for e in events] == [1]
    for day_ in (1, 6):
        _on_day(monkeypatch, day_)
        assert _job(db, settings)[seed.club.id].total == 0
    _on_day(monkeypatch, 7)
    assert _job(db, settings)[seed.club.id].counts == {"athlete": 1}
    assert len(_hold_marks(db)) == 2 and len(events) == 1


@pytest.mark.parametrize(("off", "held"), [(3, False), (4, True), (7, True), (200, True)])
def test_an_announced_record_waits_when_the_program_was_off(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
    off: int,
    held: bool,
) -> None:
    """Announced, but for the last ``off`` days before its day nobody could open the page
    and restore it: the program did not run. A break of up to three days (a long weekend)
    leaves the hold as it was; the whole week of the notice does not."""
    told = _deleted_athlete(admin_client, db, "Названий", 83)  # announced today, its day: 7
    _job(db, settings)
    for day_ in range(1, 8 - off):
        _on_day(monkeypatch, day_)
        assert _job(db, settings)[seed.club.id].total == 0
    back = max(off, 7)
    _on_day(monkeypatch, back)
    assert _job(db, settings, every_day=False)[seed.club.id].total == (0 if held else 1)
    assert _exists(db, told) is held
    if held:
        assert _items(admin_client)[told]["days_left"] == 7
        _on_day(monkeypatch, back + 7)
        assert _job(db, settings)[seed.club.id].total == 1


def test_a_clock_that_was_ahead_neither_removes_nor_blocks(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[TrashPurgeSoon] = []
    bus.subscribe(TrashPurgeSoon, events.append)
    told = _deleted_athlete(admin_client, db, "Названий", 83)
    _job(db, settings)
    _on_day(monkeypatch, 400)
    assert _job(db, settings, every_day=False)[seed.club.id].total == 0
    assert _exists(db, told)
    # The clock is right again: the marks of days that have not come are not looked at.
    _on_day(monkeypatch, 1)
    assert _items(admin_client)[told]["days_left"] == 7
    said = len(events)
    assert _job(db, settings)[seed.club.id].total == 0
    assert len(events) == said + 1
    _on_day(monkeypatch, 7)
    assert _job(db, settings)[seed.club.id].total == 0
    _on_day(monkeypatch, 8)
    assert _job(db, settings)[seed.club.id].total == 1


def test_a_mark_of_a_day_to_come_does_not_stop_the_removal(
    admin_client: TestClient, db: Session, settings: Settings, seed: Seed
) -> None:
    due = _deleted_athlete(admin_client, db, "Давній", 90)
    _announced(db, seed.club.id)
    ahead = (club_day() + timedelta(days=300)).isoformat()
    marks = {
        trash.AUDIT_HOLD: {"days": [90, 90]},
        trash.AUDIT_NOTICE: {"channel": [None, trash.NOTICE_EVENT]},
    }
    for action, changes in marks.items():
        db.add(
            AuditLog(
                id=new_id(),
                club_id=seed.club.id,
                action=action,
                entity_type=trash.AUDIT_ENTITY,
                entity_id=ahead,
                changes=changes,
                created_at=utcnow() + timedelta(days=300),
            )
        )
    db.commit()
    assert _items(admin_client)[due]["days_left"] == 0
    assert _job(db, settings)[seed.club.id].total == 1


def test_a_notice_from_before_the_hold_does_not_count(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shorter term, and nobody can be told about it: the notice given under the former
    term did not speak of these records."""
    young = _deleted_athlete(admin_client, db, "Молодий", 40)
    _deleted_athlete(admin_client, db, "Названий", 83)
    _job(db, settings)  # the notice is about the other one
    assert _set(admin_client, "core.trash_days", 30) == 200
    _nobody_receives(monkeypatch)
    monkeypatch.setattr(trash, "mailer_for", lambda *_a: None)
    for day_ in (1, 7, 8, 9):
        _on_day(monkeypatch, day_)
        assert _job(db, settings)[seed.club.id].total == 0
    assert _exists(db, young)
