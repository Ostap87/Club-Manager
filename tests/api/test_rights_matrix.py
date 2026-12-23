"""Every route of the application against the people who must not get everywhere.

Each route is asked by five people, with an empty body when it changes something (or the
smallest body the description of the API allows, when an empty one does not get as far as
the question of rights). The answers are compared with ``tests/support/rights.txt``, a
list that a person has read. So a new route, or one that suddenly answers somebody else,
fails here until its line is reviewed. The rules in ``_refused_by_rule`` hold whatever the
list says.

After a change that is meant::

    SCM_RIGHTS_UPDATE=1 pytest -o addopts= tests/api/test_rights_matrix.py
    git diff tests/support/rights.txt      # read every changed line

What a line says about each person:

* ``login`` sent to sign in; ``no`` refused; ``none`` "not found" (hidden, or not there);
* ``yes``   the route answered; ``form`` it only complained about what was sent.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request, Response
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.models import Club, ClubRole, PermissionGrant, Role, UserClub
from app.core.rbac.permissions import Level, resources
from app.core.web.templating import templates
from tests.api.conftest_b import athlete, club
from tests.api.test_portal import OPEN_TO_ATHLETES, PUBLIC, _athlete, _born, _invite, _join, _paths
from tests.conftest import Seed, add_user, club_day, page_csrf, web_login

LISTED = Path(__file__).resolve().parents[1] / "support" / "rights.txt"
UPDATE = "SCM_RIGHTS_UPDATE"
PASSWORD = "Rights-Matrix-2026!"
NOT_OBJECTS = {"day", "fmt"}  # parts of an address that nobody owns
WHO = ("nobody", "cabinet", "assistant", "other_club", "reader")
READING, WRITING = {"GET"}, {"POST", "PUT", "PATCH", "DELETE"}

# They end the session the other questions are asked with.
SIGN_OUT = {"/logout", "/api/v1/auth/logout", "/login/2fa/cancel"}

# What a person who only reads may still send: their own account, their own view of the
# application, a letter to the administrator. Nothing here changes the club's records.
OWN_THINGS = re.compile(
    r"/(account|me|login|nav|tours)(/|$)|/api/v1/(auth|account|profiles/me)(/|$)"
    r"|/(api/v1/)?notifications/(read-all|telegram/link|preferences)$"
    r"|/dashboard/customize$|/api/v1/dashboard/widgets$|/api/v1/invitations/accept$"
)
# Without anything to save these answer before they look at the right to save. They
# are asked again with something in _a_reader_with_something_to_save.
NOTHING_SENT = {
    "PATCH /api/v1/athletes/{athlete_id}",
    "POST /tournaments/{tournament_id}/register",
    "POST /tournaments/{tournament_id}/results",
}
# Taking an athlete out of one's own selection, whoever that is: nothing is told.
OWN_SELECTION = {
    "DELETE /api/v1/athletes/selection/{athlete_id}",
    "POST /athletes/{athlete_id}/csv-selection/remove",
}


def _verdict(status: int, location: str) -> str:
    if status == 401 or (status == 303 and location.startswith("/login")):
        return "login"
    return {403: "no", 404: "none", 400: "form", 422: "form"}.get(status, "yes")


def _resolved(schema: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    if "$ref" not in schema:
        return schema
    found: dict[str, Any] = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[-1]]
    return found


def _is_file(field: dict[str, Any]) -> bool:
    return field.get("format") == "binary" or "contentMediaType" in field


def _smallest(schema: dict[str, Any], spec: dict[str, Any]) -> Any:
    """The least a JSON schema of the API accepts: required fields only."""
    schema = _resolved(schema, spec)
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            return _smallest(schema[key][0], spec)
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        fields = schema.get("properties", {})
        return {f: _smallest(fields[f], spec) for f in schema.get("required", [])}
    if kind == "array":
        least = 1 if schema.get("minItems") else 0
        return [_smallest(schema["items"], spec)] * least
    if kind in {"integer", "number"}:
        return schema.get("minimum", 1)
    if kind == "boolean":
        return False
    if schema.get("format") == "date":
        return club_day().isoformat()
    return "x" * max(1, schema.get("minLength", 1))


class People:
    """Five browsers, and one object of each common kind that belongs to the first club."""

    def __init__(self, app: FastAPI, admin: TestClient, db: Session, seed: Seed) -> None:
        self.app = app
        self.spec = app.openapi()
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
            "fmt": "vcf",
        }
        self.browsers = {
            "nobody": self._browser(),
            "cabinet": _join(app, _invite(admin, child, "self")["url"], "cabinet"),
            "assistant": self._browser("assistant"),
            "other_club": self._browser("stranger"),
            "reader": self._browser("reader"),
        }
        for c in self.browsers.values():
            c.portal = admin.portal  # one event loop for all: a third of the time saved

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

    def _body(self, method: str, pattern: str) -> dict[str, Any] | None:
        """What to send where nothing is not enough, as arguments of the request."""
        path = re.sub(r":\w+\}", "}", pattern)
        route = self.spec["paths"].get(path, {}).get(method.lower(), {})
        for kind, content in route.get("requestBody", {}).get("content", {}).items():
            least = _smallest(content["schema"], self.spec)
            if kind == "application/json":
                return {"json": least}
            if kind == "multipart/form-data":
                fields = _resolved(content["schema"], self.spec)["properties"]
                files = [n for n in least if _is_file(fields[n])]
                return {
                    "files": {n: ("a.txt", b"x") for n in files},
                    "data": {n: v for n, v in least.items() if n not in files},
                }
        return None

    def ask(self, who: str, method: str, pattern: str, path: str) -> str:
        c = self.browsers[who]
        r = c.request(method, path, follow_redirects=False)
        if r.status_code == 422 and (body := self._body(method, pattern)) is not None:
            r = c.request(method, path, follow_redirects=False, **body)
        assert r.status_code < 500, f"{who}: {method} {path}: {r.status_code}"
        if r.status_code == 403:  # about the person, not about the token of the form
            assert "csrf" not in r.text, f"{who}: {method} {path}: {r.text}"
        return _verdict(r.status_code, r.headers.get("location", ""))

    def close(self) -> None:
        for c in self.browsers.values():
            c.close()


def _plain_refusal(_request: Request, _settings: Settings, status: int, key: str) -> Response:
    return PlainTextResponse(key, status)


@pytest.fixture
def people(
    app: FastAPI,
    admin_client: TestClient,
    db: Session,
    seed: Seed,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[People]:
    # Thousands of refusals: the page around the words is not drawn for each of them, and
    # the templates are not looked for on the disk again. Other tests look at that page.
    monkeypatch.setattr("app.main._error_page", _plain_refusal)
    monkeypatch.setattr(templates().env, "auto_reload", False)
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


def _refused_by_rule(who: str, method: str, pattern: str, ours: bool) -> bool:
    """Whether this person must get no answer here, whatever the list says."""
    route = f"{method} {pattern}"
    if PUBLIC.match(pattern):
        return False
    if who == "nobody":
        return True
    if who == "cabinet":
        return not OPEN_TO_ATHLETES.match(pattern)
    if who == "other_club":  # an object of the first club
        names = set(re.findall(r"\{(\w+)", pattern))
        return ours and bool(names - NOT_OBJECTS) and route not in OWN_SELECTION
    if who == "reader" and method != "GET":
        return not OWN_THINGS.match(pattern) and route not in NOTHING_SENT
    return False


def _check(app: FastAPI, people: People, methods: set[str]) -> None:
    answers: dict[str, str] = {}
    broken: list[str] = []
    for who in WHO:
        for method, pattern in _paths(app, methods):
            if pattern in SIGN_OUT or "/sample" in pattern:  # the module of the tests
                continue
            path, ours = people.address(pattern)
            said = people.ask(who, method, pattern, path)
            route = f"{method} {pattern}"
            answers[route] = f"{answers.get(route, '')} {said}".strip()
            if said == "yes" and _refused_by_rule(who, method, pattern, ours):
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


def test_every_route(app: FastAPI, people: People) -> None:
    """One test, because the people and their club take long to prepare."""
    _check(app, people, READING)
    _a_reader_with_something_to_save(people)
    _check(app, people, WRITING)


def _a_reader_with_something_to_save(people: People) -> None:
    c, known = people.browsers["reader"], people.ids["athlete_id"]
    before = c.get(f"/api/v1/athletes/{known}").json()
    cup = f"/tournaments/{people.ids['tournament_id']}"
    answers = [
        c.patch(f"/api/v1/athletes/{known}", json={"last_name": "Інший"}),
        c.post(f"{cup}/register", data={"athlete_ids": known}),
        c.post(f"{cup}/results", data={"athlete_id": known, "placement": "1"}),
    ]
    assert len(answers) == len(NOTHING_SENT)
    assert [r.status_code for r in answers] == [403] * 3
    assert c.get(f"/api/v1/athletes/{known}").json() == before
