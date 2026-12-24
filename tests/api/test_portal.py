"""The personal cabinet: accounts of athletes and parents, what they see and what stays
closed to them."""

from __future__ import annotations

import re
from datetime import date, time, timedelta
from decimal import Decimal
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import AuditLog, Role, User, UserClub
from app.modules.athletes.models import Athlete
from app.modules.attendance.models import AttendanceMark, AttendanceSession
from app.modules.groups.models import TrainingGroup, TrainingGroupMember, TrainingPlan, TrainingSlot
from app.modules.groups.service import monday_of
from app.modules.medical.models import MedicalCertificate
from app.modules.membership.models import Membership, MembershipPlan, Payment
from app.modules.portal.models import PortalLink
from app.modules.restrictions.models import Restriction
from tests.api.conftest_b import club, disable_module
from tests.api.test_admin import set_level
from tests.conftest import Seed, club_day, page_csrf

PASSWORD = "Long-Enough-Pass-2026"
TODAY = club_day()


def _born(years: int, days: int = 30) -> date:
    """A birth date of somebody who turned ``years`` a month ago."""
    day = TODAY - timedelta(days=days)
    return day.replace(year=day.year - years, day=min(day.day, 28))


def _athlete(admin: TestClient, last: str, born: date, member_club: str | None = None) -> str:
    body = {
        "last_name": last,
        "first_name": "Тест",
        "birth_date": born.isoformat(),
        "member_club": member_club,
        "phone": "+380501112233",
        "emergency_name": "Олена",
        "emergency_phone": "+380671112233",
        "email": f"{born.year}@example.com",
    }
    # One family phone for everybody here, so the duplicate warning is answered.
    r = admin.post("/api/v1/athletes", json=body, params={"confirm_duplicate": "true"})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _invite(client: TestClient, athlete_id: str, relation: str, expect: int = 201) -> Any:
    r = client.post(
        f"/api/v1/athletes/{athlete_id}/account/invitations",
        json={"relation": relation, "display_name": "Гість"},
    )
    assert r.status_code == expect, r.text
    return r.json()


def _join(app: FastAPI, url: str, username: str, name: str = "Новий Користувач") -> TestClient:
    """Accept an invitation in a browser of its own; the person is signed in after it."""
    c = TestClient(app)
    token = url.rsplit("/", 1)[-1]
    page = c.get(f"/invite/{token}")
    assert page.status_code == 200, page.text
    data = {
        "csrf_token": page_csrf(c),
        "display_name": name,
        "username": username,
        "password": PASSWORD,
        "password2": PASSWORD,
    }
    r = c.post(f"/invite/{token}", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    me = c.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    c.headers["X-CSRF-Token"] = me.json()["csrf_token"]
    return c


def _dead(app: FastAPI, url: str, username: str) -> None:
    """The link opens nothing and creates no account, even when the form is sent."""
    token = url.rsplit("/", 1)[-1]
    with TestClient(app) as guest:
        assert guest.get(f"/invite/{token}").status_code in (404, 410)
        data = {
            "csrf_token": page_csrf(guest),
            "display_name": "Пізній Гість",
            "username": username,
            "password": PASSWORD,
            "password2": PASSWORD,
        }
        r = guest.post(f"/invite/{token}", data=data, follow_redirects=False)
        assert r.status_code in (404, 410), r.text
        assert guest.get("/api/v1/auth/me").status_code == 401


def _link(client: TestClient, athlete_id: str, expect: int = 201, **body: str) -> Any:
    r = client.post(f"/api/v1/athletes/{athlete_id}/account/links", json=body)
    assert r.status_code == expect, r.text
    return r.json()


def _account(client: TestClient, athlete_id: str) -> dict[str, Any]:
    r = client.get(f"/api/v1/athletes/{athlete_id}/account")
    assert r.status_code == 200, r.text
    return dict(r.json())


# ---- invitations and the age rule ------------------------------------------------------


def test_athlete_joins_and_sees_only_the_own_cabinet(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    mine = _athlete(admin_client, "Власний", _born(20))
    other = _athlete(admin_client, "Сторонній", _born(22))
    inv = _invite(admin_client, mine, "self")
    assert inv["relation"] == "self" and inv["state"] == "pending"
    assert [i["id"] for i in _account(admin_client, mine)["invitations"]] == [inv["id"]]
    # The page of the invitation says whose cabinet it opens.
    token = inv["url"].rsplit("/", 1)[-1]
    with TestClient(app) as guest:
        assert "Власний" in guest.get(f"/invite/{token}").text

    c = _join(app, inv["url"], "vlasnyi")
    user = db.scalar(select(User).where(User.username == "vlasnyi"))
    assert user is not None
    membership = db.scalar(select(UserClub).where(UserClub.user_id == user.id))
    assert membership is not None and membership.role == Role.ATHLETE.value
    link = db.scalar(select(PortalLink).where(PortalLink.user_id == user.id))
    assert link is not None and link.athlete_id == mine and link.relation == "self"

    # The home page is the cabinet.
    home = c.get("/", follow_redirects=False)
    assert home.status_code == 303 and home.headers["location"] == "/my"
    page = c.get("/my")
    assert page.status_code == 200
    assert "Власний" in page.text and "Сторонній" not in page.text
    data = c.get("/my/profile").text
    assert f"{_born(20).year}@example.com" in data  # the own contacts
    assert 'data-copy="+380671112233"' in data  # emergency contact
    # The menu has the cabinet and the club's page, nothing of the staff.
    hrefs = set(re.findall(r'href="(/[a-z][^"?#]*)"', page.text))
    assert "/my" in hrefs and "/club" in hrefs and "/account/settings" in hrefs
    assert not {h for h in hrefs if h.startswith(("/athletes", "/admin", "/schedule", "/me"))}
    assert c.get("/club").status_code == 200

    mine_api = c.get("/api/v1/my/athletes").json()
    assert [a["id"] for a in mine_api] == [mine] and mine_api[0]["relation"] == "self"
    # Another athlete's photo or data is not reachable through the cabinet either.
    assert c.get(f"/my/photo/{other}").status_code == 404
    assert c.get(f"/my?a={other}").status_code == 200  # falls back to the own athlete
    assert "Сторонній" not in c.get(f"/my?a={other}").text

    # The invitation is used: the staff sees the account, not the invitation.
    state = _account(admin_client, mine)
    assert state["invitations"] == []
    assert [(x["display_name"], x["relation"], x["valid"]) for x in state["links"]] == [
        ("Новий Користувач", "self", True)
    ]
    # Invitations to a cabinet are not mixed into the administrator's list of staff ones.
    assert admin_client.get("/api/v1/admin/invitations").json() == []


def _role_line(html: str) -> str:
    """The role under the name in the trigger of the user menu."""
    found = re.search(r"data-user-role>([^<]*)<", html)
    assert found, html
    return found.group(1)


def test_cabinet_account_is_named_by_its_link(app: FastAPI, admin_client: TestClient) -> None:
    own = _athlete(admin_client, "Сам", _born(20))
    child = _athlete(admin_client, "Дитина", _born(10))
    athlete = _join(app, _invite(admin_client, own, "self")["url"], "sam_sobi")
    parent = _join(app, _invite(admin_client, child, "parent")["url"], "mama_dytyny")
    assert _role_line(athlete.get("/my").text) == "Спортсмен"
    assert _role_line(parent.get("/my").text) == "Батьки спортсмена"
    # The staff keeps the role names of the core; the super-administrator has none shown.
    assert "data-user-role" not in admin_client.get("/athletes").text


def _positions(html: str) -> dict[str, str]:
    """The role under each name on the users page of the administrator, by login ("" when
    none is shown)."""
    found = {}
    for login, summary in re.findall(r'data-user-card="([^"]+)"(.*?)</summary>', html, flags=re.S):
        position = re.search(r"data-user-position>([^<]*)</span>", summary)
        found[login] = position.group(1) if position else ""
    return found


def test_athlete_who_is_also_a_parent_is_named_athlete(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    own = _athlete(admin_client, "Сам", _born(20))
    child = _athlete(admin_client, "Дитина", _born(10))
    other = _athlete(admin_client, "Інша", _born(10))
    both = _join(app, _invite(admin_client, own, "self")["url"], "sam_i_tato")
    _join(app, _invite(admin_client, other, "parent")["url"], "lyshe_mama")
    user = db.scalar(select(User).where(User.username == "sam_i_tato"))
    assert user is not None
    _link(admin_client, child, user_id=user.id, relation="parent")
    assert _role_line(both.get("/my").text) == "Спортсмен"
    # The administrator's list names every account as its own sidebar does.
    assert _positions(admin_client.get("/admin/users").text) == {
        "admin": "",
        "coach": "Тренер",
        "sam_i_tato": "Спортсмен",
        "lyshe_mama": "Батьки спортсмена",
    }


def test_age_rule(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    child = _athlete(admin_client, "Мала", _born(10))
    teen = _athlete(admin_client, "Підліток", _born(16))
    adult = _athlete(admin_client, "Доросла", _born(18))
    assert _account(admin_client, child)["relations"] == ["parent"]
    assert _account(admin_client, teen)["relations"] == ["self", "parent"]
    assert _account(admin_client, adult)["relations"] == ["self"]
    assert "relation" in _invite(admin_client, child, "self", expect=422)["errors"]
    assert "relation" in _invite(admin_client, adult, "parent", expect=422)["errors"]
    assert "relation" in _invite(admin_client, teen, "friend", expect=422)["errors"]
    _invite(admin_client, teen, "self")
    _invite(admin_client, teen, "parent")

    # The child grows up while the invitation waits: the link is dead, no account is made.
    inv = _invite(admin_client, child, "parent")
    row = db.get(Athlete, child)
    assert row is not None
    row.birth_date = _born(18)
    db.commit()
    _dead(app, inv["url"], "late")
    listed = _account(admin_client, child)["invitations"][0]
    assert (listed["id"], listed["state"]) == (inv["id"], "void")  # shown as dead
    assert "уже не діє" in admin_client.get(f"/athletes/{child}/account").text


def test_parent_with_two_children_until_they_are_adults(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    first = _athlete(admin_client, "Абрамчук", _born(9))
    second = _athlete(admin_client, "Яковенко", _born(16))
    parent = _join(app, _invite(admin_client, first, "parent")["url"], "mama", "Олена Мама")
    user = db.scalar(select(User).where(User.username == "mama"))
    assert user is not None
    # The second child needs no second account: the staff picks the existing one.
    state = _account(admin_client, second)
    assert [(x["user_id"], x["username"]) for x in state["candidates"]] == [(user.id, "mama")]
    link = {"user_id": user.id, "relation": "parent"}
    assert _link(admin_client, second, expect=422, user_id=user.id, relation="friend")
    assert _link(admin_client, second, expect=422, user_id=seed.coach.id, relation="parent")
    made = _link(admin_client, second, **link)
    assert made["relation"] == "parent" and made["display_name"] == "Олена Мама"
    assert _account(admin_client, second)["candidates"] == []  # linked already
    assert _link(admin_client, second, expect=422, **link)
    # The page of the staff offers the same for the first child of another family.
    third = _athlete(admin_client, "Третя", _born(9))
    page = admin_client.get(f"/athletes/{third}/account").text
    assert "data-portal-link-existing" in page and "Олена Мама (mama)" in page
    r = admin_client.post(
        f"/athletes/{third}/account/link", data={"user_id": "", "relation": "parent"}
    )
    assert r.status_code == 422 and "field-error" in r.text

    page = parent.get("/my")
    assert "data-portal-switch" in page.text and "Абрамчук" in page.text
    assert f'href="/my?a={second}"' in page.text
    assert "Яковенко" in parent.get(f"/my?a={second}").text
    assert len(parent.get("/api/v1/my/athletes").json()) == 2

    # At 18 the parent's access ends by itself; the staff sees why.
    row = db.get(Athlete, second)
    assert row is not None
    row.birth_date = _born(18)
    db.commit()
    assert [a["id"] for a in parent.get("/api/v1/my/athletes").json()] == [first]
    assert "data-portal-switch" not in parent.get("/my").text
    assert parent.get(f"/my/photo/{second}").status_code == 404
    assert [x["valid"] for x in _account(admin_client, second)["links"]] == [False]
    assert "Не діє" in admin_client.get(f"/athletes/{second}/account").text


def test_access_is_taken_away(app: FastAPI, admin_client: TestClient, db: Session) -> None:
    aid = _athlete(admin_client, "Тимчасовий", _born(25))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "temp")
    link = _account(admin_client, aid)["links"][0]
    r = admin_client.delete(f"/api/v1/athletes/{aid}/account/links/{link['id']}")
    assert r.status_code == 204
    assert _account(admin_client, aid)["links"] == []
    page = c.get("/my")
    assert page.status_code == 200 and "data-portal-empty" in page.text
    assert "Тимчасовий" not in page.text
    row = db.get(PortalLink, link["id"])
    assert row is not None and row.ended_at is not None and row.deleted_at is None
    audit = db.scalars(select(AuditLog).where(AuditLog.entity_type == "portal_link")).all()
    assert {a.action for a in audit} >= {"update"}
    # Ending twice is refused; a new invitation gives the access back.
    again = admin_client.delete(f"/api/v1/athletes/{aid}/account/links/{link['id']}")
    assert again.status_code == 404
    back = _join(app, _invite(admin_client, aid, "self")["url"], "temp2")
    assert "Тимчасовий" in back.get("/my").text

    # A removed account stays on the list (restoring it would bring the access back),
    # marked, and can be closed.
    user = db.scalar(select(User).where(User.username == "temp2"))
    assert user is not None
    assert admin_client.delete(f"/api/v1/admin/users/{user.id}").status_code in (200, 204)
    listed = _account(admin_client, aid)["links"]
    assert [(x["user_id"], x["valid"]) for x in listed] == [(user.id, False)]
    assert "Обліковий запис видалено" in admin_client.get(f"/athletes/{aid}/account").text
    r = admin_client.delete(f"/api/v1/athletes/{aid}/account/links/{listed[0]['id']}")
    assert r.status_code == 204

    # An athlete in the recycle bin has no cabinet, and the invitations that wait for
    # them create no accounts.
    third = _join(app, _invite(admin_client, aid, "self")["url"], "temp3")
    assert admin_client.delete(f"/api/v1/athletes/{aid}").status_code == 204
    assert "data-portal-empty" in third.get("/my").text
    other = _athlete(admin_client, "Видалений", _born(26))
    waiting = _invite(admin_client, other, "self")
    assert admin_client.delete(f"/api/v1/athletes/{other}").status_code == 204
    _dead(app, waiting["url"], "ghost")
    assert db.scalar(select(User).where(User.username == "ghost")) is None


def test_invitation_is_renewed_and_revoked_on_the_athlete_page(
    app: FastAPI, admin_client: TestClient
) -> None:
    aid = _athlete(admin_client, "Запрошений", _born(30))
    page = admin_client.get(f"/athletes/{aid}/account")
    assert page.status_code == 200 and "data-portal-invite" in page.text
    r = admin_client.post(
        f"/athletes/{aid}/account/invite",
        data={"relation": "self", "display_name": "Петро"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == f"/athletes/{aid}/account"
    shown = admin_client.get(f"/athletes/{aid}/account").text
    first = re.search(r'id="invite-url"[^>]*value="([^"]+)"', shown)
    assert first is not None and "Петро" in shown
    # The link is handed over in a cookie of this page only, never in an address.
    cookie = r.headers["set-cookie"]
    assert f"Path=/athletes/{aid}/account" in cookie and "HttpOnly" in cookie

    inv = _account(admin_client, aid)["invitations"][0]
    r = admin_client.post(
        f"/athletes/{aid}/account/invitations/{inv['id']}/renew", follow_redirects=False
    )
    assert r.status_code == 303
    second = re.search(
        r'id="invite-url"[^>]*value="([^"]+)"', admin_client.get(f"/athletes/{aid}/account").text
    )
    assert second is not None and second.group(1) != first.group(1)
    with TestClient(app) as guest:  # the first link is dead, the second works
        assert guest.get(first.group(1)).status_code in (404, 410)
        assert guest.get(second.group(1)).status_code == 200

    # An invitation of another athlete is not managed from this page.
    other = _athlete(admin_client, "Інший", _born(30))
    foreign = _invite(admin_client, other, "self")
    r = admin_client.post(f"/athletes/{aid}/account/invitations/{foreign['id']}/revoke")
    assert r.status_code == 404
    r = admin_client.post(
        f"/athletes/{aid}/account/invitations/{inv['id']}/revoke", follow_redirects=False
    )
    assert r.status_code == 303
    assert _account(admin_client, aid)["invitations"] == []
    with TestClient(app) as guest:
        assert guest.get(second.group(1)).status_code in (404, 410)

    # A wrong choice comes back with the form.
    bad = admin_client.post(f"/athletes/{aid}/account/invite", data={"relation": "parent"})
    assert bad.status_code == 422 and "field-error" in bad.text


# ---- coaches ---------------------------------------------------------------------------


def test_coach_invites_only_with_the_right_and_only_own_athletes(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    south = club(admin_client, "Південь", [seed.coach.id])
    north = club(admin_client, "Північ")
    mine = _athlete(admin_client, "Свій", _born(20), south)
    foreign = _athlete(admin_client, "Чужий", _born(20), north)
    assert set_level(admin_client, seed, "athlete.core", "read") == 204

    # Without the right: no section on the profile, no page, no invitation.
    assert "data-portal-section" not in coach_client.get(f"/athletes/{mine}").text
    assert coach_client.get(f"/athletes/{mine}/account").status_code == 403
    _invite(coach_client, mine, "self", expect=403)

    # Read: sees who has access, cannot invite.
    assert set_level(admin_client, seed, "athlete.account", "read") == 204
    assert "data-portal-section" in coach_client.get(f"/athletes/{mine}?tab=contact").text
    page = coach_client.get(f"/athletes/{mine}/account")
    assert page.status_code == 200 and "data-portal-invite" not in page.text
    _invite(coach_client, mine, "self", expect=403)
    _link(coach_client, mine, expect=403, user_id=seed.admin.id, relation="self")

    # Write: invites for athletes of the own member clubs only.
    assert set_level(admin_client, seed, "athlete.account", "write") == 204
    inv = _invite(coach_client, mine, "self")
    _invite(coach_client, foreign, "self", expect=404)
    assert coach_client.get(f"/athletes/{foreign}/account").status_code == 404
    # The right gives nothing else: the coach still cannot invite staff.
    r = coach_client.post("/api/v1/admin/invitations", json={"role": "coach"})
    assert r.status_code == 403
    c = _join(app, inv["url"], "sviy")
    assert "Свій" in c.get("/my").text

    # Accounts the coach is offered for "has an account already": only those that see
    # an athlete of the coach's own member clubs; the administrator is offered all.
    north_mom = _join(app, _invite(admin_client, foreign, "self")["url"], "northmom")
    assert north_mom.get("/my").status_code == 200
    # (For a child: an account that is somebody's own is not offered as the own account
    # of one more athlete.)
    second = _athlete(admin_client, "Другий", _born(10), south)
    assert [x["username"] for x in _account(coach_client, second)["candidates"]] == ["sviy"]
    everybody = {x["username"] for x in _account(admin_client, second)["candidates"]}
    assert everybody == {"sviy", "northmom"}
    north_user = next(
        x for x in _account(admin_client, second)["candidates"] if x["username"] == "northmom"
    )
    _link(coach_client, second, expect=422, user_id=north_user["user_id"], relation="parent")

    # An invitation is worth as much as the coach's right to issue it today.
    third = _athlete(admin_client, "Третій", _born(21), south)
    waiting = _invite(coach_client, third, "self")
    assert set_level(admin_client, seed, "athlete.account", "read") == 204
    _dead(app, waiting["url"], "norights")
    assert set_level(admin_client, seed, "athlete.account", "write") == 204
    with TestClient(app) as guest:  # the right is back: so is the link
        assert guest.get(waiting["url"]).status_code == 200
    # ...and as the coach's account.
    assert admin_client.delete(f"/api/v1/admin/users/{seed.coach.id}").status_code in (200, 204)
    _dead(app, waiting["url"], "nocoach")


# ---- what the cabinet shows ----------------------------------------------------------------


def test_cabinet_cards(app: FastAPI, admin_client: TestClient, db: Session, seed: Seed) -> None:
    south = club(admin_client, "Південь")
    aid = _athlete(admin_client, "Картковий", _born(20), south)
    other = _athlete(admin_client, "Сусід", _born(20), south)
    c = _join(app, _invite(admin_client, aid, "self")["url"], "cards")
    # Nothing recorded yet: only the cards that always have something to say.
    empty = c.get("/my/documents").text
    assert re.findall(r'data-portal-card="(\w+)"', empty) == ["medical", "insurance"]
    for section in ("training", "payment", "results"):
        assert "data-portal-nothing" in c.get(f"/my/{section}").text, section
    assert "Немає довідки" in empty

    cid = seed.club.id
    group = TrainingGroup(club_id=cid, member_club_id=south, name="Дорослі вечір")
    hidden = TrainingGroup(club_id=cid, member_club_id=south, name="Чужа група")
    db.add_all([group, hidden])
    db.flush()
    week_ago = TODAY - timedelta(days=7)
    db.add_all(
        [
            TrainingGroupMember(club_id=cid, group_id=group.id, athlete_id=aid, joined_on=week_ago),
            TrainingGroupMember(
                club_id=cid, group_id=hidden.id, athlete_id=other, joined_on=week_ago
            ),
            TrainingSlot(
                club_id=cid,
                group_id=group.id,
                weekday=TODAY.isoweekday(),
                starts_at="19:00",
                ends_at="20:30",
                place="Зал 2",
                started_on=week_ago,
            ),
            TrainingPlan(
                club_id=cid,
                group_id=group.id,
                week_start=monday_of(TODAY),
                theme="Проходи в ноги",
                content="Розминка\nВідпрацювання",
            ),
            TrainingPlan(
                club_id=cid, group_id=hidden.id, week_start=monday_of(TODAY), theme="Чужа тема"
            ),
        ]
    )
    session = AttendanceSession(
        club_id=cid, member_club_id=south, held_on=TODAY, start_time=time(19, 0)
    )
    db.add(session)
    db.flush()
    db.add_all(
        [
            AttendanceMark(club_id=cid, session_id=session.id, athlete_id=aid, status="present"),
            AttendanceMark(club_id=cid, session_id=session.id, athlete_id=other, status="absent"),
        ]
    )
    plan = MembershipPlan(club_id=cid, name="Безліміт", price=Decimal("1200"), duration_months=1)
    db.add(plan)
    db.flush()
    membership = Membership(
        club_id=cid,
        athlete_id=aid,
        plan_id=plan.id,
        start_date=TODAY,
        end_date=TODAY + timedelta(days=30),
        price=Decimal("1200"),
    )
    db.add(membership)
    db.flush()
    db.add_all(
        [
            Payment(
                club_id=cid,
                membership_id=membership.id,
                athlete_id=aid,
                paid_on=TODAY,
                amount=Decimal("500"),
            ),
            MedicalCertificate(
                club_id=cid,
                athlete_id=aid,
                issued_on=TODAY,
                valid_until=TODAY + timedelta(days=200),
            ),
            Restriction(
                club_id=cid,
                athlete_id=aid,
                title="Коліно",
                level="limited",
                since=TODAY,
                note="Нотатка лише для тренерів",
            ),
            Restriction(club_id=cid, athlete_id=other, title="Плече сусіда", since=TODAY),
        ]
    )
    db.commit()

    sections = {s: c.get(f"/my/{s}").text for s in ("training", "payment", "documents")}
    keys = {s: re.findall(r'data-portal-card="(\w+)"', html) for s, html in sections.items()}
    assert keys == {
        "training": ["restrictions", "absence", "groups", "attendance"],
        "payment": ["membership", "payments"],
        "documents": ["medical", "insurance"],
    }
    page = "".join(sections.values()) + c.get("/my").text
    assert "Дорослі вечір" in page and "19:00–20:30" in page and "Зал 2" in page
    assert "Проходи в ноги" in page and "Відпрацювання" in page
    assert "Безліміт" in page and "700" in page  # what is left to pay
    assert "Дійсна" in page and "Коліно" in page
    # Other people's rows and the staff's notes stay out, and so do links to staff pages.
    for foreign in ("Чужа група", "Чужа тема", "Плече сусіда", "Нотатка лише для тренерів"):
        assert foreign not in page
    assert not re.findall(r'href="/(athletes|schedule|attendance|membership|medical)', page)

    # A module switched off for athletes takes its card away.
    r = admin_client.put(
        "/api/v1/admin/modules", json={"module": "membership", "role": "athlete", "enabled": False}
    )
    assert r.status_code == 204, r.text
    assert "membership" not in re.findall(r'data-portal-card="(\w+)"', c.get("/my/payment").text)


# ---- what stays closed -----------------------------------------------------------------------

OPEN_TO_ATHLETES = re.compile(
    r"^/($|my($|/)|club$|account/|logout$|help($|/)|api/v1/(my/|auth/|club$|help($|/)))"
)
# No session is needed for these at all.
PUBLIC = re.compile(
    r"^/(login|healthz|static|invite/|setup|password/|sign-in/not-me/|api/v1/invitations/|api/v1/openapi\.json|api/docs"
    r"|manifest\.webmanifest$|sw\.js$|offline$|branding/logo$|trial/|api/v1/trials/public/)"
)


def _paths(app: FastAPI, methods: set[str]) -> list[tuple[str, str]]:
    """(method, path pattern) of every route with one of the methods, whichever way
    this FastAPI keeps included routers (copied routes, or resolved on a request)."""
    found: set[tuple[str, str]] = set()
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is not None:
            items = contexts() if callable(contexts) else contexts
        elif isinstance(route, APIRoute):
            items = [route]
        else:
            continue
        found |= {(m, c.path) for c in items for m in (c.methods or ()) if m in methods}
    return sorted(found)


def _get_paths(app: FastAPI) -> list[str]:
    return [path for _method, path in _paths(app, {"GET"})]


def test_staff_pages_are_closed_to_an_athlete_account(
    app: FastAPI, admin_client: TestClient
) -> None:
    aid = _athlete(admin_client, "Допитливий", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "curious")
    checked = 0
    for pattern in _get_paths(app):
        if OPEN_TO_ATHLETES.match(pattern) or PUBLIC.match(pattern):
            continue
        path = re.sub(r"\{athlete_id[^}]*\}", aid, pattern)
        path = re.sub(r"\{[^}]+\}", "x", path)
        r = c.get(path, follow_redirects=False)
        assert r.status_code == 403, f"{pattern}: {r.status_code}"
        checked += 1
    assert checked > 150  # the whole application, not a handful of routes
    written = 0
    for method, pattern in _paths(app, {"POST", "PUT", "PATCH", "DELETE"}):
        if OPEN_TO_ATHLETES.match(pattern) or PUBLIC.match(pattern):
            continue
        path = re.sub(r"\{[^}]+\}", "x", re.sub(r"\{athlete_id[^}]*\}", aid, pattern))
        r = c.request(method, path, follow_redirects=False)
        assert r.status_code == 403, f"{method} {pattern}: {r.status_code}"
        written += 1
    assert written > 200
    assert c.get("/api/docs").status_code in (403, 404)

    # Writing is closed the same way, whatever the route checks itself.
    assert c.post("/api/v1/athletes", json={}).status_code == 403
    assert c.post(f"/athletes/{aid}/account/invite", data={"relation": "self"}).status_code == 403
    assert c.put("/api/v1/club", json={}).status_code == 403
    assert c.get("/club/edit").status_code == 403
    # The own account stays manageable.
    assert c.get("/account/password").status_code == 200
    assert c.get("/api/v1/auth/me").json()["role"] == "athlete"


def test_cabinet_is_for_athlete_accounts_only(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient
) -> None:
    for staff in (admin_client, coach_client):
        r = staff.get("/my", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/"
        assert staff.get("/api/v1/my/athletes").json() == []
        assert 'href="/my"' not in staff.get("/").text


def test_module_switched_off(app: FastAPI, admin_client: TestClient) -> None:
    aid = _athlete(admin_client, "Вимкнений", _born(16))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "off")
    assert c.get("/my").status_code == 200
    waiting = _invite(admin_client, aid, "parent")
    disable_module(admin_client, "portal")
    _dead(app, waiting["url"], "offline")  # no accounts for a cabinet that is closed
    assert c.get("/my").status_code == 404
    assert c.get("/", follow_redirects=False).status_code == 403  # no dashboard instead
    assert admin_client.get(f"/athletes/{aid}/account").status_code == 404
    assert "data-portal-section" not in admin_client.get(f"/athletes/{aid}?tab=contact").text


# ---- the administration ------------------------------------------------------------------


def test_admin_edits_an_athlete_account_without_changing_its_role(
    app: FastAPI, admin_client: TestClient, db: Session
) -> None:
    aid = _athlete(admin_client, "Обліковий", _born(20))
    c = _join(app, _invite(admin_client, aid, "self")["url"], "acc")
    user = db.scalar(select(User).where(User.username == "acc"))
    assert user is not None
    page = admin_client.get(f"/admin/users/{user.id}")
    assert page.status_code == 200 and "data-fixed-role" in page.text
    assert 'type="hidden" name="role" value="athlete"' in page.text
    r = admin_client.post(
        f"/admin/users/{user.id}",
        data={"display_name": "Нове Ім'я", "role": "admin", "is_active": "true"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    db.expire_all()
    membership = db.scalar(select(UserClub).where(UserClub.user_id == user.id))
    assert membership is not None and membership.role == Role.ATHLETE.value
    assert db.get(User, user.id).display_name == "Нове Ім'я"  # type: ignore[union-attr]
    assert c.get("/my").status_code == 200
    # The invitation dialog of the administration offers the staff roles only.
    assert '<option value="athlete"' not in admin_client.get("/admin/users").text
