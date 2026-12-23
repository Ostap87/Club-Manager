"""«Функції програми» in a browser: after a switch the page reloads and the focus is
back on the same switch, both when it asks first (off) and when it does not (on)."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import open_folds
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

SWITCH = '[data-function-switch="medical:coach"]'


def test_the_focus_comes_back_to_the_switch(page: Page) -> None:
    login(page)
    page.goto("/admin/modules")
    open_folds(page)
    switch = page.locator(SWITCH)
    expect(switch).to_have_attribute("aria-checked", "true")
    try:
        switch.click()
        page.locator("[data-confirm-dialog-ok]").click()
        expect(switch).to_have_attribute("aria-checked", "false")
        expect(switch).to_be_focused()
        assert "#" not in page.url
        switch.click()  # switching on does not ask
        expect(switch).to_have_attribute("aria-checked", "true")
        expect(switch).to_be_focused()
    finally:
        # The club is shared by the tests of the session: the switch goes back on.
        page.goto("/admin/modules")
        open_folds(page)
        if page.locator(SWITCH).get_attribute("aria-checked") == "false":
            page.locator(SWITCH).click()
    expect(page.locator(SWITCH)).to_have_attribute("aria-checked", "true")
