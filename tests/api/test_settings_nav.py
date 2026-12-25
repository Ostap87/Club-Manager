"""Settings, task A: the navigation, the page header, the home page ``/admin`` and who sees
what (docs/development/design/settings.md, sections 2.1-2.8, criteria of 8)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import settings_nav
from app.core.context import Actor
from app.core.models import Role
from app.core.modules.registry import AdminTab
from app.core.storage.space import SpaceStatus
from tests.api.test_admin_rights import _signed_in, _staff
from tests.conftest import Seed

ROWS = re.compile(r"data-admin-(?:groups|tabs).*?</nav>", re.S)
SELECT = re.compile(r"<select[^>]*data-settings-select.*?</select>", re.S)
HOME = re.compile(r"data-settings-home.*", re.S)
TITLE = re.compile(r"<title>(.*?)</title>", re.S)
H1 = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S)
OWNER_WORDS = ("власник", "головний адміністратор", "суперадмін")
# Words the settings no longer say (2.4).
OLD_WORDS = ("Модулі", "Інтерфейс", "Параметри клубу", "Сховище", "Хмара", "2FA")


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment)).strip()


def _nav(html: str) -> str:
    return "".join(ROWS.findall(html)) + "".join(SELECT.findall(html))


@pytest.fixture
def deputy(app: FastAPI, admin_client: TestClient, db: Session) -> TestClient:
    """A second administrator with the default rights."""
    _staff(admin_client, db, "deputy", "admin")
    return _signed_in(app, "deputy")


def test_home_lists_every_section_and_no_tab_rows(admin_client: TestClient) -> None:
    r = admin_client.get("/admin", follow_redirects=False)
    assert r.status_code == 200
    html = r.text
    assert "data-admin-groups" not in html and "data-settings-select" not in html
    home = HOME.search(html)
    assert home
    sections = re.findall(r'data-settings-section="([^"]+)"', home.group(0))
    assert sections == [k for k, _l, _i in settings_nav.ADMIN_GROUPS]
    pages = re.findall(r'data-settings-page="([^"]+)"', home.group(0))
    assert {"users", "2fa", "permissions", "admin_rights", "backups", "trash"} <= set(pages)
    # The personal settings are a link inside the sentence, not a section.
    personal = html.split("data-settings-personal>", 1)[1].split("</p>", 1)[0]
    assert '«<a href="/account/settings">Мої налаштування</a>».' in personal
    assert "{link}" not in personal
    assert _text(TITLE.findall(html)[0]).startswith("Налаштування")
    assert _text(H1.findall(html)[0]) == "Налаштування"


def test_home_rows_follow_the_section_order(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    html = admin_client.get("/admin").text
    owner = Actor(seed.admin.id, None, seed.club.id, Role.ADMIN, is_superadmin=True)
    for group in settings_nav.group(settings_nav.build(db, owner)):
        block = html.split(f'data-settings-section="{group.key}"', 1)[1].split("</section>", 1)[0]
        assert re.findall(r'data-settings-page="([^"]+)"', block) == [t.key for t in group.tabs]


RARE = {
    "reference": [
        "member_clubs",
        "disciplines",
        "age_groups",
        "federations",
        "ranks",
        "weight_categories",
        "attendance_devices",
    ],
    "data": ["cloud", "storage", "exchange", "personal-data"],
}


def _section(html: str, key: str) -> tuple[list[str], list[str], str]:
    """The pages of a card in sight, those under «Додатково», and the line of the fold."""
    block = html.split(f'data-settings-section="{key}"', 1)[1].split("</section>", 1)[0]
    seen, _, folded = block.partition("data-settings-more=")
    lead = re.search(r'class="fold-lead">(.*?)</span>', folded, re.S)
    pages = r'data-settings-page="([^"]+)"'
    return re.findall(pages, seen), re.findall(pages, folded), _text(lead[1]) if lead else ""


def test_rare_pages_are_folded_and_named_on_the_fold(admin_client: TestClient) -> None:
    html = admin_client.get("/admin").text
    listed = []
    for key, _label, _icon in settings_nav.ADMIN_GROUPS:
        seen, folded, lead = _section(html, key)
        assert seen, key
        assert folded == RARE.get(key, []), key
        assert len(lead.split(", ")) == len(folded) or not folded
        listed += seen + folded
    assert sorted(listed) == sorted(t.key for t in settings_nav.all_tabs())  # nobody lost
    assert "Вагові категорії" in _section(html, "reference")[2]
    # Closed at first, a plain <details>: it opens without scripts too.
    fold = html.split('id="settings-more-reference"', 1)[1].split(">", 1)[0]
    assert " open" not in fold


def test_the_row_of_a_section_folds_the_rare_pages_and_keeps_the_current(
    admin_client: TestClient,
) -> None:
    def row(path: str) -> list[str]:
        sub = admin_client.get(path).text.split("data-admin-tabs", 1)[1].split("</nav>", 1)[0]
        return re.findall(r'href="([^"]+)"', sub)

    assert row("/admin/tags") == [
        "/admin/membership-plans",
        "/admin/membership-discounts",
        "/admin/tags",
        "/admin#settings-more-reference",
    ]
    inside = row("/admin/ranks")
    assert "/admin/ranks" in inside and "/admin/weight-categories" in inside
    assert not [href for href in inside if "#" in href]


def test_a_page_with_a_problem_is_not_folded(
    admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tabs = {t.key: t for t in settings_nav.all_tabs()}
    assert {k for k, t in tabs.items() if t.waiting} == {"cloud", "storage", "personal-data"}
    # The disk is nearly full: the same source as on «Потребує уваги» (its own test).
    monkeypatch.setattr(
        "app.modules.storage_monitor.attention.space_status",
        lambda _settings: SpaceStatus(total=100 * 1024**3, free=1024, low=True, level="critical"),
    )
    html = admin_client.get("/admin").text
    seen, folded, _lead = _section(html, "data")
    assert "storage" in seen and folded == ["cloud", "exchange", "personal-data"]
    assert html.count("data-settings-waiting") == 1
    assert (
        "/admin/storage"
        in admin_client.get("/admin/trash")
        .text.split("data-admin-tabs", 1)[1]
        .split("</nav>", 1)[0]
    )


def test_what_cannot_be_asked_is_shown(db: Session, seed: Seed) -> None:
    def broken(_db: Session, _actor: Actor) -> bool:
        raise RuntimeError("no answer")

    def tab(key: str, order: int, **extra: Any) -> AdminTab:
        return AdminTab(
            key, key, f"/admin/{key}", "tag", order, "data", lead_key=key, affects=("all",), **extra
        )

    owner = Actor(seed.admin.id, None, seed.club.id, Role.ADMIN, is_superadmin=True)
    pages = [tab("a", 1, rare=True, waiting=broken), tab("b", 2, rare=True), tab("c", 3)]
    waiting = settings_nav.waiting(db, owner, pages)
    assert waiting == {"a"}
    # One rare page is not worth a fold; two are; a section of rare pages alone has none.
    assert settings_nav.group(pages, waiting)[0].more == ()
    assert [t.key for t in settings_nav.group(pages)[0].more] == ["a", "b"]
    assert [t.key for t in settings_nav.group(pages)[0].tabs] == ["c", "a", "b"]
    assert settings_nav.group(pages[:2])[0].more == ()


def test_go_opens_the_page_and_refuses_the_unknown(admin_client: TestClient) -> None:
    r = admin_client.get("/admin/go?to=trash", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/trash"
    assert admin_client.get("/admin/go?to=nonsense", follow_redirects=False).status_code == 404
    assert admin_client.get("/admin/go", follow_redirects=False).status_code == 404


def test_a_coach_is_refused_the_settings(coach_client: TestClient) -> None:
    for path in ("/admin", "/admin/go?to=users", "/admin/users", "/admin/backups"):
        assert coach_client.get(path, follow_redirects=False).status_code == 403, path


def test_every_page_names_itself_in_heading_title_and_navigation(
    admin_client: TestClient,
) -> None:
    for path in ("/admin/users", "/admin/2fa", "/admin/trash", "/admin/backups"):
        html = admin_client.get(path).text
        active = re.search(
            r'class="subtab subtab-active" aria-current="page"[^>]*>(.*?)</a>', html, re.S
        )
        assert active, path
        name = _text(active.group(1))
        assert _text(H1.findall(html)[0]) == name, path
        assert _text(TITLE.findall(html)[0]).startswith(f"{name} · Налаштування"), path
        selected = re.search(r"<option[^>]*selected[^>]*>(.*?)</option>", html, re.S)
        assert selected and _text(selected.group(1)) == name, path
        assert html.count('aria-current="true"') >= 1  # the section
        assert html.count("data-affects") == 1, path
        assert 'href="#settings-content"' in html and 'id="settings-content"' in html
        nav = _text(_nav(html))
        title = _text(TITLE.findall(html)[0])
        for word in OLD_WORDS:
            assert word not in nav and word not in title and word not in name, (path, word)


def test_the_select_lists_what_the_rows_list(admin_client: TestClient) -> None:
    html = admin_client.get("/admin/users").text
    select = SELECT.search(html)
    assert select
    groups = re.findall(r'<optgroup label="([^"]+)"', select.group(0))
    sections = re.findall(r'data-admin-group="[^"]+"[^>]*>(.*?)</a>', html, re.S)
    names = [_text(s) for s in sections]
    # The everyday pages of every section first, then the rare ones of those that have some.
    assert groups[: len(names)] == names
    assert groups[len(names) :] == [
        "Додатково: Довідники",
        "Додатково: Резервні копії та дані",
    ]
    assert 'action="/admin/go"' in html


def test_a_sub_page_keeps_its_name_and_links_back(admin_client: TestClient, seed: Seed) -> None:
    html = admin_client.get(f"/admin/users/{seed.coach.id}").text
    head = html.split("data-settings-head", 1)[1]
    assert 'href="/admin/users"' in head.split("</nav>", 1)[0]  # the breadcrumb
    h1 = H1.findall(html)[0]
    assert "Coach" in _text(h1)


def test_the_change_requests_page_has_no_settings_navigation(admin_client: TestClient) -> None:
    html = admin_client.get("/admin/changes").text
    assert "data-admin-groups" not in html and "data-settings-select" not in html


def test_a_second_admin_does_not_see_the_head_only_pages(deputy: TestClient) -> None:
    for path in ("/admin", "/admin/users"):
        html = deputy.get(path).text
        for href in ("/admin/backups", "/admin/admin-rights", "/admin/storage"):
            assert f'"{href}"' not in html, (path, href)
        for key in ("backups", "admin_rights", "storage"):
            assert f'value="{key}"' not in html and f'data-settings-page="{key}"' not in html
        low = html.lower()
        for word in OWNER_WORDS:
            assert word not in low, (path, word)
    assert deputy.get("/admin/go?to=backups", follow_redirects=False).status_code == 404


@pytest.mark.parametrize("path", ["/admin/backups", "/admin/admin-rights", "/admin/storage"])
def test_a_head_only_page_refuses_without_naming_anyone(deputy: TestClient, path: str) -> None:
    r = deputy.get(path, follow_redirects=False)
    assert r.status_code == 403
    assert "data-head-only" in r.text
    assert "Ця сторінка вам недоступна." in r.text
    assert _text(TITLE.findall(r.text)[0]).startswith("Немає доступу")
    low = r.text.lower()
    for word in OWNER_WORDS:
        assert word not in low, word


def test_an_ordinary_refusal_keeps_the_general_hint(deputy: TestClient) -> None:
    r = deputy.get("/admin/options")
    assert r.status_code == 403 and "data-head-only" not in r.text
    shown = (_text(TITLE.findall(r.text)[0]) + " " + _text(H1.findall(r.text)[0])).lower()
    for word in OWNER_WORDS:
        assert word not in shown, word


def test_the_owner_sees_the_head_only_mark(admin_client: TestClient) -> None:
    home = HOME.search(admin_client.get("/admin").text)
    assert home
    row = home.group(0).split('data-settings-page="backups"', 1)[1].split("</a>", 1)[0]
    assert "badge" in row


def test_a_module_page_takes_its_place_in_its_section() -> None:
    tab = AdminTab("x", "x", "/admin/x", "tag", 85, "data", lead_key="x", affects=("admins",))
    near = [
        AdminTab("a", "a", "/admin/a", "tag", 84, "data", lead_key="a", affects=("all",)),
        AdminTab("b", "b", "/admin/b", "tag", 86, "data", lead_key="b", affects=("all",)),
        AdminTab("c", "c", "/admin/c", "tag", 10, "people", lead_key="c", affects=("all",)),
    ]
    settings_nav.check([*near, tab])
    groups = settings_nav.group([*near, tab])
    assert [g.key for g in groups] == ["people", "data"]
    assert [t.key for t in groups[1].tabs] == ["a", "x", "b"]
    with pytest.raises(RuntimeError):
        settings_nav.check(
            [*near, AdminTab("y", "y", "/y", "tag", 84, "data", lead_key="y", affects=("all",))]
        )
    with pytest.raises(RuntimeError):
        settings_nav.check(
            [AdminTab("z", "z", "/z", "tag", 1, "nowhere", lead_key="z", affects=("all",))]
        )


def test_head_only_addresses() -> None:
    assert settings_nav.head_only_path("/admin/backups")
    assert settings_nav.head_only_path("/admin/backups/1/download")
    assert settings_nav.head_only_path("/admin/admin-rights")
    assert settings_nav.head_only_path("/admin/storage")
    assert settings_nav.head_only_path("/admin/audit")
    assert settings_nav.head_only_path("/admin/audit/export")
    assert not settings_nav.head_only_path("/admin/backupsx")
    assert not settings_nav.head_only_path("/admin/users")


def test_a_page_of_a_function_that_is_off_is_gone(admin_client: TestClient) -> None:
    off = {"module": "membership", "role": "*", "enabled": False}
    assert admin_client.get("/admin/membership-plans").status_code == 200
    assert admin_client.put("/api/v1/admin/modules", json=off).status_code == 204
    for path in ("/admin", "/admin/users"):
        html = admin_client.get(path).text
        assert '"/admin/membership-plans"' not in html and 'value="membership_plans"' not in html
    assert admin_client.get("/admin/membership-plans").status_code == 404
    assert admin_client.get("/admin/go?to=membership_plans").status_code == 404


def test_a_page_select_post_without_a_token_changes_nothing(deputy: TestClient) -> None:
    deputy.headers.pop("X-CSRF-Token", None)
    assert deputy.post("/admin/go", data={"to": "users"}).status_code in (403, 405)
