"""Coaches write to the administrator from the program (owner's decision of 19.12.2026):
only coach-tier people write, the message is stored for the super-administrator, whose
name and address the pages never show. Nothing is mailed (decision of 20.12.2026): the
super-administrator reads the messages in the program and gets an in-app notice."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import mailer as core_mailer
from app.core.events.bus import bus
from app.core.models import AuditLog, Club, ClubRole, Role, User, UserClub
from app.modules.admin_contact import service
from app.modules.admin_contact.events import AdminContactReceived
from app.modules.admin_contact.models import AdminContactMessage
from app.modules.notifications import outgoing
from app.modules.notifications.admin_contact_notice import KIND, on_admin_contact
from app.modules.notifications.models import Delivery, Notification, NotificationPref
from tests.api.conftest_b import disable_module, menu_with_tabs
from tests.conftest import Seed, add_user, clock_was_ahead, page_csrf, web_login

PASSWORD = "Long-Enough-Pass-2026"
OWNER_MAIL = "owner-of-install@example.org"
PAGE = "/contact-admin"
API = "/api/v1/contact-admin"
INBOX = "/contact-admin/inbox"
SENT = "Повідомлення адміністратору надіслано."


@pytest.fixture
def mail_calls(monkeypatch: pytest.MonkeyPatch, db: Session, seed: Seed) -> list[Any]:
    """Every attempt to find a mailer or to send a letter, from anywhere."""
    calls: list[Any] = []

    def spy(*args: Any, **kwargs: Any) -> None:
        calls.append(args)

    monkeypatch.setattr(core_mailer, "mailer_for", spy)
    monkeypatch.setattr(outgoing, "send_mail", spy)
    seed.admin.email = OWNER_MAIL  # the super-administrator of the tests
    db.commit()
    return calls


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


def _notices(db: Session, user_id: str | None = None) -> list[Notification]:
    db.expire_all()
    stmt = select(Notification).where(Notification.kind == KIND)
    if user_id is not None:
        stmt = stmt.where(Notification.user_id == user_id)
    return list(db.scalars(stmt))


def _user_id(db: Session, username: str) -> str:
    return db.scalars(select(User.id).where(User.username == username)).one()


# ---- who writes -----------------------------------------------------------------------------


def test_a_coach_sends_it_is_stored_and_nothing_is_mailed(
    coach_client: TestClient, mail_calls: list[Any], db: Session, seed: Seed
) -> None:
    page = coach_client.get(PAGE)
    assert page.status_code == 200
    assert OWNER_MAIL not in page.text and "електронною поштою" not in page.text
    r = _post(coach_client, subject="Доступ до звітів", text="Прошу відкрити звіти.")
    assert r.status_code == 303 and r.headers["location"] == PAGE
    after = coach_client.get(PAGE).text
    assert SENT in after and OWNER_MAIL not in after
    assert mail_calls == []
    (m,) = _messages(db)
    assert (m.status, m.author_user_id, m.club_id) == ("sent", seed.coach.id, seed.club.id)
    assert (m.subject, m.text) == ("Доступ до звітів", "Прошу відкрити звіти.")


def test_the_super_administrator_alone_is_told_in_the_app(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    mail_calls: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    deputy = _person(app, db, seed.club, "deputy", Role.ADMIN)
    assert deputy.get("/").status_code == 200
    r = coach_client.post(API, json={"subject": "Звіти", "text": "Прошу відкрити звіти."})
    assert r.status_code == 200 and r.json() == {"status": "sent"}
    (notice,) = _notices(db)
    assert notice.user_id == seed.admin.id and notice.club_id == seed.club.id
    assert notice.title == "Нове повідомлення від тренера"
    assert seed.coach.display_name in notice.body and "Test Club" in notice.body
    assert "Звіти" in notice.body
    (m,) = _messages(db)
    assert notice.link == f"{INBOX}#m-{m.id}"
    assert f'id="m-{m.id}"' in admin_client.get(INBOX).text
    # Never through the club's delivery log, which the club's administrators read.
    assert db.scalars(select(Delivery).where(Delivery.kind == KIND)).all() == []
    assert _notices(db, _user_id(db, "deputy")) == [] and _notices(db, seed.coach.id) == []
    assert mail_calls == []


def test_the_notice_in_the_clubs_of_the_super_administrator(
    app: FastAPI, client: TestClient, mail_calls: list[Any], db: Session, seed: Seed
) -> None:
    # ``client`` starts the application, which subscribes the notice to the event.
    other = Club(name="Club B", slug="club-b")
    db.add(other)
    db.flush()
    coach_b = _person(app, db, other, "coach_b", Role.COACH)
    assert coach_b.post(API, json={"text": "З клубу Б"}).status_code == 200
    # The coach's club and the club the super-administrator is a member of.
    assert {n.club_id for n in _notices(db, seed.admin.id)} == {other.id, seed.club.id}
    assert all("Club B" in n.body for n in _notices(db))


def test_the_event_handled_twice_tells_once(
    coach_client: TestClient, mail_calls: list[Any], db: Session, seed: Seed
) -> None:
    assert coach_client.post(API, json={"text": "Один раз"}).status_code == 200
    (m,) = _messages(db)
    evt = AdminContactReceived(club_id=seed.club.id, actor_id=seed.coach.id, message_id=m.id)
    # A second start of the application subscribes again: the same event, again.
    assert on_admin_contact(db, evt) == 0
    bus.dispatch(evt)
    assert len(_notices(db, seed.admin.id)) == 1


def test_an_inactive_super_administrator_is_not_told(
    coach_client: TestClient, mail_calls: list[Any], db: Session, seed: Seed
) -> None:
    seed.admin.is_active = False
    db.commit()
    assert coach_client.post(API, json={"text": "Нікому"}).status_code == 200
    assert _notices(db) == []
    assert [m.text for m in _messages(db)] == ["Нікому"]


def test_an_old_failed_row_still_shows_in_the_inbox(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    old = AdminContactMessage(
        club_id=seed.club.id,
        author_user_id=seed.coach.id,
        author_name="Тренер",
        subject="Старе",
        text="Не дійшло поштою колись",
        status="failed",
    )
    db.add(old)
    db.commit()
    page = admin_client.get(INBOX)
    assert page.status_code == 200
    row = page.text.split(f'<tr id="m-{old.id}">', 1)[1].split("</tr>", 1)[0]
    assert "Старе" in row and "Не дійшло поштою колись" in row and "Test Club" in row
    assert "failed" not in row and "Не надіслано" not in row


def test_without_notifications_the_message_is_still_kept(
    admin_client: TestClient,
    coach_client: TestClient,
    mail_calls: list[Any],
    db: Session,
    seed: Seed,
) -> None:
    db.add(NotificationPref(user_id=seed.admin.id, club_id=seed.club.id, channels=["email"]))
    db.commit()
    assert coach_client.post(API, json={"text": "Без дзвіночка"}).status_code == 200
    assert _notices(db) == []  # in-app switched off by the super-administrator
    db.execute(NotificationPref.__table__.delete())
    db.commit()
    disable_module(admin_client, "notifications")
    assert coach_client.post(API, json={"text": "Модуль вимкнено"}).status_code == 200
    assert _notices(db) == []
    assert [(m.text, m.status) for m in _messages(db)] == [
        ("Без дзвіночка", "sent"),
        ("Модуль вимкнено", "sent"),
    ]
    page = admin_client.get(INBOX).text
    assert "Без дзвіночка" in page and "Модуль вимкнено" in page
    assert mail_calls == []


def test_the_coach_is_offered_the_page_in_the_menu(
    app: FastAPI, coach_client: TestClient, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    assert f'href="{PAGE}"' in menu_with_tabs(coach_client)
    assert f'href="{PAGE}"' not in menu_with_tabs(admin_client)
    deputy = _person(app, db, seed.club, "deputy", Role.ADMIN)
    assert f'href="{PAGE}"' not in menu_with_tabs(deputy)
    powered = _person(app, db, seed.club, "powered", Role.COACH, admin_rights=True)
    assert f'href="{PAGE}"' in menu_with_tabs(powered)


def test_an_assistant_and_a_coach_with_the_admin_powers_send_too(
    app: FastAPI, client: TestClient, mail_calls: list[Any], db: Session, seed: Seed
) -> None:
    helper = _person(app, db, seed.club, "helper", Role.COACH, ClubRole.ASSISTANT)
    powered = _person(app, db, seed.club, "powered", Role.COACH, admin_rights=True)
    assert _post(helper, text="Від помічника").status_code == 303
    r = powered.post(API, json={"text": "Від тренера з повноваженнями"})
    assert r.status_code == 200 and r.json() == {"status": "sent"}
    assert OWNER_MAIL not in r.text
    assert [m.status for m in _messages(db)] == ["sent", "sent"]
    assert len(_notices(db, seed.admin.id)) == 2
    # The coach with the administrator's powers is not told of messages, his own or not.
    assert _notices(db, _user_id(db, "powered")) == []
    assert mail_calls == []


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
    mail_calls: list[Any],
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
    assert _messages(db) == [] and _notices(db) == []


def test_the_super_administrator_and_nobody_signed_in_are_refused(
    admin_client: TestClient, client: TestClient, mail_calls: list[Any], db: Session
) -> None:
    assert admin_client.get(PAGE).status_code == 403
    assert admin_client.post(API, json={"text": "x"}).status_code == 403
    assert client.get(PAGE, follow_redirects=False).status_code == 303  # to the sign-in
    assert client.post(API, json={"text": "x"}).status_code in (401, 403)
    assert _messages(db) == []


# ---- the form ---------------------------------------------------------------------------------


def test_the_text_is_required_and_limited(
    coach_client: TestClient, mail_calls: list[Any], db: Session
) -> None:
    r = _post(coach_client, subject="Тема", text="   ")
    assert r.status_code == 422
    assert "data-error-summary" in r.text and "Напишіть текст повідомлення." in r.text
    r = _post(coach_client, subject="x" * 151, text="y" * 4001)
    assert r.status_code == 422
    assert coach_client.post(API, json={"text": ""}).json()["errors"] == {
        "text": "admin_contact.error.text_required"
    }
    assert _messages(db) == [] and _notices(db) == []


def test_the_limit_of_an_hour(
    coach_client: TestClient, mail_calls: list[Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    for i in range(service.HOURLY_LIMIT):
        assert coach_client.post(API, json={"text": f"№{i}"}).status_code == 200
    r = coach_client.post(API, json={"text": "ще один"})
    assert r.status_code == 429
    page = _post(coach_client, text="і ще")
    assert page.status_code == 429 and "Забагато повідомлень за годину" in page.text
    assert service.HOURLY_LIMIT == len(_messages(db)) == len(_notices(db))
    clock_was_ahead(monkeypatch, service)
    assert coach_client.post(API, json={"text": "годинник виправлено"}).status_code == 200


# ---- the clubs, the change log and the inbox --------------------------------------------------


def test_another_clubs_coach_reaches_the_same_owner_and_sees_nothing_else(
    app: FastAPI, coach_client: TestClient, mail_calls: list[Any], db: Session, seed: Seed
) -> None:
    other = Club(name="Club B", slug="club-b")
    db.add(other)
    db.flush()
    coach_b = _person(app, db, other, "coach_b", Role.COACH)
    assert coach_client.post(API, json={"text": "Секрет клубу А"}).status_code == 200
    page = coach_b.get(PAGE).text
    assert "Секрет клубу А" not in page
    assert coach_b.post(API, json={"text": "З клубу Б"}).status_code == 200
    # The list of messages is the super-administrator's alone.
    for c in (coach_client, coach_b):
        assert c.get(INBOX).status_code == 404
    assert {m.club_id for m in _messages(db)} == {seed.club.id, other.id}
    assert {n.user_id for n in _notices(db)} == {seed.admin.id}


def test_only_the_super_administrator_reads_the_inbox(
    app: FastAPI,
    admin_client: TestClient,
    coach_client: TestClient,
    mail_calls: list[Any],
    db: Session,
) -> None:
    coach_client.post(API, json={"subject": "Пароль", "text": "Не можу увійти з телефона"})
    page = admin_client.get(INBOX)
    assert page.status_code == 200
    assert "Не можу увійти з телефона" in page.text
    assert "Не надіслано" not in page.text and "поштою" not in page.text
    # The notice is under his bell.
    bell = admin_client.get("/notifications").text
    assert "Нове повідомлення від тренера" in bell
    (notice,) = _notices(db)
    token = page_csrf(admin_client, "/notifications")
    opened = admin_client.post(
        f"/notifications/{notice.id}/read", data={"csrf_token": token}, follow_redirects=False
    )
    assert opened.headers["location"].startswith(f"{INBOX}#m-")


def test_an_ordinary_administrator_does_not_find_the_inbox_nor_the_notice(
    app: FastAPI, coach_client: TestClient, mail_calls: list[Any], db: Session, seed: Seed
) -> None:
    deputy = _person(app, db, seed.club, "deputy", Role.ADMIN)
    powered = _person(app, db, seed.club, "powered", Role.COACH, admin_rights=True)
    coach_client.post(API, json={"text": "Для власника"})
    for c in (deputy, powered):
        r = c.get(INBOX)
        assert r.status_code == 404 and "Для власника" not in r.text
        page = c.get("/notifications").text
        assert "Нове повідомлення від тренера" not in page
    log = deputy.get("/admin/notifications").text
    assert "Нове повідомлення від тренера" not in log and "Повідомлення від тренера" not in log
    assert db.scalars(select(Delivery).where(Delivery.kind == KIND)).all() == []


def test_only_the_super_administrator_finds_the_inbox_in_the_menu(
    app: FastAPI, admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    link = f'href="{INBOX}"'
    home = menu_with_tabs(admin_client)
    assert link in home and "Повідомлення від тренерів" in home
    assert "суперадмін" not in home.lower()
    deputy = _person(app, db, seed.club, "deputy", Role.ADMIN)
    powered = _person(app, db, seed.club, "powered", Role.COACH, admin_rights=True)
    athlete = _person(app, db, seed.club, "sportsman", Role.ATHLETE, ClubRole.ATHLETE)
    for c in (coach_client, deputy, powered, athlete):
        assert link not in menu_with_tabs(c)
    for c in (coach_client, deputy, powered):
        assert c.get(INBOX).status_code == 404
    # The help chapter: the one who reads the messages has it, an ordinary administrator not.
    assert "Повідомлення від тренерів" in admin_client.get("/help/contact-admin").text
    assert deputy.get("/help/contact-admin").status_code == 404
    # The staff pages are closed to an athlete's account before any route answers.
    assert athlete.get(INBOX).status_code == 403


def test_the_text_is_not_in_the_change_log(
    coach_client: TestClient, admin_client: TestClient, mail_calls: list[Any], db: Session
) -> None:
    coach_client.post(API, json={"subject": "Скарга", "text": "Особиста історія"})
    entries = db.scalars(select(AuditLog)).all()
    assert not [e for e in entries if e.entity_type == "admin_contact_message"]
    for e in entries:
        assert "Особиста історія" not in str(e.changes) + str(e.summary)
    log = admin_client.get("/admin/audit").text
    assert "Особиста історія" not in log and "Скарга" not in log


def test_the_owner_is_never_named_on_the_coachs_pages(
    coach_client: TestClient, mail_calls: list[Any], db: Session, seed: Seed
) -> None:
    owner = db.get(User, seed.admin.id)
    assert owner is not None
    owner.display_name = "Власник Інсталяції"
    db.commit()
    for path in (PAGE, "/help/contact-admin"):
        html = coach_client.get(path).text
        assert OWNER_MAIL not in html and "Власник Інсталяції" not in html
        assert "суперадмін" not in html.lower()
