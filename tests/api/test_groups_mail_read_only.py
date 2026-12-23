""" "Read" on groups and mail (owner's decision Q8-8, stage 2 S2.F): the pages show the
values with no form and no editing control, and every write is refused (403); "write"
stays as before."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.models import Role
from app.modules.mail import sync
from app.modules.mail.fake import FakeServer
from app.modules.mail.models import Mailbox
from tests.api.conftest_b import athlete, club, set_level
from tests.api.test_mail_sync import PASSWORD as MAIL_PASSWORD
from tests.api.test_mail_sync import connect
from tests.conftest import Seed, add_user, club_day

# What the layout around every page posts to (signing out, pinning a menu entry).
_LAYOUT_POSTS = {"/logout", "/nav/pin", "/account/2fa/later"}
TODAY = club_day().isoformat()


def _post_targets(html: str) -> set[str]:
    """Where the page's forms and HTMX controls send a change to."""
    forms = re.findall(r'<form\b[^>]*\bmethod="post"[^>]*\baction="([^"]*)"', html)
    forms += re.findall(r'<form\b[^>]*\baction="([^"]*)"[^>]*\bmethod="post"', html)
    return set(forms) | set(re.findall(r'\bhx-(?:post|put|patch|delete)="([^"]*)"', html))


def _call(c: TestClient, method: str, url: str, **kw: object) -> int:
    return c.request(method, url, follow_redirects=False, **kw).status_code  # type: ignore[arg-type]


# ---- groups ------------------------------------------------------------------------------


def _groups_writes(g: str, a: str) -> list[tuple[str, str, dict]]:
    week = {"week": TODAY}
    return [
        ("POST", "/schedule/groups/new", {"data": {"name": "X"}}),
        ("POST", f"/schedule/groups/{g}/edit", {"data": {"name": "X"}}),
        ("POST", f"/schedule/groups/{g}/members", {"data": {"athlete_id": a}}),
        ("POST", f"/schedule/groups/{g}/members/{a}/remove", {}),
        ("POST", f"/schedule/groups/{g}/waitlist", {"data": {"athlete_id": a}}),
        ("POST", f"/schedule/groups/{g}/waitlist/x/move", {"data": {"direction": "up"}}),
        ("POST", f"/schedule/groups/{g}/waitlist/x/remove", {}),
        ("POST", f"/schedule/groups/{g}/slots", {"data": {"weekday": "1"}}),
        ("POST", f"/schedule/groups/{g}/slots/x/remove", {}),
        ("POST", f"/schedule/plans/{g}", {"data": {**week, "theme": "T"}}),
        ("POST", f"/schedule/plans/{g}/copy", {"data": week}),
        ("POST", "/api/v1/groups", {"json": {"name": "X"}}),
        ("PATCH", f"/api/v1/groups/{g}", {"json": {"name": "X"}}),
        ("POST", f"/api/v1/groups/{g}/members", {"json": {"athlete_ids": [a]}}),
        ("DELETE", f"/api/v1/groups/{g}/members/{a}", {}),
        ("POST", f"/api/v1/groups/{g}/waitlist", {"json": {"athlete_ids": [a]}}),
        ("POST", f"/api/v1/groups/{g}/waitlist/x/move", {"json": {"position": 1}}),
        ("DELETE", f"/api/v1/groups/{g}/waitlist/x", {}),
        ("POST", f"/api/v1/groups/{g}/slots", {"json": {"weekday": 1, "starts_at": "18:00"}}),
        ("DELETE", f"/api/v1/groups/{g}/slots/x", {}),
        ("PUT", f"/api/v1/groups/{g}/plan", {"json": {"theme": "T"}}),
    ]


def test_groups_at_read_show_no_forms_and_refuse_every_write(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    mine = club(admin_client, "Читання", [seed.coach.id])
    r = admin_client.post(
        "/api/v1/groups",
        json={"name": "Читачі", "member_club_id": mine, "coach_user_id": seed.coach.id},
    )
    g = r.json()["id"]
    a = athlete(admin_client, "Учень", mine)
    assert admin_client.post(f"/api/v1/groups/{g}/members", json={"athlete_ids": [a]}).is_success
    r = admin_client.post(f"/api/v1/groups/{g}/slots", json={"weekday": 1, "starts_at": "18:00"})
    assert r.status_code == 201, r.text
    r = admin_client.put(f"/api/v1/groups/{g}/plan", json={"theme": "Тема тижня"})
    assert r.status_code == 200, r.text
    for resource in ("training.group", "training.plan"):
        assert set_level(admin_client, seed, resource, "read") == 204
    pages = {
        "/schedule": False,
        "/schedule/groups": True,
        f"/schedule/groups/{g}": True,
        "/schedule/plans": True,
    }
    for path, notice in pages.items():
        r = coach_client.get(path)
        assert r.status_code == 200, path
        assert _post_targets(r.text) <= _LAYOUT_POSTS, (path, _post_targets(r.text))
        assert ("data-read-only" in r.text) is notice, path
    # The schedule alone shows the training, not the people; the athletes' right adds them.
    group = coach_client.get(f"/schedule/groups/{g}").text
    assert "18:00" in group and "Учень" not in group
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    group = coach_client.get(f"/schedule/groups/{g}").text
    assert "Учень" in group and "18:00" in group  # the values, as text
    assert "data-add-members" not in group and "data-slot-form" not in group
    assert "Тема тижня" in coach_client.get("/schedule/plans").text
    assert 'href="/schedule/groups/new"' not in coach_client.get("/schedule/groups").text
    assert f'href="/schedule/groups/{g}/edit"' not in group
    for path in ("/schedule/groups/new", f"/schedule/groups/{g}/edit"):
        assert coach_client.get(path).status_code == 403, path
    for method, url, kw in _groups_writes(g, a):
        assert _call(coach_client, method, url, **kw) == 403, (method, url)
    # "write": the forms come back and the writes go through as before.
    for resource in ("training.group", "training.plan"):
        assert set_level(admin_client, seed, resource, "write") == 204
    group = coach_client.get(f"/schedule/groups/{g}").text
    assert "data-read-only" not in group and "data-slot-form" in group
    assert f"/schedule/groups/{g}/members/{a}/remove" in _post_targets(group)
    assert f"/schedule/plans/{g}" in _post_targets(coach_client.get("/schedule/plans").text)
    assert coach_client.get("/schedule/groups/new").status_code == 200
    r = coach_client.patch(f"/api/v1/groups/{g}", json={"note": "Нотатка"})
    assert r.status_code == 200, r.text
    r = coach_client.put(f"/api/v1/groups/{g}/plan", json={"theme": "Інша тема"})
    assert r.status_code == 200, r.text


def test_plans_at_read_with_groups_at_write(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    """The plan has its own level: "read" on it leaves the plans page without forms even
    when the groups are the coach's to change."""
    mine = club(admin_client, "Плани", [seed.coach.id])
    body = {"name": "П", "member_club_id": mine, "coach_user_id": seed.admin.id}
    g = admin_client.post("/api/v1/groups", json=body).json()
    assert set_level(admin_client, seed, "training.group", "write") == 204
    assert set_level(admin_client, seed, "training.plan", "read") == 204
    page = coach_client.get("/schedule/plans").text
    assert "data-read-only" in page and _post_targets(page) <= _LAYOUT_POSTS
    assert _call(coach_client, "PUT", f"/api/v1/groups/{g['id']}/plan", json={"theme": "T"}) == 403
    data = {"week": TODAY, "theme": "T"}
    assert _call(coach_client, "POST", f"/schedule/plans/{g['id']}", data=data) == 403


# ---- mail --------------------------------------------------------------------------------


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], None]]:
    """The mail worker is never started: its jobs are only collected here."""
    queue: list[Callable[[], None]] = []
    monkeypatch.setattr(sync, "launcher", queue.append)
    return queue


@pytest.fixture
def server() -> Iterator[FakeServer]:
    """The in-memory mail server stands in for any real one."""
    s = FakeServer(password=MAIL_PASSWORD)
    s.install()
    yield s
    FakeServer.uninstall()


def test_mail_at_read_shows_the_settings_as_text_and_refuses_every_change(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    db: Session,
    seed: Seed,
    server: FakeServer,
    jobs: list,
) -> None:
    other = add_user(db, seed.club, "reader2", "Reader-Pass-2026!", Role.COACH)
    assert set_level(admin_client, seed, "mail", "write") == 204
    mb = connect(coach_client, address="coach-box@example.org", signature="З повагою")["id"]
    shares = f"/api/v1/mail/mailboxes/{mb}/shares"
    r = coach_client.post(shares, json={"grantee_user_id": other.id, "level": "read"})
    assert r.status_code == 201, r.text
    share = r.json()["id"]
    # The connection was checked (the worker is never run here): the page offers a new check.
    box = db.get(Mailbox, mb)
    assert box is not None
    box.test_status = "ok"
    db.commit()
    settings_page, access_page = f"/mail/mailboxes/{mb}", f"/mail/mailboxes/{mb}/access"
    written = {p: _post_targets(coach_client.get(p).text) for p in (settings_page, access_page)}
    assert f"/mail/mailboxes/{mb}" in written[settings_page]
    assert f"/mail/mailboxes/{mb}/delete" in written[settings_page]
    assert f"/mail/mailboxes/{mb}/test" in written[settings_page]
    assert f"/mail/shares/{share}/revoke" in written[access_page]

    assert set_level(admin_client, seed, "mail", "read") == 204
    page = coach_client.get(settings_page)
    assert page.status_code == 200
    assert "data-read-only" in page.text and "data-mailbox-values" in page.text
    assert "coach-box@example.org" in page.text and "З повагою" in page.text
    assert 'name="password"' not in page.text and "data-test-connection" not in page.text
    assert _post_targets(page.text) <= _LAYOUT_POSTS, _post_targets(page.text)
    test_state = coach_client.get(f"/mail/mailboxes/{mb}/test")
    assert test_state.status_code == 200 and "data-test-connection" not in test_state.text
    page = coach_client.get(access_page)
    assert page.status_code == 200 and "data-read-only" in page.text
    assert other.display_name in page.text and 'data-share-level="read"' in page.text
    assert "Тут можна надати доступ" not in page.text  # a reader is not told to share
    assert _post_targets(page.text) <= _LAYOUT_POSTS, _post_targets(page.text)
    mail = coach_client.get(f"/mail?mb={mb}").text
    assert "data-mail-compose" not in mail
    refused = [
        ("POST", f"/mail/mailboxes/{mb}", {"data": {"address": "x@example.org"}}),
        ("POST", f"/mail/mailboxes/{mb}/delete", {}),
        ("POST", f"/mail/mailboxes/{mb}/test", {}),
        ("POST", access_page, {"data": {"grantee_user_id": other.id, "level": "write"}}),
        ("POST", f"/mail/shares/{share}/revoke", {}),
        ("POST", "/mail/mailboxes", {"data": {"address": "y@example.org"}}),
        ("POST", "/mail/compose", {"data": {"mailbox_id": mb, "to": "a@example.org"}}),
        ("PATCH", f"/api/v1/mail/mailboxes/{mb}", {"json": {"signature": "x"}}),
        ("DELETE", f"/api/v1/mail/mailboxes/{mb}", {}),
        ("POST", f"/api/v1/mail/mailboxes/{mb}/test", {}),
        ("POST", shares, {"json": {"grantee_user_id": other.id, "level": "write"}}),
        ("DELETE", f"/api/v1/mail/shares/{share}", {}),
        ("POST", "/api/v1/mail/mailboxes", {"json": {"address": "z@example.org"}}),
        ("POST", f"/api/v1/mail/mailboxes/{mb}/send", {"json": {"to": ["a@example.org"]}}),
    ]
    for method, url, kw in refused:
        assert _call(coach_client, method, url, **kw) == 403, (method, url)
    # Nothing changed: the share and the mailbox are still there.
    assert coach_client.get("/api/v1/mail/mailboxes").json()[0]["id"] == mb
    assert [s["level"] for s in coach_client.get(shares).json()] == ["read"]

    # "write" again: the forms are back and the owner changes his mailbox as before.
    assert set_level(admin_client, seed, "mail", "write") == 204
    page = coach_client.get(settings_page).text
    assert "data-read-only" not in page and "data-test-connection" in page
    r = coach_client.post(shares, json={"grantee_user_id": other.id, "level": "write"})
    assert r.status_code == 201 and r.json()["level"] == "write"
    assert coach_client.delete(f"/api/v1/mail/shares/{share}").status_code == 204
