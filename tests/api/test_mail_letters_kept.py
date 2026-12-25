"""Letters that exist only in the program: they outlive a change of the mailbox settings
(paused, sent by an explicit click only), and what a new password does to them."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import utcnow
from app.core.storage import current_storage
from app.modules.mail import service as mail_service
from app.modules.mail import sync, transport
from app.modules.mail.fake import FakeServer
from app.modules.mail.models import Mailbox, MailMessage, MailOutbox
from app.modules.mail.settings import MailEnv
from app.modules.mail.transport import AuthFailed, MailError
from tests.api.test_attention import _of
from tests.api.test_mail_sync import PASSWORD, connect, full_sync, inbox_raw, run_jobs
from tests.conftest import page_csrf


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    queue: list[Callable[[], None]] = []
    monkeypatch.setattr(sync, "launcher", queue.append)
    return queue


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


def _write(c: TestClient, mb_id: str, to: str, *, file: bytes = b"plan", **data: str) -> None:
    r = c.post(
        "/mail/compose",
        data={
            "csrf_token": page_csrf(c, f"/mail/compose?mb={mb_id}"),
            "mailbox_id": mb_id,
            "to": to,
            "subject": f"Для {to}",
            "body": f"Текст для {to}",
            **data,
        },
        files=[("files", (f"{to[0]}.txt", file, "text/plain"))],
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text


def _rows(db: Session) -> dict[str, MailOutbox]:
    db.expire_all()
    return {o.to_addrs[0]: o for o in db.scalars(select(MailOutbox))}


def _patch(c: TestClient, mb_id: str, **values: object) -> None:
    r = c.patch(f"/api/v1/mail/mailboxes/{mb_id}", json=values)
    assert r.status_code == 200, r.text


@pytest.fixture
def two(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> str:
    """A mailbox with one received letter, one letter waiting for its next attempt
    (queued@) and one the server refused (error@), each with an attachment."""
    server.add("INBOX", inbox_raw(1))
    mb = str(connect(admin_client)["id"])
    full_sync(db, settings, mb)
    jobs.clear()
    server.smtp_fail = MailError("recipients", transient=False)
    _write(admin_client, mb, "error@example.org")
    run_jobs(jobs)
    server.smtp_fail = MailError("network")
    _write(admin_client, mb, "queued@example.org")
    run_jobs(jobs)
    server.smtp_fail = None
    assert {k: o.status for k, o in _rows(db).items()} == {
        "error@example.org": "error",
        "queued@example.org": "queued",
    }
    return mb


def _run_everything(db: Session, settings: Settings, mb_id: str, jobs: list) -> None:
    """The kicked workers, and the scheduled job long after any backoff."""
    run_jobs(jobs)
    full_sync(db, settings, mb_id)
    sync.run_sync(db, settings, now=utcnow() + timedelta(days=1))
    db.expire_all()


# ---- 02: another server or account -----------------------------------------------------


def test_unsent_letters_outlive_another_port_and_another_login(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    two: str,
) -> None:
    for change in ({"imap_port": 994}, {"username": "second@example.org"}):
        cached = db.scalar(select(MailMessage.id))
        _patch(admin_client, two, **change)
        db.expire_all()
        assert cached and db.get(MailMessage, cached) is None  # the cache itself is dropped
        _run_everything(db, settings, two, jobs)
        sync.cleanup(db, now=utcnow() + timedelta(days=30))
        rows = _rows(db)
        assert set(rows) == {"error@example.org", "queued@example.org"}
        for to, o in rows.items():
            assert (o.status, o.body) == ("paused", f"Текст для {to}")
            assert current_storage().get(str(o.attachments[0]["key"])) == b"plan"
        assert server.sent == []

    page = admin_client.get(f"/mail?mb={two}").text
    assert 'data-letters-paused="2"' in page and page.count('data-outbox-next="paused"') == 2
    assert "auto_after_fix" not in page
    assert page.count("Надіслати з club@example.org") == 2
    settings_page = admin_client.get(f"/mail/mailboxes/{two}").text
    assert 'data-letters-paused="2"' in settings_page
    states = admin_client.get(f"/api/v1/mail/mailboxes/{two}/outbox").json()
    assert {(o["state"], o["auto_retry"]) for o in states} == {("paused", False)}
    waiting = _of(admin_client, "mail.letter")
    assert [i["title"] for i in waiting] == ["Лист на паузі: сам не надішлеться"] * 2

    # Only the chosen letter goes, once, however often the button is pressed.
    chosen = _rows(db)["queued@example.org"].id
    form = {"csrf_token": page_csrf(admin_client, "/mail"), "sender": "club@example.org"}
    for _ in range(2):
        r = admin_client.post(f"/mail/outbox/{chosen}/retry", data=form, follow_redirects=False)
        assert r.status_code == 303
    _run_everything(db, settings, two, jobs)
    [out] = server.sent
    assert out.rcpts == ["queued@example.org"] and b"q.txt" in out.raw
    assert _rows(db)["error@example.org"].status == "paused"


def test_a_queued_letter_never_leaves_from_another_address_by_itself(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    two: str,
) -> None:
    """The login stays (the form sends the old one), only the address is another."""
    stale = page_csrf(admin_client, "/mail")
    _patch(admin_client, two, address="other@example.org", username="club@example.org")
    assert db.scalar(select(MailMessage.id)) is not None  # the same account: the cache stays
    _run_everything(db, settings, two, jobs)
    assert server.sent == []
    item = _rows(db)["queued@example.org"].id
    assert "Надіслати з other@example.org" in admin_client.get("/mail").text
    # A page opened before the change named the old address: that click sends nothing.
    for sender in ({"sender": "club@example.org"}, {}):
        r = admin_client.post(
            f"/mail/outbox/{item}/retry",
            data={"csrf_token": stale, **sender},
            follow_redirects=False,
        )
        assert r.status_code == 303 and "retry_sender" in r.headers["set-cookie"]
    # The API asks to confirm a paused letter.
    assert admin_client.post(f"/api/v1/mail/outbox/{item}/retry").status_code == 409
    _run_everything(db, settings, two, jobs)
    assert server.sent == []
    r = admin_client.post(f"/api/v1/mail/outbox/{item}/retry", params={"confirm": "true"})
    assert r.status_code == 200 and r.json()["status"] == "queued"
    _run_everything(db, settings, two, jobs)
    [out] = server.sent
    assert out.from_addr == "other@example.org"


def test_a_possibly_sent_letter_still_asks_to_confirm_after_the_pause(
    admin_client: TestClient, db: Session, two: str
) -> None:
    row = _rows(db)["error@example.org"]
    row.last_error = "unconfirmed"
    db.commit()
    _patch(admin_client, two, imap_port=994)
    assert (_rows(db)["error@example.org"].status, row.last_error) == ("paused", "unconfirmed")
    page = admin_client.get("/mail").text
    assert 'name="confirm" value="1"' in page
    r = admin_client.post(
        f"/mail/outbox/{row.id}/retry",
        data={"csrf_token": page_csrf(admin_client, "/mail"), "sender": "club@example.org"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and _rows(db)["error@example.org"].status == "paused"


@pytest.mark.parametrize("failure", [None, MailError("network"), AuthFailed(535)])
def test_the_account_changes_while_a_letter_is_being_sent(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    monkeypatch: pytest.MonkeyPatch,
    failure: MailError | None,
) -> None:
    """The letter on its way ends as the old account ends it; it is not queued for the new
    one, and the refusal of the old login is not put on the new settings."""
    mb = str(connect(admin_client)["id"])
    full_sync(db, settings, mb)
    jobs.clear()
    _write(admin_client, mb, "first@example.org")
    _write(admin_client, mb, "second@example.org")

    def send(config: object, sender: str, rcpts: list[str], raw: bytes) -> None:
        _patch(admin_client, mb, address="other@example.org", username="other@example.org")
        monkeypatch.setattr(transport, "sender", server.send)
        if failure is not None:
            raise failure
        server.send(config, sender, rcpts, raw)  # type: ignore[arg-type]

    monkeypatch.setattr(transport, "sender", send)
    sync.work_now(mb, settings)
    rows = _rows(db)
    assert rows["second@example.org"].status == "paused"
    assert rows["first@example.org"].status == ("sent" if failure is None else "paused")
    _run_everything(db, settings, mb, jobs)
    assert [m.from_addr for m in server.sent] == ([] if failure else ["club@example.org"])
    box = db.get(Mailbox, mb)
    assert box is not None and box.status == "ok"


def test_disconnecting_says_how_many_unsent_letters_go(
    admin_client: TestClient, db: Session, two: str
) -> None:
    keys = [str(o.attachments[0]["key"]) for o in _rows(db).values()]
    page = admin_client.get(f"/mail/mailboxes/{two}").text
    assert 'data-disconnect-unsent="2"' in page
    token = page_csrf(admin_client, "/mail")
    # The page was opened before the letters were written: ask again, delete nothing.
    r = admin_client.post(
        f"/mail/mailboxes/{two}/delete", data={"csrf_token": token}, follow_redirects=False
    )
    assert r.headers["location"].startswith(f"/mail/mailboxes/{two}")
    r = admin_client.delete(f"/api/v1/mail/mailboxes/{two}")
    assert r.status_code == 409 and r.json()["detail"] == "mail.error.disconnect_unsent"
    assert len(_rows(db)) == 2
    r = admin_client.post(
        f"/mail/mailboxes/{two}/delete",
        data={"csrf_token": token, "letters": " ".join(o.id for o in _rows(db).values())},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/mail" and _rows(db) == {}
    assert not any(current_storage().exists(k) for k in keys)


def test_a_paused_letter_is_opened_as_a_new_one_with_its_files(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    two: str,
) -> None:
    old = _rows(db)["queued@example.org"]
    old.in_reply_to, old.bcc_addrs = "<first@example.org>", ["hidden@example.org"]
    db.commit()
    _patch(admin_client, two, username="second@example.org")
    url = f"/mail/compose?letter={old.id}"
    assert f'href="{url}"' in admin_client.get("/mail").text
    page = admin_client.get(url).text
    assert "Текст для queued@example.org" in page and "q.txt" in page
    assert "hidden@example.org" in page  # to the one who wrote it
    assert re.search(r'name="kept" value="0" checked', page)
    data = {
        "csrf_token": page_csrf(admin_client, "/mail"),
        "letter": old.id,
        "mailbox_id": two,
        "to": "fixed@example.org",
        "subject": "Нова тема",
        "body": "Новий текст",
        "kept": "0",
    }
    bad = admin_client.post("/mail/compose", data={**data, "to": "x"})
    assert bad.status_code == 422 and re.search(r'name="kept" value="0" checked', bad.text)
    assert _rows(db)["queued@example.org"].status == "paused"
    for _ in range(2):  # a double click: one letter
        r = admin_client.post("/mail/compose", data=data, follow_redirects=False)
        assert r.status_code == 303
    assert set(_rows(db)) == {"fixed@example.org", "error@example.org"}
    _run_everything(db, settings, two, jobs)
    [out] = server.sent
    assert out.rcpts == ["fixed@example.org"] and b"q.txt" in out.raw
    assert b"In-Reply-To: <first@example.org>" in out.raw


# ---- 03: a new password --------------------------------------------------------------------


def test_the_form_says_what_a_new_password_does_before_it_is_saved(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    two: str,
) -> None:
    """A letter stopped by an older version (failed, a refused login), one held by the
    refused login, one the server refused for good: what the form promises happens."""
    _write(admin_client, two, "held@example.org")
    _write(admin_client, two, "paused@example.org")
    jobs.clear()
    rows = _rows(db)
    rows["queued@example.org"].status = "error"
    rows["queued@example.org"].last_error = "auth_535"
    rows["held@example.org"].last_error = "smtp_auth_535"
    rows["paused@example.org"].status = "paused"
    db.get(Mailbox, two).status = "auth"  # type: ignore[union-attr]
    db.commit()
    page = admin_client.get(f"/mail/mailboxes/{two}").text
    goes = int(re.search(r'data-letters-go="(\d+)"', page)[1])  # type: ignore[index]
    stay = int(re.search(r'data-letters-stay="(\d+)"', page)[1])  # type: ignore[index]
    for _ in range(2):  # a double click on "save"
        _patch(admin_client, two, password=PASSWORD)
    run_jobs(jobs)
    _run_everything(db, settings, two, jobs)  # the workers of a restarted program
    _run_everything(db, settings, two, jobs)
    sent = [m.rcpts[0] for m in server.sent]
    assert (len(sent), len(set(sent))) == (goes, goes)
    assert sum(o.status != "sent" for o in _rows(db).values()) == stay
    # "It will not be sent by itself" holds for the failed letter, until a click.
    assert sent == ["held@example.org"]
    failed = _rows(db)["queued@example.org"]
    assert (failed.status, failed.last_error) == ("error", "auth_535")
    assert admin_client.post(f"/api/v1/mail/outbox/{failed.id}/retry").status_code == 200
    _run_everything(db, settings, two, jobs)
    assert [m.rcpts[0] for m in server.sent] == ["held@example.org", "queued@example.org"]
