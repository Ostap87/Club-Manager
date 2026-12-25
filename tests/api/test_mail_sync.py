"""Mail sync and sending against the in-memory fake IMAP/SMTP server: initial and
incremental sync, UIDVALIDITY change, flags and moves written back, sending with a copy
in "Sent", errors with backoff, authentication errors, and passwords never logged."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import utcnow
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
from tests.conftest import Seed, page_csrf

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
        "when": utcnow() - timedelta(days=days_ago),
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
    now = utcnow()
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


# ---- robustness (review fixes) -------------------------------------------------------------


def test_crafted_date_header_does_not_stop_the_sync(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    bad = inbox_raw(1).replace(
        next(line for line in inbox_raw(1).split(b"\n") if line.startswith(b"Date:")),
        b"Date: Fri, 31 Dec 9999 23:59:59 -1200",
    )
    server.add("INBOX", bad)
    server.add("INBOX", inbox_raw(2))
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    assert len(messages(admin_client, mb["id"])) == 2
    assert admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}").json()["status"] == "ok"


def test_attachment_with_unusual_extension_is_saved(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    for name in ("\u0437\u0432\u0456\u0442.\u0434\u043e\u043a", "budget.numbers"):
        server.add(
            "INBOX", inbox_raw(1, attachment=(name, b"DATA-" + name.encode(), "application/x-any"))
        )
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    for row in messages(admin_client, mb["id"]):
        admin_client.get(f"/api/v1/mail/messages/{row['id']}")
        run_jobs(jobs)
        [att] = admin_client.get(f"/api/v1/mail/messages/{row['id']}").json()["attachments"]
        assert admin_client.get(f"/api/v1/mail/attachments/{att['id']}").status_code == 202
        run_jobs(jobs)
        got = admin_client.get(f"/api/v1/mail/attachments/{att['id']}")
        assert got.status_code == 200 and got.content.startswith(b"DATA-")
    assert sync.storage_ext("x.SQLITE3") == "sqlit" and sync.storage_ext("noext") == "bin"


def test_subject_line_breaks_and_unexpected_errors_do_not_stick_in_sending(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    url = f"/api/v1/mail/mailboxes/{mb['id']}/send"
    r = admin_client.post(
        url, json={"to": ["a@example.org"], "subject": "One\r\nBcc: evil@example.org", "body": "x"}
    )
    assert r.status_code == 202, r.text
    run_jobs(jobs)
    [sent] = server.sent
    assert sent.rcpts == ["a@example.org"] and b"\nBcc:" not in sent.raw
    assert b"Subject: One Bcc: evil@example.org" in sent.raw

    def boom(*_a: object, **_k: object) -> None:
        raise KeyError("unexpected")

    monkeypatch.setattr(sync.transport, "sender", boom)
    assert admin_client.post(url, json={"to": ["b@example.org"], "body": "y"}).status_code == 202
    assert admin_client.post(url, json={"to": ["c@example.org"], "body": "z"}).status_code == 202
    run_jobs(jobs)
    db.expire_all()
    rows = db.scalars(select(MailOutbox).order_by(MailOutbox.created_at)).all()
    assert [(o.status, o.last_error) for o in rows[1:]] == [("error", "internal")] * 2


def test_interrupted_send_is_not_resent_automatically(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    url = f"/api/v1/mail/mailboxes/{mb['id']}/send"
    assert admin_client.post(url, json={"to": ["a@example.org"], "body": "x"}).status_code == 202
    jobs.clear()
    out = db.scalar(select(MailOutbox))
    assert out is not None
    out.status = "sending"  # the process died in the middle of a send
    db.commit()
    db.execute(MailOutbox.__table__.update().values(updated_at=utcnow() - timedelta(hours=1)))
    db.commit()
    full_sync(db, settings, mb["id"])
    db.refresh(out)
    assert (out.status, out.last_error) == ("error", "unconfirmed") and server.sent == []
    page = f"/mail?mb={mb['id']}"
    html = admin_client.get(page).text
    assert 'type="checkbox" name="confirm" value="1" required' in html
    assert 'type="hidden" name="confirm"' not in html
    retry = f"/mail/outbox/{out.id}/retry"
    form = {"csrf_token": page_csrf(admin_client, page), "sender": "club@example.org"}
    for value in ({}, {"confirm": "0"}):
        r = admin_client.post(retry, data=form | value, follow_redirects=False)
        assert r.status_code == 303 and "mail.error.retry_unconfirmed" in r.headers["set-cookie"]
    full_sync(db, settings, mb["id"])
    assert server.sent == [] and out.status == "error"
    for _ in range(2):
        r = admin_client.post(retry, data=form | {"confirm": "1"}, follow_redirects=False)
        assert r.status_code == 303
    jobs.clear()  # restart before the background job runs
    full_sync(db, settings, mb["id"])
    full_sync(db, settings, mb["id"])
    assert len(server.sent) == 1 and out.status == "sent"
    assert db.scalars(select(MailOutbox)).all() == [out]
    # The connection dropped while the message was on its way: also no automatic resend.
    server.smtp_fail = MailError("unconfirmed")
    assert admin_client.post(url, json={"to": ["b@example.org"], "body": "y"}).status_code == 202
    run_jobs(jobs)
    db.expire_all()
    second = db.scalars(select(MailOutbox).order_by(MailOutbox.created_at)).all()[1]
    assert (second.status, second.last_error) == ("error", "unconfirmed")


def test_every_save_checks_both_servers_even_offline(
    admin_client: TestClient, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)
    run_jobs(jobs)
    url = f"/mail/mailboxes/{mb['id']}"
    api = "/api/v1" + url
    server.fail = MailError("timeout")
    data = {
        "csrf_token": page_csrf(admin_client, url),
        "address": mb["address"],
        "display_name": "Renamed",
        "imap_host": mb["imap_host"],
        "smtp_host": mb["smtp_host"],
    }
    r = admin_client.post(url, data=data, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == url + "?saved=1"
    pending = admin_client.get(api).json()
    assert pending["test_status"] == "requested"
    assert pending["test_imap"] is None and pending["test_smtp"] is None
    run_jobs(jobs)
    page = admin_client.get(r.headers["location"]).text
    assert 'data-test-imap="timeout"' in page and 'data-test-smtp="timeout"' in page
    assert PASSWORD not in page and "Збережено, але" in page
    server.fail = None
    assert admin_client.patch(api, json={"signature": "Club"}).json()["test_status"] == "requested"
    run_jobs(jobs)
    assert admin_client.get(api).json()["test_status"] == "ok" and server.sent == []
    assert admin_client.get(api).json()["last_sync_at"]
    changed = admin_client.patch(api, json={"imap_host": "new.example.org"})
    assert changed.json()["last_sync_at"] is None


def test_save_during_check_does_not_publish_the_previous_result(
    admin_client: TestClient, server: FakeServer, jobs: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    mb = connect(admin_client)
    api = f"/api/v1/mail/mailboxes/{mb['id']}"

    def save_while_checking(_: object) -> None:
        assert admin_client.patch(api, json={"smtp_port": 587}).status_code == 200
        raise MailError("timeout")

    with monkeypatch.context() as patch:
        patch.setattr(sync, "smtp_checker", save_while_checking)
        jobs.pop(0)()
    pending = admin_client.get(api).json()
    assert pending["test_status"] == "requested" and pending["test_smtp"] is None
    run_jobs(jobs)
    assert admin_client.get(api).json()["test_status"] == "ok"


def test_outbox_row_is_claimed_once(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    url = f"/api/v1/mail/mailboxes/{mb['id']}/send"
    assert admin_client.post(url, json={"to": ["a@example.org"], "body": "x"}).status_code == 202
    jobs.clear()
    original = sync.server_config

    def other_worker_takes_it(m: Mailbox, s: Settings, proto: str) -> object:
        # Between loading the queue and claiming the row, another process claims it.
        if proto == "smtp":
            other = sync.get_db().session()
            other.execute(MailOutbox.__table__.update().values(status="sending"))
            other.commit()
            other.close()
        return original(m, s, proto)

    sync.server_config = other_worker_takes_it  # type: ignore[assignment]
    try:
        full_sync(db, settings, mb["id"])
    finally:
        sync.server_config = original
    assert server.sent == []


def test_permanent_server_refusal_does_not_block_the_mailbox(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    server.add("INBOX", inbox_raw(1))
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    msg = messages(admin_client, mb["id"])[0]
    r = admin_client.post(f"/api/v1/mail/messages/{msg['id']}/move", json={"target": "archive"})
    assert r.status_code in (200, 204), r.text
    jobs.clear()
    from app.modules.mail.fake import FakeImap

    real_move = FakeImap.move

    def refuse(self: FakeImap, uids: object, dest: str) -> None:
        raise MailError("server", transient=False)

    FakeImap.move = refuse  # type: ignore[method-assign]
    try:
        server.add("INBOX", inbox_raw(2))
        full_sync(db, settings, mb["id"])
    finally:
        FakeImap.move = real_move  # type: ignore[method-assign]
    got = admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}").json()
    assert got["status"] == "ok"
    # The refused move is dropped, the message is back in the inbox, new mail arrived.
    assert sorted(m["subject"] for m in messages(admin_client, mb["id"])) == [
        "\u041b\u0438\u0441\u0442 1",
        "\u041b\u0438\u0441\u0442 2",
    ]
    row = db.scalar(select(MailMessage).where(MailMessage.id == msg["id"]))
    assert row is not None
    db.refresh(row)
    assert row.pending is None and row.removed is False


def test_sync_skips_disabled_module_and_inactive_owner(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    seed: Seed,
) -> None:
    from tests.api.conftest_b import disable_module

    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    server.add("INBOX", inbox_raw(1))
    logins = server.logins
    disable_module(admin_client, "mail")
    db.expire_all()
    assert sync.run_sync(db, settings)["mailboxes"] == 0 and server.logins == logins


def test_orphaned_mail_files_are_swept(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    import os

    from app.core.storage import current_storage, new_key

    mb = connect(admin_client)
    club_id = db.scalar(select(Mailbox.club_id))
    assert club_id is not None
    old = new_key(club_id, "mail", "pdf")
    fresh = new_key(club_id, "mail", "pdf")
    kept = new_key(club_id, "medical", "pdf")
    for key in (old, fresh, kept):
        current_storage().put(key, b"x")
    past = (utcnow() - timedelta(days=3)).timestamp()
    for key in (old, kept):
        os.utime(settings.uploads_dir / key, (past, past))
    assert sync.sweep_orphans(db) == 1
    assert not current_storage().exists(old)
    assert current_storage().exists(fresh) and current_storage().exists(kept)
    assert mb["id"]


def test_server_flags_still_refresh_after_a_local_change_was_written_back(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    """Found with a real Gmail account: after a local change was written back, ``pending``
    was stored as JSON ``null`` instead of SQL NULL, so the message never took flags from
    the server again and the mailbox looked busy on every run."""
    server.add("INBOX", inbox_raw(1))
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    one = messages(admin_client, mb["id"])[0]["id"]
    r = admin_client.patch(f"/api/v1/mail/messages/{one}", json={"seen": True})
    assert r.status_code == 200
    run_jobs(jobs)
    assert server.folders["INBOX"].messages[1].flags == {"\\Seen"}
    db.expire_all()
    assert db.get(MailMessage, one).pending is None  # type: ignore[union-attr]
    assert not sync._has_work(db, db.get(Mailbox, mb["id"]))  # type: ignore[arg-type]
    # Marked unread elsewhere (Gmail web): the next sync shows it.
    server.folders["INBOX"].messages[1].flags.discard("\\Seen")
    full_sync(db, settings, mb["id"])
    assert messages(admin_client, mb["id"])[0]["seen"] is False


def test_rows_left_with_json_null_pending_heal_on_the_next_run(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    """Installations that ran the old code have rows with JSON ``null``: they are cleaned."""
    server.add("INBOX", inbox_raw(1))
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    one = messages(admin_client, mb["id"])[0]["id"]
    db.execute(text("update mail_message set pending = 'null' where id = :i"), {"i": one})
    db.commit()
    server.folders["INBOX"].messages[1].flags.add("\\Flagged")
    full_sync(db, settings, mb["id"])
    full_sync(db, settings, mb["id"])
    raw = db.execute(text("select pending from mail_message where id = :i"), {"i": one})
    assert raw.scalar() is None
    assert messages(admin_client, mb["id"])[0]["flagged"] is True


def test_message_page_forms_carry_the_csrf_token(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    """Found in a browser: the message partial imported ``csrf`` without context, so the
    flag / move forms had an empty token and every click answered 403."""
    server.add("INBOX", inbox_raw(1))
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    one = messages(admin_client, mb["id"])[0]["id"]
    page = admin_client.get(f"/mail?m={one}")
    assert page.status_code == 200
    tokens = re.findall(
        r'action="/mail/messages/[^"]+/(?:flags|move)">\s*<input type="hidden" '
        r'name="csrf_token" value="([^"]*)"',
        page.text,
    )
    assert len(tokens) >= 3 and all(tokens)
    r = admin_client.post(
        f"/mail/messages/{one}/flags",
        data={"csrf_token": tokens[0], "flagged": "1", "back": "/mail"},
        headers={"X-CSRF-Token": ""},
        follow_redirects=False,
    )
    assert r.status_code == 303
    test_page = admin_client.get(f"/mail/mailboxes/{mb['id']}")
    assert 'name="csrf_token" value=""' not in test_page.text


# ---- what happened to a letter and what to do next (S-MAIL-STATUS) ------------------

WRONG = "Wrong-Pass-7781"


def _send(c: TestClient, mb_id: str, to: str = "parent@example.org") -> None:
    r = c.post(f"/api/v1/mail/mailboxes/{mb_id}/send", json={"to": [to], "body": "x"})
    assert r.status_code == 202, r.text


def _no_secret(db: Session, *texts: str) -> None:
    audit = " ".join(f"{a.summary} {a.changes}" for a in db.scalars(select(AuditLog)).all())
    for blob in (*texts, audit):
        for secret in (PASSWORD, WRONG, "Username and Password not accepted"):
            assert secret not in blob


def test_held_letter_after_a_refused_login_shows_why_and_is_sent_once_after_the_fix(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    server.password = WRONG  # the password was changed in the mailbox itself
    _send(admin_client, mb["id"])
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    out = db.scalar(select(MailOutbox))
    assert out is not None and out.status == "queued" and server.sent == []
    page = admin_client.get(f"/mail?mb={mb['id']}").text
    assert 'data-outbox-reason="auth"' in page and "data-outbox-held" in page
    assert "parent@example.org" in page  # to whom the waiting letter is addressed
    assert 'data-outbox-next="auto_after_fix"' in page
    assert f'href="/mail/mailboxes/{mb["id"]}#mail-test" data-outbox-check' in page
    assert "Перевірте адресу та пароль додатка" in page
    # One reason, said once: the held note, then the specific hint.
    assert "data-outbox-held-note" in page and page.count("Сервер відхилив вхід") == 1
    assert "сервер не прийняв вхід у скриньку" not in page
    assert "data-mailbox-queued" in page
    [row] = admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}/outbox").json()
    assert row["held_by_mailbox"] is True and row["auto_retry"] is True
    assert row["to"] == ["parent@example.org"] and row["category"] == "auth"
    # Fixed: the held letter goes out by itself, exactly once, however often the job runs.
    r = admin_client.patch(f"/api/v1/mail/mailboxes/{mb['id']}", json={"password": WRONG})
    assert r.status_code == 200
    run_jobs(jobs)
    sync.work_now(mb["id"], settings)
    full_sync(db, settings, mb["id"])
    full_sync(db, settings, mb["id"])
    assert len(server.sent) == 1 and server.sent[0].rcpts == ["parent@example.org"]
    db.refresh(out)
    assert out.status == "sent"
    page = admin_client.get(f"/mail?mb={mb['id']}").text
    assert 'data-outbox-next="sent_note"' in page and "data-outbox-held" not in page
    _no_secret(db, page)


def test_smtp_535_names_the_part_the_hint_and_the_code_for_an_administrator(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    server.smtp_password = "smtp-only-secret"  # receiving works, sending is refused
    mb = connect(admin_client)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    got = admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}").json()
    assert got["test_status"] == "error" and got["test_imap"] == "ok"
    assert got["test_smtp"].startswith("auth") and got["status"] == "auth"
    test_page = admin_client.get(f"/mail/mailboxes/{mb['id']}").text
    assert 'data-test-imap="ok"' in test_page and 'data-test-smtp="auth"' in test_page
    assert "SMTP 535" in test_page and "smtp-only-secret" not in test_page
    jobs.clear()
    _send(admin_client, mb["id"])
    run_jobs(jobs)
    sync.work_now(mb["id"], settings)
    db.expire_all()
    out = db.scalar(select(MailOutbox))
    assert out is not None and out.status == "queued" and out.attempts == 0
    page = admin_client.get(f"/mail?mb={mb['id']}").text
    assert 'data-outbox-reason="auth"' in page and "data-outbox-code" in page
    assert "SMTP 535" in page and "Перевірте адресу та пароль додатка" in page
    [row] = admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}/outbox").json()
    assert row["smtp_code"] == 535 and row["held_by_mailbox"] is True
    # The password is fixed: the connection test passes both parts, the letter goes once.
    server.smtp_password = None
    r = admin_client.patch(f"/api/v1/mail/mailboxes/{mb['id']}", json={"password": PASSWORD})
    assert r.status_code == 200
    run_jobs(jobs)
    sync.work_now(mb["id"], settings)
    full_sync(db, settings, mb["id"])
    got = admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}").json()
    assert (got["test_imap"], got["test_smtp"], got["status"]) == ("ok", "ok", "ok")
    assert len(server.sent) == 1
    _no_secret(db, page, test_page, "smtp-only-secret")
    tests = db.scalars(select(AuditLog).where(AuditLog.action == "mail_test")).all()
    assert tests and all("smtp-only-secret" not in str(a.changes) for a in tests)


def test_manual_retry_reuses_the_row_and_a_second_retry_does_nothing(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    server.smtp_fail = MailError("recipients", transient=False)
    _send(admin_client, mb["id"])
    run_jobs(jobs)
    out = db.scalar(select(MailOutbox))
    assert out is not None
    db.refresh(out)
    assert out.status == "error"
    server.smtp_fail = None
    url = f"/api/v1/mail/outbox/{out.id}/retry"
    first, second = admin_client.post(url), admin_client.post(url)  # a double click
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] == second.json()["id"] == out.id
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    assert len(server.sent) == 1
    assert len(db.scalars(select(MailOutbox)).all()) == 1
    retries = db.scalars(select(AuditLog).where(AuditLog.action == "mail_retry")).all()
    assert len(retries) == 1
    # Retrying a sent letter is a no-op on the web too.
    token = page_csrf(admin_client, f"/mail?mb={mb['id']}")
    r = admin_client.post(
        f"/mail/outbox/{out.id}/retry", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    full_sync(db, settings, mb["id"])
    assert len(server.sent) == 1


def test_an_unconfirmed_letter_is_retried_only_when_confirmed(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    server.smtp_fail = MailError("unconfirmed", transient=False)
    _send(admin_client, mb["id"])
    run_jobs(jobs)
    server.smtp_fail = None
    out = db.scalar(select(MailOutbox))
    assert out is not None
    db.refresh(out)
    page = admin_client.get(f"/mail?mb={mb['id']}").text
    assert 'data-outbox-next="no_auto"' in page and 'name="confirm" value="1"' in page
    url = f"/api/v1/mail/outbox/{out.id}/retry"
    r = admin_client.post(url)
    assert r.status_code == 409 and r.json()["detail"] == "mail.error.retry_unconfirmed"
    assert server.sent == []
    r = admin_client.post(url, params={"confirm": "true"})
    assert r.status_code == 200 and r.json()["status"] == "queued"
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    assert len(server.sent) == 1


def test_another_smtp_server_on_a_refused_mailbox_asks_for_a_check_and_lets_the_letter_go(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    server.smtp_password = "smtp-only-secret"  # the old sending server refuses the login
    mb = connect(admin_client)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    _send(admin_client, mb["id"])
    jobs.clear()
    sync.work_now(mb["id"], settings)
    row = db.get(Mailbox, mb["id"])
    assert row is not None and row.status == "auth" and row.test_status == "error"
    server.smtp_password = None  # the new one accepts it
    r = admin_client.patch(f"/api/v1/mail/mailboxes/{mb['id']}", json={"smtp_port": 587})
    assert r.status_code == 200
    db.refresh(row)
    assert row.test_status == "requested" and row.test_requested_at is not None
    run_jobs(jobs)
    sync.work_now(mb["id"], settings)
    full_sync(db, settings, mb["id"])
    db.refresh(row)
    assert row.test_status == "ok" and row.status != "auth"
    assert len(server.sent) == 1 and db.scalar(select(MailOutbox)).status == "sent"


def test_a_new_password_requeues_failed_letters_without_their_old_reason(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    mb = connect(admin_client)
    full_sync(db, settings, mb["id"])
    jobs.clear()
    _send(admin_client, mb["id"], "a@example.org")
    _send(admin_client, mb["id"], "b@example.org")
    jobs.clear()
    failed, held = db.scalars(select(MailOutbox).order_by(MailOutbox.id)).all()
    # Stopped by an older version, and held by a refused SMTP login.
    failed.status, failed.last_error, failed.attempts = "error", "auth_535", 3
    held.status, held.last_error = "queued", "smtp_auth_535"
    db.get(Mailbox, mb["id"]).status = "auth"  # type: ignore[union-attr]
    db.commit()
    r = admin_client.patch(f"/api/v1/mail/mailboxes/{mb['id']}", json={"password": PASSWORD})
    assert r.status_code == 200
    db.expire_all()
    for row in (failed, held):
        assert (row.status, row.last_error, row.attempts) == ("queued", None, 0)
    out = admin_client.get(f"/api/v1/mail/mailboxes/{mb['id']}/outbox").json()
    assert [o["category"] for o in out] == [None, None]
    run_jobs(jobs)
    sync.work_now(mb["id"], settings)
    full_sync(db, settings, mb["id"])
    assert sorted(m.rcpts[0] for m in server.sent) == ["a@example.org", "b@example.org"]
