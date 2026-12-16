"""The rows of an exchange import: each is committed on its own, a row that fails does
not undo the others, and an import that cannot go on says so and keeps the package.

Everything goes through the real routes. A handler is made to refuse or to raise where a
test needs a row to fail; the database is looked at through another connection.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core import db as core_db
from app.core.config import Settings
from app.core.db import get_db
from app.core.models import AuditLog, ChangeRequest, ChangeStatus
from app.core.storage import key_area
from app.modules.athletes.models import Athlete
from app.modules.exchange.extensions import Applied, FieldHandler
from app.modules.exchange.models import ExchangeLink, ImportRecord, PendingUpload
from app.modules.exchange.service import ExchangeService
from app.modules.medical.models import MedicalCertificate
from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_exchange import _export, _preview, _rich_athlete, other_installation
from tests.api.test_member_clubs import _club
from tests.api.test_shop_import import _png
from tests.conftest import Seed

COMMIT = "/api/v1/exchange/import/commit"
LASTS = ("Перший", "Другий", "Третій")


def _values(column: Any, *where: Any) -> list[Any]:
    """What is committed: the column as another connection reads it."""
    with get_db().session() as other:
        return sorted(other.scalars(select(column).where(*where)), key=str)


def _count(model: Any, *where: Any) -> int:
    with get_db().session() as other:
        return int(other.scalar(select(func.count()).select_from(model).where(*where)) or 0)


def _stored_files(uploads: Path) -> set[str]:
    """Keys of the files in the storage."""
    return {p.relative_to(uploads).as_posix() for p in uploads.rglob("*") if p.is_file()}


def _body(prev: dict[str, Any], target: str | None, action: str = "create") -> dict[str, Any]:
    return {
        "token": prev["token"],
        "actions": {row["source_id"]: action for row in prev["rows"]},
        "columns": prev["importable_columns"],
        "target_member_club_id": target,
    }


class Trouble:
    """Makes the handler that writes the athlete misbehave on chosen rows, after it has
    done its work: ``at[2] = RuntimeError(...)`` raises on the second row, ``at[2] =
    Applied("error")`` refuses it. ``written`` lists the athlete each row wrote."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.at: dict[int, Exception | Applied] = {}
        self.written: list[str | None] = []
        handlers = ExchangeService.handlers
        trouble = self

        def with_trouble(self: ExchangeService) -> list[FieldHandler]:
            found = list(handlers(self))
            core = next(h for h in found if h.creates_athlete)

            def apply(*args: Any) -> Applied:
                result = core.apply(*args)  # the row is written...
                trouble.written.append(result.athlete_id)
                what = trouble.at.get(len(trouble.written))
                if isinstance(what, Exception):
                    raise what  # ...and then something breaks
                return what or result

            return [replace(h, apply=apply) if h is core else h for h in found]

        monkeypatch.setattr(ExchangeService, "handlers", with_trouble)


@pytest.fixture
def trouble(monkeypatch: pytest.MonkeyPatch) -> Trouble:
    return Trouble(monkeypatch)


def _locked() -> OperationalError:
    return OperationalError("INSERT", {}, sqlite3.OperationalError("database is locked"))


# ---- a row that fails does not undo the others ----------------------------------------------


def test_a_row_that_raises_counts_as_an_error_and_the_import_goes_on(
    admin_client: TestClient,
    tmp_path: Path,
    template_db: Path,
    trouble: Trouble,
    caplog: pytest.LogCaptureFixture,
) -> None:
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        prev = _preview(b, data)
        trouble.at[2] = RuntimeError("the second row breaks")
        with caplog.at_level(logging.ERROR, logger="app.modules.exchange.service"):
            r = b.post(COMMIT, json=_body(prev, target))
        assert r.status_code == 200, r.text
        assert r.json() == {"created": 2, "updated": 0, "proposed": 0, "skipped": 0, "errors": 1}
        # The rows around the broken one are there whole; of the broken one nothing is.
        assert all(trouble.written) and len(trouble.written) == 3
        assert _values(Athlete.id) == sorted([trouble.written[0], trouble.written[2]])
        assert _count(MedicalCertificate) == 2 and _count(ExchangeLink) == 2
        # Nor a file: everything in the storage belongs to a record.
        assert _stored_files(tmp_path / "other" / "uploads") == set(
            _values(MedicalCertificate.file_key)
        )
        # The import is recorded as usual, with the error in its counts.
        (counts,) = _values(ImportRecord.counts)
        assert counts == r.json()
        (summary,) = _values(AuditLog.summary, AuditLog.action == "import")
        assert "created=2" in summary and "errors=1" in summary
        assert _count(PendingUpload) == 0  # done: the package is not kept
        # The log names the row by its id in the package and nothing of the person.
        broken = prev["rows"][1]["source_id"]
        logged = [r for r in caplog.records if "the row" in r.getMessage()]
        assert [r.getMessage() for r in logged] == [f"Exchange import: the row {broken} failed"]
        assert logged[0].exc_info is not None  # with the traceback
        session.rollback()


def test_the_log_of_a_failed_row_quotes_no_value_of_the_row(
    admin_client: TestClient,
    tmp_path: Path,
    template_db: Path,
    trouble: Trouble,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A database error, as SQLAlchemy words it, quotes the statement and the values
    bound into it. The log gets what the driver said, and the traceback."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS[:2]])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Branch")
        statement = "INSERT INTO athlete (last_name) VALUES (?)"
        cause = sqlite3.IntegrityError("UNIQUE constraint failed: athlete.id")
        trouble.at[1] = IntegrityError(statement, ("Secret Surname",), cause)
        with caplog.at_level(logging.ERROR, logger="app.modules.exchange.service"):
            r = b.post(COMMIT, json=_body(_preview(b, data), target))
        assert r.status_code == 200 and (r.json()["created"], r.json()["errors"]) == (1, 1)
        assert "UNIQUE constraint failed: athlete.id" in caplog.text
        assert "in _apply_row" in caplog.text  # and where it happened
        assert "Secret Surname" not in caplog.text and statement not in caplog.text
        session.rollback()


def test_a_refused_row_gives_up_what_it_wrote(
    admin_client: TestClient, tmp_path: Path, template_db: Path, trouble: Trouble
) -> None:
    """A row whose athlete the handler refuses after writing counts as an error and
    leaves nothing behind; the rows around it are imported, and so is the record."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        trouble.at[2] = Applied("error", None, "exchange.error.field")
        r = b.post(COMMIT, json=_body(_preview(b, data), target))
        assert r.status_code == 200, r.text
        assert (r.json()["created"], r.json()["errors"]) == (2, 1)
        assert _values(Athlete.id) == sorted([trouble.written[0], trouble.written[2]])
        assert _count(MedicalCertificate) == 2 and _count(ExchangeLink) == 2
        assert _count(ImportRecord) == 1
        session.rollback()


def test_a_proposed_row_keeps_its_proposal_and_the_administrator_is_told(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    """A coach who may only propose: the row leaves its savepoint early, what it wrote
    (the change request) stays, and the notice about it is queued: the subscriber, in a
    session of its own, is told when the request is really committed."""
    mine = _club(admin_client, "Моя", [seed.coach.id])
    aid = admin_client.post("/api/v1/athletes", json={**ADULT, "member_club": mine}).json()["id"]
    data = _export(
        admin_client, [aid], columns=["full_name", "birth_date"], files=[], passphrase=None
    )
    db.execute(Athlete.__table__.update().values(deleted_at=func.now()))  # gone locally
    db.commit()
    set_level(admin_client, seed, "exchange", "write")
    set_level(admin_client, seed, "athlete.core", "propose")
    prev = _preview(coach_client, data, "")
    r = coach_client.post(COMMIT, json={**_body(prev, mine), "columns": []})
    assert r.status_code == 200 and r.json()["proposed"] == 1, r.text
    waiting = ChangeRequest.status == ChangeStatus.PENDING.value
    assert _count(ChangeRequest, waiting, ChangeRequest.requested_by == seed.coach.id) == 1
    assert _count(Athlete, Athlete.deleted_at.is_(None)) == 0 and _count(ImportRecord) == 1
    told = (Delivery.kind == delivery.CHANGE_KIND, Delivery.recipient_user_id == seed.admin.id)
    assert _count(Delivery, *told) == 1


def test_the_notices_of_proposed_rows_do_not_depend_on_a_row_that_fails(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session, trouble: Trouble
) -> None:
    """Three rows a coach may only propose, and the second raises. Its change request is
    gone with it; the other two are stored, each with its own row, and the administrator
    is told about each of them once."""
    mine = _club(admin_client, "Моя", [seed.coach.id])
    ids = []
    for last in LASTS:
        r = admin_client.post(
            "/api/v1/athletes", json={**ADULT, "last_name": last, "member_club": mine}
        )
        ids.append(r.json()["id"])
    data = _export(
        admin_client, ids, columns=["full_name", "birth_date"], files=[], passphrase=None
    )
    db.execute(Athlete.__table__.update().values(deleted_at=func.now()))  # gone locally
    db.commit()
    set_level(admin_client, seed, "exchange", "write")
    set_level(admin_client, seed, "athlete.core", "propose")
    prev = _preview(coach_client, data, "")
    trouble.at[2] = RuntimeError("the second row breaks")
    r = coach_client.post(COMMIT, json={**_body(prev, mine), "columns": []})
    assert r.status_code == 200, r.text
    assert r.json() == {"created": 0, "updated": 0, "proposed": 2, "skipped": 0, "errors": 1}
    waiting = ChangeRequest.status == ChangeStatus.PENDING.value
    assert _count(ChangeRequest, waiting, ChangeRequest.requested_by == seed.coach.id) == 2
    told = (Delivery.kind == delivery.CHANGE_KIND, Delivery.recipient_user_id == seed.admin.id)
    assert _count(Delivery, *told) == 2
    assert _count(ImportRecord) == 1


# ---- row by row -------------------------------------------------------------------------------


def _write_lock_is_free() -> bool:
    """Could another request write right now? Asked without waiting."""
    other = sqlite3.connect(str(get_db().engine.url.database), timeout=0)
    try:
        other.execute("BEGIN IMMEDIATE")
        other.execute("ROLLBACK")
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        other.close()


def test_the_write_lock_is_free_between_the_rows(
    admin_client: TestClient, tmp_path: Path, template_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An import of a hundred athletes must not shut every other writer out for its
    whole length: each row is its own transaction."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        prev = _preview(b, data)
        between: list[bool] = []
        inside: list[bool] = []
        apply_row, link = ExchangeService._apply_row, ExchangeService._link

        def before_a_row(self: ExchangeService, *args: Any) -> str:
            between.append(_write_lock_is_free())
            return apply_row(self, *args)

        def at_the_end_of_a_row(self: ExchangeService, *args: Any) -> None:
            inside.append(_write_lock_is_free())
            link(self, *args)

        monkeypatch.setattr(ExchangeService, "_apply_row", before_a_row)
        monkeypatch.setattr(ExchangeService, "_link", at_the_end_of_a_row)
        r = b.post(COMMIT, json=_body(prev, target))
        assert r.status_code == 200 and r.json()["created"] == 3, r.text
        assert inside == [False, False, False]  # a row that is being written holds the lock
        assert between == [True, True, True]  # and lets it go before the next one
        session.rollback()


def test_photos_survive_a_row_that_fails(
    admin_client: TestClient, settings: Settings, trouble: Trouble
) -> None:
    """Two athletes with photos get new ones from a package; the second row fails. The
    first has the new photo and its old files are gone; the second keeps the old photo,
    and the new files written for it are gone. No photo is named and missing."""
    red, blue = _png((200, 30, 30)), _png((30, 30, 200))

    def photo(athlete_id: str, last: str, image: bytes) -> None:
        r = admin_client.post(
            f"/athletes/{athlete_id}/edit",
            data={**ADULT, "last_name": last},
            files={"photo": ("p.png", image, "image/png")},
            follow_redirects=False,
        )
        assert r.status_code == 303, r.text

    def keys() -> dict[str, tuple[str, str]]:
        with get_db().session() as other:
            rows = other.execute(select(Athlete.id, Athlete.photo_key, Athlete.photo_thumb_key))
            return {id_: (full, thumb) for id_, full, thumb in rows}

    people = {}
    for last in LASTS[:2]:
        r = admin_client.post("/api/v1/athletes", json={**ADULT, "last_name": last})
        people[r.json()["id"]] = last
        photo(r.json()["id"], last, red)
    ids = list(people)
    data = _export(
        admin_client, ids, columns=["full_name", "birth_date"], files=["photo"], passphrase=None
    )
    for athlete_id, last in people.items():  # the club changed the photos since the export
        photo(athlete_id, last, blue)
    before = keys()
    prev = _preview(admin_client, data, "")
    assert [row["status"] for row in prev["rows"]] == ["duplicate", "duplicate"]
    kept, failed = (row["source_id"] for row in prev["rows"])
    trouble.at[2] = RuntimeError("the second row breaks")
    r = admin_client.post(COMMIT, json=_body(prev, None, "update"))
    assert r.status_code == 200, r.text
    assert (r.json()["updated"], r.json()["errors"]) == (1, 1)

    after = keys()
    assert after[failed] == before[failed]  # rolled back with its row
    assert not set(after[kept]) & set(before[kept])  # the photo of the package
    for athlete_id in ids:
        for size in ("", "?size=thumb"):
            assert admin_client.get(f"/athletes/{athlete_id}/photo{size}").status_code == 200
    # In the storage: exactly the four files the two athletes name. The replaced files
    # of the first went after its commit; the files written for the second went with it.
    named = {key for pair in after.values() for key in pair}
    area = key_area(next(iter(named)))
    photos = {key for key in _stored_files(settings.uploads_dir) if key_area(key) == area}
    assert photos == named


# ---- an import that cannot go on --------------------------------------------------------------


def test_an_import_that_cannot_go_on_records_what_it_did_and_keeps_the_package(
    admin_client: TestClient, tmp_path: Path, template_db: Path, trouble: Trouble
) -> None:
    """The database is busy (or the session is beyond use): no point in trying the rows
    that follow. What was imported stays and is recorded, the answer is a message and
    not a bare failure, and the same package can be imported again."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        prev = _preview(b, data)
        first, second, third = (row["source_id"] for row in prev["rows"])

        # Through the page: the second row meets a locked database.
        trouble.at[2] = _locked()
        form = {
            "token": prev["token"],
            "target_member_club_id": target,
            "columns": prev["importable_columns"],
            **{f"action_{src}": "create" for src in (first, second, third)},
        }
        r = b.post("/exchange/import/commit", data=form)
        assert r.status_code == 503
        assert 'data-import-stopped="1"' in r.text and "Імпорт зупинено" in r.text
        assert len(trouble.written) == 2  # the third row was not tried
        assert _count(Athlete) == 1 and _count(ExchangeLink) == 1
        (counts,) = _values(ImportRecord.counts)
        assert counts == {"created": 1, "updated": 0, "proposed": 0, "skipped": 0, "errors": 1}
        (summary,) = _values(AuditLog.summary, AuditLog.action == "import")
        assert "created=1" in summary and "errors=1" in summary
        assert _count(PendingUpload) == 1  # the package is kept
        # The page offers the same package again; the row that went through is found by
        # its link and offered as an update, not as a second athlete.
        assert f'value="{prev["token"]}"' in r.text
        assert re.findall(r'data-status="(\w+)"', r.text) == ["duplicate", "new", "new"]

        # Through the API, the retry breaks once more, on its second row again.
        trouble.at = {4: _locked()}
        body = {
            **_body(prev, target),
            "actions": {first: "update", second: "create", third: "create"},
        }
        r = b.post(COMMIT, json=body)
        assert r.status_code == 503
        answer = r.json()
        assert answer["code"] == "exchange.import.stopped" and "Імпорт зупинено" in answer["detail"]
        assert answer["counts"]["errors"] == 1 and answer["counts"]["created"] == 0
        assert _count(Athlete) == 1 and _count(ImportRecord) == 2 and _count(PendingUpload) == 1

        # The database is back: the same token goes through, and nobody is there twice.
        trouble.at = {}
        r = b.post(COMMIT, json=body)
        assert r.status_code == 200 and r.json()["created"] == 2, r.text
        assert len(_values(Athlete.last_name)) == 3 == len(set(_values(Athlete.last_name)))
        assert _count(ExchangeLink) == 3 and _count(ImportRecord) == 3
        assert _count(PendingUpload) == 0
        session.rollback()


def test_a_database_that_is_really_locked_stops_the_import_with_the_message(
    admin_client: TestClient,
    tmp_path: Path,
    template_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Not a pretended error: another connection holds the write lock when the second
    row comes to write, and keeps it. The row gives up after the wait, the import stops
    there, the first row stays, and the answer is the message. Even the record of the
    stopped import cannot be written then, which is logged and changes nothing else."""
    pragmas = core_db._sqlite_pragmas

    def impatient(dbapi_conn: Any, record: Any) -> None:
        pragmas(dbapi_conn, record)
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA busy_timeout=50")  # the application waits 5 seconds
        cur.close()

    monkeypatch.setattr(core_db, "_sqlite_pragmas", impatient)
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Branch")
        prev = _preview(b, data)
        first, second, third = (row["source_id"] for row in prev["rows"])
        other = sqlite3.connect(
            str(get_db().engine.url.database),
            timeout=0,
            isolation_level=None,
            check_same_thread=False,  # the request runs in a thread of its own
        )
        apply_row = ExchangeService._apply_row
        tried: list[str] = []

        def locked_from_the_second_row(self: ExchangeService, *args: Any) -> str:
            tried.append(args[1]["source_id"])
            if len(tried) == 2:
                other.execute("BEGIN IMMEDIATE")
            return apply_row(self, *args)

        monkeypatch.setattr(ExchangeService, "_apply_row", locked_from_the_second_row)
        try:
            with caplog.at_level(logging.ERROR, logger="app.modules.exchange.service"):
                r = b.post(COMMIT, json=_body(prev, target))
            assert r.status_code == 503, r.text
            assert r.json()["code"] == "exchange.import.stopped"
            assert r.json()["counts"] == {
                "created": 1,
                "updated": 0,
                "proposed": 0,
                "skipped": 0,
                "errors": 1,
            }
            assert tried == [first, second]  # the third row was not tried
            assert "database is locked" in caplog.text
            assert "the stopped import could not be recorded" in caplog.text
            assert _count(Athlete) == 1 and _count(ExchangeLink) == 1
            assert _count(ImportRecord) == 0 and _count(PendingUpload) == 1
            assert _stored_files(tmp_path / "other" / "uploads") == set(
                _values(MedicalCertificate.file_key)
            )
        finally:
            other.close()  # the lock is free again

        # The same session of the application goes on, and the same package goes through.
        again = {
            **_body(prev, target),
            "actions": {first: "update", second: "create", third: "create"},
        }
        r = b.post(COMMIT, json=again)
        assert r.status_code == 200 and r.json()["created"] == 2, r.text
        assert _count(Athlete) == 3 and _count(ImportRecord) == 1 and _count(PendingUpload) == 0
        session.rollback()


def test_a_session_that_cannot_be_rolled_back_lets_go_of_the_database(
    admin_client: TestClient,
    tmp_path: Path,
    template_db: Path,
    trouble: Trouble,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worst case: a row failed and the session cannot even be rolled back. Its
    connection is dropped, so the write lock the row took does not stand in the way of
    recording what was imported, and the answer is still the message."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Branch")
        prev = _preview(b, data)
        first, second, third = (row["source_id"] for row in prev["rows"])
        trouble.at[2] = RuntimeError("the second row breaks")
        rollback = Session.rollback
        refused: list[Session] = []

        def refusing_once(self: Session) -> None:
            if len(trouble.written) == 2 and not refused:
                refused.append(self)
                raise OperationalError("ROLLBACK", {}, sqlite3.OperationalError("disk I/O error"))
            rollback(self)

        monkeypatch.setattr(Session, "rollback", refusing_once)
        r = b.post(COMMIT, json=_body(prev, target))
        assert r.status_code == 503 and len(refused) == 1, r.text
        counts = {"created": 1, "updated": 0, "proposed": 0, "skipped": 0, "errors": 1}
        assert r.json()["counts"] == counts
        assert len(trouble.written) == 2  # the third row was not tried
        # Of the second row nothing stayed, and the import is recorded: at once, the
        # record did not have to wait for a lock nobody would give back.
        assert _count(Athlete) == 1 and _count(ExchangeLink) == 1
        assert _values(ImportRecord.counts) == [counts]
        assert _count(PendingUpload) == 1
        assert _stored_files(tmp_path / "other" / "uploads") == set(
            _values(MedicalCertificate.file_key)
        )

        trouble.at = {}
        again = {
            **_body(prev, target),
            "actions": {first: "update", second: "create", third: "create"},
        }
        r = b.post(COMMIT, json=again)
        assert r.status_code == 200 and r.json()["created"] == 2, r.text
        assert _count(Athlete) == 3 and _count(ImportRecord) == 2 and _count(PendingUpload) == 0
        session.rollback()


def test_an_import_that_cannot_be_recorded_keeps_the_package_too(
    admin_client: TestClient, tmp_path: Path, template_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All rows went through and the database fails at the very end: the rows stay, the
    record is written anyway (in a session of its own), and the package is still there."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS[:2]])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Branch")
        prev = _preview(b, data)
        record = ExchangeService._record
        calls: list[Session] = []

        def failing_once(self: ExchangeService, into: Session, *args: Any) -> None:
            calls.append(into)
            if len(calls) == 1:
                raise _locked()
            record(self, into, *args)

        monkeypatch.setattr(ExchangeService, "_record", failing_once)
        r = b.post(COMMIT, json=_body(prev, target))
        assert r.status_code == 503 and r.json()["counts"]["created"] == 2, r.text
        assert len(calls) == 2 and calls[0] is not calls[1]
        assert _count(Athlete) == 2 and _count(ImportRecord) == 1
        assert _count(PendingUpload) == 1
        again = _body(prev, target, "update")  # the same token: the file is there as well
        r = b.post(COMMIT, json=again)
        assert r.status_code == 200 and r.json()["created"] == 0, r.text
        assert _count(Athlete) == 2 and _count(PendingUpload) == 0
        assert b.post(COMMIT, json=again).status_code == 422  # used up now
        session.rollback()
