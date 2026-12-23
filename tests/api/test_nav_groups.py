"""The grouped sidebar: groups per role, a single entry shown without its group, open
groups remembered in a cookie, pinned entries."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from tests.api.test_admin import set_level
from tests.api.test_ui_config import ui_set
from tests.conftest import Seed, page_csrf

GROUP = re.compile(r'data-nav-group="([a-z]+)"( open)?')


def _nav(client: TestClient, path: str = "/") -> str:
    html = client.get(path).text
    start = html.index("<nav ")
    return html[start : html.index("</nav>", start)]


def _groups(client: TestClient, path: str = "/") -> list[str]:
    return [m.group(1) for m in GROUP.finditer(_nav(client, path))]


def _open(client: TestClient, path: str = "/") -> list[str]:
    return [m.group(1) for m in GROUP.finditer(_nav(client, path)) if m.group(2)]


def _preset(admin: TestClient, seed: Seed, preset: str) -> None:
    body = {"user_id": seed.coach.id, "preset": preset}
    assert admin.post("/api/v1/admin/permissions/preset", json=body).status_code == 200


def test_groups_follow_the_role(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "head")
    assert _groups(admin_client) == [
        "athletes",
        "training",
        "competitions",
        "data",
        "comms",
        "club",
    ]
    assert _groups(coach_client) == [
        "training",
        "athletes",
        "competitions",
        "comms",
        "data",
        "club",
    ]
    # A coach gets the trainings first, an administrator the people and the memberships.
    coach, admin = _nav(coach_client), _nav(admin_client)
    assert coach.index('href="/attendance"') < coach.index('href="/athletes"')
    assert admin.index('href="/athletes"') < admin.index('href="/membership"')
    assert admin.index('href="/membership"') < admin.index('href="/attendance"')
    # Nothing is open on the home page; the group of the current page is.
    assert _open(admin_client) == []
    assert _open(admin_client, "/tournaments") == ["competitions"]
    assert 'href="/tournaments" class="nav-link nav-link-child nav-link-active"' in _nav(
        admin_client, "/tournaments"
    )


def test_single_entry_is_shown_without_its_group(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "none")
    assert set_level(admin_client, seed, "attendance", "read") == 204
    ui_set(admin_client, "nav:/today", False)  # attendance opens two entries: keep one
    nav = _nav(coach_client)
    assert "training" not in _groups(coach_client)
    assert 'href="/attendance" class="nav-link"' in nav
    assert "data-nav-pin" not in nav.split('href="/attendance"')[1].split("</a>")[0]


def test_open_groups_come_from_the_cookie(admin_client: TestClient) -> None:
    admin_client.cookies.set("scm_nav_open", "comms.data.bogus")
    assert _open(admin_client) == ["data", "comms"]
    assert _open(admin_client, "/tournaments") == ["competitions", "data", "comms"]


def test_pin_and_unpin(admin_client: TestClient) -> None:
    def pin(href: str, next_: str = "/") -> None:
        token = page_csrf(admin_client, "/")
        r = admin_client.post(
            "/nav/pin",
            data={"href": href, "next": next_, "csrf_token": token},
            follow_redirects=False,
        )
        assert r.status_code == 303 and r.headers["location"] == (
            next_ if next_.startswith("/") and not next_.startswith("//") else "/"
        )

    def pinned() -> list[str]:
        top = _nav(admin_client).split("<details", 1)[0]
        return re.findall(r'<div class="nav-row">\s*<a href="([^"]+)"', top)

    assert pinned() == []
    pin("/attendance", "/athletes?q=abc&page=2")
    pin("/teams")
    assert pinned() == ["/attendance", "/teams"]
    # Pinned entries keep their place in the group too, marked as pinned.
    assert _nav(admin_client).count('data-nav-pin="/attendance"') == 2
    pin("/attendance")
    assert pinned() == ["/teams"]
    # Not menu entries: ignored. The return address must be local.
    pin("/admin/users")
    pin("https://evil.example/")
    pin("/", "//evil.example")
    assert pinned() == ["/teams"]
    # At most six.
    for href in ("/athletes", "/attendance", "/membership", "/medical", "/insurance"):
        pin(href)
    assert len(pinned()) == 6
    pin("/tournaments")
    assert len(pinned()) == 6 and "/tournaments" not in pinned()


def test_pins_of_entries_the_user_cannot_see_are_dropped(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "head")
    token = page_csrf(coach_client, "/")
    for href in ("/medical", "/attendance"):
        coach_client.post("/nav/pin", data={"href": href, "csrf_token": token})
    assert _nav(coach_client).count('data-nav-pin="/medical"') == 2  # pinned copy + group
    assert set_level(admin_client, seed, "medical", "none") == 204
    nav = _nav(coach_client)
    assert 'href="/medical"' not in nav and nav.count('data-nav-pin="/attendance"') == 2


def test_pinned_page_is_current_once_and_does_not_force_its_group(
    admin_client: TestClient,
) -> None:
    token = page_csrf(admin_client, "/")
    admin_client.post("/nav/pin", data={"href": "/tournaments", "csrf_token": token})
    nav = _nav(admin_client, "/tournaments")
    assert nav.count('aria-current="page"') == 1
    assert _open(admin_client, "/tournaments") == []
    # Without the pin the group opens for the current page, marked as not the user's choice.
    admin_client.post("/nav/pin", data={"href": "/tournaments", "csrf_token": token})
    nav = _nav(admin_client, "/tournaments")
    assert 'data-nav-group="competitions" open data-nav-forced' in nav
    admin_client.cookies.set("scm_nav_open", "competitions")
    assert "data-nav-forced" not in _nav(admin_client, "/tournaments")


def test_pin_form_returns_to_the_page_with_its_filters(admin_client: TestClient) -> None:
    nav = _nav(admin_client, "/athletes?q=abc")
    assert 'name="next" value="/athletes?q=abc"' in nav


def test_single_entry_of_a_group_cannot_be_pinned(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "none")
    assert set_level(admin_client, seed, "attendance", "read") == 204
    ui_set(admin_client, "nav:/today", False)
    token = page_csrf(coach_client, "/")
    coach_client.post("/nav/pin", data={"href": "/attendance", "csrf_token": token})
    assert coach_client.cookies.get("scm_nav_pins", "").strip('"') == ""


def _group(client: TestClient, key: str) -> str:
    nav = _nav(client)
    start = nav.index(f'data-nav-group="{key}"')
    return nav[start : nav.index("</details>", start)]


def _hrefs(html: str) -> list[str]:
    return re.findall(r'<a href="([^"]+)" class="nav-link', html)


def test_comms_holds_the_chats_the_mail_and_telegram(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "head")
    comms = _group(admin_client, "comms")
    assert _hrefs(comms)[:3] == ["/messages", "/mail", "/telegram"]
    for label in ("Чати зі спортсменами й батьками", "Електронна пошта", "Telegram"):
        assert f">{label}</span>" in comms
    # Writing to the administrator moved from "Клуб" to "Зв'язок".
    coach = _group(coach_client, "comms")
    assert 'href="/contact-admin"' in coach and "Написати адміністратору" in coach
    assert "/contact-admin" not in _group(coach_client, "club")
    assert "/contact-admin" not in _group(admin_client, "club")
    # The long name wraps in the menu; the bar at the bottom shows the short one.
    _preset(admin_client, seed, "none")
    assert set_level(admin_client, seed, "message", "read") == 204
    home = coach_client.get("/").text
    bar = home[home.index("data-bottom-nav") : home.index("data-bottom-menu")]
    assert ">Чати</span>" in bar and 'title="Чати зі спортсменами й батьками"' in bar


def test_expenses_are_in_the_club_group(admin_client: TestClient) -> None:
    assert "/expenses" in _hrefs(_group(admin_client, "club"))
    assert "/expenses" not in _hrefs(_group(admin_client, "data"))
    # The page of the sections follows the menu: the same fold as the shop.
    html = admin_client.get("/admin/modules").text
    folds = [html.rindex("<details", 0, html.index(f'id="fn-{m}"')) for m in ("expenses", "shop")]
    assert folds[0] == folds[1]
