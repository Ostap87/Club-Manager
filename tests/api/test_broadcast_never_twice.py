"""Broadcasts, the cases found by the review: a sender without a row in the club, an answer
that never came, a parent known under another key since, a debt paid in the meantime, and
what a coach learns from a draft somebody else finished."""

from __future__ import annotations

import smtplib
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.models import AuditLog, User, UserClub
from app.modules.athletes.models import Athlete, AthleteParent
from app.modules.broadcast import engine
from app.modules.membership.models import Membership
from app.modules.notifications.channels import TelegramChannel
from app.modules.notifications.delivery import dispatch
from app.modules.notifications.models import Delivery
from tests.api.broadcast_helpers import (
    API,
    Post,
    account,
    at,
    confirm,
    deliveries,
    draft,
    job,
    later,
    notify_settings,
    person,
    preview,
    recipients,
    send,
    stored,
)
from tests.api.conftest_b import club, set_level
from tests.api.test_broadcast import _debt
from tests.api.test_notifications import FAKE_TOKEN
from tests.conftest import Seed

REFUSED = (403, {"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked"})


@pytest.mark.parametrize("row", ["none", "coach"])
@pytest.mark.parametrize("scheduled", [False, True])
def test_the_super_administrator_sends_in_a_club_without_an_own_admin_row(
    admin_client: TestClient, db: Session, seed: Seed, row: str, scheduled: bool
) -> None:
    db.execute(update(User).where(User.id == seed.admin.id).values(is_superadmin=True))
    a = person(db, seed, "Одна", email="one@example.com")
    due = later(5)
    b = send(admin_client, [a], **({"scheduled_at": at(due)} if scheduled else {}))
    # The flag alone gives the rights: the row is gone, or a lower one.
    if row == "none":
        db.execute(delete(UserClub).where(UserClub.user_id == seed.admin.id))
    else:
        db.execute(
            update(UserClub)
            .where(UserClub.user_id == seed.admin.id)
            .values(role="coach", club_role="coach")
        )
    db.commit()
    post = Post(db)
    if scheduled:
        job(db, due)
    post.run(due)
    assert post.letters() == ["one@example.com"] and stored(db, b).status == "done"


class _Silent:
    """A Telegram server that takes the message and never answers."""

    def __init__(self, error: type[httpx.TransportError]) -> None:
        self.error, self.calls = error, 0

    def channel(self) -> TelegramChannel:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            raise self.error("no answer", request=request)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        return TelegramChannel(FAKE_TOKEN, api_url="https://api.test", client=client)


def test_no_answer_from_telegram_is_not_repeated(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Без відповіді", chat="910", email="silent@example.com")
    b = send(admin_client, [a])
    post, silent = Post(db), _Silent(httpx.ReadTimeout)
    post.bot = silent  # type: ignore[assignment]
    for hours in (0, 1, 3, 30):
        post.run(later(hours))
    assert silent.calls == 1 and post.letters() == []
    assert [r.status for r in recipients(db, b)] == ["unconfirmed"]


def test_no_connection_to_telegram_is_tried_again(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """Nothing left the application, so there is nothing to double."""
    a = person(db, seed, "Без мережі", chat="911", email="offline@example.com")
    b = send(admin_client, [a])
    post, silent = Post(db), _Silent(httpx.ConnectError)
    post.bot = silent  # type: ignore[assignment]
    for hours in (0, 1, 3):
        post.run(later(hours))
    assert silent.calls == 2 and post.letters() == ["offline@example.com"]
    assert [r.status for r in recipients(db, b)] == ["sent"]


def test_a_letter_cut_off_after_it_was_handed_over_is_not_repeated(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Обрив", email="drop@example.com")
    b = send(admin_client, [a])
    post = Post(db, mail_error=TimeoutError("no answer"))
    post.run()
    post.mail_error = None
    for hours in (1, 3, 30):
        post.run(later(hours))
    assert post.letters() == []
    assert [r.status for r in recipients(db, b)] == ["unconfirmed"]


def test_a_repeat_does_not_reach_the_other_parent_twice(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The parent who got the letter opened a cabinet since; the other one's address was
    taken off the card."""
    kid = person(
        db,
        seed,
        "Дитина",
        years=10,
        parents=(("Перший", "bad@example.com"), ("Друга", "good@example.com")),
    )
    b = send(admin_client, [kid])
    db.execute(
        update(Delivery)
        .where(Delivery.recipient == "bad@example.com")
        .values(status="failed", attempts=5, last_error="refused")
    )
    db.commit()
    post = Post(db)
    post.run()
    assert post.letters() == ["good@example.com"]
    account(db, seed, "second", kid, relation="parent", email="good@example.com", letters=True)
    db.execute(
        update(AthleteParent).where(AthleteParent.email == "bad@example.com").values(email=None)
    )
    db.commit()
    _retry(admin_client, b)
    for _ in range(3):
        post.run()
    assert post.letters() == ["good@example.com"] and len(deliveries(db)) == 2


def test_a_parent_who_got_an_account_is_still_found(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    kid = person(db, seed, "Дитина", years=10)
    other = person(db, seed, "Інша", email="other@example.com")
    b = send(admin_client, [kid, other])
    assert sorted(r.status for r in recipients(db, b)) == ["no_channel", "pending"]
    account(db, seed, "mother", kid, relation="parent")
    post = Post(db)
    post.run()
    _retry(admin_client, b)
    post.run()
    assert sorted((r.channel or "", r.status) for r in recipients(db, b)) == [
        ("email", "sent"),
        ("in_app", "sent"),
    ]


def _retry(client: TestClient, broadcast_id: str) -> None:
    r = client.post(f"{API}/{broadcast_id}/retry", json={})
    assert r.status_code == 200, r.text


def _pay(db: Session, athlete_id: str) -> None:
    db.execute(update(Membership).where(Membership.athlete_id == athlete_id).values(price=0))
    db.commit()


def test_who_paid_since_is_not_reminded(admin_client: TestClient, db: Session, seed: Seed) -> None:
    repeated = person(db, seed, "Повтор", chat="920")
    waiting = person(db, seed, "Черга", email="waits@example.com")
    for a in (repeated, waiting):
        _debt(db, seed, a)
    b = draft(admin_client, [], selection={"segments": ["debtors"]})
    confirm(admin_client, b)
    post = Post(db)
    post.bot.replies = [REFUSED]
    _pay(db, waiting)  # while the letter waits in the queue
    post.run()
    assert post.letters() == []
    _pay(db, repeated)
    _retry(admin_client, b)
    for _ in range(2):
        post.run()
    assert post.chats() == ["920"]  # only the first, refused attempt
    # What became of the first try stays; nobody was sent to, so nothing is logged.
    assert sorted(r.status for r in recipients(db, b)) == ["cancelled", "failed"]
    assert db.scalar(select(AuditLog).where(AuditLog.action == "broadcast_retried")) is None


def test_a_coach_learns_nothing_from_a_draft_an_administrator_finished(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    home = club(admin_client, "Клуб тренера", [seed.coach.id])
    set_level(admin_client, seed, "athlete.core", "read")
    set_level(admin_client, seed, "broadcast", "write")
    a = person(db, seed, "Мій", email="mine@example.com", member_club=home)
    debtor = person(db, seed, "Боржник", email="debt@example.com")
    _debt(db, seed, debtor)
    b = draft(coach_client, [a])
    r = admin_client.put(
        f"{API}/{b}",
        json={"title": "Т", "text": "Т", "selection": {"segments": ["debtors"]}},
    )
    assert r.status_code == 200, r.text
    before: dict[str, Any] = coach_client.get(f"{API}/{b}").json()
    confirm(admin_client, b)
    after = coach_client.get(f"{API}/{b}").json()
    for got in (before, after, coach_client.get(API).json()["items"][0]):
        assert got["counts"] == {} and got["about_money"] is False
        assert got["selection"]["segments"] == []
    page = coach_client.get(f"/broadcasts/{b}").text
    assert "Про гроші" not in page and "Боржник" not in page
    assert "0 / 1" not in coach_client.get("/broadcasts").text
    assert admin_client.get(f"{API}/{b}").json()["counts"] == {"pending": 1}


def test_a_broken_guard_does_not_stop_the_queue(
    admin_client: TestClient, db: Session, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = person(db, seed, "Зламана", email="broken@example.com")
    send(admin_client, [a])
    db.add(
        Delivery(
            club_id=seed.club.id,
            kind="custom",
            channel="email",
            recipient="other@example.com",
            title="Інше",
            body="Інше",
            dedup_key="other-1",
        )
    )
    db.commit()

    def broken(*_a: object) -> str | None:
        raise RuntimeError("boom")

    from app.modules.notifications import delivery
    from app.modules.notifications.guard import DeliveryGuard

    guard = DeliveryGuard(engine.KINDS, broken)
    monkeypatch.setattr(delivery, "guards", lambda: dict.fromkeys(engine.KINDS, guard))
    stats = dispatch(db, notify_settings(), "dev")
    db.expire_all()
    assert stats.get("deferred") == 1
    mine = deliveries(db)[0]
    assert mine.status == "queued" and mine.next_attempt_at is not None


def test_the_saved_choice_without_telegram_is_respected(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The chat is linked in the Telegram section, the cabinet's own choice has only
    letters."""
    a = person(db, seed, "Обирає", chat="930")
    account(db, seed, "chooser", a, email="chooser@example.com", letters=True)
    assert preview(admin_client, draft(admin_client, [a]))["by_channel"] == {"email": 1}


def test_a_teenager_with_the_parents_email_is_not_the_parent(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    teen = person(db, seed, "Підліток", years=16, parents=(("Мама", "family@example.com"),))
    account(db, seed, "teen", teen, email="family@example.com")
    b = send(admin_client, [teen])
    assert sorted((r.relation, r.channel) for r in recipients(db, b)) == [
        ("parent", "email"),
        ("self", "in_app"),
    ]


def test_an_attempt_spent_in_the_application_ends(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    from app.core.db import utcnow

    a = person(db, seed, "Кабінетна")
    account(db, seed, "stuck", a)
    b = send(admin_client, [a])
    db.execute(
        update(Delivery).values(
            status="sending", attempts=5, updated_at=utcnow() - timedelta(hours=2)
        )
    )
    db.commit()
    post = Post(db)
    post.run()
    assert stored(db, b).status == "done"


@pytest.mark.parametrize("years", [16, 30])
def test_one_letter_goes_to_an_address(
    admin_client: TestClient, db: Session, seed: Seed, years: int
) -> None:
    """An account with letters on and a parent's contact with the same e-mail: the
    teenager on the family's address, or an adult who trains and is a parent."""
    address = "family@example.com"
    kid = person(db, seed, "Дитина", years=9, parents=(("Мама", address),))
    parents = (("Мама", address),) if years == 16 else ()
    own = person(db, seed, "Спортсмен", years=years, parents=parents)
    account(db, seed, "own", own, email=address, letters=True)
    b = send(admin_client, [own, kid])
    post = Post(db)
    post.run()
    assert post.letters() == [address]
    found = sorted((r.relation, r.channel, r.status) for r in recipients(db, b))
    if years == 16:
        assert found == [("parent", "email", "sent"), ("self", "in_app", "sent")]
    else:
        assert found == [("parent", "email", "sent")]


def test_a_parent_of_two_debtors_is_told_about_the_one_who_still_owes(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    kids = [
        person(db, seed, last, years=9, parents=(("Мама", "two@example.com"),))
        for last in ("Перша", "Друга")
    ]
    for kid, first in zip(kids, ("Оля", "Іра"), strict=True):
        db.execute(update(Athlete).where(Athlete.id == kid).values(first_name=first))
        _debt(db, seed, kid)
    # The parent is known by the card of the first child by name.
    by_name = sorted(kids, key=lambda i: db.get_one(Athlete, i).sort_name)
    b = draft(admin_client, [], selection={"segments": ["debtors"]}, text="Борг: {ім'я}")
    confirm(admin_client, b)
    paid, owes = by_name
    names = {i: db.get_one(Athlete, i).first_name for i in kids}
    _pay(db, paid)
    post = Post(db)
    post.run()
    assert post.letters() == ["two@example.com"]
    text = deliveries(db)[0].body
    assert names[owes] in text and names[paid] not in text
    assert [(r.athlete_ids, r.status) for r in recipients(db, b)] == [([owes], "sent")]


def test_a_refused_parent_with_a_new_account_is_found_by_the_address(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    kid = person(
        db,
        seed,
        "Дитина",
        years=9,
        parents=(("Одна", "one@example.com"), ("Два", "two@example.com")),
    )
    b = send(admin_client, [kid])
    db.execute(
        update(Delivery)
        .where(Delivery.recipient == "one@example.com")
        .values(status="failed", attempts=5, last_error="refused")
    )
    db.commit()
    post = Post(db)
    post.run()
    account(db, seed, "one", kid, relation="parent", email="one@example.com")
    _retry(admin_client, b)
    post.run()
    assert sorted((r.channel, r.status) for r in recipients(db, b)) == [
        ("email", "sent"),
        ("in_app", "sent"),
    ]
    assert post.letters() == ["two@example.com"]


def test_an_address_the_mail_server_does_not_take_is_a_definite_refusal(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    a = person(db, seed, "Адреса", email="strange@example.com")
    b = send(admin_client, [a])
    Post(db, mail_error=smtplib.SMTPNotSupportedError("no SMTPUTF8")).run()
    assert [r.status for r in recipients(db, b)] == ["failed"]


def test_a_fallback_does_not_repeat_a_letter_to_the_same_address(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The teenager's account has the family's e-mail, which is only on the card of the
    younger one; Telegram refuses the teenager."""
    address = "family@example.com"
    kid = person(db, seed, "Менша", years=9, parents=(("Мама", address),))
    teen = person(db, seed, "Старший", years=16)
    account(db, seed, "teen", teen, email=address, chat="940", letters=True)
    b = send(admin_client, [kid, teen], audience="athletes")
    post = Post(db)
    post.bot.replies = [REFUSED]
    for _ in range(3):
        post.run()
    assert post.chats() == ["940"] and post.letters() == [address]
    assert sorted((r.relation, r.channel, r.status) for r in recipients(db, b)) == [
        ("parent", "email", "sent"),
        ("self", "in_app", "sent"),
    ]


def test_a_parent_who_opened_a_cabinet_before_the_fallback_is_told_there(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    kid = person(db, seed, "Дитина", years=9, parents=(("Мама", "new@example.com"),))
    b = send(admin_client, [kid])
    db.execute(update(Delivery).values(status="failed", attempts=5, last_error="refused"))
    db.commit()
    account(db, seed, "mother", kid, relation="parent", email="new@example.com")
    post = Post(db)
    for _ in range(3):
        post.run()
    assert [(r.channel, r.status) for r in recipients(db, b)] == [("in_app", "sent")]
