"""Item 6 of the roadmap: tabs on the athlete profile and the user's own choice of
dashboard widgets."""

from __future__ import annotations

import re
from html.parser import HTMLParser

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.models import UserPref
from tests.api.conftest_b import athlete, club
from tests.api.test_admin import set_level
from tests.conftest import Seed, page_csrf

TAB = re.compile(r'data-tab="([a-z]+)"')
PANEL = re.compile(r'class="tab-panel space-y-6( tab-panel-off)?" data-tab-panel="([a-z]+)"')


def _panel_around(html: str, element_id: str) -> str | None:
    """Key of the tab panel that contains the element with this id (None: outside)."""

    class Finder(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.stack: list[str | None] = []
            self.found: list[str | None] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            a = dict(attrs)
            if a.get("id") == element_id:
                self.found.append(next((p for p in reversed(self.stack) if p), None))
            if tag == "div":
                self.stack.append(a.get("data-tab-panel"))

        def handle_endtag(self, tag: str) -> None:
            if tag == "div" and self.stack:
                self.stack.pop()

    finder = Finder()
    finder.feed(html)
    assert len(finder.found) == 1, (element_id, finder.found)
    return finder.found[0]


def _profile(client: TestClient, athlete_id: str, query: str = "") -> str:
    r = client.get(f"/athletes/{athlete_id}{query}")
    assert r.status_code == 200, r.text
    return r.text


def _new_athlete(admin: TestClient) -> str:
    return athlete(admin, "Табенко", club(admin, "Північ"))


# ---- profile tabs -----------------------------------------------------------------------


def test_admin_sees_all_tabs_and_overview_first(admin_client: TestClient) -> None:
    html = _profile(admin_client, _new_athlete(admin_client))
    tabs = ["overview", "training", "health", "sport", "competitions", "contact", "history"]
    assert TAB.findall(html) == tabs
    panels = {key: off == "" for off, key in PANEL.findall(html)}
    assert panels == {key: key == "overview" for key in tabs}
    # Blocks sit in the panel of their tab.
    training = html.split('data-tab-panel="training"')[1].split('data-tab-panel="health"')[0]
    health = html.split('data-tab-panel="health"')[1].split('data-tab-panel="sport"')[0]
    sport = html.split('data-tab-panel="sport"')[1].split('data-tab-panel="competitions"')[0]
    competitions = html.split('data-tab-panel="competitions"')[1].split('data-tab-panel="contact"')[
        0
    ]
    assert 'id="weight"' in sport and 'id="regalia"' in sport
    assert 'id="registrations"' in competitions and 'id="results"' in competitions
    assert 'id="teams"' in competitions and 'id="results"' not in sport
    assert 'id="medical"' in health and 'id="insurance"' in health and "identity-h" in health
    assert 'id="membership"' in training and 'id="attendance"' in training
    assert 'id="membership"' not in sport and 'id="weight"' not in health
    # The progress dialog is outside every panel: inside a hidden one it would open
    # invisibly and block the page.
    assert _panel_around(html, "progress-dialog") is None
    assert _panel_around(html, "weight") == "sport"


def test_tab_from_the_query_string(admin_client: TestClient) -> None:
    athlete_id = _new_athlete(admin_client)
    html = _profile(admin_client, athlete_id, "?tab=health")
    panels = {key: off == "" for off, key in PANEL.findall(html)}
    assert panels["health"] is True and panels["overview"] is False
    assert (
        'id="tabbtn-health" data-tab="health" aria-controls="tab-health" aria-selected="true"'
        in html
    )
    # An unknown tab falls back to the overview.
    panels = {
        key: off == "" for off, key in PANEL.findall(_profile(admin_client, athlete_id, "?tab=x"))
    }
    assert panels["overview"] is True
    # The old key of the training tab still opens it (links and bookmarks).
    panels = {
        key: off == ""
        for off, key in PANEL.findall(_profile(admin_client, athlete_id, "?tab=payments"))
    }
    assert panels["training"] is True and panels["overview"] is False


def test_coach_gets_only_tabs_with_something_to_show(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    north = club(admin_client, "Північ", [seed.coach.id])
    athlete_id = athlete(admin_client, "Табенко", north)
    body = {"user_id": seed.coach.id, "preset": "none"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    assert set_level(admin_client, seed, "athlete.core", "read") == 204
    # Core data only: the overview and the history (the timeline says when they joined).
    html = _profile(coach_client, athlete_id)
    assert TAB.findall(html) == ["overview", "history"]
    assert [key for _off, key in PANEL.findall(html)] == ["overview", "history"]
    assert 'id="weight"' not in html and 'id="medical"' not in html
    assert set_level(admin_client, seed, "medical", "read") == 204
    assert set_level(admin_client, seed, "attendance", "read") == 204
    tabs = TAB.findall(_profile(coach_client, athlete_id))
    assert tabs == ["overview", "training", "health", "history"]


# ---- dashboard widgets ------------------------------------------------------------------


def _widgets(client: TestClient) -> dict[str, bool]:
    return {w["key"]: w["enabled"] for w in client.get("/api/v1/dashboard/widgets").json()}


def _shown(client: TestClient) -> list[str]:
    return re.findall(r'aria-labelledby="w-([a-z_]+)"', client.get("/").text)


def test_new_user_gets_the_default_widgets_only(admin_client: TestClient) -> None:
    widgets = _widgets(admin_client)
    assert widgets["athletes_attention"] is True and widgets["attendance_overview"] is True
    assert widgets["athletes_roster"] is False and widgets["last_backup"] is False
    assert widgets["medical_overview"] is False and widgets["recent_changes"] is False
    shown = _shown(admin_client)
    # On by default, but with no mailbox and nothing in Telegram they have nothing to say.
    assert widgets["mail_unread"] is True and widgets["telegram_unread"] is True
    assert "mail_unread" not in shown and "telegram_unread" not in shown
    assert "athletes_attention" in shown and "upcoming_tournaments" in shown
    assert "athletes_roster" not in shown and "last_backup" not in shown
    # Not a matter of choice: the first steps of a new club are always there.
    assert "first_steps" in shown and "first_steps" not in widgets
    assert "data-dashboard-customize" in admin_client.get("/").text


def test_user_switches_widgets_on_and_off(
    admin_client: TestClient, coach_client: TestClient, db: Session, seed: Seed
) -> None:
    keys = [k for k, on in _widgets(admin_client).items() if on]
    keys.remove("athletes_attention")
    keys.append("athletes_roster")
    r = admin_client.put("/api/v1/dashboard/widgets", json={"enabled": [*keys, "bogus"]})
    assert r.status_code == 200
    after = _widgets(admin_client)
    assert after["athletes_roster"] is True and after["athletes_attention"] is False
    shown = _shown(admin_client)
    assert "athletes_roster" in shown and "athletes_attention" not in shown
    # Only the differences from the defaults are stored, per user.
    pref = db.scalars(select(UserPref).where(UserPref.user_id == seed.admin.id)).one()
    assert pref.value == {"athletes_attention": False, "athletes_roster": True}
    assert db.scalars(select(UserPref).where(UserPref.user_id == seed.coach.id)).all() == []
    # Back to the defaults: the preference is removed.
    token = page_csrf(admin_client, "/dashboard/customize")
    r = admin_client.post(
        "/dashboard/customize", data={"reset": "1", "csrf_token": token}, follow_redirects=False
    )
    assert r.status_code == 303
    db.expire_all()
    assert db.scalars(select(UserPref)).all() == []
    assert _widgets(admin_client)["athletes_attention"] is True


def test_customize_form(admin_client: TestClient) -> None:
    page = admin_client.get("/dashboard/customize").text
    assert 'name="widgets" value="athletes_attention" checked' in page
    assert 'name="widgets" value="athletes_roster">' in page
    token = page_csrf(admin_client, "/dashboard/customize")
    r = admin_client.post(
        "/dashboard/customize",
        data={"widgets": ["athletes_roster", "last_backup"], "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/"
    on = [k for k, v in _widgets(admin_client).items() if v]
    assert sorted(on) == ["athletes_roster", "last_backup"]
    shown = _shown(admin_client)
    assert "last_backup" in shown and "upcoming_tournaments" not in shown


def test_widgets_a_coach_may_not_have_are_not_offered(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    body = {"user_id": seed.coach.id, "preset": "none"}
    assert admin_client.post("/api/v1/admin/permissions/preset", json=body).status_code == 200
    assert set_level(admin_client, seed, "attendance", "read") == 204
    offered = _widgets(coach_client)
    assert "attendance_overview" in offered
    assert "medical_overview" not in offered and "last_backup" not in offered
    # Asking for one anyway changes nothing.
    r = coach_client.put("/api/v1/dashboard/widgets", json={"enabled": ["last_backup"]})
    assert r.status_code == 200 and "last_backup" not in _shown(coach_client)
