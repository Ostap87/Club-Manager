"""Shared helpers for the attendance / membership / medical API tests (Task B).

Plain helpers (not fixtures), imported explicitly by the test modules, so the existing
fixtures in ``tests/conftest.py`` stay untouched.
"""

from __future__ import annotations

import re
from datetime import date
from html import unescape

from fastapi.testclient import TestClient

from tests.api.test_admin import set_level
from tests.api.test_member_clubs import _club

__all__ = [
    "athlete",
    "club",
    "disable_module",
    "discipline",
    "nav_hrefs",
    "read_by_people",
    "set_level",
    "without_ids",
]


def club(client: TestClient, name: str, coaches: list[str] | None = None) -> str:
    return _club(client, name, coaches or [])


def discipline(client: TestClient, index: int = 0) -> str:
    items = client.get("/api/v1/disciplines").json()
    return str(items[index]["id"])


def athlete(
    client: TestClient,
    last: str,
    member_club: str | None,
    disciplines: list[str] | None = None,
    *,
    first: str = "Тест",
) -> str:
    body = {
        "last_name": last,
        "first_name": first,
        "birth_date": date(1995, 5, 5).isoformat(),
        "member_club": member_club,
        "disciplines": disciplines or [],
    }
    r = client.post("/api/v1/athletes", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def disable_module(client: TestClient, module: str, role: str = "*") -> None:
    r = client.put("/api/v1/admin/modules", json={"module": module, "role": role, "enabled": False})
    assert r.status_code == 204, r.text


def nav_hrefs(client: TestClient) -> str:
    """HTML of the dashboard: navigation and widgets of the current user."""
    r = client.get("/?home=1")  # "/" may lead a coach to "Today"
    assert r.status_code == 200, r.text
    return r.text


def menu_with_tabs(client: TestClient) -> str:
    """The home page and the tabs of the entry «Зв'язок», which only its own pages draw."""
    html = nav_hrefs(client)
    entry = ("messages", "broadcasts", "mail", "telegram", "notifications", "helpers")
    for path in entry:
        r = client.get(f"/{path}")
        if r.status_code == 200 and "data-section-tabs=" in r.text:
            return html + r.text.split("data-section-tabs=", 1)[1].split("</nav>", 1)[0]
    return html


def enable_widgets(client: TestClient, *keys: str) -> None:
    """Switch dashboard widgets on for the client's user, keeping the ones already on."""
    current = [w["key"] for w in client.get("/api/v1/dashboard/widgets").json() if w["enabled"]]
    r = client.put("/api/v1/dashboard/widgets", json={"enabled": [*current, *keys]})
    assert r.status_code == 200, r.text


_ID = re.compile(r"[0-9a-f]{8}-?(?:[0-9a-f]{4}-?){3}[0-9a-f]{12}")


def without_ids(value: object) -> str:
    """The value as text without its random ids. A sum that must not be there is looked for
    in this: three digits in a row turn up in an id by chance."""
    return _ID.sub("", str(value))


def read_by_people(html: str) -> str:
    """What a person reads on a page (its main part) or in a piece of one. Addresses, versions
    of files, one-time codes and drawn QR codes are left out: they hold any digits by chance."""
    if "<main" in html:
        html = html[html.index("<main") : html.index("</main>")]
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", html)).split())
