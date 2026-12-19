"""The super-administrator in the people pickers of groups and mail (roles.md §10.7.3,
owner's decision Q8-8 of 18.12.2026): nobody else is offered him as the coach of a group
or as the person a mailbox is shared with, a request naming him is refused, a group he
already leads keeps him when someone else saves it; he still picks everyone himself."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.context import Actor, ClubContext
from app.core.models import Role
from app.core.rbac.service import PermissionService
from app.modules.groups.models import TrainingGroup
from app.modules.groups.service import GroupService
from app.modules.mail import sync
from app.modules.mail.fake import FakeServer
from app.modules.mail.models import MailboxShare
from app.modules.mail.service import MailService
from tests.api.conftest_b import club
from tests.api.test_admin_rights import RIGHTS, _club_b, _signed_in, _staff
from tests.api.test_groups import RESPONSIBLE
from tests.api.test_mail_sync import PASSWORD as MAIL_PASSWORD
from tests.api.test_mail_sync import connect
from tests.conftest import COACH_PASSWORD, Seed, add_user, page_csrf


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


def _others(app: FastAPI, admin: TestClient, db: Session, seed: Seed) -> dict[str, TestClient]:
    """An ordinary administrator and a coach with the administrator's powers."""
    _staff(admin, db, "deputy", "admin")
    r = admin.put(f"{RIGHTS}/people/{seed.coach.id}", json={"enabled": True})
    assert r.status_code == 204, r.text
    return {
        "deputy": _signed_in(app, "deputy"),
        "powered": _signed_in(app, "coach", COACH_PASSWORD),
    }


def _options(html: str, name: str) -> set[str]:
    """The values a <select name=...> of the page offers."""
    select = re.search(rf'<select[^>]*name="{name}"[^>]*>(.*?)</select>', html, re.S)
    assert select, name
    return set(re.findall(r'<option value="([^"]*)"', select.group(1)))


def _group(client: TestClient, member_club: str, name: str, **over: Any) -> dict:
    # A group needs a coach or a responsible person (K1): an outside one unless given.
    body = {"name": name, "member_club_id": member_club, **RESPONSIBLE, **over}
    r = client.post("/api/v1/groups", json=body)
    assert r.status_code == 201, r.text
    return dict(r.json())


# ---- groups ------------------------------------------------------------------------------


def test_nobody_else_is_offered_the_superadmin_as_a_coach(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    root = seed.admin
    home = club(admin_client, "Пікер")
    others = _others(app, admin_client, db, seed)
    # The super-administrator picks everyone, himself included.
    own = _options(admin_client.get("/schedule/groups/new").text, "coach_user_id")
    assert root.id in own and seed.coach.id in own
    for who, c in others.items():
        offered = _options(c.get("/schedule/groups/new").text, "coach_user_id")
        assert root.id not in offered, who
        assert seed.coach.id in offered, who
        # A crafted request naming him is refused: the API, then the web form.
        body = {"name": f"Х {who}", "member_club_id": home, "coach_user_id": root.id}
        r = c.post("/api/v1/groups", json=body)
        assert r.status_code == 422 and "coach_user_id" in r.json()["errors"], (who, r.text)
        mine = _group(c, home, f"Група {who}", coach_user_id=seed.coach.id)
        r = c.patch(f"/api/v1/groups/{mine['id']}", json={"coach_user_id": root.id})
        assert r.status_code == 422 and "coach_user_id" in r.json()["errors"], who
        token = page_csrf(c, "/schedule/groups/new")
        r = c.post(
            "/schedule/groups/new",
            data={
                "csrf_token": token,
                "name": f"Веб {who}",
                "member_club_id": home,
                "coach_user_id": root.id,
                "color": "sky",
            },
            follow_redirects=False,
        )
        assert r.status_code == 422, (who, r.status_code)
        assert root.id not in _options(r.text, "coach_user_id")
        r = c.post(
            f"/schedule/groups/{mine['id']}/edit",
            data={
                "csrf_token": token,
                "name": mine["name"],
                "member_club_id": home,
                "coach_user_id": root.id,
                "color": "sky",
            },
            follow_redirects=False,
        )
        assert r.status_code == 422, (who, r.status_code)
    db.expire_all()
    assert not db.scalars(select(TrainingGroup).where(TrainingGroup.coach_user_id == root.id)).all()


def test_a_group_the_superadmin_leads_keeps_him(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    root = seed.admin
    home = club(admin_client, "Своя")
    led = _group(admin_client, home, "Його група", coach_user_id=root.id, note="x")
    others = _others(app, admin_client, db, seed)
    for who, c in others.items():
        form = c.get(f"/schedule/groups/{led['id']}/edit").text
        # Named as the group's coach (a fact), never offered as a choice.
        assert root.id not in _options(form, "coach_user_id"), who
        assert "data-kept-coach" in form and root.display_name in form, who
        token = page_csrf(c, f"/schedule/groups/{led['id']}/edit")
        r = c.post(
            f"/schedule/groups/{led['id']}/edit",
            data={
                "csrf_token": token,
                "name": led["name"],
                "member_club_id": home,
                "coach_user_id": "",
                "color": "amber",
                "is_active": "1",
            },
            follow_redirects=False,
        )
        assert r.status_code == 303, (who, r.text)
        group = c.get(f"/api/v1/groups/{led['id']}").json()
        assert group["coach_user_id"] == root.id and group["color"] == "amber", who
        # The API: a change of other fields, or an empty coach, keeps him too.
        r = c.patch(f"/api/v1/groups/{led['id']}", json={"note": f"by {who}"})
        assert r.status_code == 200 and r.json()["coach_user_id"] == root.id, who
        r = c.patch(f"/api/v1/groups/{led['id']}", json={"coach_user_id": ""})
        assert r.status_code == 200 and r.json()["coach_user_id"] == root.id, who
        # His name stays where it is a fact: the group page and the list.
        assert root.display_name in c.get(f"/schedule/groups/{led['id']}").text, who
    # Another coach the administrator may pick replaces him.
    r = others["deputy"].patch(f"/api/v1/groups/{led['id']}", json={"coach_user_id": seed.coach.id})
    assert r.status_code == 200 and r.json()["coach_user_id"] == seed.coach.id
    # The super-administrator takes it back and may clear it.
    r = admin_client.patch(f"/api/v1/groups/{led['id']}", json={"coach_user_id": root.id})
    assert r.status_code == 200 and r.json()["coach_user_id"] == root.id
    assert "data-kept-coach" not in admin_client.get(f"/schedule/groups/{led['id']}/edit").text
    r = admin_client.patch(f"/api/v1/groups/{led['id']}", json={"coach_user_id": ""})
    assert r.status_code == 200 and r.json()["coach_user_id"] is None


def test_another_club_keeps_its_own_coaches(db: Session, seed: Seed) -> None:
    other, admin_b = _club_b(db)
    coach_b = add_user(db, other, "coach_b", "Coach-B-Pass-2026!", Role.COACH)
    actor = Actor(admin_b.id, None, other.id, Role.ADMIN)
    svc = GroupService(db, ClubContext(other.id, actor), PermissionService(db, actor))
    picked = {u.id for u in svc.coaches()}
    assert picked == {admin_b.id, coach_b.id}
    assert seed.admin.id not in picked


# ---- mail --------------------------------------------------------------------------------


def test_nobody_else_shares_a_mailbox_with_the_superadmin(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    server: FakeServer,
    jobs: list,
) -> None:
    root = seed.admin
    others = _others(app, admin_client, db, seed)
    deputy_id = others["deputy"].get("/api/v1/auth/me").json()["id"]
    # His own mailbox: he may share it with everyone else.
    own = connect(admin_client, address="root-box@example.org")
    offered = _options(
        admin_client.get(f"/mail/mailboxes/{own['id']}/access").text, "grantee_user_id"
    )
    assert {deputy_id, seed.coach.id} <= offered and root.id not in offered
    for who, c in others.items():
        mb = connect(c, address=f"{who}-box@example.org")
        page = c.get(f"/mail/mailboxes/{mb['id']}/access").text
        offered = _options(page, "grantee_user_id")
        assert root.id not in offered and offered, who
        url = f"/api/v1/mail/mailboxes/{mb['id']}/shares"
        r = c.post(url, json={"grantee_user_id": root.id, "level": "read"})
        assert r.status_code == 422 and "grantee_user_id" in r.json()["errors"], who
        token = page_csrf(c, f"/mail/mailboxes/{mb['id']}/access")
        r = c.post(
            f"/mail/mailboxes/{mb['id']}/access",
            data={"csrf_token": token, "grantee_user_id": root.id, "level": "write"},
            follow_redirects=False,
        )
        assert r.status_code == 422, who
        assert c.get(url).json() == [], who
        # Someone he may pick is shared with as before.
        r = c.post(url, json={"grantee_user_id": next(iter(offered)), "level": "read"})
        assert r.status_code == 201, (who, r.text)


def test_a_share_given_to_the_superadmin_stays_on_the_page(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    server: FakeServer,
    jobs: list,
) -> None:
    """A share he was given before the rule: its row is a fact of the page (his name), its
    level may still change; a revoked one is not given again."""
    root = seed.admin
    deputy = _others(app, admin_client, db, seed)["deputy"]
    me = deputy.get("/api/v1/auth/me").json()["id"]
    mb = connect(deputy, address="kept-box@example.org")
    row = MailboxShare(
        club_id=seed.club.id,
        mailbox_id=mb["id"],
        owner_user_id=me,
        grantee_user_id=root.id,
        level="read",
    )
    db.add(row)
    db.commit()
    page = deputy.get(f"/mail/mailboxes/{mb['id']}/access").text
    assert root.display_name in page
    assert root.id not in _options(page, "grantee_user_id")
    url = f"/api/v1/mail/mailboxes/{mb['id']}/shares"
    r = deputy.post(url, json={"grantee_user_id": root.id, "level": "write"})
    assert r.status_code == 201 and r.json()["level"] == "write", r.text
    assert deputy.delete(f"/api/v1/mail/shares/{row.id}").status_code == 204
    r = deputy.post(url, json={"grantee_user_id": root.id, "level": "write"})
    assert r.status_code == 422


def test_another_club_keeps_its_own_share_candidates(
    db: Session, seed: Seed, settings: Settings
) -> None:
    other, admin_b = _club_b(db)
    coach_b = add_user(db, other, "coach_b", "Coach-B-Pass-2026!", Role.COACH)
    actor = Actor(admin_b.id, None, other.id, Role.ADMIN)
    svc = MailService(db, ClubContext(other.id, actor), settings)
    assert {u.id for u in svc.share_candidates()} == {coach_b.id}
    root = Actor(seed.admin.id, None, seed.club.id, Role.ADMIN, is_superadmin=True)
    mine = MailService(db, ClubContext(seed.club.id, root), settings)
    assert {u.id for u in mine.share_candidates()} == {seed.coach.id}
