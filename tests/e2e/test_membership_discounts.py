"""Discounts in a browser: the offer follows the athlete and the price typed, unticking it
sticks, the total is stored; nothing scrolls sideways on a phone. With ``SCM_SHOTS`` set
to a folder the pages are also saved there as pictures (synthetic people only)."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e
SETTINGS = "/admin/membership-discounts"
LONG = "Довгопрізвищенко-Надзвичайна"


def _post(page: Page, url: str, body: dict[str, object]) -> str:
    """A record through the API with the page's own session."""
    made = page.evaluate(
        """async ([url, body]) => {
            const token = document.querySelector('meta[name=csrf-token]')?.content
                || document.querySelector('[name=csrf_token]')?.value || '';
            const r = await fetch(url, {method: 'POST', body: JSON.stringify(body),
                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': token}});
            return [r.status, await r.json()];
        }""",
        [url, body],
    )
    assert made[0] == 201, made
    return str(made[1]["id"])


def _shot(page: Page, name: str) -> None:
    folder = os.environ.get("SCM_SHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(folder) / f"{name}.png"), full_page=True)


def _fits(page: Page) -> None:
    wide = page.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert wide <= 0


def test_the_offer_follows_the_form(page: Page) -> None:
    login(page)
    page.goto("/account/password")  # a page with the session's token
    mother = {"name": "Мати Тестова", "relation": "mother", "phone": "+380670000001"}
    people = []
    for first in ("Перша", "Друга"):
        body = {"last_name": LONG, "first_name": first, "birth_date": "1999-05-05"}
        people.append(_post(page, "/api/v1/athletes", {**body, "parents": [mother]}))
    stranger = {"last_name": "Чужа", "first_name": "Дитина", "birth_date": "1999-05-05"}
    other = _post(page, "/api/v1/athletes", stranger)
    plan = {"name": "Дитячий зі знижкою", "price": "1200", "duration_months": 1}
    plan_id = _post(page, "/api/v1/membership/plans", plan)

    page.goto(SETTINGS)
    form = page.locator("form[action$='/rules']")
    form.locator("[name=name]").fill("Друга дитина")
    form.locator("[name=value]").fill("10")
    form.locator("button[type=submit]").click()
    expect(page.locator("[data-discount-rule]")).to_have_count(1)
    _shot(page, "settings-light")

    page.goto("/membership/new")
    offer = page.locator("[data-discount-offer]")
    page.select_option("#ms-plan", plan_id)
    page.select_option("#ms-athlete", other)
    page.wait_for_load_state("networkidle")
    expect(offer).to_have_count(0)
    page.select_option("#ms-athlete", people[1])
    calc = page.locator("[data-discount-calc]")
    expect(calc).to_contain_text(re.compile(r"1\s080"))
    page.fill("#ms-price", "1000")
    expect(calc).to_contain_text("900")
    # A refusal survives another change of the form.
    page.uncheck("#ms-discount")
    page.fill("#ms-price", "1200")
    expect(calc).to_contain_text(re.compile(r"1\s080"))
    expect(page.locator("#ms-discount")).not_to_be_checked()
    # ... a moment without an offer ...
    page.fill("#ms-price", "0")
    expect(offer).to_have_count(0)
    page.fill("#ms-price", "1100")
    expect(calc).to_contain_text("990")
    expect(page.locator("#ms-discount")).not_to_be_checked()
    page.check("#ms-discount")
    page.wait_for_load_state("networkidle")
    # ... and an answer that was on its way when the box was unticked.
    page.evaluate(
        """document.addEventListener('htmx:xhr:loadstart',
            () => setTimeout(() => document.querySelector('#ms-discount').click(), 0),
            {once: true})"""
    )
    page.fill("#ms-price", "1200")
    expect(calc).to_contain_text(re.compile(r"1\s080"))
    expect(page.locator("#ms-discount")).not_to_be_checked()
    page.check("#ms-discount")
    page.fill("#ms-start", server_day().isoformat())
    page.wait_for_load_state("networkidle")

    dark = "document.documentElement.classList.toggle('dark', {})"
    for width, height in ((390, 844), (360, 740)):
        page.set_viewport_size({"width": width, "height": height})
        _fits(page)
        _shot(page, f"form-phone-{width}")
    page.set_viewport_size({"width": 1280, "height": 900})
    _shot(page, "form-light")
    page.evaluate(dark.format("true"))
    _shot(page, "form-dark")
    page.evaluate(dark.format("false"))
    page.locator("#ms-form button[type=submit]").click()
    expect(page).to_have_url(re.compile(r"/membership/[0-9A-Z]{26}$"))
    expect(page.locator("[data-discount-stored]")).to_contain_text(re.compile(r"1\s080"))
    _shot(page, "membership-light")

    for width, height in ((390, 844), (360, 740)):
        page.set_viewport_size({"width": width, "height": height})
        _fits(page)
        _shot(page, f"membership-phone-{width}")
    page.goto(SETTINGS)
    page.locator("[data-discount-rule] summary").click()
    page.locator("details:has([data-families]) summary").click()
    _fits(page)
    _shot(page, "settings-phone-360")
    page.set_viewport_size({"width": 1280, "height": 900})
    page.evaluate(dark.format("true"))
    _shot(page, "settings-dark")
