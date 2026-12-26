"""The grouped sidebar: groups per role, a single entry shown without its group, open
groups remembered in a cookie, pinned entries."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.core.modules.registry import registry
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
        "club",
    ]
    assert _groups(coach_client) == [
        "training",
        "athletes",
        "competitions",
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
    # "comms" was a group to open until 1.5.1: an old cookie may name it.
    admin_client.cookies.set("scm_nav_open", "comms.data.bogus")
    assert _open(admin_client) == ["data"]
    assert _open(admin_client, "/tournaments") == ["competitions", "data"]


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


TAB = re.compile(r'<a href="([^"]+)" class="tab[^>]*data-section-tab[^>]*>([^<]*)(.*?)</a>', re.S)
COMMS = [
    ("/messages", "Чати"),
    ("/broadcasts", "Розсилки"),
    ("/mail", "Електронна пошта"),
    ("/telegram", "Telegram"),
    ("/notifications", "Сповіщення"),
    ("/helpers", "Контакти"),
]
INBOX = ("/contact-admin/inbox", "Повідомлення від тренерів")
WRITE = ("/contact-admin", "Написати адміністратору")


def _tabs(client: TestClient, path: str) -> list[tuple[str, str]]:
    r = client.get(path)
    assert r.status_code == 200, path
    return [(m.group(1), m.group(2)) for m in TAB.finditer(r.text)]


def _entry(client: TestClient, path: str = "/") -> str:
    """The entry «Зв'язок» of the menu: its whole link, "" without one."""
    links = re.findall(r'<a href="[^"]+" class="nav-link.*?</a>', _nav(client, path), re.S)
    return next((x for x in links if ">Зв&#39;язок</span>" in x), "")


def test_comms_is_one_entry_with_the_same_tabs_on_every_page(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "head")
    for client, tabs in ((admin_client, [*COMMS, INBOX]), (coach_client, [*COMMS, WRITE])):
        assert 'href="/messages"' in _entry(client)  # the first page the person may open
        nav = _nav(client)
        assert not [href for href, _label in tabs[1:] if f'href="{href}"' in nav]
        for href, _label in tabs:
            assert _tabs(client, href) == tabs, href
            html = client.get(href).text
            row = html.split("data-section-tabs=", 1)[1].split("</nav>", 1)[0]
            assert re.findall(
                r'href="([^"]+)" class="tab tab-active" aria-current="page"', row
            ) == [href]
            assert 'aria-current="page"' in _entry(client, href), href
    # A page further in keeps the row; any other page has none.
    assert _tabs(admin_client, "/telegram/chats") and _tabs(admin_client, "/notifications/rules")
    assert "data-section-tabs" not in admin_client.get("/athletes").text


def test_a_page_the_coach_may_not_open_has_no_tab(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "head")
    assert set_level(admin_client, seed, "message", "none") == 204  # no right
    ui_set(admin_client, "nav:/mail", False)  # hidden by the administrator
    off = {"module": "telegram_hub", "role": "coach", "enabled": False}  # switched off
    assert admin_client.put("/api/v1/admin/modules", json=off).status_code == 204
    left = [("/broadcasts", "Розсилки"), *COMMS[4:], WRITE]
    assert _tabs(coach_client, "/broadcasts") == left
    assert 'href="/broadcasts"' in _entry(coach_client)
    assert coach_client.get("/messages").status_code == 403
    assert coach_client.get("/mail").status_code == 404
    assert coach_client.get("/telegram").status_code == 404
    # The refusal itself is no page of the entry.
    assert "data-section-tabs" not in coach_client.get("/mail").text
    # The administrator keeps every tab.
    assert _tabs(admin_client, "/mail") == [*COMMS, INBOX]


def test_the_last_page_left_is_an_entry_under_its_own_name(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "none")
    ui_set(admin_client, "nav:/notifications", False)
    coach_client.cookies.set("scm_nav_pins", "/contact-admin")
    assert _entry(coach_client) == ""
    nav = _nav(coach_client)
    assert nav.count('href="/contact-admin" class="nav-link"') == 1
    assert ">Написати адміністратору</span>" in nav
    assert _tabs(coach_client, "/contact-admin") == []


def test_the_count_of_unread_chats_is_on_the_entry_and_on_its_tab(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = registry.get("messages")
    assert spec is not None
    counted = [replace(n, count=lambda _db, _ctx: 7) if n.count else n for n in spec.nav]
    monkeypatch.setattr(spec, "nav", counted)
    assert '<span class="nav-count">7</span>' in _entry(admin_client)
    row = {m.group(1): m.group(3) for m in TAB.finditer(admin_client.get("/mail").text)}
    assert ">7<" in row["/messages"]
    assert not [href for href, rest in row.items() if rest and href != "/messages"]


def test_pins_of_the_pages_that_became_tabs(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    # The domain is the one the answers of the server use: the pin form replaces this cookie.
    old = "/mail|/nowhere|/messages"
    admin_client.cookies.set("scm_nav_pins", old, domain="testserver.local", path="/")
    nav = _nav(admin_client, "/mail")
    top = nav.split("<details", 1)[0]
    pinned = re.findall(r'<div class="nav-row">\s*<a href="([^"]+)" class="([^"]+)"', top)
    assert pinned == [("/mail", "nav-link nav-link-active"), ("/messages", "nav-link")]
    # The pinned copy is the current page of the menu, once; the tab is of the page's row.
    assert nav.count('aria-current="page"') == 1
    assert "aria-current" not in _entry(admin_client, "/mail")
    # The star beside the tabs takes the pin away and puts it back.
    html = admin_client.get("/mail").text
    assert 'aria-label="Відкріпити: Електронна пошта" data-tab-pin="/mail"' in html
    for left in ("/messages", "/messages|/mail"):
        data = {"href": "/mail", "next": "/mail", "csrf_token": page_csrf(admin_client, "/")}
        r = admin_client.post("/nav/pin", data=data, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/mail"
        assert admin_client.cookies.get("scm_nav_pins", "").strip('"') == left
    # A pin of a page that is closed now is dropped quietly.
    _preset(admin_client, seed, "none")
    coach_client.cookies.set("scm_nav_pins", "/mail|/messages")
    assert 'href="/mail"' not in _nav(coach_client)


def test_the_bar_of_a_phone_shows_the_entry_once(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    _preset(admin_client, seed, "none")
    assert set_level(admin_client, seed, "message", "read") == 204

    def bar() -> str:
        home = coach_client.get("/").text
        return home[home.index("data-bottom-nav") : home.index("data-bottom-menu")]

    assert ">Зв&#39;язок</span>" in bar() and bar().count('href="/messages"') == 1
    # Pinned, the page takes the place under its short name.
    coach_client.cookies.set("scm_nav_pins", "/messages")
    assert ">Чати</span>" in bar() and 'title="Чати зі спортсменами й батьками"' in bar()
    assert bar().count('href="/messages"') == 1


def test_expenses_are_in_the_club_group(admin_client: TestClient) -> None:
    assert "/expenses" in _hrefs(_group(admin_client, "club"))
    assert "/expenses" not in _hrefs(_group(admin_client, "data"))
    # The page of the sections follows the menu: the same fold as the shop.
    html = admin_client.get("/admin/modules").text
    folds = [html.rindex("<details", 0, html.index(f'id="fn-{m}"')) for m in ("expenses", "shop")]
    assert folds[0] == folds[1]
