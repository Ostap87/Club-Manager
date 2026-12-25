"""Letters stopped coming: the owner is told by the program itself, of the mailboxes the
owner may open, once for all of them and without an address."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import utcnow
from app.modules.mail.fake import FakeServer
from app.modules.mail.models import Mailbox
from tests.api.test_mail_sync import connect, env, jobs, server  # noqa: F401
from tests.api.test_storage_monitor import disk  # noqa: F401
from tests.api.test_troubles import NOW, STEP, _outside, _tell, _titles, _told, healthy, troubles  # noqa: F401

TITLE = "Отримання пошти: Нові листи не надходять у програму"


@pytest.fixture
def box(
    admin_client: TestClient,
    db: Session,
    server: FakeServer,  # noqa: F811
    jobs: list[Callable[[], None]],  # noqa: F811
) -> str:
    return str(connect(admin_client)["id"])


def _set(db: Session, box: str, **values: object) -> None:
    db.expire_all()
    row = db.get(Mailbox, box)
    assert row is not None
    for key, value in values.items():
        setattr(row, key, value)
    db.commit()


def test_told_when_it_begins_and_when_it_is_over(db: Session, box: str) -> None:
    _set(db, box, status="ok", last_sync_at=utcnow())
    assert _tell(db) == 0
    _set(db, box, status="auth", last_error="auth")
    assert troubles.tell(db, NOW + STEP) == 0
    assert troubles.tell(db, NOW + 2 * STEP) == 1
    assert _titles(db) == [TITLE]
    (said,) = _told(db)
    assert said.link == "/mail"
    assert "club@example.org" not in said.title + said.body and "Клуб" not in said.title
    _set(db, box, status="ok", last_error=None)
    troubles.tell(db, NOW + 3 * STEP)
    assert troubles.tell(db, NOW + 8 * STEP) == 1
    assert _titles(db)[1] == "Проблеми більше немає: Отримання пошти"


def test_a_short_break_of_the_connection_is_not_told(db: Session, box: str) -> None:
    _set(db, box, status="error", last_error="network", attempts=2)
    assert _tell(db) == 0
    _set(db, box, attempts=4)
    assert _tell(db, NOW + 3 * STEP) == 1


def test_receiving_that_is_off_is_no_trouble(db: Session, box: str) -> None:
    _set(db, box, status="auth", last_error="auth", sync_enabled=False)
    assert _tell(db) == 0


def test_a_mailbox_of_somebody_else_stays_private(
    coach_client: TestClient,
    db: Session,
    seed,  # type: ignore[no-untyped-def]
    box: str,
) -> None:
    _set(db, box, status="auth", last_error="auth", owner_user_id=seed.coach.id)
    assert _tell(db) == 0


def test_two_mailboxes_one_notice(admin_client: TestClient, db: Session, box: str) -> None:
    other = str(connect(admin_client, address="second@example.org")["id"])
    for one in (box, other):
        _set(db, one, status="auth", last_error="auth")
    assert _tell(db) == 1
    assert _outside(db) == []
