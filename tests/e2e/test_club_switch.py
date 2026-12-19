"""The club menu of the top bar in the browser (roles.md section 10.1): the
super-administrator moves his session to another club and back by the keyboard."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

OTHER = "01E2ECLVBSW1TCH00000000000"


def _other_club(e2e_data: Path, add: bool) -> None:
    db = sqlite3.connect(e2e_data / "scm.db")
    try:
        if add:
            db.execute(
                "INSERT INTO club (id, name, slug, settings, created_at, updated_at)"
                " VALUES (?, 'E2E Second Club', 'e2e-second', '{}', '2026-01-01 00:00:00',"
                " '2026-01-01 00:00:00')",
                (OTHER,),
            )
        else:
            for table in ("user_session", "user_pref"):
                db.execute(f"DELETE FROM {table} WHERE club_id = ?", (OTHER,))  # noqa: S608
            db.execute("DELETE FROM club WHERE id = ?", (OTHER,))
        db.commit()
    finally:
        db.close()


def test_switch_club_from_the_menu(page: Page, e2e_data: Path) -> None:
    _other_club(e2e_data, add=True)
    try:
        login(page)
        page.goto("/athletes")
        trigger = page.locator("#club-menu-btn")
        menu = page.locator("#club-menu")
        expect(menu).to_be_hidden()
        trigger.focus()
        page.keyboard.press("ArrowDown")
        expect(menu).to_be_visible()
        # The menu opens on the current club, checked; the arrows move to the other one.
        current = page.locator("#club-menu [aria-checked=true]")
        expect(current).to_be_focused()
        page.keyboard.press("ArrowDown")
        other = page.locator(f"[data-club-choice='{OTHER}']")
        expect(other).to_be_focused()
        page.keyboard.press("Enter")
        expect(page).to_have_url(page.url.split("/athletes")[0] + "/")
        expect(page.locator(".topbar-name, .sidebar").first).to_contain_text("E2E Second Club")
        expect(page.locator(f"[data-club-choice='{OTHER}']")).to_have_attribute(
            "aria-checked", "true"
        )
        # And back with the mouse.
        page.locator("#club-menu-btn").click()
        page.locator("#club-menu [aria-checked=false]").click()
        expect(page.locator(f"[data-club-choice='{OTHER}']")).to_have_attribute(
            "aria-checked", "false"
        )
    finally:
        _other_club(e2e_data, add=False)
