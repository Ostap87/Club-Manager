"""«Загальні налаштування»: «Діє на» under every option, and the time zone as a short
list with «Інший…» (settings.md 4.1, criteria 21, 22, 24-28)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import options, timezones
from app.core.models import ClubOptionValue
from app.core.options import ClubOption, OptionKind
from tests.conftest import Seed

PAGE = "/admin/options"
ZONE = "core.timezone"


@pytest.fixture(autouse=True)
def _kyiv(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(timezones, "get_settings", lambda: SimpleNamespace(timezone="Europe/Kyiv"))
    options.reset_cache()
    yield
    options.reset_cache()


def _row(html: str, key: str) -> str:
    start = html.index(f'data-option="{key}"')
    return html[start : html.index("</li>", start)]


def _short_list(row: str) -> list[tuple[str, str]]:
    """(value, label) of the options of the time-zone select itself."""
    select = row[row.index('id="option-core-timezone"') :]
    select = select[: select.index("</select>")]
    return re.findall(r'<option value="([^"]*)"[^>]*>([^<]*)</option>', select)


def _stored(db: Session, club_id: str) -> dict[str, object]:
    db.expire_all()
    rows = db.scalars(select(ClubOptionValue).where(ClubOptionValue.club_id == club_id))
    return {r.key: r.value for r in rows}


def test_every_option_says_whom_it_affects(admin_client: TestClient) -> None:
    html = admin_client.get(PAGE).text
    rows = re.findall(r'data-option="([^"]+)"', html)
    assert ZONE in rows
    for key in rows:
        row = _row(html, key)
        assert 'class="affects' in row and "Діє на:" in row, key
        assert f'id="{_dom(key)}-affects"' in row, key
    zone = _row(html, ZONE)
    assert re.search(r"Діє на:</span> усіх користувачів клубу\.", zone)
    assert zone.count("Діє на") == 1  # the hint itself no longer says it
    assert f'aria-describedby="{_dom(ZONE)}-hint {_dom(ZONE)}-affects"' in zone
    logo = html[
        html.index("data-logo-card") : html.index("</section>", html.index("data-logo-card"))
    ]
    assert logo.count("Діє на") == 1 and 'data-affects="all"' in logo
    # The hint «i» next to the first «типово» badge only.
    assert html.count('data-hint="admin.options.hints.default"') == 1
    # Group headings are card titles.
    assert re.search(r'data-option-group>\s*<summary.*?<h2 class="fold-title">', html, re.S)


def _dom(key: str) -> str:
    return "option-" + key.replace(".", "-")


def test_api_returns_affects(admin_client: TestClient) -> None:
    listed = {o["key"]: o for o in admin_client.get("/api/v1/admin/options").json()}
    assert listed[ZONE]["affects"] == ["all"]
    assert listed["core.trash_days"]["affects"] == ["admins"]
    assert all(o["affects"] for o in listed.values())
    # The API still offers every zone that can be set, with words instead of raw names.
    labels = {c["value"]: c["label"] for c in listed[ZONE]["choices"]}
    assert labels["America/New_York"].startswith("New York (UTC")
    assert labels["Europe/Kyiv"].startswith("Київ (UTC+")


def test_an_option_without_affects_stops_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    bare = ClubOption(
        key="core.bare", kind=OptionKind.BOOL, default=False, label_key="x", hint_key="x"
    )
    monkeypatch.setattr(options, "CORE_OPTIONS", [*options.CORE_OPTIONS, bare])
    with pytest.raises(RuntimeError, match="affects is required"):
        options.declared()
    odd = ClubOption(
        key="core.odd",
        kind=OptionKind.BOOL,
        default=False,
        label_key="x",
        hint_key="x",
        affects=("aliens",),
    )
    monkeypatch.setattr(options, "CORE_OPTIONS", [*options.CORE_OPTIONS[:-1], odd])
    with pytest.raises(RuntimeError, match="not allowed"):
        options.declared()


def test_short_list_with_city_names_and_other(admin_client: TestClient) -> None:
    zone = _row(admin_client.get(PAGE).text, ZONE)
    short = _short_list(zone)
    assert len(short) <= 21
    assert short[0][0] == "Europe/Kyiv" and re.fullmatch(r"Київ \(UTC\+[23]\)", short[0][1])
    assert short[-1] == ("__other__", "Інший…")
    labels = [label for _, label in short]
    assert "UTC — всесвітній час" in labels
    assert not any("/" in label for label in labels)  # no raw name such as «Africa/Abidjan»
    # Behind «Інший…»: the parts of the world, and every city for a browser without scripts.
    assert 'name="area"' in zone and 'name="value_city"' in zone
    assert ">Америка</option>" in zone and ">Арктика</option>" in zone
    assert '<option value="America/New_York">New York (UTC' in zone
    assert 'hx-get="/admin/options/zones"' in zone and 'x-show="other"' in zone


def test_zones_of_an_area(admin_client: TestClient, coach_client: TestClient) -> None:
    r = admin_client.get("/admin/options/zones?area=america")
    assert r.status_code == 200
    found = re.findall(r'<option value="([^"]*)">([^<]*)</option>', r.text)
    assert found[0] == ("", "—")
    assert ("America/New_York", f"New York (UTC{timezones.offset('America/New_York')})") in found
    assert all(v.startswith("America/") for v, _ in found[1:])
    assert admin_client.get("/admin/options/zones?area=mars").status_code == 404
    # «—» again: only the placeholder, the cities of the last part are gone.
    for url in ("/admin/options/zones?area=", "/admin/options/zones"):
        r = admin_client.get(url)
        assert r.status_code == 200
        assert re.findall(r"<option[^>]*>[^<]*</option>", r.text) == ['<option value="">—</option>']
    assert coach_client.get("/admin/options/zones?area=america").status_code == 403


def test_save_a_city_behind_other(admin_client: TestClient, db: Session, seed: Seed) -> None:
    hx = {"HX-Request": "true"}
    r = admin_client.post(
        PAGE,
        data={
            "key": ZONE,
            "value": "__other__",
            "area": "america",
            "value_city": "America/New_York",
        },
        headers=hx,
    )
    assert r.status_code == 200, r.text
    assert _stored(db, seed.club.id) == {ZONE: "America/New_York"}
    # After a reload the stored zone is the first, selected option.
    zone = _row(admin_client.get(PAGE).text, ZONE)
    short = _short_list(zone)
    assert short[0][0] == "America/New_York" and short[0][1].startswith("New York (UTC")
    assert '<option value="America/New_York" selected>' in zone and len(short) <= 21


def test_other_without_a_city_and_not_a_zone(
    admin_client: TestClient, db: Session, seed: Seed
) -> None:
    hx = {"HX-Request": "true"}
    r = admin_client.post(
        PAGE, data={"key": ZONE, "value": "__other__", "value_city": ""}, headers=hx
    )
    assert r.status_code == 422
    assert "Оберіть місто." in r.text and 'class="field-error"' in r.text
    assert '<option value="__other__" selected>' in r.text  # the two lists stay open
    for data in ({"value": "Mars/Base"}, {"value": "__other__", "value_city": "Mars/Base"}):
        r = admin_client.post(PAGE, data={"key": ZONE, **data}, headers=hx)
        assert r.status_code == 422 and "Оберіть значення зі списку." in r.text
    assert _stored(db, seed.club.id) == {}


def test_without_scripts(admin_client: TestClient, db: Session, seed: Seed) -> None:
    """A plain form post: «Інший…» and a city, back to the page with the zone saved."""
    r = admin_client.post(
        PAGE,
        data={"key": ZONE, "value": "__other__", "area": "", "value_city": "Asia/Tokyo"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert _stored(db, seed.club.id) == {ZONE: "Asia/Tokyo"}
    r = admin_client.post(PAGE, data={"key": ZONE, "value": "__other__"}, follow_redirects=False)
    assert r.status_code == 422 and "Оберіть місто." in r.text


def test_offsets() -> None:
    from datetime import UTC, datetime

    winter = datetime(2026, 1, 15, tzinfo=UTC)
    summer = datetime(2026, 7, 15, tzinfo=UTC)
    assert timezones.offset("Europe/Kyiv", winter) == "+2"
    assert timezones.offset("Europe/Kyiv", summer) == "+3"
    assert timezones.offset("Asia/Kolkata", winter) == "+5:30"
    assert timezones.offset("America/St_Johns", winter) == "-3:30"
    assert timezones.offset("UTC", winter) == "+0"
    assert timezones.place("America/Argentina/Buenos_Aires") == "Buenos Aires"


HINT = 'data-hint="admin.options.hints.default"'


def test_the_default_hint_stays_on_its_row(admin_client: TestClient) -> None:
    """The hint «i» belongs to the first option of the page, by «типово» or by «Скинути»:
    a row redrawn alone shows it just as the whole page does, and only there."""
    html = admin_client.get(PAGE).text
    first = re.findall(r'data-option="([^"]+)"', html)[0]
    assert html.count(HINT) == 1 and HINT in _row(html, first)
    hx = {"HX-Request": "true"}
    saved = admin_client.post(PAGE, data={"key": ZONE, "value": "Europe/Lisbon"}, headers=hx)
    assert saved.status_code == 200 and HINT not in saved.text
    reset = admin_client.post(f"{PAGE}/reset", data={"key": ZONE}, headers=hx)
    assert reset.status_code == 200 and HINT not in reset.text
    refused = admin_client.post(PAGE, data={"key": first, "value": "no-such"}, headers=hx)
    assert refused.status_code == 422 and HINT in refused.text

    listed = {o["key"]: o for o in admin_client.get("/api/v1/admin/options").json()}
    other = next(
        c["value"] for c in listed[first]["choices"] if c["value"] != listed[first]["value"]
    )
    put = admin_client.put("/api/v1/admin/options", json={"key": first, "value": other})
    assert put.status_code == 200, put.text
    html = admin_client.get(PAGE).text
    row = _row(html, first)
    assert html.count(HINT) == 1 and "data-option-reset" in row and HINT in row


def test_an_overlong_city_is_refused_in_the_row(admin_client: TestClient) -> None:
    hx = {"HX-Request": "true"}
    data = {"key": ZONE, "value": "__other__", "value_city": "A" * 500}
    r = admin_client.post(PAGE, data=data, headers=hx)
    assert r.status_code == 422 and "Оберіть місто." in r.text
    r = admin_client.post(PAGE, data=data, follow_redirects=False)
    assert r.status_code == 422 and "Оберіть місто." in r.text
