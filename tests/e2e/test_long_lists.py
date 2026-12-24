"""The long lists of the staff on a phone: a row is the name and what matters, a tap or
the keyboard opens the rest and its actions; a day of the schedule, the steps of the
export, the groups of «Що бачать тренери»."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.conftest import club_day
from tests.e2e.test_smaller_pages import OVERFLOW, PHONE, SCREENS
from tests.e2e.test_smaller_pages import phone as phone
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

TODAY = club_day()
PAGES = (
    "/membership?tab=all",
    "/membership/summary",
    "/insurance",
    "/shop",
    "/shop/orders?status=all",
    "/schedule",
    "/athletes",
    "/grading?show=all",
    "/results",
    "/exchange/export",
    "/admin/interface",
    "/reports?k=contacts",
)


def _api(page: Page, path: str, body: dict[str, Any]) -> dict[str, Any]:
    csrf = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    r = page.request.post(f"/api/v1/{path}", data=body, headers={"X-CSRF-Token": csrf})
    assert r.ok, r.text()
    return dict(r.json())


def _athletes(page: Page, prefix: str, count: int) -> list[str]:
    base = {"first_name": "Іван", "birth_date": "1994-05-06"}
    return [
        str(_api(page, "athletes", {**base, "last_name": f"{prefix}{n:02}"})["id"])
        for n in range(count)
    ]


def _debts(page: Page, prefix: str, count: int) -> None:
    plan = _api(
        page,
        "membership/plans",
        {"name": f"Місяць {prefix}", "price": "900", "duration_months": 1},
    )
    for a in _athletes(page, prefix, count):
        body = {"athlete_id": a, "plan_id": plan["id"], "start_date": TODAY.isoformat()}
        _api(page, "membership", body)


def test_a_membership_row_opens_and_a_refused_payment_keeps_it_open(phone: Page) -> None:
    _debts(phone, "Рядок", 22)
    phone.goto("/membership?tab=debtors")
    assert phone.evaluate(SCREENS) <= 3
    assert phone.evaluate(OVERFLOW) <= 0
    phone.locator("[data-pager-next]").tap()
    expect(phone).to_have_url(re.compile(r"tab=debtors&page=2$"))
    row = phone.locator("tr").filter(has=phone.locator(".row-toggle")).last
    pay = row.locator("[aria-haspopup=dialog]")
    expect(pay).to_be_hidden()
    # A tap by coordinates does not scroll by itself (a notice above moves the list down).
    row.locator(".row-head").evaluate("el => el.scrollIntoView({block: 'center'})")
    head = row.locator(".row-head").bounding_box()
    assert head is not None and head["height"] >= 44
    # The whole head opens the row, except the link of the name on a wide screen.
    phone.touchscreen.tap(head["x"] + head["width"] / 2, head["y"] + head["height"] - 6)
    expect(pay).to_be_visible()
    # By keyboard as well.
    row.locator(".row-toggle > summary").press("Enter")
    expect(pay).to_be_hidden()
    row.locator(".row-toggle > summary").press("Enter")
    pay.tap()
    dialog = phone.locator("dialog[open]")
    dialog.locator("[name=amount]").fill("abc")
    dialog.locator("button[type=submit]").tap()
    expect(phone).to_have_url(re.compile(r"tab=debtors&page=2"))
    expect(phone.locator("[data-pay-refused]")).to_be_visible()


def test_the_desktop_table_stays_a_table(browser: Browser, base_url: str) -> None:
    context = browser.new_context(base_url=base_url, viewport={"width": 1280, "height": 800})
    page = context.new_page()
    login(page)
    _debts(page, "Стіл", 1)
    page.goto("/membership?tab=debtors&page=all")
    row = page.locator("tr", has_text="Стіл00")
    expect(row.locator("td").last).to_be_visible()
    expect(row.locator(".row-toggle")).to_be_hidden()
    expect(page.locator(".row-list thead")).to_be_visible()
    assert page.evaluate(OVERFLOW) <= 0
    context.close()


def test_the_schedule_opens_today_and_the_day_of_a_link(phone: Page) -> None:
    token = phone.request.get("/api/v1/auth/me").json()["csrf_token"]
    phone.request.post(
        "/admin/member-clubs",
        form={"name": "Розкладний", "color": "blue", "sort_order": "1", "csrf_token": token},
    )
    clubs = phone.request.get("/api/v1/member-clubs").json()
    home = next(c for c in clubs if c["name"] == "Розкладний")
    me = phone.request.get("/api/v1/auth/me").json()["id"]
    group = _api(
        phone, "groups", {"name": "Ранок", "member_club_id": home["id"], "coach_user_id": me}
    )
    for weekday in range(1, 8):
        slot = {"weekday": weekday, "starts_at": "09:00", "ends_at": "10:00"}
        _api(phone, f"groups/{group['id']}/slots", slot)
    phone.goto("/schedule")
    day = phone.locator(f"#day-{TODAY}")
    expect(day.locator(".phone-fold-body")).to_be_visible()
    expect(phone.locator(".phone-fold-body:visible")).to_have_count(1)
    monday = TODAY - timedelta(days=TODAY.isoweekday() - 1)
    other = monday if monday != TODAY else monday + timedelta(days=1)
    phone.locator(f"#day-{other} .row-toggle > summary").tap()
    expect(phone.locator(f"#day-{other} .phone-fold-body")).to_be_visible()
    phone.goto(f"/schedule?day={other}")
    expect(phone.locator(f"#day-{other} .phone-fold-body")).to_be_visible()
    expect(day.locator(".phone-fold-body")).to_be_hidden()


def test_the_export_has_two_steps(phone: Page) -> None:
    _athletes(phone, "Пакет", 2)
    phone.goto("/exchange/export")
    expect(phone.locator("[name=athletes]:checked")).to_have_count(0)
    expect(phone.get_by_placeholder("Пошук за ім'ям")).to_be_hidden()
    phone.locator("[name=athletes]").first.check()
    with phone.expect_download() as got:
        phone.locator("button[value=export]").last.tap()
    assert got.value.suggested_filename.endswith(".gce")


def test_the_sections_for_coaches_are_grouped_as_the_menu(phone: Page) -> None:
    phone.goto("/admin/interface")
    group = phone.locator("#ui-group-athletes")
    section = group.locator("details").first
    expect(section).to_be_hidden()
    group.locator("> summary").tap()
    expect(section).to_be_visible()
    # An old link to a section opens its group too.
    name = section.get_attribute("id")
    phone.goto("/admin/ranks")
    phone.goto(f"/admin/interface#{name}")
    expect(section).to_have_attribute("open", "")
    expect(group).to_have_attribute("open", "")


@pytest.mark.parametrize("width", [390, 320])
def test_no_page_scrolls_sideways(phone: Page, width: int) -> None:
    # Numbers with their copy button and messengers: the widest thing that does not wrap.
    # Without an own number the one of a parent stands in the right column of the row.
    parent = {"name": "Марія", "relation": "mother", "phone": f"+380671113{width}"}
    person = {"first_name": "Іван", "birth_date": "1994-05-06"}
    _api(phone, "athletes", {**person, "last_name": f"Номер{width}", "parents": [parent]})
    phone.set_viewport_size({"width": width, "height": 844})
    for path in PAGES:
        phone.goto(path)
        assert phone.evaluate(OVERFLOW) <= 0, path
        # Neither does a table inside its card, also with every row open.
        inside = phone.evaluate(
            "() => { document.querySelectorAll('.row-toggle').forEach(d => { d.open = true });"
            " return [...document.querySelectorAll('.table-scroll:has(.row-list)')]"
            ".filter(e => e.scrollWidth > e.clientWidth + 1).length }"
        )
        assert inside == 0, path
        assert phone.evaluate(OVERFLOW) <= 0, path


def test_the_export_says_what_really_goes(phone: Page) -> None:
    _athletes(phone, "Слово", 3)
    phone.goto("/exchange/export")
    said = phone.locator("[data-fields-chosen]")
    chosen = phone.locator("[data-chosen]")
    expect(chosen).to_have_text("Вибрано: 0")
    expect(phone.get_by_text("Спочатку вибрано:")).to_be_hidden()
    # Every change of the fields and of the files is in the line at once.
    phone.locator("#x-columns > summary").tap()
    names = phone.locator("[name=columns]").evaluate_all(
        "els => { els.forEach(e => { if (!e.checked) e.click() });"
        " return els.map(e => e.dataset.name) }"
    )
    files = phone.locator("[name=files]").evaluate_all(
        "els => { els.slice(0, 1).forEach(e => e.click());"
        " return els.slice(0, 1).map(e => e.dataset.name) }"
    )
    assert names and files
    expect(said.locator("[data-ticks-names]")).to_have_text(", ".join([*names, *files]))
    phone.locator("[name=columns], [name=files]").evaluate_all(
        "els => els.forEach(e => { if (e.checked) e.click() })"
    )
    expect(said.locator("[data-ticks-names]")).to_have_text("Поки нічого не вибрано.")

    # Back from another page: the browser ticks the boxes again, the number follows them.
    phone.locator("[data-athlete]").nth(0).check()
    phone.locator("[data-athlete]").nth(1).check()
    expect(chosen).to_have_text("Вибрано: 2")
    phone.goto("/insurance")
    phone.go_back()
    count = phone.locator("[data-athlete]:checked").count()
    expect(chosen).to_have_text(f"Вибрано: {count}")
    ticked = phone.locator("[name=columns]:checked, [name=files]:checked").evaluate_all(
        "els => els.map(e => e.dataset.name).join(', ')"
    )
    expect(said.locator("[data-ticks-names]")).to_have_text(ticked or "Поки нічого не вибрано.")


def test_a_refused_field_of_a_closed_row_opens_it(phone: Page) -> None:
    _athletes(phone, "Пароль", 1)
    phone.goto("/exchange/export")
    phone.locator("[data-athlete]").first.check()
    fold = phone.locator("#x-pass")
    fold.locator("> summary").tap()
    phone.locator("#x-passphrase").press_sequentially("short")
    fold.locator("> summary").tap()
    expect(phone.locator("#x-passphrase")).to_be_hidden()
    phone.locator("button[value=export]").last.tap()
    expect(phone.locator("#x-passphrase")).to_be_visible()
    expect(phone.locator("#x-passphrase")).to_be_focused()
    # The same for a row of a list and a part of a page that fold on a phone only.
    phone.goto("/results")
    opened = phone.evaluate(
        "() => { const part = document.createElement('div'); part.className = 'phone-fold';"
        " part.innerHTML = '<details class=row-toggle></details><form><input required></form>';"
        " document.body.append(part); part.querySelector('form').reportValidity();"
        " return part.querySelector('details').open }"
    )
    assert opened


def test_the_export_without_scripts_says_nothing_false(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        base_url=base_url, viewport=PHONE, locale="uk-UA", java_script_enabled=False
    )
    page = context.new_page()
    login(page)
    page.goto("/exchange/export")
    expect(page.get_by_text("Спочатку вибрано:")).to_be_visible()
    # A number that nobody would update is not shown.
    expect(page.locator("[data-chosen]")).to_be_hidden()
    context.close()


def test_the_name_of_a_row_is_a_tap_away(phone: Page) -> None:
    _debts(phone, "Назва", 1)
    phone.goto("/membership/summary")
    row = phone.locator("[data-summary-debtors] tbody tr", has_text="Назва00")
    link = row.locator("[data-open-row]")
    expect(link).to_be_hidden()
    row.locator(".row-toggle > summary").tap()
    link.tap()
    expect(phone).to_have_url(re.compile(r"/membership/[0-9A-Z]{26}$"))
    # Whatever link the closed head of a row covers is repeated inside the opened row.
    for path in PAGES:
        phone.goto(path)
        lost = phone.evaluate(
            "() => { document.querySelectorAll('.row-toggle').forEach(d => { d.open = true });"
            " return [...document.querySelectorAll('.row-list tbody tr')].filter(tr => {"
            " const head = tr.querySelector('td:has(> .row-toggle)');"
            " const inside = [...tr.querySelectorAll('td:not(:has(> .row-toggle)) a')]"
            ".filter(a => a.offsetParent).map(a => a.getAttribute('href').split('#')[0]);"
            " return [...head.querySelectorAll('a')].some(a =>"
            " !inside.includes(a.getAttribute('href').split('#')[0])) }).length }"
        )
        assert lost == 0, path
