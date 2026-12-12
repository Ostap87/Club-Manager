"""Mail sync and sending against the in-memory fake IMAP/SMTP server: initial and
incremental sync, UIDVALIDITY change, flags and moves written back, sending with a copy
in "Sent", errors with backoff, authentication errors, and passwords never logged."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.models import AuditLog
from app.modules.mail import service as mail_service
from app.modules.mail import sync
from app.modules.mail.fake import FakeServer, make_raw
from app.modules.mail.models import (
    Mailbox,
    MailFolder,
    MailMessage,
    MailOutbox,
)
from app.modules.mail.settings import MailEnv
from app.modules.mail.transport import MailError
from tests.conftest import Seed

PASSWORD = "app-pass-xyzw-1234"


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    """Background work kicked by requests is collected here instead of threads."""
    queue: list[Callable[[], None]] = []
    monkeypatch.setattr(sync, "launcher", queue.append)
    return queue


def run_jobs(queue: list[Callable[[], None]]) -> None:
    while queue:
        queue.pop(0)()


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> MailEnv:
    e = MailEnv(_env_file=None, initial_max=50, prefetch_bodies=0)  # type: ignore[call-arg]
    monkeypatch.setattr(sync, "mail_env", lambda: e)
    monkeypatch.setattr(mail_service, "mail_env", lambda: e)
    return e


@pytest.fixture
def server(env: MailEnv) -> Iterator[FakeServer]:
    s = FakeServer(password=PASSWORD)
    s.install()
    yield s
    FakeServer.uninstall()


def inbox_raw(n: int, *, days_ago: float = 0, **kw: object) -> bytes:
    defaults: dict[str, object] = {
        "subject": f"Лист {n}",
        "sender": f"Відправник {n} <sender{n}@example.org>",
        "to": "club@example.org",
        "text": f"Текст листа {n}",
        "when": datetime.now(UTC) - timedelta(days=days_ago),
    }
    defaults.update(kw)
    return make_raw(**defaults)  # type: ignore[arg-type]


def connect(c: TestClient, **over: object) -> dict:
    body = {
        "provider": "other",
        "display_name": "Клуб",
        "address": "club@example.org",
        "password": PASSWORD,
        "imap_host": "imap.test",
        "smtp_host": "smtp.test",
        "imap_security": "ssl",
        "smtp_security": "ssl",
        "append_sent": True,
        **over,
    }
    r = c.post("/api/v1/mail/mailboxes", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def messages(c: TestClient, mb_id: str, folder: str = "inbox") -> list[dict]:
    folders = {f["role"]: f["id"] for f in c.get(f"/api/v1/mail/mailboxes/{mb_id}/folders").json()}
    r = c.get(f"/api/v1/mail/mailboxes/{mb_id}/messages", params={"folder": folders[folder]})
    assert r.status_code == 200, r.text
    return list(r.json())


def full_sync(db: Session, settings: Settings, mb_id: str) -> None:
    db.expire_all()
    sync.work_now(mb_id, settings, sync=True)
    db.expire_all()


def test_connect_test_and_initial_sync(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    env: MailEnv,
    jobs: list,
) -> None:
    server.add("INBOX", inbox_raw(1, days_ago=200))  # outside the initial window
    for n in range(2, 6):
        server.add("INBOX", inbox_raw(n, days_ago=6 - n))
    env.initial_max = 3
    mb = connect(admin_client)
    assert mb["test_status"] == "requested" and "password" not in mb
    run_jobs(jobs)  # the connection test, then the first sync of the kicked worker
    full_sync(db, settings, mb["id"])
    got = admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}").json()
    assert got["test_status"] == "ok" and got["status"] == "ok"
    rows = messages(admin_client, mb["id"])
    # The newest three of the four messages inside the window, newest first.
    assert [m["subject"] for m in rows] == ["Лист 5", "Лист 4", "Лист 3"]
    assert rows[0]["from_name"] == "Відправник 5" and rows[0]["seen"] is False
    roles = {
        f["role"] for f in admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}/folders").json()
    }
    assert {"inbox", "sent", "archive", "trash", "drafts"} <= roles


def test_incremental_sync_and_uidvalidity_change(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    server.add("INBOX", inbox_raw(1))
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    assert len(messages(admin_client, mb["id"])) == 1
    server.add("INBOX", inbox_raw(2))
    server.add("INBOX", inbox_raw(3))
    full_sync(db, settings, mb["id"])
    rows = messages(admin_client, mb["id"])
    assert sorted(m["subject"] for m in rows) == ["Лист 1", "Лист 2", "Лист 3"]
    ids_before = {m["id"] for m in rows}
    server.renumber("INBOX")
    full_sync(db, settings, mb["id"])
    rows = messages(admin_client, mb["id"])
    assert sorted(m["subject"] for m in rows) == ["Лист 1", "Лист 2", "Лист 3"]
    assert not ids_before & {m["id"] for m in rows}  # the cache was rebuilt
    folder = db.scalar(select(MailFolder).where(MailFolder.raw_name == "INBOX"))
    assert folder is not None and folder.uidvalidity == 2


def test_deleted_on_server_is_removed(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    uid = server.add("INBOX", inbox_raw(1))
    server.add("INBOX", inbox_raw(2))
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    del server.folders["INBOX"].messages[uid]
    full_sync(db, settings, mb["id"])
    assert [m["subject"] for m in messages(admin_client, mb["id"])] == ["Лист 2"]


def test_flags_round_trip_and_moves(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    server.add("INBOX", inbox_raw(1))
    server.add("INBOX", inbox_raw(2), ["\\Seen"])
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    rows = {m["subject"]: m for m in messages(admin_client, mb["id"])}
    assert rows["Лист 2"]["seen"] is True and rows["Лист 1"]["seen"] is False
    # Server -> local: a flag set elsewhere shows up on the next sync.
    server.folders["INBOX"].messages[1].flags.add("\\Flagged")
    full_sync(db, settings, mb["id"])
    assert messages(admin_client, mb["id"])[-1]["flagged"] is True
    # Local -> server: read + unflag, then archive.
    one = rows["Лист 1"]["id"]
    r = admin_client.patch(f"/api/v1/mail/messages/{one}", json={"seen": True, "flagged": False})
    assert r.status_code == 200 and r.json()["seen"] is True
    run_jobs(jobs)
    assert server.folders["INBOX"].messages[1].flags == {"\\Seen"}
    r = admin_client.post(
        f"/api/v1/mail/messages/{rows['Лист 2']['id']}/move", json={"target": "archive"}
    )
    assert r.status_code == 204
    run_jobs(jobs)
    assert (
        len(server.folders["Archive"].messages) == 1 and 2 not in server.folders["INBOX"].messages
    )
    full_sync(db, settings, mb["id"])
    assert [m["subject"] for m in messages(admin_client, mb["id"], "archive")] == ["Лист 2"]
    # Trash is audited (no contents), unknown targets are refused.
    r = admin_client.post(f"/api/v1/mail/messages/{one}/move", json={"target": "trash"})
    assert r.status_code == 204
    bad = admin_client.post(f"/api/v1/mail/messages/{one}/move", json={"target": "spam"})
    assert bad.status_code in (404, 422)
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "mail_deleted")).all()
    assert len(audit) == 1 and "Лист" not in str(audit[0].changes) + str(audit[0].summary)


def test_lazy_body_and_attachment(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    server.add(
        "INBOX",
        inbox_raw(
            1,
            html="<p>Привіт</p><img src='https://t.example/p.gif'><script>alert(1)</script>",
            attachment=("звіт.pdf", b"%PDF-1.4 test", "application/pdf"),
        ),
    )
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    msg_id = messages(admin_client, mb["id"])[0]["id"]
    first = admin_client.get(f"/api/v1/mail/messages/{msg_id}").json()
    assert first["body_state"] == "requested" and first["text"] is None
    run_jobs(jobs)
    detail = admin_client.get(f"/api/v1/mail/messages/{msg_id}").json()
    assert detail["body_state"] == "ready" and "Текст листа 1" in detail["text"]
    assert detail["has_html"] and detail["has_remote_images"]
    [att] = detail["attachments"]
    assert att["filename"] == "звіт.pdf" and att["downloaded"] is False
    pending = admin_client.get(f"/api/v1/mail/attachments/{att['id']}")
    assert pending.status_code == 202
    run_jobs(jobs)
    got = admin_client.get(f"/api/v1/mail/attachments/{att['id']}")
    assert got.status_code == 200 and got.content == b"%PDF-1.4 test"
    assert got.headers["content-disposition"].startswith("attachment;")
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.headers["content-type"] == "application/octet-stream"
    frame = admin_client.get(f"/mail/messages/{msg_id}/body")
    assert frame.status_code == 200
    assert "<script" not in frame.text and "t.example" not in frame.text
    csp = frame.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "sandbox" in csp and "script-src" not in csp
    assert "img-src data:;" in csp
    shown = admin_client.get(f"/mail/messages/{msg_id}/body", params={"images": 1})
    assert (
        "https://t.example/p.gif" in shown.text
        and "https:" in shown.headers["content-security-policy"]
    )


def test_send_reply_with_copy_in_sent(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    server.add("INBOX", inbox_raw(1, message_id="<orig-1@example.org>"))
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    src = messages(admin_client, mb["id"])[0]
    r = admin_client.post(
        f"/api/v1/mail/mailboxes/{mb['id']}/send",
        json={
            "to": ["sender1@example.org"],
            "cc": ["Тренер <coach@example.org>"],
            "subject": "Re: Лист 1",
            "body": "Дякуємо, отримали.",
            "mode": "reply",
            "reply_to_message_id": src["id"],
        },
    )
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "queued" and r.json()["recipients"] == 2
    run_jobs(jobs)
    [sent] = server.sent
    assert sent.rcpts == ["sender1@example.org", "coach@example.org"]
    assert b"In-Reply-To: <orig-1@example.org>" in sent.raw
    assert server.appends == ["Sent"]
    out = db.scalar(select(MailOutbox))
    assert out is not None and out.status == "sent"
    assert [m["subject"] for m in messages(admin_client, mb["id"], "sent")] == ["Re: Лист 1"]
    # The original is marked answered on the server on the next run.
    full_sync(db, settings, mb["id"])
    assert "\\Answered" in server.folders["INBOX"].messages[1].flags
    audit = db.scalars(select(AuditLog).where(AuditLog.action == "mail_send")).all()
    assert len(audit) == 1
    text = f"{audit[0].summary} {audit[0].changes}"
    assert "Дякуємо" not in text and "sender1" not in text and "Re:" not in text


def test_provider_saving_sent_gets_no_append(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client, append_sent=False)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    r = admin_client.post(
        f"/api/v1/mail/mailboxes/{mb['id']}/send",
        json={"to": ["a@example.org"], "subject": "Hi", "body": "x"},
    )
    assert r.status_code == 202
    run_jobs(jobs)
    assert len(server.sent) == 1 and server.appends == []


def test_send_validation_and_size_limit(
    admin_client: TestClient, server: FakeServer, env: MailEnv, jobs: list
) -> None:
    mb = connect(admin_client)
    url = f"/api/v1/mail/mailboxes/{mb['id']}/send"
    assert admin_client.post(url, json={"to": [], "body": "x"}).status_code == 422
    assert admin_client.post(url, json={"to": ["not-an-address"]}).status_code == 422
    env.max_send_mb = 1
    big = admin_client.post(url, json={"to": ["a@example.org"], "body": "x" * 1_100_000})
    assert big.status_code == 422


def test_errors_back_off_and_do_not_block_others(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good = connect(admin_client, address="good@example.org")
    bad = connect(admin_client, address="bad@example.org", imap_host="imap.broken")
    jobs.clear()
    server.add("INBOX", inbox_raw(1))
    real = server.connect

    def flaky(config):  # type: ignore[no-untyped-def]
        if config.host == "imap.broken":
            raise MailError("timeout")
        return real(config)

    monkeypatch.setattr(sync.transport, "connector", flaky)
    now = datetime.now(UTC)
    stats = sync.run_sync(db, settings, now=now)
    assert stats["mailboxes"] == 2
    db.expire_all()
    g, b = db.get(Mailbox, good["id"]), db.get(Mailbox, bad["id"])
    assert g is not None and b is not None
    assert g.status == "ok" and len(messages(admin_client, good["id"])) == 1
    assert b.status == "error" and b.last_error == "timeout" and b.attempts == 1
    first = sync._aware(b.next_sync_at)
    assert first is not None and first > now
    # Not due yet: skipped; when due again: the backoff grows.
    sync.run_sync(db, settings, now=now + timedelta(seconds=30))
    db.expire_all()
    assert db.get(Mailbox, bad["id"]).attempts == 1  # type: ignore[union-attr]
    sync.run_sync(db, settings, now=now + timedelta(minutes=3))
    db.expire_all()
    b2 = db.get(Mailbox, bad["id"])
    assert b2 is not None and b2.attempts == 2
    assert sync._aware(b2.next_sync_at) - (now + timedelta(minutes=3)) == timedelta(minutes=5)  # type: ignore[operator]


def test_auth_failure_stops_mailbox_and_send_retries(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    server.password = "changed"
    full_sync(db, settings, mb["id"])
    got = admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}").json()
    assert got["status"] == "auth" and got["last_error"] == "auth"
    # Fixed by entering the new password.
    r = admin_client.patch(f"/api/v1/mail/mailboxes/{mb['id']}", json={"password": "changed"})
    assert r.status_code == 200 and r.json()["status"] == "ok"
    run_jobs(jobs)
    assert admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}").json()["test_status"] == "ok"
    # A transient SMTP error keeps the message queued with backoff.
    server.smtp_fail = MailError("network")
    admin_client.post(
        f"/api/v1/mail/mailboxes/{mb['id']}/send", json={"to": ["a@example.org"], "body": "x"}
    )
    run_jobs(jobs)
    out = db.scalar(select(MailOutbox))
    assert out is not None
    db.refresh(out)
    assert out.status == "queued" and out.attempts == 1 and out.last_error == "network"
    # A permanent one ends in "error"; retry puts it back.
    server.smtp_fail = MailError("recipients", transient=False)
    out.next_attempt_at = None
    db.commit()
    sync.work_now(mb["id"], settings)
    db.refresh(out)
    assert out.status == "error"
    server.smtp_fail = None
    r = admin_client.post(f"/api/v1/mail/outbox/{out.id}/retry")
    assert r.status_code == 200 and r.json()["status"] == "queued"
    run_jobs(jobs)
    db.refresh(out)
    assert out.status == "sent" and len(server.sent) == 1


def test_connection_test_reports_stage(
    admin_client: TestClient, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)
    server.smtp_fail = MailError("tls")
    run_jobs(jobs)
    got = admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}").json()
    assert got["test_status"] == "error" and got["test_result"] == "smtp_tls"


def test_password_unreadable_after_key_change(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
) -> None:
    mb = connect(admin_client)
    jobs.clear()
    other = settings.model_copy(
        update={"secret_key": "another-secret-key-after-restore-0123456789"}
    )
    sync.work_now(mb["id"], other, sync=True)
    db.expire_all()
    row = db.get(Mailbox, mb["id"])
    assert row is not None and row.status == "password"


def test_password_never_logged_or_returned(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    mb = connect(admin_client)
    run_jobs(jobs)
    server.fail = MailError("network")
    full_sync(db, settings, mb["id"])
    server.fail = None
    admin_client.patch(f"/api/v1/mail/mailboxes/{mb['id']}", json={"password": PASSWORD + "x"})
    run_jobs(jobs)
    assert PASSWORD not in caplog.text
    listing = admin_client.get("/api/v1/mail/mailboxes").text
    assert PASSWORD not in listing and "password" not in listing
    row = db.get(Mailbox, mb["id"])
    assert row is not None and row.password_blob and PASSWORD not in row.password_blob
    for a in db.scalars(select(AuditLog)).all():
        assert PASSWORD not in f"{a.summary} {a.changes}"
        assert "password_blob" not in str(a.changes)
    page = admin_client.get(f"/mail/mailboxes/{mb['id']}").text
    assert PASSWORD not in page


def test_mailbox_disconnect_drops_cache(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    server.add("INBOX", inbox_raw(1))
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    assert db.scalar(select(MailMessage.id)) is not None
    r = admin_client.delete(f"/api/v1/mail/mailboxes/{mb['id']}")
    assert r.status_code == 204
    db.expire_all()
    assert db.scalar(select(MailMessage.id)) is None
    row = db.get(Mailbox, mb["id"])
    assert row is not None and row.deleted_at is not None and row.password_blob is None
    assert admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}").status_code == 404


def test_seed_demo_mailbox(db: Session, seed: Seed) -> None:
    from app.core.context import Actor, ClubContext
    from app.core.models import Role
    from app.modules.mail.seed import seed as mail_seed

    ctx = ClubContext(
        club_id=seed.club.id,
        actor=Actor(seed.admin.id, "admin", seed.club.id, Role.ADMIN),
    )
    mail_seed(db, ctx, 10)
    db.commit()
    rows = db.scalars(select(MailMessage)).all()
    assert len(rows) >= 19
    mb = db.scalar(select(Mailbox))
    assert mb is not None and mb.sync_enabled is False and mb.password_blob is None
    mail_seed(db, ctx, 10)  # idempotent
    assert db.scalar(select(Mailbox.id).where(Mailbox.id != mb.id)) is None
