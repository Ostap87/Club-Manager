"""Profiles module: own profile (/me), photo, coach assignments and cards, visibility."""

from __future__ import annotations

import io
from datetime import timedelta

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit.service import bind_actor
from app.core.context import Actor, ClubContext
from app.core.models import AuditLog, Role, User
from app.modules.profiles.models import CoachAssignment, UserProfile
from tests.api.conftest_b import athlete, club, disable_module, discipline, nav_hrefs, set_level
from tests.conftest import COACH_PASSWORD, Seed, add_user, club_day, web_login

TODAY = club_day()
ASSIGN = "/api/v1/coach-assignments"


def _png(w: int = 120, h: int = 80) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(out, "PNG")
    return out.getvalue()


def _assign(client: TestClient, user_id: str, member_club: str, **kw: object) -> dict:
    body = {"user_id": user_id, "member_club_id": member_club, "since": TODAY.isoformat(), **kw}
    r = client.post(ASSIGN, json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ---- own profile ----------------------------------------------------------------------------


def test_me_page_saves_profile_and_audits(admin_client: TestClient, db: Session) -> None:
    assert admin_client.get("/me").status_code == 200
    r = admin_client.post(
        "/me",
        data={
            "bio": "Тренер з 2010 року",
            "hobbies": "Шахи",
            "phone": "050 123 45 67",
            "public_email": "Coach@Example.com",
            "birth_date": "1990-02-28",
            "contact_way_1": "telegram",
            "telegram_username": "@scm_coach",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    me = admin_client.get("/api/v1/profiles/me").json()
    assert me["phone"] == "+380501234567"
    assert me["public_email"] == "coach@example.com"
    assert me["telegram_username"] == "scm_coach"
    assert me["contact_ways"] == ["telegram"]
    assert me["birth_date"] == "1990-02-28"
    audit = db.scalars(select(AuditLog).where(AuditLog.entity_type == "user_profile")).all()
    assert [a.action for a in audit] == ["create"]
    assert "bio" in audit[0].changes["_private"] and "2010" not in str(audit[0].changes)

    r = admin_client.patch("/api/v1/profiles/me", json={"hobbies": "Біг"})
    assert r.status_code == 200
    assert r.json()["bio"] == "Тренер з 2010 року"  # partial update keeps other fields
    db.expire_all()
    upd = db.scalars(
        select(AuditLog).where(AuditLog.entity_type == "user_profile", AuditLog.action == "update")
    ).one()
    assert upd.changes == {"_private": ["hobbies"]}


def test_me_validation(admin_client: TestClient) -> None:
    r = admin_client.post(
        "/me",
        data={"phone": "12", "public_email": "nope", "birth_date": "2999-01-01"},
        follow_redirects=False,
    )
    assert r.status_code == 422
    assert "Некоректний номер телефону" in r.text
    r = admin_client.patch("/api/v1/profiles/me", json={"preferred_channel": "pigeon"})
    assert r.status_code == 422
    assert r.json()["errors"] == {"preferred_channel": "profiles.error.choice"}


def test_photo_upload_crop_and_access(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    r = admin_client.put(
        "/api/v1/profiles/me/photo",
        files={"file": ("me.png", _png(), "image/png")},
        data={"crop_x": "10", "crop_y": "0", "crop_size": "80"},
    )
    assert r.status_code == 200, r.text
    url = r.json()["photo_url"]
    img = admin_client.get(url)
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(img.content)).size == (80, 80)

    # Another club member sees the photo only with coach.read.
    assert coach_client.get(url).status_code == 403
    assert set_level(admin_client, seed, "coach", "read") == 204
    assert coach_client.get(url).status_code == 200

    bad = admin_client.put(
        "/api/v1/profiles/me/photo", files={"file": ("x.txt", b"hello", "text/plain")}
    )
    assert bad.status_code == 422
    assert admin_client.delete("/api/v1/profiles/me/photo").json()["photo_url"] is None
    assert admin_client.get(url).status_code == 404


def test_every_user_edits_only_own_profile(coach_client: TestClient, seed: Seed) -> None:
    r = coach_client.patch("/api/v1/profiles/me", json={"bio": "Я тренер"})
    assert r.status_code == 200
    assert r.json()["user_id"] == seed.coach.id
    assert coach_client.get("/me").status_code == 200  # no permission grant needed


# ---- coach assignments --------------------------------------------------------------------


def test_assignments_are_admin_only_and_keep_history(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    a_club = club(admin_client, "Філія А", [seed.coach.id])
    d1 = discipline(admin_client, 0)
    a = _assign(
        admin_client,
        seed.coach.id,
        a_club,
        disciplines=[d1],
        groups=["Діти 7–10", " Діти 7–10 ", "Дорослі"],
        since=(TODAY - timedelta(days=100)).isoformat(),
    )
    assert a["groups"] == ["Діти 7–10", "Дорослі"] and a["is_current"] is True

    # The coach can edit neither assignments nor create them: the coach cards are
    # read-only, so even a "write" level cannot be stored.
    assert set_level(admin_client, seed, "coach", "write") == 422
    assert coach_client.post(ASSIGN, json={"user_id": seed.coach.id}).status_code == 403
    assert coach_client.patch(f"{ASSIGN}/{a['id']}", json={"note": "x"}).status_code == 403
    assert coach_client.delete(f"{ASSIGN}/{a['id']}").status_code == 403

    cards = admin_client.get("/api/v1/coaches").json()
    assert [c["user_id"] for c in cards] == [seed.coach.id]
    assert cards[0]["disciplines"][0]["id"] == d1

    # Another coach takes over; the first one stops (until yesterday): history stays.
    other = add_user(db, seed.club, "coach2", COACH_PASSWORD, Role.COACH)
    _assign(admin_client, other.id, a_club)
    r = admin_client.patch(
        f"{ASSIGN}/{a['id']}", json={"until": (TODAY - timedelta(days=1)).isoformat()}
    )
    assert r.json()["is_current"] is False
    current = {c["user_id"] for c in admin_client.get("/api/v1/coaches").json()}
    assert current == {other.id}
    everyone = admin_client.get("/api/v1/coaches?former=true").json()
    assert {c["user_id"]: c["is_current"] for c in everyone} == {
        other.id: True,
        seed.coach.id: False,
    }
    detail = admin_client.get(f"/api/v1/coaches/{seed.coach.id}").json()
    assert detail["current"] == [] and len(detail["past"]) == 1

    page = admin_client.get("/coaches?former=1").text
    assert "Колишній тренер" in page

    # Validation and soft delete / restore.
    bad = admin_client.post(
        ASSIGN,
        json={
            "user_id": "nobody",
            "member_club_id": a_club,
            "since": TODAY.isoformat(),
            "until": (TODAY - timedelta(days=5)).isoformat(),
        },
    )
    assert bad.status_code == 422
    assert set(bad.json()["errors"]) == {"user_id", "until"}
    assert admin_client.delete(f"{ASSIGN}/{a['id']}").status_code == 204
    assert admin_client.post(f"{ASSIGN}/{a['id']}/restore").status_code == 200

    actions = db.scalars(
        select(AuditLog.action).where(
            AuditLog.entity_type == "coach_assignment", AuditLog.entity_id == a["id"]
        )
    ).all()
    assert actions.count("create") == 1 and "delete" in actions and "restore" in actions
    disc = db.scalars(
        select(AuditLog).where(
            AuditLog.entity_type == "coach_assignment", AuditLog.entity_id == a["id"]
        )
    ).all()
    assert any(r.changes and "disciplines" in r.changes for r in disc)


def test_close_assignment_web(admin_client: TestClient, seed: Seed, db: Session) -> None:
    a_club = club(admin_client, "Філія А", [])
    r = admin_client.post(
        "/admin/coaches",
        data={
            "user_id": seed.coach.id,
            "member_club_id": a_club,
            "since": (TODAY - timedelta(days=30)).isoformat(),
            "groups": "Діти\nДорослі",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    a = db.scalars(select(CoachAssignment)).one()
    assert a.groups == ["Діти", "Дорослі"]
    page = admin_client.get("/admin/coaches")
    assert page.status_code == 200 and "Тренує" in page.text
    r = admin_client.post(f"/admin/coaches/{a.id}/close", follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert db.get(CoachAssignment, a.id).until == TODAY


def test_coach_card_counts_and_contacts_respect_visibility(
    admin_client: TestClient, coach_client: TestClient, seed: Seed, db: Session
) -> None:
    mine = club(admin_client, "Моя філія", [seed.coach.id])
    foreign = club(admin_client, "Чужа філія", [])
    athlete(admin_client, "Мій", mine)
    athlete(admin_client, "Чужий1", foreign)
    athlete(admin_client, "Чужий2", foreign)
    head = add_user(db, seed.club, "head", COACH_PASSWORD, Role.COACH)
    _assign(admin_client, head.id, mine)
    _assign(admin_client, head.id, foreign)
    with TestClient(admin_client.app) as head_client:
        web_login(head_client, "head", COACH_PASSWORD)
        head_client.patch(
            "/api/v1/profiles/me", json={"phone": "0501234567", "bio": "Старший тренер"}
        )

    admin_view = admin_client.get(f"/api/v1/coaches/{head.id}").json()
    assert admin_view["athlete_counts"] == {mine: 1, foreign: 2}
    assert admin_view["phone"] == "+380501234567"

    for resource in ("coach", "athlete.core"):
        set_level(admin_client, seed, resource, "read")
    coach_view = coach_client.get(f"/api/v1/coaches/{head.id}").json()
    assert coach_view["athlete_counts"] == {mine: 1}  # the foreign club is not visible
    assert coach_view["bio"] == "Старший тренер"
    assert coach_view["phone"] is None  # contacts need profile.read
    html = coach_client.get(f"/coaches/{head.id}").text
    assert "Чужа філія" in html and "+380" not in html
    set_level(admin_client, seed, "profile", "read")
    assert coach_client.get(f"/api/v1/coaches/{head.id}").json()["phone"] == "+380501234567"


def test_coach_without_permission_or_club(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    assert coach_client.get("/coaches").status_code == 403
    assert coach_client.get("/api/v1/coaches").status_code == 403
    a_club = club(admin_client, "Філія", [])
    athlete(admin_client, "Х", a_club)
    _assign(admin_client, seed.admin.id, a_club)
    set_level(admin_client, seed, "coach", "read")
    set_level(admin_client, seed, "athlete.core", "read")
    detail = coach_client.get(f"/api/v1/coaches/{seed.admin.id}").json()
    assert detail["athlete_counts"] == {}  # a coach with no club sees no athletes


def test_athlete_section_lists_matching_coaches(
    admin_client: TestClient, seed: Seed, db: Session
) -> None:
    a_club = club(admin_client, "Філія", [])
    d1, d2 = discipline(admin_client, 0), discipline(admin_client, 1)
    aid = athlete(admin_client, "Спортсмен", a_club, [d1])
    c2 = add_user(db, seed.club, "coach_d2", COACH_PASSWORD, Role.COACH)
    c_all = add_user(db, seed.club, "coach_all", COACH_PASSWORD, Role.COACH)
    c_old = add_user(db, seed.club, "coach_old", COACH_PASSWORD, Role.COACH)
    _assign(admin_client, seed.coach.id, a_club, disciplines=[d1])
    _assign(admin_client, c2.id, a_club, disciplines=[d2])
    _assign(admin_client, c_all.id, a_club)
    _assign(
        admin_client,
        c_old.id,
        a_club,
        since=(TODAY - timedelta(days=60)).isoformat(),
        until=(TODAY - timedelta(days=1)).isoformat(),
    )
    html = admin_client.get(f"/athletes/{aid}").text
    assert "Coach" in html and "Coach_All" in html
    assert "Coach_D2" not in html and "Coach_Old" not in html


def test_module_disabled_hides_everything(admin_client: TestClient, seed: Seed) -> None:
    assert "/coaches" in nav_hrefs(admin_client) and 'href="/me"' in nav_hrefs(admin_client)
    disable_module(admin_client, "profiles")
    assert admin_client.get("/me").status_code == 404
    assert admin_client.get("/coaches").status_code == 404
    assert admin_client.get("/api/v1/coaches").status_code == 404
    assert admin_client.get("/admin/coaches").status_code == 404
    html = nav_hrefs(admin_client)
    assert 'href="/coaches"' not in html and 'href="/me"' not in html


def test_seed_creates_coaches_with_history(db: Session, seed: Seed) -> None:
    from app.modules.athletes.seed import seed as athletes_seed
    from app.modules.profiles.seed import seed as profiles_seed

    admin = Actor(seed.admin.id, "seed", seed.club.id, Role.ADMIN)
    bind_actor(db, admin)
    ctx = ClubContext(club_id=seed.club.id, actor=admin)
    athletes_seed(db, ctx, 10)
    db.commit()
    profiles_seed(db, ctx, 10)
    db.commit()
    rows = db.scalars(select(CoachAssignment)).all()
    assert len({r.user_id for r in rows}) == 4
    assert any(r.until is not None and r.until < TODAY for r in rows)  # a former coach
    assert db.scalar(select(UserProfile).limit(1)) is not None
    users = db.scalars(select(User.username).where(User.username.like("demo.coach%"))).all()
    assert len(users) == 4
