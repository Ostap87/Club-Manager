"""The filter bar of the administration's lists: the accounts, the change requests, the
trash and the deliveries of notices."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.db import get_db, utcnow
from app.core.models import Club, Role, User, UserClub
from tests.api.test_admin_rights import _signed_in, _staff
from tests.conftest import Seed

ACCOUNTS = "/admin/users"


@contextmanager
def queries() -> Iterator[list[str]]:
    """The statements sent to the database meanwhile."""
    seen: list[str] = []

    def watch(_conn: object, _cursor: object, statement: str, *_rest: object) -> None:
        seen.append(statement)

    engine = get_db().engine
    event.listen(engine, "before_cursor_execute", watch)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", watch)


def _people(db: Session, club: Club, names: list[str], role: str = "athlete") -> list[User]:
    """Accounts of people who have signed in once."""
    made = [
        User(username=f"{role}{n:02}", display_name=name, password_hash="x", last_login_at=utcnow())
        for n, name in enumerate(names)
    ]
    db.add_all(made)
    db.flush()
    db.add_all(UserClub(user_id=u.id, club_id=club.id, role=role) for u in made)
    db.commit()
    return made


def _cards(html: str) -> list[str]:
    return re.findall(r'data-user-card="([^"]+)"', html)


def test_accounts_by_name_login_and_page(admin_client: TestClient, db: Session, seed: Seed) -> None:
    _people(db, seed.club, ["Ґалаґан Мар’яна", *(f"Кабінетна {n:02}" for n in range(24))])
    first = admin_client.get(f"{ACCOUNTS}?kind=cabinet").text
    assert len(_cards(first)) == 20 and "Знайдено: 25" in first
    # The Ukrainian order: «Ґ» stands before «К»; the filter stays on the next page.
    assert _cards(first)[0] == "athlete00" and "kind=cabinet&amp;page=2" in first
    assert len(_cards(admin_client.get(f"{ACCOUNTS}?kind=cabinet&page=2").text)) == 5
    for q in ("галаган мар'яна", "мар`ян", "ATHLETE00"):
        assert _cards(admin_client.get(ACCOUNTS, params={"q": q}).text) == ["athlete00"], q
    assert _cards(admin_client.get(f"{ACCOUNTS}?kind=staff").text) == ["admin", "coach"]
    nobody = admin_client.get(f"{ACCOUNTS}?q=немає").text
    assert "За цими умовами нікого не знайдено." in nobody and "data-filter-reset" in nobody


def test_accounts_by_state_role_and_sign_in(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    off, gone, new = _people(db, seed.club, ["Вимкнена", "Видалена", "Нова"], "coach")
    off.is_active = False
    gone.is_active, gone.deleted_at = False, utcnow()
    new.last_login_at = None
    db.commit()
    page = admin_client.get(ACCOUNTS).text
    assert 'name="state"' in page and 'name="signed"' in page and 'name="kind"' not in page
    assert _cards(admin_client.get(f"{ACCOUNTS}?state=off").text) == ["coach00"]
    found = admin_client.get(f"{ACCOUNTS}?state=off&deleted=true").text
    assert _cards(found) == ["coach00"] and 'name="deleted" value="true"' in found
    assert "coach01" in _cards(admin_client.get(f"{ACCOUNTS}?deleted=true&q=видалена").text)
    assert "coach02" in _cards(admin_client.get(f"{ACCOUNTS}?signed=never").text)
    assert "coach00" not in _cards(admin_client.get(f"{ACCOUNTS}?signed=never").text)
    assert _cards(admin_client.get(f"{ACCOUNTS}?role=admin").text) == ["admin"]


def test_invitations_answer_the_filters(admin_client: TestClient, seed: Seed) -> None:
    for name, role in (("Мар'ян", "coach"), ("Олена", "reception")):
        body = {"display_name": name, "role": role}
        assert admin_client.post("/api/v1/admin/invitations", json=body).status_code == 201
    every = admin_client.get(ACCOUNTS).text
    assert every.count('data-invitation="pending"') == 2
    page = admin_client.get(f"{ACCOUNTS}?invite=pending&role=reception").text
    assert not _cards(page) and page.count("data-invitation=") == 1 and "Знайдено: 1" in page
    assert "data-invitation=" not in admin_client.get(f"{ACCOUNTS}?invite=expired").text
    assert admin_client.get(f"{ACCOUNTS}?q=мар’ян").text.count("data-invitation=") == 1
    assert "data-invitation=" not in admin_client.get(f"{ACCOUNTS}?state=active&q=олена").text


def test_filters_do_not_name_the_hidden_accounts(
    app: FastAPI, admin_client: TestClient, db: Session, seed: Seed
) -> None:
    """The super-administrator and the people of another club are not found, counted or
    offered as a choice."""
    other = Club(name="Інший", slug="other")
    db.add(other)
    db.commit()
    _people(db, other, ["Чужа Людина"])
    seed.admin.last_login_at = None
    _staff(admin_client, db, "deputy", "admin")
    deputy = _signed_in(app, "deputy")
    seed.coach.last_login_at = utcnow()
    db.commit()
    page = deputy.get(ACCOUNTS).text
    assert "Знайдено: 2" in page and "Чужа" not in page
    assert 'name="signed"' not in page and 'name="kind"' not in page
    for query in ("q=admin", "q=чужа", "signed=never", "kind=cabinet", "state=off"):
        page = deputy.get(f"{ACCOUNTS}?{query}").text
        assert not _cards(page) and "Знайдено: 0" in page, query


def test_accounts_ask_the_database_the_same_for_many(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    _people(db, seed.club, ["Перша", "Друга"])
    admin_client.get(ACCOUNTS)
    with queries() as few:
        admin_client.get(ACCOUNTS)
    _people(db, seed.club, [f"Людина {n}" for n in range(60)], Role.COACH.value)
    with queries() as many:
        assert len(_cards(admin_client.get(ACCOUNTS).text)) == 20
    assert len(many) <= len(few) + 1
