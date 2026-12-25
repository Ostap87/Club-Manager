"""A long name of a membership without a space fits a phone of 360 px, on every page that
shows it."""

from __future__ import annotations

from datetime import timedelta

import pytest
from playwright.sync_api import Browser, Page

from tests.e2e.conftest import server_day
from tests.e2e.test_attendance_scanner import _join
from tests.e2e.test_family import PHONE
from tests.e2e.test_membership_discounts import _post, _shot
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PLAN = "Надзвичайнодовгийабонементнавсітренуваннятижнябезобмежень"
# Not ``innerWidth``: on a phone it grows together with a page that is too wide.
WIDE = """() => {
    const width = document.documentElement.clientWidth;
    const over = [...document.querySelectorAll('main *')].filter(e => {
        const r = e.getBoundingClientRect();
        return r.width && r.right > width + 1 && getComputedStyle(e).position !== 'fixed'
            && !e.closest('.overflow-x-auto, .table-scroll, .tabs, [role=tablist]');
    });
    return [document.documentElement.scrollWidth - width,
        over.slice(0, 3).map(e => e.outerHTML.slice(0, 160))];
}"""


def test_a_long_plan_name_fits_a_phone(browser: Browser, live_server: str) -> None:
    context = browser.new_context(base_url=live_server, **PHONE)
    page = context.new_page()
    login(page)
    page.goto("/account/password")  # a page with the session's token
    body = {"last_name": "Абонементенко", "first_name": "Тест", "birth_date": "1999-05-05"}
    athlete = _post(page, "/api/v1/athletes", body)
    plan = {"name": PLAN, "price": "1200", "duration_months": 1}
    plan_id = _post(page, "/api/v1/membership/plans", plan)
    today = server_day()

    def membership(start: int, end: int) -> str:
        dates = {
            "start_date": (today + timedelta(days=start)).isoformat(),
            "end_date": (today + timedelta(days=end)).isoformat(),
        }
        return _post(
            page, "/api/v1/membership", {"athlete_id": athlete, "plan_id": plan_id, **dates}
        )

    membership(-70, -41)  # owed
    now = membership(-25, 3)
    membership(4, 33)
    _post(page, f"/api/v1/membership/{now}/payments", {"amount": "100"})
    invited = {"relation": "self", "display_name": "Гість"}
    made = page.evaluate(
        """async ([url, body]) => {
            const token = document.querySelector('meta[name=csrf-token]')?.content
                || document.querySelector('[name=csrf_token]')?.value || '';
            const r = await fetch(url, {method: 'POST', body: JSON.stringify(body),
                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': token}});
            return await r.json();
        }""",
        [f"/api/v1/athletes/{athlete}/account/invitations", invited],
    )
    wide: list[str] = []

    def look(who: Page, address: str, *, named: bool = True) -> None:
        answer = who.goto(address)
        assert answer and answer.ok, address
        if named:
            assert PLAN in who.content(), address
        # What is folded on a phone is opened: the name may be inside.
        who.evaluate(
            "document.querySelectorAll('main [aria-expanded=false]').forEach(b =>"
            " b.matches('[aria-haspopup]') || b.click());"
            "document.querySelectorAll('main details').forEach(d => { d.open = true })"
        )
        who.wait_for_timeout(300)
        assert who.evaluate("document.documentElement.clientWidth") == 360
        found = who.evaluate(WIDE)
        if found[0] > 0 or found[1]:
            wide.append(f"{address}: {found}")
        _shot(who, "plan-" + address.strip("/").replace("/", "-").replace("?", "-")[:40])

    for address in (
        f"/membership/{now}",
        f"/membership/new?renew={now}",
        f"/membership/new?athlete_id={athlete}",
        "/membership",
        "/membership?tab=expiring",
        "/membership?tab=debtors",
        "/membership/summary",
        "/membership/renewals",
        "/admin/membership-plans",
        "/admin/membership-discounts",
        f"/athletes/{athlete}",
    ):
        look(page, address, named=address.startswith((f"/membership/{now}", "/admin/membership-p")))
    cabinet = _join(browser, live_server, str(made["url"]), "plan.long", **PHONE)
    try:
        look(cabinet, "/my", named=False)
        look(cabinet, "/my/payment")
    finally:
        cabinet.context.close()
        context.close()
    assert not wide, "\n".join(wide)
