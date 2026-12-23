"""Every route of the application against the people who must not get everywhere.

Each route is asked by five people, with an empty body when it changes something, and the
answers are compared with ``tests/support/rights.txt``, a list that a person has read. So a
new route, or one that suddenly answers somebody else, fails here until its line is
reviewed. The rules under the list hold whatever the list says.

After a change that is meant::

    SCM_RIGHTS_UPDATE=1 pytest -o addopts= tests/api/test_rights_matrix.py
    git diff tests/support/rights.txt      # read every changed line

What a line says about each person:

* ``login`` sent to sign in; ``no`` refused; ``none`` "not found" (hidden, or not there);
* ``yes``   the route answered: a page, or a complaint about the empty form.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.models import Club, ClubRole, PermissionGrant, Role, UserClub
from app.core.rbac.permissions import Level, resources
from tests.api.conftest_b import athlete, club
from tests.api.test_portal import OPEN_TO_ATHLETES, PUBLIC, _athlete, _born, _invite, _join, _paths
from tests.conftest import Seed, add_user, club_day, page_csrf, web_login

LISTED = Path(__file__).resolve().parents[1] / "support" / "rights.txt"
UPDATE = "SCM_RIGHTS_UPDATE"
PASSWORD = "Rights-Matrix-2026!"
WHO = ("nobody", "cabinet", "assistant", "other_club", "reader")
READING, WRITING = {"GET"}, {"POST", "PUT", "PATCH", "DELETE"}

# They end the session the other questions are asked with.
SIGN_OUT = {"/logout", "/api/v1/auth/logout"}

# What a person who only reads may still send: their own account, their own view of the
# application, a message to the administrator. Nothing here changes the club's records.
OWN_THINGS = re.compile(
    r"/(login|setup|password)(/|$)|/api/v1/(auth|account)/|/account/|/api/v1/invitations/accept$"
    r"|/invite/|/trial/|/api/v1/trials/public/"
)


def _verdict(status: int, location: str) -> str:
    if status == 401 or (status == 303 and location.startswith("/login")):
        return "login"
    return {403: "no", 404: "none"}.get(status, "yes")


class People:
    """Five browsers, and one object of each common kind that belongs to the first club."""

    def __init__(self, app: FastAPI, admin: TestClient, db: Session, seed: Seed) -> None:
        self.app = app
        # The readers' own training place, so that a refusal is about the right and not
        # about somebody else's athletes.
        reader = add_user(db, seed.club, "reader", PASSWORD, Role.COACH)
        assistant = add_user(db, seed.club, "assistant", PASSWORD, Role.COACH)
        membership = db.get(UserClub, (assistant.id, seed.club.id))
        assert membership is not None
        membership.club_role, membership.inherit_defaults = ClubRole.ASSISTANT.value, True
        elsewhere = Club(name="Other Club", slug="other-club")
        db.add(elsewhere)
        db.flush()
        stranger = add_user(db, elsewhere, "stranger", PASSWORD, Role.COACH)
        for res in resources.all():
            if res.admin_only:
                continue
            for user, where, level in (
                (reader, seed.club, Level.READ),
                (stranger, elsewhere, Level.WRITE),  # everything a coach can have, there
            ):
                db.add(
                    PermissionGrant(
                        club_id=where.id,
                        user_id=user.id,
                        resource=res.key,
                        level=res.clamp(level).value,
                    )
                )
        db.commit()

        place = club(admin, "Зал", [reader.id, assistant.id])
        known = athlete(admin, "Відомий", place)
        child = _athlete(admin, "Кабінетний", _born(20))
        today = club_day().isoformat()

        def made(url: str, body: dict[str, object]) -> str:
            r = admin.post(f"/api/v1/{url}", json=body)
            assert r.status_code == 201, f"{url}: {r.text}"
            return str(r.json()["id"])

        self.ids = {
            "athlete_id": known,
            "club_id": place,
            "user_id": seed.coach.id,
            "group_id": made(
                "groups",
                {"name": "Група", "member_club_id": place, "coach_user_id": reader.id},
            ),
            "team_id": made("teams", {"name": "Збірна"}),
            "tournament_id": made("tournaments", {"name": "Кубок", "starts_on": today}),
            "tag_id": made("tags", {"name": "Мітка"}),
            "day": today,
        }
        self.browsers = {
            "nobody": self._browser(),
            "cabinet": _join(app, _invite(admin, child, "self")["url"], "cabinet"),
            "assistant": self._browser("assistant"),
            "other_club": self._browser("stranger"),
            "reader": self._browser("reader"),
        }

    def _browser(self, username: str = "") -> TestClient:
        c = TestClient(self.app)
        if username:
            web_login(c, username, PASSWORD)
        else:
            # A valid form token, so that the answer is about the person, not the token.
            c.headers["X-CSRF-Token"] = page_csrf(c)
        return c

    def address(self, pattern: str) -> tuple[str, bool]:
        """The address to ask, and whether every object in it exists in the first club."""
        names = [n.partition(":")[0] for n in re.findall(r"\{([^}]+)\}", pattern)]
        for name in names:
            pattern = re.sub(rf"\{{{name}[^}}]*\}}", self.ids.get(name, "x"), pattern, count=1)
        return pattern, bool(names) and all(n in self.ids for n in names)

    def ask(self, who: str, method: str, path: str) -> str:
        c = self.browsers[who]
        r = c.request(method, path, follow_redirects=False)
        assert r.status_code < 500, f"{who}: {method} {path}: {r.status_code}"
        return _verdict(r.status_code, r.headers.get("location", ""))

    def close(self) -> None:
        for c in self.browsers.values():
            c.close()


@pytest.fixture
def people(app: FastAPI, admin_client: TestClient, db: Session, seed: Seed) -> Iterator[People]:
    found = People(app, admin_client, db, seed)
    yield found
    found.close()


def _listed() -> dict[str, str]:
    if not LISTED.is_file():
        return {}
    lines = LISTED.read_text(encoding="utf-8").splitlines()
    rows = [line.split() for line in lines if line and not line.startswith("#")]
    return {f"{method} {path}": " ".join(rest) for method, path, *rest in rows}


def _save(answers: dict[str, str]) -> None:
    head = (
        "# Who gets an answer from each route; read by tests/api/test_rights_matrix.py, which",
        "# also says how to renew the list. Read every line you change.",
        "# " + " ".join(["method", "route", *WHO]),
    )
    body = (f"{route} {row}" for route, row in sorted(answers.items(), key=_order))
    LISTED.write_text("\n".join([*head, *body]) + "\n", encoding="utf-8", newline="\n")


def _order(item: tuple[str, str]) -> tuple[str, str]:
    method, _, path = item[0].partition(" ")
    return path, method


def _check(app: FastAPI, people: People, methods: set[str]) -> None:
    answers: dict[str, str] = {}
    broken: list[str] = []
    for who in WHO:
        for method, pattern in _paths(app, methods):
            if pattern in SIGN_OUT or "/sample" in pattern:  # the module of the tests
                continue
            path, ours = people.address(pattern)
            said = people.ask(who, method, path)
            route = f"{method} {pattern}"
            answers[route] = f"{answers.get(route, '')} {said}".strip()
            if said != "yes" or PUBLIC.match(pattern):
                continue
            if (
                who == "nobody"
                or (who == "cabinet" and not OPEN_TO_ATHLETES.match(pattern))
                or (
                    who == "other_club" and ours and set(re.findall(r"\{(\w+)", pattern)) != {"day"}
                )
                or (who == "reader" and method != "GET" and not OWN_THINGS.match(pattern))
            ):
                broken.append(f"{who}: {route}")
        if who != "nobody":  # nobody was signed out on the way: the answers are theirs
            assert people.browsers[who].get("/api/v1/auth/me").status_code == 200, who

    listed = _listed()
    if os.environ.get(UPDATE):
        others = {k: v for k, v in listed.items() if k.partition(" ")[0] not in methods}
        _save(others | answers)
        listed = _listed()
    assert not broken, "answered to a person who must be refused:\n" + "\n".join(broken)
    mine = {k: v for k, v in listed.items() if k.partition(" ")[0] in methods}
    wrong = [
        f"{route}: {answers.get(route, 'no such route')} (listed: {mine.get(route, 'nothing')})"
        for route in sorted(answers.keys() | mine.keys())
        if answers.get(route) != mine.get(route)
    ]
    order = " ".join(WHO)
    assert not wrong, f"review tests/support/rights.txt ({order}):\n" + "\n".join(wrong)


def test_pages_and_reading(app: FastAPI, people: People) -> None:
    _check(app, people, READING)


def test_changes_with_an_empty_body(app: FastAPI, people: People) -> None:
    _check(app, people, WRITING)
