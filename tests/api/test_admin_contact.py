"""Coaches write to the administrator from the program (owner's decision of 19.12.2026):
only coach-tier people write, the letter goes to the super-administrator, whose address
the page never shows; every message is kept, sent or not."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.models import AuditLog, Club, ClubRole, Role, User, UserClub
from app.modules.admin_contact import service
from app.modules.admin_contact.models import AdminContactMessage
from tests.conftest import Seed, add_user, page_csrf, web_login

PASSWORD = "Long-Enough-Pass-2026"
OWNER_MAIL = "owner-of-install@example.org"
COACH_MAIL = "coach-one@example.org"
PAGE = "/contact-admin"
API = "/api/v1/contact-admin"
INBOX = "/contact-admin/inbox"
SENT = "Лист адміністратору успішно надіслано."
FAILED = "Лист адміністратору зараз не вдалося надіслати."


class _Mailer:
    def __init__(self, works: bool = True) -> None:
        self.works = works
        self.sent: list[tuple[str, str, str]] = []

    def configured(self, session: Session, settings: Settings, club_id: str) -> bool:
        return True

    def send(
        self, session: Session, settings: Settings, club_id: str, to: str, subject: str, text: str
    ) -> bool:
        if not self.works:
            return False
        self.sent.append((to, subject, text))
        return True


@pytest.fixture
def mailer(monkeypatch: pytest.MonkeyPatch, db: Session, seed: Seed) -> _Mailer:
    found = _Mailer()
    monkeypatch.setattr(service, "mailer_for", lambda *_a: found)
    seed.admin.email = OWNER_MAIL  # the super-administrator of the tests
    seed.coach.email = COACH_MAIL
    db.commit()
    return found


def _person(
    app: FastAPI,
    db: Session,
    club: Club,
    username: str,
    role: Role,
    club_role: ClubRole | None = None,
    admin_rights: bool = False,
) -> TestClient:
    user = add_user(db, club, username, PASSWORD, role)
    link = db.scalars(select(UserClub).where(UserClub.user_id == user.id)).one()
    if club_role is not None:
        link.set_club_role(club_role)
    link.admin_rights = admin_rights
    db.commit()
    c = TestClient(app)
    web_login(c, username, PASSWORD)
    return c


def _post(c: TestClient, **data: str) -> Any:
    token = page_csrf(c, PAGE)
    return c.post(PAGE, data={"csrf_token": token, **data}, follow_redirects=False)


def _messages(db: Session) -> list[AdminContactMessage]:
    db.expire_all()
    return list(db.scalars(select(AdminContactMessage).order_by(AdminContactMessage.created_at)))


# ---- who writes -----------------------------------------------------------------------------


def test_a_coach_sends_and_the_owner_gets_the_letter(
    coach_client: TestClient, mailer: _Mailer, db: Session, seed: Seed
) -> None:
    page = coach_client.get(PAGE)
    assert page.status_code == 200
    assert OWNER_MAIL not in page.text
    r = _post(coach_client, subject="Доступ до звітів", text="Прошу відкрити звіти.")
    assert r.status_code == 303 and r.headers["location"] == PAGE
    after = coach_client.get(PAGE).text
    assert SENT in after and FAILED not in after and OWNER_MAIL not in after
    ((to, subject, text),) = mailer.sent
    assert to == OWNER_MAIL
    assert "Доступ до звітів" in subject
    assert "Прошу відкрити звіти." in text and "Test Club" in text
    assert seed.coach.display_name in text and COACH_MAIL in text
    (m,) = _messages(db)
    assert (m.status, m.author_user_id, m.club_id) == ("sent", seed.coach.id, seed.club.id)


def test_the_coach_is_offered_the_page_in_the_menu(
    app: FastAPI, coach_client: TestClient, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    assert f'href="{PAGE}"' in coach_client.get("/").text
    assert f'href="{PAGE}"' not in admin_client.get("/").text
    deputy = _person(app, db, seed.club, "deputy", Role.ADMIN)
    assert f'href="{PAGE}"' not in deputy.get("/").text
    powered = _person(app, db, seed.club, "powered", Role.COACH, admin_rights=True)
    assert f'href="{PAGE}"' in powered.get("/").text


def test_an_assistant_and_a_coach_with_the_admin_powers_send_too(
    app: FastAPI, mailer: _Mailer, db: Session, seed: Seed
) -> None:
    helper = _person(app, db, seed.club, "helper", Role.COACH, ClubRole.ASSISTANT)
    powered = _person(app, db, seed.club, "powered", Role.COACH, admin_rights=True)
    assert _post(helper, text="Від помічника").status_code == 303
    r = powered.post(API, json={"text": "Від тренера з повноваженнями"})
    assert r.status_code == 200 and r.json() == {"status": "sent"}
    assert OWNER_MAIL not in r.text
    assert [to for to, _s, _t in mailer.sent] == [OWNER_MAIL, OWNER_MAIL]
    assert [m.status for m in _messages(db)] == ["sent", "sent"]


@pytest.mark.parametrize(
    ("role", "club_role"),
    [
        (Role.ADMIN, None),
        (Role.ATHLETE, ClubRole.ATHLETE),
        (Role.ATHLETE, ClubRole.PARENT),
    ],
)
def test_others_are_refused(
    app: FastAPI,
    mailer: _Mailer,
    db: Session,
    seed: Seed,
    role: Role,
    club_role: ClubRole | None,
) -> None:
    c = _person(app, db, seed.club, "other", role, club_role)
    assert c.get(PAGE).status_code == 403
    token = page_csrf(c, "/account/settings")
    r = c.post(PAGE, data={"csrf_token": token, "text": "x"}, follow_redirects=False)
    assert r.status_code == 403
    assert c.post(API, json={"text": "x"}).status_code == 403
    assert mailer.sent == [] and _messages(db) == []


def test_the_super_administrator_and_nobody_signed_in_are_refused(
    admin_client: TestClient, client: TestClient, mailer: _Mailer, db: Session
) -> None:
    assert admin_client.get(PAGE).status_code == 403
    assert admin_client.post(API, json={"text": "x"}).status_code == 403
    assert client.get(PAGE, follow_redirects=False).status_code == 303  # to the sign-in
    assert client.post(API, json={"text": "x"}).status_code in (401, 403)
    assert mailer.sent == [] and _messages(db) == []


# ---- the form ---------------------------------------------------------------------------------


def test_the_text_is_required_and_limited(
    coach_client: TestClient, mailer: _Mailer, db: Session
) -> None:
    r = _post(coach_client, subject="Тема", text="   ")
    assert r.status_code == 422
    assert "data-error-summary" in r.text and "Напишіть текст повідомлення." in r.text
    r = _post(coach_client, subject="x" * 151, text="y" * 4001)
    assert r.status_code == 422
    assert coach_client.post(API, json={"text": ""}).json()["errors"] == {
        "text": "admin_contact.error.text_required"
    }
    assert mailer.sent == [] and _messages(db) == []


def test_the_limit_of_an_hour(coach_client: TestClient, mailer: _Mailer, db: Session) -> None:
    for i in range(service.HOURLY_LIMIT):
        assert coach_client.post(API, json={"text": f"№{i}"}).status_code == 200
    r = coach_client.post(API, json={"text": "ще один"})
    assert r.status_code == 429
    page = _post(coach_client, text="і ще")
    assert page.status_code == 429 and "Забагато листів за годину" in page.text
    assert len(mailer.sent) == service.HOURLY_LIMIT == len(_messages(db))


# ---- when the mail does not work --------------------------------------------------------------


def test_a_refused_letter_is_kept_and_the_coach_is_told(
    coach_client: TestClient, mailer: _Mailer, db: Session
) -> None:
    mailer.works = False
    r = _post(coach_client, text="Не дійде")
    assert r.status_code == 303
    after = coach_client.get(PAGE).text
    assert FAILED in after and SENT not in after
    assert coach_client.post(API, json={"text": "І це"}).json() == {"status": "failed"}
    assert [(m.text, m.status) for m in _messages(db)] == [
        ("Не дійде", "failed"),
        ("І це", "failed"),
    ]


def test_no_mailer_or_no_address_keeps_it_as_failed(
    coach_client: TestClient,
    mailer: _Mailer,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "mailer_for", lambda *_a: None)
    assert coach_client.post(API, json={"text": "Пошти немає"}).json() == {"status": "failed"}
    monkeypatch.setattr(service, "mailer_for", lambda *_a: mailer)
    seed.admin.email = None
    db.commit()
    assert coach_client.post(API, json={"text": "Адреси немає"}).json() == {"status": "failed"}
    assert mailer.sent == []
    assert [m.status for m in _messages(db)] == ["failed", "failed"]


def test_a_broken_mailer_is_a_failure_not_an_error(
    coach_client: TestClient, mailer: _Mailer, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: Any) -> bool:
        raise RuntimeError("smtp down")

    monkeypatch.setattr(mailer, "send", boom)
    assert coach_client.post(API, json={"text": "Збій"}).json() == {"status": "failed"}
    assert [m.status for m in _messages(db)] == ["failed"]


# ---- the clubs, the change log and the inbox --------------------------------------------------


def test_another_clubs_coach_reaches_the_same_owner_and_sees_nothing_else(
    app: FastAPI, coach_client: TestClient, mailer: _Mailer, db: Session, seed: Seed
) -> None:
    other = Club(name="Club B", slug="club-b")
    db.add(other)
    db.flush()
    coach_b = _person(app, db, other, "coach_b", Role.COACH)
    assert coach_client.post(API, json={"text": "Секрет клубу А"}).status_code == 200
    page = coach_b.get(PAGE).text
    assert "Секрет клубу А" not in page
    assert coach_b.post(API, json={"text": "З клубу Б"}).status_code == 200
    assert [to for to, _s, _t in mailer.sent] == [OWNER_MAIL, OWNER_MAIL]
    assert "Club B" in mailer.sent[1][2]
    # The list of messages is the super-administrator's alone.
    for c in (coach_client, coach_b):
        assert c.get(INBOX).status_code == 404
    assert {m.club_id for m in _messages(db)} == {seed.club.id, other.id}


def test_only_the_super_administrator_reads_the_inbox(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, mailer: _Mailer, db: Session
) -> None:
    mailer.works = False
    coach_client.post(API, json={"subject": "Пароль", "text": "Не можу увійти з телефона"})
    page = admin_client.get(INBOX)
    assert page.status_code == 200
    assert "Не можу увійти з телефона" in page.text and "Не надіслано" in page.text


def test_an_ordinary_administrator_does_not_find_the_inbox(
    app: FastAPI, coach_client: TestClient, mailer: _Mailer, db: Session, seed: Seed
) -> None:
    coach_client.post(API, json={"text": "Для власника"})
    deputy = _person(app, db, seed.club, "deputy", Role.ADMIN)
    powered = _person(app, db, seed.club, "powered", Role.COACH, admin_rights=True)
    for c in (deputy, powered):
        r = c.get(INBOX)
        assert r.status_code == 404 and "Для власника" not in r.text


def test_only_the_super_administrator_finds_the_inbox_in_the_menu(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    link = f'href="{INBOX}"'
    home = admin_client.get("/").text
    assert link in home and "Листи від тренерів" in home
    assert "суперадмін" not in home.lower()
    deputy = _person(app, db, seed.club, "deputy", Role.ADMIN)
    powered = _person(app, db, seed.club, "powered", Role.COACH, admin_rights=True)
    athlete = _person(app, db, seed.club, "sportsman", Role.ATHLETE, ClubRole.ATHLETE)
    for c in (coach_client, deputy, powered, athlete):
        assert link not in c.get("/").text
    for c in (coach_client, deputy, powered):
        assert c.get(INBOX).status_code == 404
    # The help chapter: the one who reads the letters has it, an ordinary administrator not.
    assert "Листи від тренерів" in admin_client.get("/help/contact-admin").text
    assert deputy.get("/help/contact-admin").status_code == 404
    # The staff pages are closed to an athlete's account before any route answers.
    assert athlete.get(INBOX).status_code == 403


def test_the_text_is_not_in_the_change_log(
    coach_client: TestClient, admin_client: TestClient, mailer: _Mailer, db: Session
) -> None:
    coach_client.post(API, json={"subject": "Скарга", "text": "Особиста історія"})
    entries = db.scalars(select(AuditLog)).all()
    assert not [e for e in entries if e.entity_type == "admin_contact_message"]
    for e in entries:
        assert "Особиста історія" not in str(e.changes) + str(e.summary)
    log = admin_client.get("/admin/audit").text
    assert "Особиста історія" not in log and "Скарга" not in log


def test_the_owner_is_never_named_on_the_coachs_pages(
    coach_client: TestClient, mailer: _Mailer, db: Session, seed: Seed
) -> None:
    owner = db.get(User, seed.admin.id)
    assert owner is not None
    owner.display_name = "Власник Інсталяції"
    db.commit()
    for path in (PAGE, "/help/contact-admin"):
        html = coach_client.get(path).text
        assert OWNER_MAIL not in html and "Власник Інсталяції" not in html
        assert "суперадмін" not in html.lower()
