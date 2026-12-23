"""The rows of an exchange import: each is committed on its own, a row that fails does
not undo the others, and an import that cannot go on says so and keeps the package.

Everything goes through the real routes. A handler is made to refuse or to raise where a
test needs a row to fail; the database is looked at through another connection.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable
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
from app.modules.exchange import package as pkg
from app.modules.exchange.extensions import Applied, FieldHandler
from app.modules.exchange.models import ExchangeLink, ImportRecord, PendingUpload
from app.modules.exchange.service import ExchangeService
from app.modules.medical.models import MedicalCertificate
from app.modules.notifications import delivery
from app.modules.notifications.models import Delivery
from tests.api.test_admin import set_level
from tests.api.test_athletes import ADULT
from tests.api.test_exchange import PASS, _export, _preview, _rich_athlete, other_installation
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
        # What the preview warned about (some tests import athletes who are deleted here).
        "confirm_duplicates": [r["confirm_token"] for r in prev["rows"] if r["confirm_token"]],
    }


class Trouble:
    """Makes the handler that writes the athlete misbehave on chosen rows, after it has
    done its work: ``at[2] = RuntimeError(...)`` raises on the second row, ``at[2] =
    Applied("error")`` refuses it, ``at[2] = function`` calls the function there (the
    row is written, its transaction still open). ``written`` lists the athlete each
    row wrote."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.at: dict[int, Exception | Applied | Callable[[], None]] = {}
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
                if callable(what):
                    what()
                    return result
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
    db.execute(Athlete.__table__.update().values(deleted_at=core_db.utcnow()))  # gone locally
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
    db.execute(Athlete.__table__.update().values(deleted_at=core_db.utcnow()))  # gone locally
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


def test_somebody_else_gets_to_write_during_a_long_import(
    admin_client: TestClient,
    db: Session,
    trouble: Trouble,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The next row takes the write lock a moment after the last one let it go, and one
    who waits for the lock looks again only every 100 ms: left to that, it would wait
    for the whole import. So a long import stands still between two rows now and then,
    with nothing open, and the other writer gets through while the import is running."""
    monkeypatch.setenv("SCM_EXCHANGE_IMPORT_YIELD_EVERY_SECONDS", "0.2")
    monkeypatch.setenv("SCM_EXCHANGE_IMPORT_YIELD_SECONDS", "0.15")
    target = _club(admin_client, "Branch")
    ids = []
    for n in range(6):
        r = admin_client.post("/api/v1/athletes", json={**ADULT, "last_name": f"Row{n}"})
        ids.append(r.json()["id"])
    data = _export(
        admin_client, ids, columns=["full_name", "birth_date"], files=[], passphrase=None
    )
    db.execute(Athlete.__table__.update().values(deleted_at=core_db.utcnow()))  # gone locally
    db.commit()
    prev = _preview(admin_client, data, "")
    path = str(get_db().engine.url.database)
    with sqlite3.connect(path) as setup:
        setup.execute("CREATE TABLE somebody_else (n INTEGER)")
    started, finished = threading.Event(), threading.Event()
    wrote: list[bool] = []  # one per write: did it get through while the import ran?
    failed: list[str] = []

    def slow_row() -> None:  # a row with a photo to re-encode: the lock is held meanwhile
        started.set()
        time.sleep(0.12)

    trouble.at = dict.fromkeys(range(1, 7), slow_row)

    def somebody_else() -> None:
        other = sqlite3.connect(path, timeout=5, isolation_level=None)
        try:
            while not finished.is_set():
                try:
                    other.execute("INSERT INTO somebody_else (n) VALUES (1)")
                    wrote.append(not finished.is_set())
                except sqlite3.OperationalError as e:
                    failed.append(str(e))
                time.sleep(0.02)
        finally:
            other.close()

    writer = threading.Thread(target=somebody_else)
    answers: list[Any] = []

    def run_import() -> None:
        answers.append(admin_client.post(COMMIT, json=_body(prev, target)))
        finished.set()

    importing = threading.Thread(target=run_import)
    importing.start()
    try:
        assert started.wait(30)  # the import is in its first row and holds the lock
        writer.start()
    finally:
        importing.join(60)
        finished.set()
        if writer.ident is not None:
            writer.join(30)
    assert answers[0].status_code == 200 and answers[0].json()["created"] == 6, answers[0].text
    assert not failed
    assert wrote.count(True) >= 2, wrote


@pytest.mark.parametrize("step", ["page upload", "page import", "api preview"])
def test_other_requests_are_answered_while_a_package_is_read_or_imported(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The work is not done on the event loop: while a request is in the middle of it
    (held there by the test), another request is answered. On the loop it would wait
    until the first one is through."""
    data = _export(admin_client, [_rich_athlete(admin_client, LASTS[0])])
    prev = _preview(admin_client, data)  # for the import: a parked package
    method = "commit" if step == "page import" else "upload"
    real = getattr(ExchangeService, method)
    inside, go_on = threading.Event(), threading.Event()

    def held(self: ExchangeService, *args: Any) -> Any:
        inside.set()
        assert go_on.wait(60)
        return real(self, *args)

    monkeypatch.setattr(ExchangeService, method, held)
    package = {"file": ("p.gce", data, "application/octet-stream")}
    answers: dict[str, Any] = {}

    def heavy() -> None:
        if step == "page import":
            form = {**_page_form(prev, None), f"action_{prev['rows'][0]['source_id']}": "skip"}
            answers["heavy"] = admin_client.post("/exchange/import/commit", data=form)
        else:
            url = "/exchange/import" if step == "page upload" else "/api/v1/exchange/import/preview"
            answers["heavy"] = admin_client.post(url, files=package, data={"passphrase": PASS})

    def light() -> None:
        answers["light"] = admin_client.get("/healthz")

    first, second = threading.Thread(target=heavy), threading.Thread(target=light)
    first.start()
    try:
        assert inside.wait(30)  # the heavy request is in the middle of its work
        second.start()
        second.join(10)
        answered_meanwhile = not second.is_alive()
    finally:
        go_on.set()
        first.join(60)
        if second.ident is not None:
            second.join(60)
    assert answered_meanwhile and answers["light"].status_code == 200
    assert answers["heavy"].status_code == 200, answers["heavy"].text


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


# ---- an import that cannot go on, and going on with it ---------------------------------------

WHOLE = {"created": 3, "updated": 0, "proposed": 0, "skipped": 0, "errors": 0}
STOPPED_AT_2 = {"created": 1, "updated": 0, "proposed": 0, "skipped": 0, "errors": 1}


def _page_form(prev: dict[str, Any], target: str | None, **over: Any) -> dict[str, Any]:
    """The form of the preview page, every row "create"."""
    return {
        "token": prev["token"],
        "target_member_club_id": target or "",
        "columns": prev["importable_columns"],
        "confirm_duplicates": " ".join(row["confirm_token"] for row in prev["rows"]),
        **{f"action_{row['source_id']}": "create" for row in prev["rows"]},
        **over,
    }


def _rows_on_page(html: str) -> dict[str, str]:
    """How the page shows each row of the package: "done:<outcome>" for a row that is
    stored already (no choice of an action), else "choice:<status>"."""
    shown = {}
    for chunk in html.split('data-row="')[1:]:
        source_id = chunk.split('"', 1)[0]
        done = re.search(r'data-done="(\w+)"', chunk)
        status = re.search(r'data-status="(\w+)"', chunk)
        if done:
            assert f'name="action_{source_id}"' not in chunk and status is None
            shown[source_id] = f"done:{done.group(1)}"
        else:
            assert f'name="action_{source_id}"' in chunk and status is not None
            shown[source_id] = f"choice:{status.group(1)}"
    return shown


def test_a_stopped_import_can_be_sent_again_as_it_is(
    admin_client: TestClient, tmp_path: Path, template_db: Path, trouble: Trouble
) -> None:
    """Through the API: the database is busy when the second of three rows is written.
    No point in trying the rows that follow: the answer says what is stored, by row,
    and the client may send the very same request again. Nobody is imported twice, and
    the one import record describes the whole import."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        prev = _preview(b, data)
        first, second, _third = (row["source_id"] for row in prev["rows"])
        body = _body(prev, target)  # every row: create

        trouble.at[2] = _locked()
        r = b.post(COMMIT, json=body)
        assert r.status_code == 503 and int(r.headers["retry-after"]) > 0
        answer = r.json()
        assert answer["code"] == "exchange.import.stopped" and "Імпорт зупинено" in answer["detail"]
        assert answer["counts"] == STOPPED_AT_2 and answer["done"] == {first: "created"}
        assert len(trouble.written) == 2  # the third row was not tried
        assert _count(Athlete) == 1 and _count(ExchangeLink) == 1
        # The package is kept and knows what it did (written with the row itself: it
        # would know as much if the process had been killed there).
        assert _values(PendingUpload.done) == [{first: "created"}]
        assert _values(ImportRecord.counts) == [STOPPED_AT_2]
        (summary,) = _values(AuditLog.summary, AuditLog.action == "import")
        assert "created=1" in summary and "errors=1" in summary and "stopped" in summary

        # The same file uploaded anew is another package: nothing is marked as done,
        # the athlete that is there already is a match to update, as after any import.
        anew = _preview(b, data)
        assert [row["default_action"] for row in anew["rows"]] == ["update", "create", "create"]

        # The same request again; this time the third row meets the busy database.
        trouble.at = {4: _locked()}
        r = b.post(COMMIT, json=body)
        assert r.status_code == 503, r.text
        assert r.json()["done"] == {first: "created", second: "created"}
        assert r.json()["counts"] == {**STOPPED_AT_2, "created": 2}
        assert len(trouble.written) == 4  # the first row was not written again

        # And once more, now to the end.
        trouble.at = {}
        r = b.post(COMMIT, json=body)
        assert r.status_code == 200 and r.json() == WHOLE, r.text
        assert len(trouble.written) == 5
        assert _values(Athlete.last_name) == sorted(LASTS)
        assert _count(ExchangeLink) == 3 and _count(MedicalCertificate) == 3
        assert _values(ImportRecord.counts) == [WHOLE]  # one record, of the whole import
        assert _count(AuditLog, AuditLog.action == "import") == 3  # an entry per attempt
        assert _values(PendingUpload.file_name) == ["p.gce"]  # only the one uploaded anew
        assert b.post(COMMIT, json=body).status_code == 422  # used up now
        session.rollback()


def test_a_stopped_import_on_the_page_shows_what_is_done_and_goes_on(
    admin_client: TestClient, tmp_path: Path, template_db: Path, trouble: Trouble
) -> None:
    """The page answers with a redirect, and a new request shows the package again: the
    message, the stored row as done and no longer a choice, the rest to import."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        prev = _preview(b, data)
        first, second, third = (row["source_id"] for row in prev["rows"])
        form = _page_form(prev, target)

        trouble.at[2] = _locked()
        r = b.post("/exchange/import/commit", data=form, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/exchange/import"
        assert prev["token"] not in r.headers["location"]
        for _reload in range(2):  # the package waits there until it is imported or given up
            r = b.get("/exchange/import")
            assert r.status_code == 200
            assert 'data-import-stopped="1"' in r.text and "Імпорт зупинено" in r.text
            assert _rows_on_page(r.text) == {
                first: "done:created",
                second: "choice:new",
                third: "choice:new",
            }
            assert f'value="{prev["token"]}"' in r.text
            # The button goes off with the first click (Alpine, on the form's submit).
            assert '@submit="sent = true"' in r.text and ':disabled="sent"' in r.text
        assert _count(Athlete) == 1 and _count(PendingUpload) == 1

        # "Імпортувати" once more: even a form that still asks to create the first row
        # (the page before the stop, reached with "back") does not import it twice.
        trouble.at = {}
        r = b.post("/exchange/import/commit", data=form)
        assert r.status_code == 200 and 'data-count="created">3<' in r.text, r.text
        assert _values(Athlete.last_name) == sorted(LASTS) and _count(MedicalCertificate) == 3
        assert _values(ImportRecord.counts) == [WHOLE] and _count(PendingUpload) == 0
        r = b.get("/exchange/import")  # nothing waits any more: the upload form
        assert 'name="file"' in r.text and "data-import-stopped" not in r.text
        session.rollback()


def test_a_stopped_import_of_proposals_does_not_propose_twice(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session, trouble: Trouble
) -> None:
    """A coach who may only propose: a proposed row leaves no athlete and no link to
    recognise it by. The package itself remembers it, so going on with the import files
    no second change request and sends no second notice."""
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
    db.execute(Athlete.__table__.update().values(deleted_at=core_db.utcnow()))  # gone locally
    db.commit()
    set_level(admin_client, seed, "exchange", "write")
    set_level(admin_client, seed, "athlete.core", "propose")
    prev = _preview(coach_client, data, "")
    first, second, third = (row["source_id"] for row in prev["rows"])
    form = _page_form(prev, mine, columns=[])
    waiting = (
        ChangeRequest.status == ChangeStatus.PENDING.value,
        ChangeRequest.requested_by == seed.coach.id,
    )
    told = (Delivery.kind == delivery.CHANGE_KIND, Delivery.recipient_user_id == seed.admin.id)

    trouble.at[2] = _locked()
    r = coach_client.post("/exchange/import/commit", data=form, follow_redirects=False)
    assert r.status_code == 303
    r = coach_client.get("/exchange/import")
    assert 'data-import-stopped="1"' in r.text
    assert _rows_on_page(r.text) == {
        first: "done:proposed",
        second: "choice:new",
        third: "choice:new",
    }
    assert _count(ChangeRequest, *waiting) == 1 and _count(Delivery, *told) == 1

    trouble.at = {}
    again = {k: v for k, v in form.items() if k != f"action_{first}"}  # what the page sends
    r = coach_client.post("/exchange/import/commit", data=again)
    assert r.status_code == 200 and 'data-count="proposed">3<' in r.text, r.text
    assert _count(ChangeRequest, *waiting) == 3 and _count(Delivery, *told) == 3
    (counts,) = _values(ImportRecord.counts)
    assert counts == {**WHOLE, "created": 0, "proposed": 3}

    # Given up instead: "Скасувати" forgets the package that waits.
    prev = _preview(coach_client, data, "")
    trouble.at = {6: _locked()}
    r = coach_client.post(
        "/exchange/import/commit", data=_page_form(prev, mine, columns=[]), follow_redirects=False
    )
    assert r.status_code == 303
    assert "data-import-stopped" in coach_client.get("/exchange/import").text
    assert "data-import-stopped" not in coach_client.get("/exchange/import?new=1").text
    assert "data-import-stopped" not in coach_client.get("/exchange/import").text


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
            assert r.json()["counts"] == STOPPED_AT_2 and r.json()["done"] == {first: "created"}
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

        # The same session of the application goes on, and the same request goes through.
        r = b.post(COMMIT, json=_body(prev, target))
        assert r.status_code == 200 and r.json() == WHOLE, r.text
        assert tried == [first, second, second, third]
        assert _count(Athlete) == 3 and _count(PendingUpload) == 0
        assert _values(ImportRecord.counts) == [WHOLE]
        session.rollback()


@pytest.mark.parametrize("through", ["page", "api"])
def test_a_rollback_that_fails_still_ends_with_the_message(
    admin_client: TestClient,
    tmp_path: Path,
    template_db: Path,
    trouble: Trouble,
    monkeypatch: pytest.MonkeyPatch,
    through: str,
) -> None:
    """The worst case: a row failed and the driver refuses the rollback too. The
    session's connection is dropped, so the write lock the row took does not stand in
    the way of recording what was imported; the objects of the request are expired and
    detached by then, and the answer is still the message, not a failure."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Branch")
        prev = _preview(b, data)
        first = next(row["source_id"] for row in prev["rows"])
        trouble.at[2] = RuntimeError("the second row breaks")
        dialect = get_db().engine.dialect
        do_rollback = dialect.do_rollback
        refused: list[Any] = []

        def disk_error_once(dbapi_connection: Any) -> None:
            if len(trouble.written) == 2 and not refused:
                refused.append(dbapi_connection)
                raise sqlite3.OperationalError("disk I/O error")
            do_rollback(dbapi_connection)

        monkeypatch.setattr(dialect, "do_rollback", disk_error_once)
        if through == "api":
            r = b.post(COMMIT, json=_body(prev, target))
            assert r.status_code == 503 and r.json()["counts"] == STOPPED_AT_2, r.text
            assert r.json()["done"] == {first: "created"}
        else:
            r = b.post(
                "/exchange/import/commit", data=_page_form(prev, target), follow_redirects=False
            )
            assert r.status_code == 303, r.text
            r = b.get("/exchange/import")
            assert r.status_code == 200 and 'data-import-stopped="1"' in r.text
            assert _rows_on_page(r.text)[first] == "done:created"
        assert len(refused) == 1 and len(trouble.written) == 2  # the third row was not tried
        # Of the second row nothing stayed, and the import is recorded: at once, the
        # record did not have to wait for a lock nobody would give back.
        assert _count(Athlete) == 1 and _count(ExchangeLink) == 1
        assert _values(ImportRecord.counts) == [STOPPED_AT_2]
        assert _count(PendingUpload) == 1
        assert _stored_files(tmp_path / "other" / "uploads") == set(
            _values(MedicalCertificate.file_key)
        )

        trouble.at = {}
        r = b.post(COMMIT, json=_body(prev, target))
        assert r.status_code == 200 and r.json() == WHOLE, r.text
        assert _count(Athlete) == 3 and _count(PendingUpload) == 0
        assert _values(ImportRecord.counts) == [WHOLE]
        session.rollback()


def test_an_import_that_cannot_be_recorded_keeps_the_package_too(
    admin_client: TestClient, tmp_path: Path, template_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All rows went through and the database fails at the very end: the rows stay, the
    record is written anyway (in a session of its own), and the package is still there.
    Sent again, the request has nothing left to import and only uses the package up."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS[:2]])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Branch")
        prev = _preview(b, data)
        record = ExchangeService._record
        calls: list[Session] = []

        def failing_once(self: ExchangeService, into: Session, *args: Any, **kw: Any) -> Any:
            calls.append(into)
            if len(calls) == 1:
                raise _locked()
            return record(self, into, *args, **kw)

        monkeypatch.setattr(ExchangeService, "_record", failing_once)
        whole = {**WHOLE, "created": 2}
        r = b.post(COMMIT, json=_body(prev, target))
        assert r.status_code == 503 and r.json()["counts"] == whole, r.text
        assert len(calls) == 2 and calls[0] is not calls[1]
        assert _count(Athlete) == 2 and _values(ImportRecord.counts) == [whole]
        assert _count(PendingUpload) == 1
        r = b.post(COMMIT, json=_body(prev, target))  # the same token: the file is there too
        assert r.status_code == 200 and r.json() == whole, r.text
        assert _count(Athlete) == 2 and _count(PendingUpload) == 0
        assert _values(ImportRecord.counts) == [whole]
        assert b.post(COMMIT, json=_body(prev, target)).status_code == 422  # used up now
        session.rollback()


# ---- the same package in two requests at once ------------------------------------------------


def _at_once(
    monkeypatch: pytest.MonkeyPatch,
    trouble: Trouble,
    send: Callable[[], Any],
    second_row: str,
) -> tuple[Any, Any]:
    """The same import sent twice (a second click, a retry sent too early). The first
    request is held inside its second row: the row is written, its transaction is open.
    The second request is started and comes to that row too; then the first is let go.
    Both answers."""
    held, let_go, the_other_is_there = threading.Event(), threading.Event(), threading.Event()

    def hold() -> None:
        held.set()
        assert let_go.wait(30)

    trouble.at[2] = hold
    import_row = ExchangeService._import_row
    came: list[str] = []

    def watched(self: ExchangeService, *args: Any) -> str:
        came.append(args[1]["source_id"])
        if came.count(second_row) == 2:
            the_other_is_there.set()
        return import_row(self, *args)

    monkeypatch.setattr(ExchangeService, "_import_row", watched)
    answers: dict[str, Any] = {}
    first = threading.Thread(target=lambda: answers.update(first=send()))
    second = threading.Thread(target=lambda: answers.update(second=send()))
    first.start()
    try:
        assert held.wait(30)
        second.start()
        assert the_other_is_there.wait(30)
        time.sleep(0.2)  # ...and on to the write lock, where it has to wait
    finally:
        let_go.set()
        first.join(60)
        if second.ident is not None:
            second.join(60)
    return answers["first"], answers["second"]


def test_the_same_import_sent_twice_at_once_stores_each_row_once(
    admin_client: TestClient,
    tmp_path: Path,
    template_db: Path,
    trouble: Trouble,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each row's block asks the package itself, under the write lock, whether the row
    is stored: the two requests share the rows between them. One of them records the
    import, and both answer with the counts of the package."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Branch")
        prev = _preview(b, data)
        body = _body(prev, target)
        first, second = _at_once(
            monkeypatch, trouble, lambda: b.post(COMMIT, json=body), prev["rows"][1]["source_id"]
        )
        assert (first.status_code, second.status_code) == (200, 200), (first.text, second.text)
        assert first.json() == WHOLE and second.json() == WHOLE
        assert len(trouble.written) == 3  # no row was written twice, not even to be given up
        assert _values(Athlete.last_name) == sorted(LASTS)
        assert _count(ExchangeLink) == 3 and _count(MedicalCertificate) == 3
        assert _values(ImportRecord.counts) == [WHOLE] and _count(PendingUpload) == 0
        assert _count(AuditLog, AuditLog.action == "import") == 1
        session.rollback()


def test_a_double_click_on_the_page_proposes_each_row_once(
    admin_client: TestClient,
    coach_client: TestClient,
    seed: Seed,
    db: Session,
    trouble: Trouble,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A coach who may only propose presses the button twice: a proposed row leaves no
    athlete and no link, and still there is one change request and one notice per row,
    one import record, and two pages with the result (not an error for the second)."""
    mine = _club(admin_client, "Mine", [seed.coach.id])
    ids = []
    for last in LASTS:
        r = admin_client.post(
            "/api/v1/athletes", json={**ADULT, "last_name": last, "member_club": mine}
        )
        ids.append(r.json()["id"])
    data = _export(
        admin_client, ids, columns=["full_name", "birth_date"], files=[], passphrase=None
    )
    db.execute(Athlete.__table__.update().values(deleted_at=core_db.utcnow()))  # gone locally
    db.commit()
    set_level(admin_client, seed, "exchange", "write")
    set_level(admin_client, seed, "athlete.core", "propose")
    prev = _preview(coach_client, data, "")
    form = _page_form(prev, mine, columns=[])
    first, second = _at_once(
        monkeypatch,
        trouble,
        lambda: coach_client.post("/exchange/import/commit", data=form),
        prev["rows"][1]["source_id"],
    )
    for answer in (first, second):
        assert answer.status_code == 200 and 'data-count="proposed">3<' in answer.text
    assert len(trouble.written) == 3
    waiting = (
        ChangeRequest.status == ChangeStatus.PENDING.value,
        ChangeRequest.requested_by == seed.coach.id,
    )
    told = (Delivery.kind == delivery.CHANGE_KIND, Delivery.recipient_user_id == seed.admin.id)
    assert _count(ChangeRequest, *waiting) == 3 and _count(Delivery, *told) == 3
    assert _values(ImportRecord.counts) == [{**WHOLE, "created": 0, "proposed": 3}]


def test_an_import_that_stops_while_another_request_finishes_it_answers_with_the_whole(
    admin_client: TestClient,
    tmp_path: Path,
    template_db: Path,
    trouble: Trouble,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One request gives up at a busy database; before it has recorded that, the other
    one has gone through the rest and finished the import. Nothing is left to go on
    with: the first answers with the result too, and the record stays that of the whole
    import (it is not written over with "stopped at the second row")."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Branch")
        prev = _preview(b, data)
        body = _body(prev, target)
        record_stopped = ExchangeService._record_stopped
        others: list[Any] = []

        def the_other_one_first(self: ExchangeService, *args: Any) -> Any:
            trouble.at = {}
            others.append(b.post(COMMIT, json=body))  # the same request, sent again
            return record_stopped(self, *args)

        monkeypatch.setattr(ExchangeService, "_record_stopped", the_other_one_first)
        trouble.at[2] = _locked()
        r = b.post(COMMIT, json=body)
        assert others[0].status_code == 200 and others[0].json() == WHOLE, others[0].text
        assert r.status_code == 200 and r.json() == WHOLE, r.text
        assert _values(Athlete.last_name) == sorted(LASTS)
        assert _values(ImportRecord.counts) == [WHOLE] and _count(PendingUpload) == 0
        (summary,) = _values(AuditLog.summary, AuditLog.action == "import")
        assert "stopped" not in summary
        session.rollback()


def test_a_package_that_is_gone_in_the_middle_ends_the_import(
    admin_client: TestClient, tmp_path: Path, template_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parked package disappears under a running import and nobody finished it (its
    hour ran out and another upload cleared it): the rows cannot be told apart any more,
    so the import ends there with "upload it again". What is stored stays."""
    data = _export(admin_client, [_rich_athlete(admin_client, last) for last in LASTS])
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Branch")
        prev = _preview(b, data)
        apply_row = ExchangeService._apply_row
        tried: list[str] = []

        def cleared_before_the_second_row(self: ExchangeService, *args: Any) -> str:
            tried.append(args[1]["source_id"])
            if len(tried) == 2:
                other = sqlite3.connect(str(get_db().engine.url.database), isolation_level=None)
                other.execute("DELETE FROM exchange_upload")
                other.close()
            return apply_row(self, *args)

        monkeypatch.setattr(ExchangeService, "_apply_row", cleared_before_the_second_row)
        r = b.post(COMMIT, json=_body(prev, target))
        assert r.status_code == 422 and r.json()["code"] == "exchange.error.upload_expired"
        assert len(tried) == 2 and _count(Athlete) == 1 and _count(ImportRecord) == 0
        session.rollback()


# ---- possible duplicates (tests/api/test_athlete_duplicates.py has the warning itself) --------


def _siblings(client: TestClient) -> bytes:
    """A package of three people with one phone."""
    ids = []
    for last in LASTS:
        r = client.post(
            "/api/v1/athletes",
            json={**ADULT, "last_name": last, "phone": "+380501112233"},
            params={"confirm_duplicate": "true"},
        )
        ids.append(r.json()["id"])
    return _export(client, ids, columns=["full_name", "phone"], files=[])


def _add_relative(client: TestClient) -> None:
    person = {**ADULT, "last_name": "Родич", "phone": "+380501112233"}
    assert client.post("/api/v1/athletes", json=person).status_code == 201


def test_a_stopped_import_goes_on_with_the_confirmations_it_began_with(
    admin_client: TestClient, tmp_path: Path, template_db: Path, trouble: Trouble
) -> None:
    data = _siblings(admin_client)
    with other_installation(tmp_path, template_db) as (b, _session, _club_id):
        target = _club(b, "Філія")
        _add_relative(b)
        body = _body(_preview(b, data), target)
        assert len(body["confirm_duplicates"]) == 3
        trouble.at[2] = _locked()
        r = b.post(COMMIT, json=body)
        assert r.status_code == 503 and r.json()["counts"]["created"] == 1
        r = b.post(COMMIT, json=body)
        assert r.status_code == 200 and r.json()["created"] == 3, r.text


@pytest.mark.parametrize("rows", [1, 3])
def test_the_same_import_running_elsewhere_is_no_new_duplicate(
    admin_client: TestClient,
    tmp_path: Path,
    template_db: Path,
    monkeypatch: pytest.MonkeyPatch,
    trouble: Trouble,
    rows: int,
) -> None:
    """The request sent twice: the other one stores ``rows`` of the three rows after this
    one has read how far the package is, and before it looks for duplicates."""
    data = _siblings(admin_client)
    linked = ExchangeService.linked
    with other_installation(tmp_path, template_db) as (b, session, _club_id):
        target = _club(b, "Філія")
        _add_relative(b)
        body = _body(_preview(b, data), target)
        if rows == 1:
            trouble.at[2] = _locked()
        answers: list[Any] = []

        def meanwhile(self: ExchangeService, source: str) -> dict[str, str]:
            monkeypatch.setattr(ExchangeService, "linked", linked)
            answers.append(b.post(COMMIT, json=body))
            return linked(self, source)

        monkeypatch.setattr(ExchangeService, "linked", meanwhile)
        r = b.post(COMMIT, json=body)
        assert answers[0].status_code == (503 if rows == 1 else 200)
        assert r.status_code == 200 and r.json()["created"] == 3, r.text
        assert len(session.scalars(select(Athlete.id)).all()) == 4


@pytest.mark.parametrize("takes", ["gives", "takes away"])
def test_an_updated_athlete_is_no_new_duplicate_of_the_rows_after_it(
    admin_client: TestClient, tmp_path: Path, template_db: Path, trouble: Trouble, takes: str
) -> None:
    """The first row gives an athlete who is there the phone of the next rows, or takes it
    away; the import stops after it and goes on with the same request."""
    data = _siblings(admin_client)
    old = "+380509998877"
    if takes == "takes away":
        old = "+380501112233"
        ids = {
            a["last_name"]: a["id"] for a in admin_client.get("/api/v1/athletes").json()["items"]
        }
        url = f"/api/v1/athletes/{ids[min(LASTS)]}"
        assert admin_client.patch(url, json={"phone": "+380509998877"}).status_code == 200
        data = _export(admin_client, [*ids.values()], columns=["full_name", "phone"], files=[])
    with other_installation(tmp_path, template_db) as (b, _session, _club_id):
        target = _club(b, "Філія")
        # The rows of a package go by the name.
        there = {**ADULT, "last_name": min(LASTS), "phone": old}
        assert b.post("/api/v1/athletes", json=there).status_code == 201
        if takes == "takes away":
            relative = {**there, "last_name": "Родич"}
            r = b.post("/api/v1/athletes", json=relative, params={"confirm_duplicate": "true"})
            assert r.status_code == 201
        prev = _preview(b, data)
        assert [r["status"] for r in prev["rows"]] == ["duplicate", "new", "new"]
        body = _body(prev, target)
        body["actions"][prev["rows"][0]["source_id"]] = "update"
        trouble.at[2] = _locked()
        r = b.post(COMMIT, json=body)
        assert r.status_code == 503 and r.json()["counts"]["updated"] == 1
        r = b.post(COMMIT, json=body)
        assert r.status_code == 200, r.text
        assert (r.json()["updated"], r.json()["created"]) == (1, 2)


def test_creating_a_matched_row_names_the_others_it_looks_like(
    admin_client: TestClient, tmp_path: Path, template_db: Path
) -> None:
    data = _siblings(admin_client)
    with other_installation(tmp_path, template_db) as (b, _session, _club_id):
        target = _club(b, "Філія")
        there = {**ADULT, "last_name": min(LASTS), "phone": "+380501112233"}
        assert b.post("/api/v1/athletes", json=there).status_code == 201
        relative = {**ADULT, "last_name": "Родич", "phone": "+380501112233"}
        r = b.post("/api/v1/athletes", json=relative, params={"confirm_duplicate": "true"})
        prev = _preview(b, data)
        first = prev["rows"][0]
        # An update changes nothing the two share; a new athlete would share the phone.
        assert first["duplicates"] == [] and first["default_action"] == "update"
        assert [d["id"] for d in first["create_duplicates"]] == [r.json()["id"]]
        body = {**_body(prev, target), "confirm_duplicates": []}
        body["actions"] = {first["source_id"]: "create"}
        assert b.post(COMMIT, json=body).status_code == 409
        body["confirm_duplicates"] = [first["confirm_token"]]
        assert b.post(COMMIT, json=body).json()["created"] == 1


def test_a_row_without_a_name_does_not_hold_up_another(admin_client: TestClient) -> None:
    phone = {"athletes.contacts": {"phone": "+380501112233"}}
    named = {"last_name": "Коваль", "first_name": "Іван", "birth_date": "1990-01-01"}
    entries = [
        {"source_id": "A" * 26, "data": {"athletes.core": {"first_name": "Хтось"}, **phone}},
        {"source_id": "B" * 26, "data": {"athletes.core": named, **phone}},
    ]
    manifest = {"source_installation": {"id": "S" * 26, "name": "X"}, "columns": []}
    prev = _preview(admin_client, pkg.build(manifest, entries, {}, None), "")
    assert [row["status"] for row in prev["rows"]] == ["error", "new"]
    assert [row["confirm_token"] for row in prev["rows"]] == ["", ""]
    target = _club(admin_client, "Філія")
    body = _body(prev, target)
    body["actions"]["A" * 26] = "skip"
    r = admin_client.post(COMMIT, json=body)
    assert r.status_code == 200 and r.json()["created"] == 1, r.text
