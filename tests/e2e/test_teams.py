"""Teams through the browser: create a team, add two athletes, add a travel leg,
download the CSV and open the print sheet."""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_smoke import create_athlete, login

pytestmark = pytest.mark.e2e


def test_team_roster_logistics_csv_and_print(page: Page, tmp_path: Path) -> None:
    login(page)
    today = server_day()
    birth = date(today.year - 20, 3, 3).isoformat()
    create_athlete(page, "Командний", "Перший", birth)
    create_athlete(page, "Командний", "Другий", birth)

    page.goto("/teams/new")
    page.fill("#f-name", "Виїзд E2E")
    page.fill("#f-starts_on", (today + timedelta(days=10)).isoformat())
    page.locator("form button[type=submit]").last.click()
    expect(page).to_have_url(re.compile(r"/teams/[0-9A-Z]{26}$"))

    # A new team has nobody yet, so the add form is already open.
    expect(page.locator("#roster-add")).to_have_attribute("open", "")
    page.fill("#p-q", "Командний")
    expect(page.locator("[data-candidate]")).to_have_count(2)
    for box in page.locator("[data-candidate]").all():
        box.check()
    page.locator("[data-add-selected]").click()
    expect(page.locator("[data-member]")).to_have_count(2)
    expect(page.locator("[data-roster]").first).to_contain_text("Командний")

    page.locator("summary", has_text="Додати етап").click()
    page.fill("#nl-title", "Збір біля залу")
    page.fill("#nl-start", f"{today + timedelta(days=10)}T07:00")
    page.locator("button[type=submit]", has_text="Додати етап").click()
    expect(page.locator("[data-leg]")).to_have_count(1)
    expect(page.locator("[data-legs]")).to_contain_text("Збір біля залу")

    with page.expect_download() as info:
        page.locator("[data-csv]").click()
    download = info.value
    assert re.fullmatch(r"team-vyizd-e2e-\d{8}\.csv", download.suggested_filename)
    target = tmp_path / download.suggested_filename
    download.save_as(target)
    raw = target.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert "Командний" in raw.decode("utf-8-sig")

    page.goto(page.url.split("#")[0] + "/print")
    expect(page.locator("[data-print-row]")).to_have_count(2)
    expect(page.locator("[data-print-sheet]")).to_contain_text("Командний")
    expect(page.locator("[data-print]")).to_be_visible()
    expect(page.locator(".sidebar")).to_have_count(0)


def test_the_number_of_chosen_follows_the_boxes(page: Page) -> None:
    login(page)
    today = server_day()
    birth = date(today.year - 20, 3, 3).isoformat()
    for first in ("Перший", "Другий"):
        create_athlete(page, "Лічений", first, birth)
    page.goto("/teams/new")
    page.fill("#f-name", "Лічильник")
    page.fill("#f-starts_on", (today + timedelta(days=10)).isoformat())
    page.locator("form button[type=submit]").last.click()
    expect(page.locator("#roster-add")).to_have_attribute("open", "")
    boxes, add = page.locator("[data-candidate]"), page.locator("[data-add-selected]")
    expect(add).to_be_disabled()
    ours = page.locator("#picker li").filter(has_text="Лічений").get_by_role("checkbox")
    ours.nth(0).check()
    ours.nth(1).check()
    expect(add).to_contain_text("(2)")

    # Back: the browser ticks the boxes again, the number and the button follow them.
    page.goto("/insurance")
    page.go_back()
    expect(ours.nth(1)).to_be_checked()
    count = page.locator("[data-candidate]:checked").count()
    assert count == 2
    expect(add).to_contain_text("(2)")
    expect(add).to_be_enabled()

    # The search keeps the ticked ones, found or not.
    page.fill("#p-q", "Немає Такого")
    expect(page.locator("#picker")).to_contain_text("Немає спортсменів")
    expect(page.locator("[data-candidate]:checked")).to_have_count(2)
    page.fill("#p-q", "Лічений")
    expect(boxes).to_have_count(2)
    expect(page.locator("[data-candidate]:checked")).to_have_count(2)
    boxes.nth(0).uncheck()
    expect(add).to_contain_text("(1)")
    page.locator("#picker input[type=checkbox]").first.check()  # all of them
    expect(add).to_contain_text("(2)")
    add.click()
    expect(page.locator("[data-member]")).to_have_count(2)

    # The way back is the list as it was filtered.
    page.goto("/teams?q=Лічильник&when=upcoming")
    page.locator("#results a[href^='/teams/']").filter(has_text="Лічильник").first.click()
    page.wait_for_url(re.compile(r"/teams/\w+$"))
    page.locator("a.breadcrumb").first.click()
    expect(page.locator("#q")).to_have_value("Лічильник")
