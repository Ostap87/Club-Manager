"""Mail privacy: a mailbox is visible only to its owner and the users it is shared with
(no admin or super-admin bypass, 404 for everybody else), read grantees cannot send or
change anything (403), grantees cannot reshare, revoking works, the module gate, the
links to people respect the viewer's own visibility, and the web pages."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.models import AuditLog, PermissionGrant, Role, User
from app.modules.helpers.models import Helper
from app.modules.mail import sync
from app.modules.mail.fake import FakeServer
from app.modules.mail.models import MailMessage, MailOutbox
from app.modules.mail.router import MAX_UPLOADS
from tests.api.conftest_b import club, disable_module, menu_with_tabs, set_level
from tests.api.test_athletes import ADULT
from tests.api.test_mail_sync import PASSWORD, connect, full_sync, inbox_raw, messages, run_jobs
from tests.conftest import ADMIN_PASSWORD, COACH_PASSWORD, Seed, add_user, page_csrf, web_login

OTHER_PASSWORD = "Other-Pass-2026!"
GMAIL_APP_PASSWORD = "abcd efgh ijkl mnop"  # what Google shows: four groups of four


def _grant(db: Session, seed: Seed, user: User, resource: str, level: str) -> None:
    db.add(PermissionGrant(club_id=seed.club.id, user_id=user.id, resource=resource, level=level))
    db.commit()


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    queue: list[Callable[[], None]] = []
    monkeypatch.setattr(sync, "launcher", queue.append)
    return queue


@pytest.fixture
def server() -> Iterator[FakeServer]:
    s = FakeServer(password=PASSWORD)
    s.install()
    yield s
    FakeServer.uninstall()


@pytest.fixture
def clients(app: FastAPI, db: Session, seed: Seed) -> Iterator[dict[str, TestClient]]:
    """admin (super-admin), admin2 (plain admin), coach and coach2 (mail=write),
    coach3 (no mail grant: level none, the default for coaches)."""
    coach2 = add_user(db, seed.club, "coach2", OTHER_PASSWORD, Role.COACH)
    add_user(db, seed.club, "coach3", OTHER_PASSWORD, Role.COACH)
    add_user(db, seed.club, "admin2", OTHER_PASSWORD, Role.ADMIN)
    for u in (seed.coach, coach2):
        _grant(db, seed, u, "mail", "write")
    logins = {
        "admin": ("admin", ADMIN_PASSWORD),
        "admin2": ("admin2", OTHER_PASSWORD),
        "coach": ("coach", COACH_PASSWORD),
        "coach2": ("coach2", OTHER_PASSWORD),
        "coach3": ("coach3", OTHER_PASSWORD),
    }
    out: dict[str, TestClient] = {}
    try:
        for key, (username, pw) in logins.items():
            c = TestClient(app)
            c.__enter__()
            web_login(c, username, pw)
            out[key] = c
        yield out
    finally:
        for c in out.values():
            c.__exit__(None, None, None)


def _uid(c: TestClient) -> str:
    return str(c.get("/api/v1/auth/me").json()["id"])


@pytest.fixture
def owned(
    clients: dict[str, TestClient], db: Session, settings: Settings, server: FakeServer, jobs: list
) -> dict[str, str]:
    """coach's mailbox with one synced message and its downloaded body and attachment."""
    server.add(
        "INBOX",
        inbox_raw(1, html="<p>x</p>", attachment=("a.txt", b"secret file", "text/plain")),
    )
    c = clients["coach"]
    mb = connect(c)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    msg = messages(c, mb["id"])[0]
    c.get(f"/api/v1/mail/messages/{msg['id']}")
    run_jobs(jobs)
    att = c.get(f"/api/v1/mail/messages/{msg['id']}").json()["attachments"][0]
    c.get(f"/api/v1/mail/attachments/{att['id']}")
    run_jobs(jobs)
    folder = c.get(f"/api/v1/mail/mailboxes/{mb['id']}/folders").json()[0]["id"]
    return {"mb": mb["id"], "msg": msg["id"], "att": att["id"], "folder": folder}


def _urls(o: dict[str, str]) -> list[tuple[str, str]]:
    mb, msg, att = o["mb"], o["msg"], o["att"]
    return [
        ("GET", f"/api/v1/mail/mailboxes/{mb}"),
        ("GET", f"/api/v1/mail/mailboxes/{mb}/folders"),
        ("GET", f"/api/v1/mail/mailboxes/{mb}/messages"),
        ("GET", f"/api/v1/mail/mailboxes/{mb}/outbox"),
        ("GET", f"/api/v1/mail/messages/{msg}"),
        ("GET", f"/api/v1/mail/attachments/{att}"),
        ("GET", f"/mail/messages/{msg}/body"),
        ("GET", f"/mail/attachments/{att}"),
        ("GET", f"/mail?mb={mb}"),
        ("GET", f"/mail?m={msg}"),
        ("GET", f"/mail/compose?reply={msg}&mode=reply"),
        ("GET", f"/mail/mailboxes/{mb}"),
        ("GET", f"/mail/mailboxes/{mb}/access"),
        ("PATCH", f"/api/v1/mail/messages/{msg}"),
        ("POST", f"/api/v1/mail/messages/{msg}/move"),
        ("POST", f"/api/v1/mail/mailboxes/{mb}/send"),
        ("POST", f"/api/v1/mail/mailboxes/{mb}/test"),
        ("GET", f"/api/v1/mail/mailboxes/{mb}/shares"),
        ("POST", f"/api/v1/mail/mailboxes/{mb}/shares"),
        ("PATCH", f"/api/v1/mail/mailboxes/{mb}"),
        ("DELETE", f"/api/v1/mail/mailboxes/{mb}"),
    ]


def _call(c: TestClient, method: str, url: str) -> int:
    body = {
        "PATCH": {"seen": True},
        "POST": {
            "target": "archive",
            "to": ["a@example.org"],
            "grantee_user_id": "x",
            "level": "read",
        },
    }
    if method == "GET":
        return c.get(url).status_code
    if method == "DELETE":
        return c.delete(url).status_code
    payload = body.get(method, {})
    if url.endswith(f"/mailboxes/{url.split('/')[-1]}") and method == "PATCH":
        payload = {"display_name": "x"}
    return c.request(method, url, json=payload).status_code


def test_message_copies_each_recipient_address_not_the_display_name(
    clients: dict[str, TestClient], owned: dict[str, str], db: Session
) -> None:
    message = db.get(MailMessage, owned["msg"])
    assert message
    message.to_addrs = [["A & B", "pair@example.org"], ["", "next@example.org"]]
    message.cc_addrs = [["CC", "cc@example.org"]]
    db.commit()
    path = f"/mail?m={owned['msg']}"
    page = clients["coach"].get(path).text
    assert "A &amp; B" in page
    for address in ("pair@example.org", "next@example.org", "cc@example.org"):
        assert f'data-copy="{address}"' in page
    assert clients["admin"].get(path).status_code == 404


def test_other_users_and_admins_get_404(
    clients: dict[str, TestClient], owned: dict[str, str]
) -> None:
    for who in ("admin", "admin2", "coach2"):
        c = clients[who]
        assert c.get("/api/v1/mail/mailboxes").json() == [], who
        for method, url in _urls(owned):
            assert _call(c, method, url) == 404, (who, method, url)
        assert owned["msg"] not in c.get("/mail").text
    assert clients["admin"].get("/api/v1/mail/unread").json() == {"unread": 0}


def test_none_level_coach_and_disabled_module(
    clients: dict[str, TestClient], owned: dict[str, str], db: Session, seed: Seed
) -> None:
    c = clients["coach3"]
    assert 'href="/mail"' not in menu_with_tabs(c)
    assert c.get("/mail").status_code == 403
    assert c.get("/api/v1/mail/mailboxes").status_code == 403
    assert c.get(f"/api/v1/mail/messages/{owned['msg']}").status_code == 403
    # Switching the module off hides everything, also from the owner.
    disable_module(clients["admin"], "mail")
    owner = clients["coach"]
    assert owner.get("/mail").status_code == 404
    assert owner.get(f"/api/v1/mail/messages/{owned['msg']}").status_code == 404
    assert owner.get(f"/mail/messages/{owned['msg']}/body").status_code == 404
    assert 'href="/mail"' not in menu_with_tabs(owner)


def test_read_share_cannot_change_or_send_and_cannot_reshare(
    clients: dict[str, TestClient], owned: dict[str, str], db: Session, jobs: list
) -> None:
    owner, grantee = clients["coach"], clients["coach2"]
    r = owner.post(
        f"/api/v1/mail/mailboxes/{owned['mb']}/shares",
        json={"grantee_user_id": _uid(grantee), "level": "read"},
    )
    assert r.status_code == 201, r.text
    share_id = r.json()["id"]
    [box] = grantee.get("/api/v1/mail/mailboxes").json()
    assert box["access"] == "read" and box["owner_name"] == "Coach"
    assert box["username"] is None and box["imap_host"] is None and box["test_result"] is None
    assert grantee.get(f"/api/v1/mail/messages/{owned['msg']}").status_code == 200
    assert grantee.get(f"/api/v1/mail/attachments/{owned['att']}").content == b"secret file"
    assert grantee.get(f"/mail/messages/{owned['msg']}/body").status_code == 200
    mb, msg = owned["mb"], owned["msg"]
    forbidden = [
        ("POST", f"/api/v1/mail/mailboxes/{mb}/send"),
        ("PATCH", f"/api/v1/mail/messages/{msg}"),
        ("POST", f"/api/v1/mail/messages/{msg}/move"),
        ("GET", f"/mail/compose?reply={msg}&mode=reply"),
        ("PATCH", f"/api/v1/mail/mailboxes/{mb}"),
        ("DELETE", f"/api/v1/mail/mailboxes/{mb}"),
        ("POST", f"/api/v1/mail/mailboxes/{mb}/test"),
        ("GET", f"/api/v1/mail/mailboxes/{mb}/shares"),
        ("POST", f"/api/v1/mail/mailboxes/{mb}/shares"),
        ("GET", f"/mail/mailboxes/{mb}"),
        ("GET", f"/mail/mailboxes/{mb}/access"),
    ]
    for method, url in forbidden:
        assert _call(grantee, method, url) == 403, (method, url)
    assert grantee.delete(f"/api/v1/mail/shares/{share_id}").status_code in (403, 404)
    page = grantee.get(f"/mail?m={msg}").text
    assert "data-reply" not in page and "data-move" not in page
    # No compose form for a read-only user: a message on the mail page, and a form posted
    # anyway is refused before validation (it used to come back with an empty "from" list).
    r = grantee.get("/mail/compose", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/mail"
    many = [("files", (f"{i}.txt", b"x", "text/plain")) for i in range(MAX_UPLOADS + 1)]
    r = grantee.post(
        "/mail/compose",
        data={"mailbox_id": mb, "to": "a@example.org", "csrf_token": page_csrf(grantee, "/mail")},
        files=many,
    )
    assert r.status_code == 403
    # Write level: may send and change flags, still may not reshare or edit settings.
    r = owner.post(
        f"/api/v1/mail/mailboxes/{mb}/shares",
        json={"grantee_user_id": _uid(grantee), "level": "write"},
    )
    assert r.status_code == 201
    sent = grantee.post(
        f"/api/v1/mail/mailboxes/{mb}/send", json={"to": ["a@example.org"], "body": "x"}
    )
    assert sent.status_code == 202
    assert grantee.patch(f"/api/v1/mail/messages/{msg}", json={"flagged": True}).status_code == 200
    assert _call(grantee, "POST", f"/api/v1/mail/mailboxes/{mb}/shares") == 403
    assert _call(grantee, "PATCH", f"/api/v1/mail/mailboxes/{mb}") == 403
    # Revoke: gone at once.
    assert owner.delete(f"/api/v1/mail/shares/{share_id}").status_code == 204
    assert grantee.get(f"/api/v1/mail/messages/{msg}").status_code == 404
    assert grantee.get("/api/v1/mail/mailboxes").json() == []
    actions = [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.created_at)).all()]
    assert "mail_shared" in actions and "mail_share_revoked" in actions


def test_share_validation(clients: dict[str, TestClient], owned: dict[str, str]) -> None:
    owner = clients["coach"]
    url = f"/api/v1/mail/mailboxes/{owned['mb']}/shares"
    assert (
        owner.post(url, json={"grantee_user_id": _uid(owner), "level": "read"}).status_code == 422
    )
    assert owner.post(url, json={"grantee_user_id": "nope", "level": "read"}).status_code == 422
    other = _uid(clients["coach2"])
    assert owner.post(url, json={"grantee_user_id": other, "level": "admin"}).status_code == 422
    # The web access page lists candidates and shares, never other mailboxes.
    page = owner.get(f"/mail/mailboxes/{owned['mb']}/access").text
    assert "Coach2" in page


def test_links_respect_viewer_visibility(
    clients: dict[str, TestClient],
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
) -> None:
    admin, coach = clients["admin"], clients["coach"]
    a = admin.post("/api/v1/athletes", json={**ADULT, "email": "taras@example.org"})
    assert a.status_code == 201, a.text
    athlete_id = a.json()["id"]
    server.add("INBOX", inbox_raw(1, sender="Тарас <Taras@Example.org>"))
    mb = connect(admin)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    msg = messages(admin, mb["id"])[0]
    links = admin.get(f"/api/v1/mail/messages/{msg['id']}").json()["links"]
    assert [(link["entity_type"], link["entity_id"]) for link in links] == [("athlete", athlete_id)]
    assert "Листування" in admin.get(f"/athletes/{athlete_id}").text
    # A link made or taken off by hand is in the change log, without the letter's subject.
    link_id = admin.get(f"/api/v1/mail/messages/{msg['id']}").json()["links"][0]["id"]
    assert admin.delete(f"/api/v1/mail/links/{link_id}").status_code == 204
    url = f"/api/v1/mail/messages/{msg['id']}/links"
    person = {"entity_type": "athlete", "entity_id": athlete_id}
    assert admin.post(url, json=person).status_code == 201
    log = admin.get(f"/api/v1/admin/audit?action=g:comms&entity_id={athlete_id}").json()
    assert [(e["action"], e["summary"], e["changes"]) for e in log] == [
        ("mail_linked", None, None),
        ("mail_unlinked", None, None),
    ]
    # The coach sees the mailbox (shared) but not the athlete: no link, no label.
    admin.post(
        f"/api/v1/mail/mailboxes/{mb['id']}/shares",
        json={"grantee_user_id": _uid(coach), "level": "read"},
    )
    detail = coach.get(f"/api/v1/mail/messages/{msg['id']}").json()
    assert detail["links"] == []
    assert ADULT["last_name"] not in coach.get(f"/mail?m={msg['id']}").text
    assert coach.get("/mail/link-options?q=Шев").json() == []
    r = coach.post(
        f"/api/v1/mail/messages/{msg['id']}/links",
        json={"entity_type": "athlete", "entity_id": athlete_id},
    )
    assert r.status_code in (403, 404, 422)


def test_link_picker_matches_the_address_for_readers_of_contacts(
    clients: dict[str, TestClient], db: Session, seed: Seed
) -> None:
    admin, coach = clients["admin"], clients["coach"]
    home = club(admin, "Пошта", [seed.coach.id])
    body = {**ADULT, "email": "taras@example.org", "member_club": home}
    athlete_id = admin.post("/api/v1/athletes", json=body).json()["id"]

    def found(c: TestClient, q: str) -> list[str]:
        return [a["id"] for a in c.get("/mail/link-options", params={"q": q}).json()]

    assert found(admin, "taras@example") == [athlete_id]
    assert found(admin, "Шевч") == [athlete_id]
    _grant(db, seed, seed.coach, "athlete.core", "read")
    assert found(coach, "Шевч") == [athlete_id]
    assert found(coach, "taras@example") == []
    _grant(db, seed, seed.coach, "athlete.contacts", "read")
    assert found(coach, "taras@example") == [athlete_id]


def test_compose_from_athlete_prefills_address(
    clients: dict[str, TestClient], server: FakeServer, jobs: list
) -> None:
    admin = clients["admin"]
    a = admin.post("/api/v1/athletes", json={**ADULT, "email": "taras@example.org"}).json()
    connect(admin)
    page = admin.get(f"/mail/compose?athlete={a['id']}").text
    assert 'value="taras@example.org"' in page
    assert f'name="athlete_id" value="{a["id"]}"' in page
    # Another user's athlete id or a garbage id prefills nothing.
    assert 'value="taras@example.org"' not in admin.get("/mail/compose?athlete=nope").text


def test_web_compose_and_mailbox_forms(
    clients: dict[str, TestClient], server: FakeServer, jobs: list
) -> None:
    c = clients["coach"]
    assert "data-mail-empty" in c.get("/mail").text
    token = page_csrf(c, "/mail/mailboxes/new")
    bad = c.post("/mail/mailboxes", data={"csrf_token": token, "provider": "gmail", "address": "x"})
    assert bad.status_code == 422 and "mail.error" not in bad.text
    gmail = {"csrf_token": token, "provider": "gmail", "address": "club@gmail.com"}
    # The normal account password (not 16 characters) is refused before anything is saved.
    normal = c.post("/mail/mailboxes", data={**gmail, "password": "My-Gmail-Pass-1"})
    assert normal.status_code == 422 and "рівно 16 символів" in normal.text
    assert "My-Gmail-Pass-1" not in normal.text
    ok = c.post(
        "/mail/mailboxes",
        data={**gmail, "password": GMAIL_APP_PASSWORD},
        follow_redirects=False,
    )
    assert ok.status_code == 303, ok.text
    mb = c.get("/api/v1/mail/mailboxes").json()[0]
    # No "saved" toast: the page shows one status, "saved, checking", then the result.
    assert ok.headers["location"] == f"/mail/mailboxes/{mb['id']}?saved=1"
    assert mb["imap_host"] == "imap.gmail.com" and mb["append_sent"] is False
    form = c.get(ok.headers["location"]).text
    assert GMAIL_APP_PASSWORD not in form and 'name="password"' in form
    assert "Збережено. Перевіряємо" in form
    # Gmail needs no login and no servers: they stay hidden (and switched off) for it.
    assert "data-username-field" in form and "x-show=\"p === 'other'\"" in form
    # Stored without the spaces Google shows: the server gets the 16 characters only.
    server.password = GMAIL_APP_PASSWORD.replace(" ", "")
    token = page_csrf(c, "/mail/compose")
    sent = c.post(
        "/mail/compose",
        data={
            "csrf_token": token,
            "mailbox_id": mb["id"],
            "to": "a@example.org",
            "subject": "Тест",
            "body": "Текст",
        },
        files=[("files", ("план.txt", "Пн, Ср".encode(), "text/plain"))],
        follow_redirects=False,
    )
    assert sent.status_code == 303, sent.text
    run_jobs(jobs)
    [out] = server.sent
    assert (
        b"filename*=utf-8''%D0%BF%D0%BB%D0%B0%D0%BD.txt" in out.raw
        or "план.txt".encode() in out.raw
    )
    widget = c.get("/").text
    assert "Нові листи" in widget


def test_reply_from_another_mailbox_does_not_change_a_read_only_one(
    clients: dict[str, TestClient],
    owned: dict[str, str],
    db: Session,
    settings: Settings,
    server: FakeServer,
    jobs: list,
) -> None:
    coach, coach2 = clients["coach"], clients["coach2"]
    coach.post(
        f"/api/v1/mail/mailboxes/{owned['mb']}/shares",
        json={"grantee_user_id": _uid(coach2), "level": "read"},
    )
    mine = connect(coach2, address="two@example.org", display_name="Two")
    run_jobs(jobs)
    token = page_csrf(coach2, "/mail/compose")
    r = coach2.post(
        "/mail/compose",
        data={
            "csrf_token": token,
            "mailbox_id": mine["id"],
            "reply": owned["msg"],
            "mode": "reply",
            "to": "a@example.org",
            "subject": "Re",
            "body": "x",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    run_jobs(jobs)
    assert len(server.sent) == 1
    full_sync(db, settings, owned["mb"])
    row = db.get(MailMessage, owned["msg"])
    assert row is not None
    db.refresh(row)
    assert row.answered is False and row.pending is None
    assert not any(flag == "\\Answered" for _f, _u, flag, _a in server.stores)


def test_profile_section_hides_auto_links_without_contacts_permission(
    clients: dict[str, TestClient],
    db: Session,
    seed: Seed,
    settings: Settings,
    server: FakeServer,
    jobs: list,
) -> None:
    admin, coach = clients["admin"], clients["coach"]
    home = club(admin, "\u0414\u0456\u043c", [seed.coach.id])
    a = admin.post(
        "/api/v1/athletes", json={**ADULT, "email": "taras@example.org", "member_club": home}
    )
    assert a.status_code == 201, a.text
    athlete_id = a.json()["id"]
    _grant(db, seed, seed.coach, "athlete.core", "read")
    server.add("INBOX", inbox_raw(1, subject="Private subject", sender="T <taras@example.org>"))
    mb = connect(admin)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    admin.post(
        f"/api/v1/mail/mailboxes/{mb['id']}/shares",
        json={"grantee_user_id": _uid(coach), "level": "read"},
    )
    page = coach.get(f"/athletes/{athlete_id}")
    assert page.status_code == 200
    # The coach may see the athlete but not the contacts: the automatic link would prove
    # whose address it is.
    assert "Private subject" not in page.text and "taras@example.org" not in page.text
    _grant(db, seed, seed.coach, "athlete.contacts", "read")
    assert "Private subject" in coach.get(f"/athletes/{athlete_id}").text


def test_saved_and_refused_by_gmail_is_one_clear_status(
    clients: dict[str, TestClient], server: FakeServer, jobs: list
) -> None:
    """A save whose check then fails must not read as a success: one status, "saved, but
    Gmail did not take the password", with the next step and no "saved" toast."""
    c = clients["coach"]
    token = page_csrf(c, "/mail/mailboxes/new")
    data = {"csrf_token": token, "provider": "gmail", "address": "club@gmail.com"}
    r = c.post("/mail/mailboxes", data={**data, "password": GMAIL_APP_PASSWORD})
    assert r.status_code == 200 and "Збережено" in r.text  # followed: the status
    assert "toast" not in r.headers.get("hx-trigger", "")
    mb = c.get("/api/v1/mail/mailboxes").json()[0]
    run_jobs(jobs)  # the fake server knows another password: Gmail says no
    page = c.get(f"/mail/mailboxes/{mb['id']}?saved=1").text
    assert 'data-test-error="auth"' in page
    assert "Збережено, але перевірка" in page and "Gmail не прийняв пароль" in page
    assert 'href="/help/mail#s2" data-gmail-help' in page
    assert "data-password-needed" not in page  # the same news is not told twice
    # Later, without "saved": the same answer, still with the way out.
    later = c.get(f"/mail/mailboxes/{mb['id']}/test").text
    assert "Перевірка з&#39;єднання не вдалася." in later and "Збережено" not in later
    assert GMAIL_APP_PASSWORD not in page + later


def test_gmail_help_link_points_at_the_app_password_section(
    clients: dict[str, TestClient],
) -> None:
    # "#s2" in mail/_test.html and mail/mailbox_form.html: the second heading of the chapter.
    html = clients["coach"].get("/help/mail").text
    assert re.search(r'<h2 id="s2">Як створити пароль додатка Gmail</h2>', html)


def test_the_technical_code_is_for_administrators_only(
    clients: dict[str, TestClient], db: Session, settings: Settings, server: FakeServer, jobs: list
) -> None:
    coach = clients["coach"]
    server.smtp_password = "smtp-only-secret"
    mb = connect(coach)
    run_jobs(jobs)
    full_sync(db, settings, mb["id"])
    r = coach.post(f"/api/v1/mail/mailboxes/{mb['id']}/send", json={"to": ["a@example.org"]})
    assert r.status_code == 202
    run_jobs(jobs)
    sync.work_now(mb["id"], settings)
    test_page = coach.get(f"/mail/mailboxes/{mb['id']}").text
    page = coach.get(f"/mail?mb={mb['id']}").text
    assert 'data-test-smtp="auth"' in test_page and 'data-outbox-reason="auth"' in page
    for text in (page, test_page):
        assert "SMTP 535" not in text and "data-outbox-code" not in text
        assert "data-test-code" not in text
    [row] = coach.get(f"/api/v1/mail/mailboxes/{mb['id']}/outbox").json()
    assert row["smtp_code"] is None and row["category"] == "auth"


def test_a_paused_letter_opened_by_another_writer_shows_no_hidden_copy_and_no_document(
    clients: dict[str, TestClient], owned: dict[str, str], db: Session, seed: Seed
) -> None:
    coach, coach2 = clients["coach"], clients["coach2"]
    item = MailOutbox(
        club_id=seed.club.id,
        mailbox_id=owned["mb"],
        created_by=seed.coach.id,
        to_addrs=["to@example.org"],
        bcc_addrs=["hidden@example.org"],
        subject="Лист",
        body="Текст листа",
        status="paused",
        attachments=[
            {"name": "own.txt", "key": f"{seed.club.id}/mail/own.txt", "size": 3, "own": True},
            {"name": "Довідка Коваль.pdf", "key": "x/medical/scan.pdf", "size": 3, "own": False},
        ],
    )
    db.add(item)
    db.commit()
    url = f"/mail/compose?letter={item.id}"
    assert "hidden@example.org" in coach.get(url).text
    form = {"csrf_token": page_csrf(coach2, "/mail"), "letter": item.id, "mailbox_id": owned["mb"]}
    send = {**form, "to": "a@example.org", "kept": "1"}
    for level, status in ((None, 404), ("read", 403), ("write", 200)):
        if level:
            coach.post(
                f"/api/v1/mail/mailboxes/{owned['mb']}/shares",
                json={"grantee_user_id": _uid(coach2), "level": level},
            )
        answer = coach2.get(url)
        assert answer.status_code == status
        assert "hidden@example.org" not in answer.text and "Коваль" not in answer.text
        if status != 200:
            assert coach2.post("/mail/compose", data=send).status_code == status
    assert "own.txt" in answer.text
    # A document of an athlete is no upload: its number in the form attaches nothing.
    r = coach2.post("/mail/compose", data=send, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    [new] = db.query(MailOutbox).all()
    assert (new.to_addrs, new.bcc_addrs, new.attachments) == (["a@example.org"], [], [])
    # The log says who replaced whose letter, and nothing of what was in it.
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "mail_rewritten"))
    assert (entry.actor_id, entry.entity_id) == (_uid(coach2), owned["mb"])
    assert entry.changes == {"author": seed.coach.id}
    # One's own letter is nobody else's business.
    new.status = "error"
    db.commit()
    own = {**send, "csrf_token": page_csrf(coach2, "/mail"), "letter": new.id}
    assert coach2.post("/mail/compose", data=own, follow_redirects=False).status_code == 303
    assert len(db.scalars(select(AuditLog).where(AuditLog.action == "mail_rewritten")).all()) == 1


def test_compose_takes_the_address_of_a_helper_from_readers_of_helpers(
    clients: dict[str, TestClient], db: Session, seed: Seed, server: FakeServer, jobs: list
) -> None:
    coach = clients["coach"]
    connect(coach)
    person = Helper(
        club_id=seed.club.id,
        owner_user_id=seed.coach.id,
        first_name="Помічник",
        email="helper@example.org",
    )
    db.add(person)
    db.commit()
    page = f"/mail/compose?helper={person.id}"
    for level, filled in (("none", False), ("read", True)):
        assert set_level(clients["admin"], seed, "helper", level) == 204
        r = coach.get(page)
        assert r.status_code == 200 and ('value="helper@example.org"' in r.text) is filled
