"""Mail retention: letters the program keeps are removed after the club's retention
(90 days unless the club chose), with their attachment files; the mail server is never
touched; and a removed letter does not come back with the next sync."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db, utcnow
from app.core.models import AuditLog, Club, ClubOptionValue
from app.core.storage import current_storage
from app.modules.mail import retention, sync
from app.modules.mail import service as mail_service
from app.modules.mail.fake import FakeServer
from app.modules.mail.jobs import JOBS
from app.modules.mail.models import (
    MailAttachment,
    Mailbox,
    MailFolder,
    MailMessage,
    MailOutbox,
    OutboxStatus,
)
from app.modules.mail.settings import MailEnv
from tests.api.test_mail_sync import PASSWORD, connect, full_sync, inbox_raw, messages, run_jobs

OPTIONS = "/api/v1/admin/options"


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    queue: list[Callable[[], None]] = []
    monkeypatch.setattr(sync, "launcher", queue.append)
    return queue


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> MailEnv:
    # The first sync reaches further back than the retention: the retention must win.
    e = MailEnv(_env_file=None, initial_days=400, prefetch_bodies=0)  # type: ignore[call-arg]
    monkeypatch.setattr(sync, "mail_env", lambda: e)
    monkeypatch.setattr(mail_service, "mail_env", lambda: e)
    return e


@pytest.fixture
def server(env: MailEnv) -> Iterator[FakeServer]:
    s = FakeServer(password=PASSWORD)
    s.install()
    yield s
    FakeServer.uninstall()


def _set(client: TestClient, key: str, value: object) -> int:
    return client.put(OPTIONS, json={"key": key, "value": value}).status_code


def _run(db: Session) -> dict[str, int]:
    db.expire_all()
    with get_db().session() as session:
        removed = retention.run(session)
    db.expire_all()
    return removed


def _subjects(client: TestClient, mb_id: str, folder: str = "inbox") -> list[str]:
    return sorted(m["subject"] for m in messages(client, mb_id, folder))


def _download(client: TestClient, jobs: list, mb_id: str, subject: str) -> str:
    """Open the letter and its attachment, as a person does; returns the storage key."""
    msg_id = next(m["id"] for m in messages(client, mb_id) if m["subject"] == subject)
    client.get(f"/api/v1/mail/messages/{msg_id}")
    run_jobs(jobs)
    [att] = client.get(f"/api/v1/mail/messages/{msg_id}").json()["attachments"]
    assert client.get(f"/api/v1/mail/attachments/{att['id']}").status_code == 202
    run_jobs(jobs)
    assert client.get(f"/api/v1/mail/attachments/{att['id']}").status_code == 200
    with get_db().session() as session:
        key = session.get(MailAttachment, att["id"]).storage_key  # type: ignore[union-attr]
    assert key and current_storage().exists(key)
    return str(key)


def test_retention_is_on_for_90_days_and_only_an_administrator_changes_it(
    admin_client: TestClient, coach_client: TestClient
) -> None:
    options = {o["key"]: o for o in admin_client.get(OPTIONS).json()}
    assert options["mail.retention"]["value"] is True
    days = options["mail.retention_days"]
    assert (days["value"], days["min"], days["max"]) == (90, 30, 365)
    assert _set(admin_client, "mail.retention_days", 29) == 422
    assert _set(admin_client, "mail.retention_days", 366) == 422
    assert _set(coach_client, "mail.retention_days", 30) == 403
    assert _set(coach_client, "mail.retention", False) == 403
    assert _set(admin_client, "mail.retention_days", 30) == 200
    audit = admin_client.get("/api/v1/admin/audit", params={"entity_type": "club_option"}).json()
    assert len(audit) == 1


def test_old_letter_goes_with_its_file_and_does_not_come_back(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
) -> None:
    pdf = ("звіт.pdf", b"%PDF-1.4 old", "application/pdf")
    server.add("INBOX", inbox_raw(1, days_ago=91, attachment=pdf))
    server.add("INBOX", inbox_raw(2, days_ago=10, attachment=pdf))
    # The club kept a year of mail when the letters were synced.
    assert _set(admin_client, "mail.retention_days", 365) == 200
    mb = connect(admin_client)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    assert _subjects(admin_client, mb["id"]) == ["Лист 1", "Лист 2"]
    old_key = _download(admin_client, jobs, mb["id"], "Лист 1")
    new_key = _download(admin_client, jobs, mb["id"], "Лист 2")
    old_id = next(m["id"] for m in messages(admin_client, mb["id"]) if m["subject"] == "Лист 1")

    club_id = _club_of(db, mb["id"])

    # Still inside the year: nothing goes.
    assert _run(db) == {club_id: 0}
    assert current_storage().exists(old_key)

    # Back to the 90 days of the owner's decision.
    assert admin_client.delete(f"{OPTIONS}/mail.retention_days").status_code == 204
    assert _run(db) == {club_id: 1}
    storage = current_storage()
    assert not storage.exists(old_key) and storage.exists(new_key)
    assert _subjects(admin_client, mb["id"]) == ["Лист 2"]
    assert db.get(MailMessage, old_id) is None
    assert db.scalars(select(MailAttachment).where(MailAttachment.message_id == old_id)).all() == []
    assert admin_client.get(f"/api/v1/mail/messages/{old_id}").status_code == 404
    inbox = db.scalar(
        select(MailFolder).where(MailFolder.mailbox_id == mb["id"], MailFolder.role == "inbox")
    )
    assert inbox is not None and inbox.total == 1 and inbox.last_uid == 2

    # Nothing was deleted, moved or flagged on the mail server.
    assert sorted(server.folders["INBOX"].messages) == [1, 2]
    assert server.moves == [] and server.stores == []

    # The audit log has the count and nothing of the letters.
    (entry,) = db.scalars(select(AuditLog).where(AuditLog.entity_type == "mail_message")).all()
    assert entry.action == "purge" and entry.club_id == club_id
    assert "messages=1, outbox=0" in (entry.summary or "") and "Лист" not in (entry.summary or "")

    # The next sync does not bring it back,
    full_sync(db, settings, mb["id"])
    assert _subjects(admin_client, mb["id"]) == ["Лист 2"]
    # nor does a new letter arriving,
    server.add("INBOX", inbox_raw(3))
    full_sync(db, settings, mb["id"])
    assert _subjects(admin_client, mb["id"]) == ["Лист 2", "Лист 3"]
    # nor a server that renumbers the folder, which makes the program read it from its
    # start again (with a first-sync window of 400 days here).
    server.renumber("INBOX")
    full_sync(db, settings, mb["id"])
    assert _subjects(admin_client, mb["id"]) == ["Лист 2", "Лист 3"]
    # And a second run of the job has nothing more to do.
    assert _run(db) == {club_id: 0}
    assert (
        len(db.scalars(select(AuditLog).where(AuditLog.entity_type == "mail_message")).all()) == 1
    )


def _club_of(db: Session, mailbox_id: str) -> str:
    db.expire_all()
    mailbox = db.get(Mailbox, mailbox_id)
    assert mailbox is not None
    return str(mailbox.club_id)


def test_a_letter_older_than_the_retention_is_never_downloaded(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    server.add("INBOX", inbox_raw(1, days_ago=120))
    server.add("INBOX", inbox_raw(2, days_ago=89))
    mb = connect(admin_client)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    assert _subjects(admin_client, mb["id"]) == ["Лист 2"]


def test_with_the_option_off_the_program_keeps_everything(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    assert _set(admin_client, "mail.retention", False) == 200
    server.add("INBOX", inbox_raw(1, days_ago=300))
    mb = connect(admin_client)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    assert _subjects(admin_client, mb["id"]) == ["Лист 1"]
    assert _run(db) == {_club_of(db, mb["id"]): 0}
    assert _subjects(admin_client, mb["id"]) == ["Лист 1"]


def test_sent_copies_go_and_waiting_letters_stay_and_other_clubs_are_left(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    club_id = _club_of(db, mb["id"])
    old = utcnow() - timedelta(days=91)
    key = f"{club_id}/mail/own-upload.pdf"
    current_storage().put(key, b"%PDF-1.4 own")
    attachment = {"name": "a.pdf", "key": key, "type": "application/pdf", "size": 12, "own": True}

    def item(club: str, mailbox: str, status: OutboxStatus, **kw: object) -> MailOutbox:
        row = MailOutbox(
            club_id=club, mailbox_id=mailbox, to_addrs=["to@example.org"], status=status.value, **kw
        )
        db.add(row)
        db.flush()
        return row

    sent_old = item(club_id, mb["id"], OutboxStatus.SENT, sent_at=old, attachments=[attachment])
    sent_new = item(club_id, mb["id"], OutboxStatus.SENT, sent_at=utcnow() - timedelta(days=10))
    waiting = item(club_id, mb["id"], OutboxStatus.QUEUED)
    waiting.created_at = old
    failed = item(club_id, mb["id"], OutboxStatus.ERROR)
    failed.created_at = old

    # Another club keeps everything: its option is off.
    other = Club(name="Other Club", slug="other-club")
    db.add(other)
    db.flush()
    box = db.get(Mailbox, mb["id"])
    assert box is not None
    theirs = Mailbox(
        club_id=other.id,
        owner_user_id=box.owner_user_id,
        display_name="Their box",
        address="their@example.org",
        imap_host="imap.test",
        smtp_host="smtp.test",
        username="their@example.org",
    )
    db.add(theirs)
    db.flush()
    their_sent = item(other.id, theirs.id, OutboxStatus.SENT, sent_at=old)
    db.add(ClubOptionValue(club_id=other.id, key="mail.retention", value=False))
    db.commit()
    ids = {
        "sent_old": sent_old.id,
        "sent_new": sent_new.id,
        "waiting": waiting.id,
        "failed": failed.id,
        "their_sent": their_sent.id,
    }

    assert _run(db) == {club_id: 1, other.id: 0}
    left = {name for name, id_ in ids.items() if db.get(MailOutbox, id_) is not None}
    assert left == {"sent_new", "waiting", "failed", "their_sent"}
    assert not current_storage().exists(key)


def test_the_job_is_scheduled_daily() -> None:
    job = next(j for j in JOBS if j.id == "mail.retention")
    assert job.cron == {"hour": 3, "minute": 50}


# ---- checks added by the independent review -----------------------------------------------


def _old_letters(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> tuple[dict, dict[str, str]]:
    """A mailbox with two letters of 91 days ago that were synced while the club kept a
    year of mail; the club is back to 90 days. Returns the mailbox and the letters' ids."""
    server.add("INBOX", inbox_raw(1, days_ago=91))
    server.add("INBOX", inbox_raw(2, days_ago=91))
    assert _set(admin_client, "mail.retention_days", 365) == 200
    mb = connect(admin_client)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    ids = {m["subject"]: m["id"] for m in messages(admin_client, mb["id"])}
    assert sorted(ids) == ["Лист 1", "Лист 2"]
    assert admin_client.delete(f"{OPTIONS}/mail.retention_days").status_code == 204
    return mb, ids


def _kept(db: Session, ids: dict[str, str]) -> list[str]:
    db.expire_all()
    return sorted(s for s, id_ in ids.items() if db.get(MailMessage, id_) is not None)


def test_a_letter_with_a_change_not_yet_on_the_server_waits(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb, ids = _old_letters(admin_client, db, settings, server, jobs)
    club_id = _club_of(db, mb["id"])
    waiting = db.get(MailMessage, ids["Лист 2"])
    assert waiting is not None
    waiting.pending = {"seen": True}
    db.commit()

    assert _run(db) == {club_id: 1}
    assert _kept(db, ids) == ["Лист 2"]

    # Once the change is written to the server the letter goes with the next run.
    waiting = db.get(MailMessage, ids["Лист 2"])
    assert waiting is not None
    waiting.pending = None
    db.commit()
    assert _run(db) == {club_id: 1}
    assert _kept(db, ids) == []
    assert sorted(server.folders["INBOX"].messages) == [1, 2]


def test_nothing_is_removed_while_the_module_is_switched_off(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb, ids = _old_letters(admin_client, db, settings, server, jobs)
    club_id = _club_of(db, mb["id"])
    switch = {"module": "mail", "role": "*", "enabled": False}
    assert admin_client.put("/api/v1/admin/modules", json=switch).status_code == 204
    assert _run(db) == {club_id: 0}
    assert _kept(db, ids) == ["Лист 1", "Лист 2"]

    switch["enabled"] = True
    assert admin_client.put("/api/v1/admin/modules", json=switch).status_code == 204
    assert _run(db) == {club_id: 2}
    assert _kept(db, ids) == []


def test_a_coach_cannot_switch_the_mail_retention_off_or_stretch_it(
    admin_client: TestClient, coach_client: TestClient, client: TestClient
) -> None:
    for who in (coach_client, client):
        for key, value in (("mail.retention", False), ("mail.retention_days", 365)):
            r = who.put(OPTIONS, json={"key": key, "value": value})
            assert r.status_code in (401, 403), f"{key}: {r.status_code}"
        assert who.delete(f"{OPTIONS}/mail.retention").status_code in (401, 403)
    options = {o["key"]: o["value"] for o in admin_client.get(OPTIONS).json()}
    assert (options["mail.retention"], options["mail.retention_days"]) == (True, 90)
