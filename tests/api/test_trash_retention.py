"""Deleted records: the club's retention, the days left, removal for good of one record
and of all, the daily job and the notice seven days before.

On ``main`` no module gives its kinds a ``purge`` yet (the modules' ``trash.py`` are not
part of this change), so the tests give the athlete the purge its module already has
(``AthleteService.purge``) and a member club the plain one: exactly the two lines the
modules add.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import clock, timezones, trash
from app.core.audit.service import bind_actor
from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.db import get_db
from app.core.events.bus import bus
from app.core.models import AuditLog, Club, Role
from app.core.modules.registry import registry
from app.core.rbac.permissions import resources
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import current_storage
from app.core.tenancy import NotFound
from app.core.trash import (
    AUTO_ACTOR_NAME,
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
from tests.conftest import SESSION_MOMENT, Seed, club_day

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
    """The athlete and the member club can be purged; every other kind stays as it is."""
    spec = registry.get("athletes")
    assert spec is not None
    kinds = spec.extensions[TRASH_EXTENSION_POINT]
    before = list(kinds)
    for i, kind in enumerate(before):
        if kind.key == "athlete" and kind.purge is None:
            kinds[i] = replace(kind, purge=_purge_athlete, purge_note=_athlete_note)
        elif kind.key == "member_club" and kind.purge is None:
            kinds[i] = replace(kind, purge=purge_row)
    yield
    kinds[:] = before


def _ago(days: int) -> datetime:
    return SESSION_MOMENT - timedelta(days=days)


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


def _exists(db: Session, athlete_id: str) -> bool:
    db.expire_all()
    return db.get(Athlete, athlete_id) is not None


def _set(client: TestClient, key: str, value: object) -> int:
    return client.put(OPTIONS, json={"key": key, "value": value}).status_code


def _items(client: TestClient) -> dict[str, dict]:
    data = client.get(TRASH).json()
    return {i["id"]: i for i in data["items"]}


def _job(db: Session, settings: Settings) -> dict[str, trash.PurgeReport]:
    db.expire_all()
    with get_db().session() as session:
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
    assert admin_client.get(TRASH).json()["retention"] == {"enabled": True, "days": 90}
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
    assert admin_client.get(TRASH).json()["retention"] == {"enabled": True, "days": 90}

    assert _set(admin_client, "core.trash_days", 30) == 200
    assert _set(admin_client, "core.trash_purge", False) == 200
    assert admin_client.get(TRASH).json()["retention"] == {"enabled": False, "days": 30}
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
    assert coach_client.post(f"{TRASH}/purge-all").status_code == 403
    web = coach_client.post(f"/admin/trash/athlete/{athlete_id}/purge", follow_redirects=False)
    assert web.status_code == 403
    assert coach_client.post("/admin/trash/purge-all", follow_redirects=False).status_code == 403
    # Nobody without a session either.
    assert client.delete(f"{TRASH}/athlete/{athlete_id}").status_code in (401, 403)
    assert client.post(f"{TRASH}/purge-all").status_code in (401, 403)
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

    r = admin_client.post(f"{TRASH}/purge-all")
    assert r.status_code == 200, r.text
    assert r.json() == {"purged": {"athlete": 2, "member_club": 1}, "failed": 0}
    assert not _exists(db, first) and not _exists(db, second)
    assert db.get(MemberClub, hall) is None
    assert set(_items(admin_client)) == {t["id"]}

    # One entry with the counts, next to the entries of the records.
    (summary,) = _audit(db, action="purge", entity_type="trash")
    assert summary.summary == "manual, all: athlete=2, member_club=1; failed=0"
    assert summary.actor_id is not None
    assert len(_audit(db, action="purge", entity_type="athlete")) == 2

    # Nothing left that can go: nothing happens and nothing is written.
    assert admin_client.post(f"{TRASH}/purge-all").json() == {"purged": {}, "failed": 0}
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

    reports = _job(db, settings)
    assert reports[seed.club.id].counts == {"athlete": 1} and reports[seed.club.id].failed == 0
    assert not _exists(db, athlete_id)
    assert _exists(db, young) and _exists(db, live)
    storage = current_storage()
    assert [storage.exists(k) for k in keys] == [False, False, False]

    # The audit log says it was automatic: nobody's name on the record, and one entry
    # with the counts.
    (row,) = _audit(db, action="purge", entity_type="athlete", entity_id=athlete_id)
    assert row.actor_id is None and row.actor_name == AUTO_ACTOR_NAME
    (summary,) = _audit(db, action="purge", entity_type="trash")
    assert summary.summary == "automatic, 90 days: athlete=1; failed=0"
    assert summary.actor_name == AUTO_ACTOR_NAME

    # A second run (a restart, another worker) removes nothing more and writes nothing.
    assert _job(db, settings)[seed.club.id].total == 0
    assert len(_audit(db, action="purge", entity_type="trash")) == 1
    assert _exists(db, young)


def test_the_job_follows_the_days_the_club_chose(
    admin_client: TestClient, db: Session, settings: Settings
) -> None:
    older = _deleted_athlete(admin_client, db, "Сорок", 40)
    assert _set(admin_client, "core.trash_days", 41) == 200
    _job(db, settings)
    assert _exists(db, older)
    assert _set(admin_client, "core.trash_days", 40) == 200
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

    reports = _job(db, settings)
    assert set(reports) == {seed.club.id}
    assert not _exists(db, mine)
    assert _exists(db, their_id)

    # And an administrator of this club reaches neither the record nor its purge.
    assert their_id not in _items(admin_client)
    assert admin_client.delete(f"{TRASH}/athlete/{their_id}").status_code == 404
    admin_client.post(f"{TRASH}/purge-all")
    assert _exists(db, their_id)
    ours = Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN)
    with pytest.raises(NotFound):
        TrashService(db, ClubContext(seed.club.id, ours)).purge("athlete", their_id)

    # With its own option on, its own run takes its own record.
    bind_actor(db, admin)
    trash.ClubOptions(db, other.id).reset("core.trash_purge", admin)
    db.commit()
    bind_actor(db, Actor(None, "test", None, None))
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
    _deleted_athlete(admin_client, db, "Рано", 82)
    _deleted_athlete(admin_client, db, "Пізно", 84)
    t = _tournament(admin_client, name="Кубок літа")
    assert admin_client.delete(f"/api/v1/tournaments/{t['id']}").status_code == 204

    _job(db, settings)
    (event,) = events
    assert (event.club_id, event.count, event.days) == (seed.club.id, 2, 7)
    assert event.purge_on == club_day() + timedelta(days=7)
    # A letter to the administrator only, never to a coach.
    ((to, subject, text),) = mailer.sent
    assert to == "admin@example.org"
    assert subject == "Видалені записи: скоро остаточне видалення"
    assert "2 записи буде видалено назавжди через 7 днів." in text
    assert "Видалені записи" in text

    # The same day again: nothing more is said.
    _job(db, settings)
    _job(db, settings)
    assert len(events) == 1 and len(mailer.sent) == 1
    assert len(_audit(db, action="notice", entity_type="trash")) == 1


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
    assert job.id == "core.trash_retention"
    assert job.cron == {"hour": 4, "minute": 10}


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

    monkeypatch.setattr(clock, "_utcnow", lambda: SESSION_MOMENT + timedelta(days=1))
    _job(db, settings)
    _job(db, settings)
    assert [e.count for e in events] == [1, 2]
    assert events[1].purge_on == club_day() + timedelta(days=8)
    assert len(_audit(db, action="notice", entity_type="trash")) == 2
    assert _exists(db, first)

    # Seven days after its notice the first record goes, and not a day earlier.
    monkeypatch.setattr(clock, "_utcnow", lambda: SESSION_MOMENT + timedelta(days=6))
    _job(db, settings)
    assert _exists(db, first)
    monkeypatch.setattr(clock, "_utcnow", lambda: SESSION_MOMENT + timedelta(days=7))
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
    for _ in range(2):
        r = admin_client.post("/admin/trash/purge-all", follow_redirects=False)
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
