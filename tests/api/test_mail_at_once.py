"""The mailbox changes while something else happens to its letters: another request, a page
opened before, the worker that sends. The same tests run on PostgreSQL, where the requests
really go side by side (``tests/support/postgres.py``)."""

from __future__ import annotations

import html
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import get_db, utcnow
from app.core.storage import current_storage
from app.modules.mail import service as mail_service
from app.modules.mail import sync, transport
from app.modules.mail.fake import FakeImap, FakeServer
from app.modules.mail.models import Mailbox, MailOutbox
from app.modules.mail.service import MailService
from app.modules.mail.settings import MailEnv
from app.modules.mail.transport import AuthFailed, MailError
from tests.api.test_at_once import _headers, live  # noqa: F401 - the fixture of the server
from tests.api.test_mail_sync import PASSWORD, connect, full_sync, inbox_raw, messages, run_jobs
from tests.conftest import page_csrf
from tests.support.other_writer import write_lock_is_free

WAIT = 20.0


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    queue: list[Callable[[], None]] = []
    monkeypatch.setattr(sync, "launcher", queue.append)
    return queue


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    e = MailEnv(_env_file=None, initial_max=50, prefetch_bodies=0)  # type: ignore[call-arg]
    monkeypatch.setattr(sync, "mail_env", lambda: e)
    monkeypatch.setattr(mail_service, "mail_env", lambda: e)
    s = FakeServer(password=PASSWORD)
    s.install()
    yield s
    FakeServer.uninstall()


@pytest.fixture
def mb(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> str:
    server.add("INBOX", inbox_raw(1))
    mailbox = str(connect(admin_client)["id"])
    full_sync(db, settings, mailbox)
    jobs.clear()
    return mailbox


def _hidden(page: str, form: str) -> dict[str, list[str]]:
    """The hidden fields of the form whose opening tag matches ``form``, as a browser sends
    them."""
    found = re.search(rf"<form[^>]*{form}.*?</form>", page, re.S)
    assert found, form
    out: dict[str, list[str]] = {}
    for tag in re.findall(r'<input[^>]*type="hidden"[^>]*>', found[0]):
        name, value = re.search(r'name="([^"]+)"', tag), re.search(r'value="([^"]*)"', tag)
        assert name and value
        out.setdefault(name[1], []).append(html.unescape(value[1]))
    return out


def _letter(db: Session, mb: str, to: str, status: str = "queued", **more: object) -> str:
    box = db.get(Mailbox, mb)
    assert box is not None
    key = f"{box.club_id}/mail/{to.split('@')[0]}.txt"
    current_storage().put(key, b"plan")
    row = MailOutbox(
        club_id=box.club_id,
        mailbox_id=mb,
        created_by=box.owner_user_id,
        to_addrs=[to],
        subject=f"Для {to}",
        body=f"Текст для {to}",
        status=status,
        attachments=[{"name": "plan.txt", "key": key, "size": 4, "own": True}],
        **more,
    )
    db.add(row)
    db.commit()
    return row.id


def _status(db: Session) -> dict[str, str]:
    db.expire_all()
    return {o.to_addrs[0]: o.status for o in db.scalars(select(MailOutbox))}


def _box(db: Session, mb: str) -> Mailbox:
    db.expire_all()
    box = db.get(Mailbox, mb)
    assert box is not None
    return box


def _files(db: Session, mb: str) -> list[str]:
    club = _box(db, mb).club_id
    names = ("shown", "sent", "unseen", "going")
    return [n for n in names if current_storage().exists(f"{club}/mail/{n}.txt")]


# ---- disconnecting: only what the person was told about ----------------------------------


def test_disconnecting_deletes_only_the_letters_that_were_shown(
    admin_client: TestClient, db: Session, mb: str
) -> None:
    """One letter is shown; it goes out and another is written before the click."""
    first = _letter(db, mb, "sent@example.org", "error")
    url = f"/mail/mailboxes/{mb}"
    form = _hidden(admin_client.get(url).text, 'action="[^"]*/delete"')
    db.get(MailOutbox, first).status = "sent"  # type: ignore[union-attr]
    db.commit()
    _letter(db, mb, "unseen@example.org", "error")
    r = admin_client.post(f"{url}/delete", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(url)
    assert _status(db)["unseen@example.org"] == "error" and "unseen" in _files(db, mb)
    assert _box(db, mb).deleted_at is None
    # The page says it now, and the same click with what it says is good.
    form = _hidden(admin_client.get(url).text, 'action="[^"]*/delete"')
    r = admin_client.post(f"{url}/delete", data=form, follow_redirects=False)
    assert r.headers["location"] == "/mail"
    assert "unseen@example.org" not in _status(db) and "unseen" not in _files(db, mb)


def test_the_api_names_the_letters_that_go_with_the_mailbox(
    admin_client: TestClient, db: Session, mb: str
) -> None:
    shown = _letter(db, mb, "shown@example.org", "paused")
    url = f"/api/v1/mail/mailboxes/{mb}"
    r = admin_client.delete(url)
    assert r.status_code == 409
    assert r.json() == {"detail": "mail.error.disconnect_unsent", "letters": [shown]}
    unseen = _letter(db, mb, "unseen@example.org")
    r = admin_client.delete(url, params={"letter": shown})
    assert r.status_code == 409 and set(r.json()["letters"]) == {shown, unseen}
    assert len(_status(db)) == 2
    assert admin_client.delete(url, params={"letter": [shown, unseen]}).status_code == 204
    assert _status(db) == {} and _files(db, mb) == []


def test_a_mailbox_is_not_disconnected_while_a_letter_is_being_sent(
    admin_client: TestClient, db: Session, mb: str
) -> None:
    going = _letter(db, mb, "going@example.org", "sending", updated_at=utcnow())
    url = f"/mail/mailboxes/{mb}"
    form = _hidden(admin_client.get(url).text, 'action="[^"]*/delete"')
    r = admin_client.post(f"{url}/delete", data=form, follow_redirects=False)
    assert r.headers["location"].startswith(url)
    assert "disconnect_sending" in r.headers["set-cookie"]
    r = admin_client.delete(f"/api/v1{url}", params={"letter": going})
    assert r.status_code == 409 and r.json()["detail"] == "mail.error.disconnect_sending"
    assert _box(db, mb).deleted_at is None and _status(db) == {"going@example.org": "sending"}
    # A program that stopped in the middle of it does not hold the mailbox for ever: the
    # letter is one of the unsent then, shown and deleted with its file.
    db.get(MailOutbox, going).updated_at = utcnow() - timedelta(minutes=20)  # type: ignore[union-attr]
    db.commit()
    page = admin_client.get(url).text
    assert 'data-disconnect-unsent="1"' in page
    form = _hidden(page, 'action="[^"]*/delete"')
    r = admin_client.post(f"{url}/delete", data=form, follow_redirects=False)
    assert r.headers["location"] == "/mail"
    assert _status(db) == {} and _files(db, mb) == []


# ---- the settings are saved at the same moment ---------------------------------------------


@contextmanager
def _saving(
    c: TestClient, mb: str, monkeypatch: pytest.MonkeyPatch, **values: object
) -> Iterator[Callable[[], None]]:
    """The settings are being saved: the letters are paused, nothing is committed yet. The
    block calls what it gets to let the save finish."""
    paused, go = threading.Event(), threading.Event()
    original = MailService._pause_letters

    def pause(self: MailService, box: Mailbox) -> None:
        original(self, box)
        paused.set()
        go.wait(WAIT)

    monkeypatch.setattr(MailService, "_pause_letters", pause)
    answers: list[int] = []
    saver = threading.Thread(
        target=lambda: answers.append(
            c.patch(f"/api/v1/mail/mailboxes/{mb}", json=values).status_code
        )
    )
    saver.start()
    assert paused.wait(WAIT)

    def finish() -> None:
        go.set()
        saver.join(WAIT)

    try:
        yield finish
    finally:
        finish()
    assert answers == [200]


NEW = {"address": "other@example.org", "username": "other@example.org"}


@pytest.mark.parametrize("what", ["retry", "retry_web", "send", "rewrite"])
def test_a_letter_asked_for_during_a_save_does_not_leave_from_the_new_address(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    mb: str,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
) -> None:
    item = _letter(db, mb, "shown@example.org", "error", last_error="smtp_recipients")
    form = {"csrf_token": page_csrf(admin_client, "/mail"), "sender": "club@example.org"}
    letter = {"mailbox_id": mb, "to": "new@example.org", "subject": "Тема", "body": "Текст"}
    db.commit()

    def ask() -> None:
        if what == "retry":
            admin_client.post(f"/api/v1/mail/outbox/{item}/retry", params={"confirm": "true"})
        elif what == "retry_web":
            admin_client.post(f"/mail/outbox/{item}/retry", data=form, follow_redirects=False)
        elif what == "send":
            admin_client.post(f"/api/v1/mail/mailboxes/{mb}/send", json={"to": ["new@example.org"]})
        else:
            admin_client.post(
                "/mail/compose",
                data={"csrf_token": form["csrf_token"], "letter": item, **letter},
                follow_redirects=False,
            )

    with _saving(admin_client, mb, monkeypatch, **NEW) as finish:
        asker = threading.Thread(target=ask)
        asker.start()
        asker.join(0.7)
        assert asker.is_alive()  # it waits for the save
        finish()
        asker.join(WAIT)
        assert not asker.is_alive()
    assert _status(db) == {"shown@example.org": "paused"}
    run_jobs(jobs)
    sync.run_sync(db, settings, now=utcnow() + timedelta(days=1))
    assert server.sent == []


@pytest.mark.parametrize("refusal", [AuthFailed(535), MailError("network"), None])
def test_a_save_and_the_worker_that_ends_a_letter_do_not_block_each_other(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    mb: str,
    monkeypatch: pytest.MonkeyPatch,
    refusal: MailError | None,
) -> None:
    _letter(db, mb, "going@example.org")
    _letter(db, mb, "shown@example.org")
    db.commit()
    sending, answer = threading.Event(), threading.Event()

    def send(config: object, sender: str, rcpts: list[str], raw: bytes) -> None:
        sending.set()
        answer.wait(WAIT)
        if refusal is not None:
            raise refusal

    monkeypatch.setattr(transport, "sender", send)
    worker = threading.Thread(target=lambda: sync.work_now(mb, settings))
    worker.start()
    assert sending.wait(WAIT)
    with _saving(admin_client, mb, monkeypatch, **NEW) as finish:
        answer.set()
        worker.join(0.7)
        assert worker.is_alive()  # it waits for the save
        finish()
        worker.join(WAIT)
        assert not worker.is_alive()
    going = "paused" if refusal else "sent"
    assert _status(db) == {"going@example.org": going, "shown@example.org": "paused"}
    assert _box(db, mb).status == "new"


# ---- the refusal of the password that is not there any more -------------------------------


@pytest.mark.parametrize("where", ["smtp", "imap"])
def test_a_refusal_of_the_old_password_is_not_put_on_the_new_one(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    mb: str,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    _letter(db, mb, "shown@example.org")
    db.commit()

    def refuse(*_: object) -> None:
        server.install()
        r = admin_client.patch(f"/api/v1/mail/mailboxes/{mb}", json={"password": PASSWORD})
        assert r.status_code == 200
        raise AuthFailed(535)

    monkeypatch.setattr(transport, "sender" if where == "smtp" else "connector", refuse)
    sync.work_now(mb, settings)
    box = _box(db, mb)
    assert (box.status, box.last_error) == ("ok", None)
    assert _status(db) == {"shown@example.org": "queued"}
    run_jobs(jobs)
    assert [m.rcpts for m in server.sent] == [["shown@example.org"]]
    assert _box(db, mb).status == "ok"


def test_a_worker_that_waited_sees_what_the_other_one_left(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    mb: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker reads the mailbox, then waits its turn; meanwhile the one before it puts
    a refusal there. The check that passes takes it off."""
    _letter(db, mb, "shown@example.org")
    assert admin_client.post(f"/api/v1/mail/mailboxes/{mb}/test").status_code == 202
    jobs.clear()
    turn = sync.mailbox_lock

    @contextmanager
    def waits(mailbox_id: str, *, wait: bool = True) -> Iterator[bool]:
        with turn(mailbox_id, wait=wait) as got:
            with get_db().session() as other:
                box = other.get(Mailbox, mailbox_id)
                assert box is not None
                box.status, box.last_error = "auth", "smtp_auth_535"
                other.commit()
            yield got

    monkeypatch.setattr(sync, "mailbox_lock", waits)
    sync.work_now(mb, settings)
    box = _box(db, mb)
    assert (box.test_status, box.status, box.last_error) == ("ok", "ok", None)
    assert [m.rcpts for m in server.sent] == [["shown@example.org"]]


# ---- a form opened before the change -------------------------------------------------------


@pytest.mark.parametrize("reply", [False, True])
def test_a_letter_written_before_the_address_changed_is_shown_again(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    mb: str,
    reply: bool,
) -> None:
    more = ""
    if reply:
        listed = admin_client.get(f"/api/v1/mail/mailboxes/{mb}/folders").json()
        inbox = next(f["id"] for f in listed if f["role"] == "inbox")
        url = f"/api/v1/mail/mailboxes/{mb}/messages?folder={inbox}"
        [received] = admin_client.get(url).json()
        more = f"&reply={received['id']}&mode=reply"
    page = admin_client.get(f"/mail/compose?mb={mb}{more}").text
    data = {
        "mailbox_id": mb,
        "to": "to@example.org",
        "subject": "Збори",
        "body": "Довгий текст листа",
    }
    form = {**_hidden(page, "data-compose"), **data}
    r = admin_client.patch(
        f"/api/v1/mail/mailboxes/{mb}",
        json={"address": "other@example.org", "username": "club@example.org"},
    )
    assert r.status_code == 200
    files = [("files", ("plan.txt", b"plan", "text/plain"))]
    r = admin_client.post("/mail/compose", data=form, files=files, follow_redirects=False)
    assert r.status_code == 422 and _status(db) == {}
    assert "Довгий текст листа" in r.text and "plan.txt" in r.text
    changed = re.search(r"data-sender-changed.*?</div>", r.text, re.S)
    assert changed and "other@example.org" in changed[0]
    # The form names the new address now: sent as it is, it goes from there.
    form = {**_hidden(r.text, "data-compose"), **data}
    r = admin_client.post("/mail/compose", data=form, follow_redirects=False)
    assert r.status_code == 303
    run_jobs(jobs)
    assert [m.from_addr for m in server.sent] == ["other@example.org"]


def _rewrite(c: TestClient, mb: str, letter: str, body: str) -> dict[str, object]:
    page = c.get(f"/mail/compose?letter={letter}").text
    return {
        **_hidden(page, "data-compose"),
        "mailbox_id": mb,
        "to": "new@example.org",
        "subject": "Тема",
        "body": body,
        "kept": "0",
    }


def test_a_letter_written_anew_after_the_old_one_went_keeps_its_text(
    admin_client: TestClient, db: Session, mb: str
) -> None:
    item = _letter(db, mb, "shown@example.org", "error", last_error="smtp_recipients")
    form = _rewrite(admin_client, mb, item, "Виправлений текст")
    assert admin_client.post(f"/api/v1/mail/outbox/{item}/retry").status_code == 200
    r = admin_client.post("/mail/compose", data=form, follow_redirects=False)
    assert r.status_code == 409 and "Виправлений текст" in r.text
    assert "data-letter-gone" in r.text and "plan.txt" in r.text  # its file is to be chosen again
    assert _status(db) == {"shown@example.org": "queued"}
    # Sent once more, knowingly: a letter of its own.
    form = {**form, **_hidden(r.text, "data-compose")}
    form.pop("letter")
    form.pop("kept")
    r = admin_client.post("/mail/compose", data=form, follow_redirects=False)
    assert r.status_code == 303
    assert _status(db) == {"shown@example.org": "queued", "new@example.org": "queued"}


def test_two_texts_for_one_letter_the_second_is_not_lost(
    admin_client: TestClient, db: Session, mb: str
) -> None:
    item = _letter(db, mb, "shown@example.org", "paused")
    one = _rewrite(admin_client, mb, item, "Перший текст")
    other = _rewrite(admin_client, mb, item, "Другий текст")
    for _ in range(2):  # a double click is one letter and no question
        r = admin_client.post("/mail/compose", data=one, follow_redirects=False)
        assert r.status_code == 303
    r = admin_client.post("/mail/compose", data=other, follow_redirects=False)
    assert r.status_code == 409 and "Другий текст" in r.text
    assert _status(db) == {"new@example.org": "queued"}


# ---- a refusal keeps nobody waiting -------------------------------------------------------


REFUSED = {
    "update_mailbox": "port",
    "disconnect": "unsent",
    "queue_send": "address",
    "retry": "address",
}


@pytest.mark.parametrize("method", REFUSED)
def test_a_refusal_gives_the_lock_back_at_once(
    admin_client: TestClient,
    db: Session,
    mb: str,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    """Not when the request ends: that needs a free moment of the program, which may be
    waiting for this very lock."""
    item = _letter(db, mb, "shown@example.org", "error", last_error="smtp_recipients")
    csrf = {"csrf_token": page_csrf(admin_client, "/mail")}
    free: list[bool] = []
    original = getattr(MailService, method)

    def watched(self: MailService, *args: object, **kw: object) -> object:
        done: object = None
        try:
            done = original(self, *args, **kw)
        finally:
            if not done:
                free.append(write_lock_is_free())
        return done

    monkeypatch.setattr(MailService, method, watched)
    url = f"/api/v1/mail/mailboxes/{mb}"
    if method == "update_mailbox":
        r = admin_client.patch(url, json={"imap_port": 70000})
    elif method == "disconnect":
        r = admin_client.delete(url)
    elif method == "queue_send":
        old = {"mailbox_id": mb, "sender": f"{mb} old@example.org", "to": "new@example.org"}
        r = admin_client.post("/mail/compose", data={**csrf, **old})
    else:
        data = {**csrf, "sender": "old@example.org"}
        r = admin_client.post(f"/mail/outbox/{item}/retry", data=data, follow_redirects=False)
    assert r.status_code in (303, 409, 422)
    assert free == [True]


@pytest.mark.parametrize("web", [True, False])
def test_a_letter_for_a_mailbox_that_is_just_gone_gives_the_lock_back(
    admin_client: TestClient, db: Session, mb: str, monkeypatch: pytest.MonkeyPatch, web: bool
) -> None:
    csrf = page_csrf(admin_client, "/mail")
    free: list[bool] = []
    original = MailService.queue_send

    def late(self: MailService, *args: object, **kw: object) -> object:
        with get_db().session() as other:
            box = other.get(Mailbox, mb)
            assert box is not None
            box.deleted_at = utcnow()
            other.commit()
        try:
            return original(self, *args, **kw)  # type: ignore[arg-type]
        finally:
            free.append(write_lock_is_free())

    monkeypatch.setattr(MailService, "queue_send", late)
    if web:
        data = {"csrf_token": csrf, "mailbox_id": mb, "to": "new@example.org"}
        r = admin_client.post("/mail/compose", data=data)
        assert "<html" in r.text  # the page of the refusal, with the menu of who asked
    else:
        url = f"/api/v1/mail/mailboxes/{mb}/send"
        r = admin_client.post(url, json={"to": ["new@example.org"], "body": "x"})
    assert r.status_code == 404 and free == [True]


def test_refused_saves_and_letters_at_once(
    admin_client: TestClient,
    db: Session,
    mb: str,
    live: str,  # noqa: F811
) -> None:
    """Against a real server: settings refused by the API beside letters written in the
    form, which waits for the lock where every other request is answered too."""
    headers = _headers(admin_client)
    letter = {"mailbox_id": mb, "subject": "Збори", "body": "Текст"}
    gate = threading.Barrier(24)

    def ask(n: int) -> int:
        with httpx.Client(base_url=live, headers=headers, timeout=60) as http:
            gate.wait(WAIT)
            if n % 2:
                port = {"imap_port": 70000}
                return http.patch(f"/api/v1/mail/mailboxes/{mb}", json=port).status_code
            data = {**letter, "to": f"to{n}@example.org"}
            return http.post("/mail/compose", data=data).status_code

    began = time.monotonic()
    with ThreadPoolExecutor(24) as pool:
        answers = Counter(pool.map(ask, range(24)))
    took = time.monotonic() - began
    assert answers == {422: 12, 303: 12}
    assert len(_status(db)) == 12
    assert took < 20, took


def test_a_mailbox_with_very_many_unsent_letters_can_be_disconnected(
    admin_client: TestClient, db: Session, mb: str
) -> None:
    box = _box(db, mb)
    db.add_all(
        MailOutbox(
            club_id=box.club_id,
            mailbox_id=mb,
            created_by=box.owner_user_id,
            to_addrs=[f"to{n}@example.org"],
            subject="Збори",
            body="Текст",
            status="paused",
        )
        for n in range(1100)
    )
    db.commit()
    url = f"/mail/mailboxes/{mb}"
    page = admin_client.get(url).text
    assert 'data-disconnect-unsent="1100"' in page
    form = _hidden(page, 'action="[^"]*/delete"')
    assert sum(len(v) for v in form.values()) < 10
    r = admin_client.post(f"{url}/delete", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/mail"
    assert _status(db) == {}


# ---- what was changed here goes to the mail server ----------------------------------------


@pytest.fixture
def pair(
    admin_client: TestClient, db: Session, settings: Settings, server: FakeServer, jobs: list
) -> tuple[str, str, str]:
    """A mailbox and its two letters, both just marked as read, not yet on the server."""
    for n in (1, 2):
        server.add("INBOX", inbox_raw(n))
    mailbox = str(connect(admin_client)["id"])
    full_sync(db, settings, mailbox)
    jobs.clear()
    ids = {m["subject"]: m["id"] for m in messages(admin_client, mailbox)}
    for one in ids.values():
        _mark(admin_client, one, seen=True)
    return mailbox, ids["Лист 1"], ids["Лист 2"]


def _mark(c: TestClient, letter: str, **flags: bool) -> None:
    assert c.patch(f"/api/v1/mail/messages/{letter}", json=flags).status_code == 200


def _on_store(monkeypatch: pytest.MonkeyPatch, act: Callable[[int], None]) -> None:
    """``act(n)`` runs while the server is asked for the n-th change, once each."""
    original, calls = FakeImap.store, []

    def store(self: FakeImap, uids: list[int], flag: str, *, add: bool) -> None:
        calls.append(1)
        act(len(calls))
        original(self, uids, flag, add=add)

    monkeypatch.setattr(FakeImap, "store", store)


def test_nobody_waits_while_the_mail_server_answers(
    pair: tuple[str, str, str], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    free: list[bool] = []
    _on_store(monkeypatch, lambda _n: free.append(write_lock_is_free()))
    sync.work_now(pair[0], settings)
    assert free == [True, True]


def test_a_change_made_while_the_one_before_it_is_on_its_way_is_not_lost(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
    pair: tuple[str, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mailbox, one, two = pair

    def act(n: int) -> None:
        if n == 1:
            for letter in (one, two):  # the one on its way and the one that waits
                _mark(admin_client, letter, seen=False, flagged=True)

    _on_store(monkeypatch, act)
    sync.work_now(mailbox, settings)
    run_jobs(jobs)
    assert [m.flags for m in server.folders["INBOX"].messages.values()] == [{"\\Flagged"}] * 2
    full_sync(db, settings, mailbox)
    shown = messages(admin_client, mailbox)
    assert [(m["seen"], m["flagged"]) for m in shown] == [(False, True)] * 2
    assert not sync._has_work(db, _box(db, mailbox))


def test_a_break_in_the_middle_neither_loses_nor_repeats_a_change(
    db: Session,
    settings: Settings,
    server: FakeServer,
    pair: tuple[str, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def act(n: int) -> None:
        if n == 2:
            raise MailError("network")

    _on_store(monkeypatch, act)
    sync.work_now(pair[0], settings)
    assert len(server.stores) == 1 and _box(db, pair[0]).status == "error"
    full_sync(db, settings, pair[0])
    assert sorted(uid for _f, uid, _flag, _add in server.stores) == [1, 2]
    assert _box(db, pair[0]).status == "ok"


def test_the_settings_change_while_the_mail_server_answers(
    admin_client: TestClient,
    db: Session,
    settings: Settings,
    jobs: list,
    pair: tuple[str, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cached letters go at that moment; the worker goes on without them."""
    mailbox = pair[0]

    def act(n: int) -> None:
        if n == 1:
            r = admin_client.patch(f"/api/v1/mail/mailboxes/{mailbox}", json={"imap_port": 994})
            assert r.status_code == 200

    _on_store(monkeypatch, act)
    sync.work_now(mailbox, settings)
    run_jobs(jobs)
    box = _box(db, mailbox)
    assert (box.status, box.last_error) == ("ok", None)
    assert [m["seen"] for m in messages(admin_client, mailbox)] == [True, True]
