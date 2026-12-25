"""Half of a character, or a zero byte: "not found" or "check what you typed", never a
failure of the program, on every route."""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

HALF = '"\\ud800"'  # as JSON may write it
JSON = {"Content-Type": "application/json"}


def _routes(app: FastAPI, method: str) -> list[str]:
    """Of the included routers too (``app.routes`` holds those as one entry each)."""
    found = set()
    for route in app.routes:
        contexts = getattr(route, "effective_route_contexts", None)
        for r in contexts() if contexts else [route]:
            path = getattr(r, "path", None)
            if path and method in (getattr(r, "methods", None) or ()):
                found.add(str(path))
    return sorted(found)


@pytest.mark.parametrize("bad", ["%00", "a%00b", "%ED%A0%80", "%FF"])
def test_no_page_fails_on_a_wrong_character_in_its_address(
    app: FastAPI, admin_client: TestClient, bad: str
) -> None:
    failed, seen = [], 0
    for path in _routes(app, "GET"):
        if "{" not in path:
            continue
        seen += 1
        answer = admin_client.get(re.sub(r"\{[^}]+\}", bad, path), follow_redirects=False)
        if answer.status_code >= 500 or ("%00" in bad and answer.status_code != 404):
            failed.append((path, answer.status_code))
    assert not failed and seen > 100


@pytest.mark.parametrize("body", [f'{{"last_name": {HALF}}}', f"{{{HALF}: 1}}", f"[[{HALF}]]"])
def test_no_route_takes_half_of_a_character(
    app: FastAPI, admin_client: TestClient, body: str
) -> None:
    seen = 0
    for method in ("POST", "PUT", "PATCH"):
        for path in _routes(app, method):
            if not path.startswith("/api/"):
                continue
            url = re.sub(r"\{[^}]+\}", "x", path)
            answer = admin_client.request(method, url, content=body, headers=JSON)
            assert answer.status_code == 422, (method, path, answer.status_code)
            assert answer.json()["detail"] == "validation_error"
            seen += 1
    assert seen > 50


def test_a_whole_character_of_two_halves_is_a_text(admin_client: TestClient) -> None:
    body = '{"last_name": "\\ud83d\\ude00", "first_name": "\\\\ud800", "birth_date": "2000-01-01"}'
    answer = admin_client.post("/api/v1/athletes", content=body, headers=JSON)
    assert answer.status_code == 201, answer.text


def test_what_is_not_json_is_answered_by_the_route(admin_client: TestClient) -> None:
    answer = admin_client.post("/api/v1/athletes", content='{"a": "\\ud800', headers=JSON)
    assert answer.status_code == 422
