"""A parent on a phone: says that the child will not come, sends the photos of a certificate
and of a policy, asks to take part in a tournament and chooses whose tournaments to follow;
the staff see the notice, confirm the photos and answer the request."""

from __future__ import annotations

import io
from collections.abc import Iterator
from datetime import timedelta

import pytest
from PIL import Image
from playwright.sync_api import Browser, BrowserContext, Page, expect

from tests.e2e.conftest import server_day
from tests.e2e.test_attendance import _api
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PASSWORD = "Cabinet-Requests-2026"


def _club(page: Page, name: str) -> str:
    token = page.request.get("/api/v1/auth/me").json()["csrf_token"]
    page.request.post(
        "/admin/member-clubs",
        form={"name": name, "color": "blue", "sort_order": "8", "csrf_token": token},
        max_redirects=0,
    )
    clubs = page.request.get("/api/v1/member-clubs").json()
    return next(str(c["id"]) for c in clubs if c["name"] == name)


@pytest.fixture
def phone(page: Page, browser: Browser, live_server: str) -> Iterator[Page]:
    login(page)
    me = page.request.get("/api/v1/auth/me").json()
    own, other = _club(page, "Запитний"), _club(page, "Сусідній")
    today = server_day()
    child = _api(
        page,
        "POST",
        "/api/v1/athletes",
        {
            "last_name": "Запитенко",
            "first_name": "Святослава",
            "birth_date": f"{today.year - 9}-01-01",
            "member_club": own,
            "emergency_name": "Олена",
            "emergency_phone": "+380671112244",
        },
    )
    group = _api(
        page,
        "POST",
        "/api/v1/groups",
        {"name": "Запитна", "member_club_id": own, "coach_user_id": me["id"]},
    )
    _api(
        page,
        "POST",
        f"/api/v1/groups/{group['id']}/slots",
        {
            "weekday": (today + timedelta(days=1)).isoweekday(),
            "starts_at": "17:00",
            "ends_at": "18:00",
            "started_on": (today - timedelta(days=7)).isoformat(),
        },
    )
    joined = page.request.post(
        f"/api/v1/groups/{group['id']}/members",
        data={"athlete_ids": [child["id"]]},
        headers={"X-CSRF-Token": me["csrf_token"]},
    )
    assert joined.ok, joined.text()
    for name, club in (("Кубок Запитного", own), ("Кубок Сусіднього", other)):
        start = (today + timedelta(days=20)).isoformat()
        _api(
            page,
            "POST",
            "/api/v1/tournaments",
            {"name": name, "starts_on": start, "member_club_id": club},
        )
    invitation = _api(
        page,
        "POST",
        f"/api/v1/athletes/{child['id']}/account/invitations",
        {"relation": "parent", "display_name": "Олена"},
    )
    context: BrowserContext = browser.new_context(
        base_url=live_server,
        viewport={"width": 320, "height": 568},
        is_mobile=True,
        has_touch=True,
    )
    cabinet = context.new_page()
    cabinet.goto(str(invitation["url"]))
    cabinet.fill("[name=display_name]", "Олена")
    cabinet.fill("[name=username]", "e2e.requests")
    cabinet.fill("[name=password]", PASSWORD)
    cabinet.fill("[name=password2]", PASSWORD)
    cabinet.locator("form button[type=submit]").first.click()
    cabinet.wait_for_url("**/my**")
    yield cabinet
    context.close()


def _fits(page: Page) -> None:
    over = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    assert page.evaluate(over) <= 0, page.url


def test_a_parent_asks_from_the_phone(page: Page, phone: Page) -> None:
    # "Will not come": one tap, a reason, own words.
    phone.goto("/my/absence")
    _fits(phone)
    expect(phone.locator("[data-absence-coming] a").first).to_be_visible()
    phone.goto("/my")
    _fits(phone)
    skip = phone.locator("[data-portal-action=open]")
    box = skip.bounding_box()
    assert box is not None and box["height"] >= 44
    skip.tap()
    expect(phone.get_by_label("Сімейні справи")).to_be_visible()
    _fits(phone)
    phone.get_by_label("Сімейні справи").check()
    phone.locator("[name=note]").fill("Їдемо до бабусі")
    phone.get_by_role("button", name="Надіслати тренеру").tap()
    expect(phone.get_by_role("button", name="Усе-таки прийду")).to_be_visible()
    phone.goto("/my")
    _fits(phone)
    expect(phone.locator("[data-portal-action=done]")).to_contain_text("Попередили")

    page.goto("/absences")
    notice = page.locator("[data-absence-staff] a", has_text="Запитенко")
    expect(notice).to_contain_text("Сімейні справи: Їдемо до бабусі")

    # The photo of a certificate goes off as soon as it is chosen.
    phone.goto("/my/medical")
    _fits(phone)
    picture = io.BytesIO()
    Image.new("RGB", (600, 800), "white").save(picture, "JPEG")
    phone.locator("[data-medical-send] input[type=file]").set_input_files(
        {"name": "photo.jpg", "mimeType": "image/jpeg", "buffer": picture.getvalue()}
    )
    expect(phone.locator("[data-medical-upload=pending]")).to_be_visible()

    page.goto("/medical")
    page.locator("[data-medical-uploads] a", has_text="Запитенко").click()
    today = server_day()
    page.fill("[name=issued_on]", today.isoformat())
    page.fill("[name=valid_until]", (today + timedelta(days=365)).isoformat())
    page.get_by_role("button", name="Підтвердити довідку").click()
    page.wait_for_load_state()
    phone.goto("/my/medical")
    expect(phone.locator("[data-medical-upload=pending]")).to_have_count(0)
    expect(phone.locator("main")).to_contain_text("Дійсна")

    # The photo of a policy, with the last day the family knows.
    phone.goto("/my/insurance")
    _fits(phone)
    until = (today + timedelta(days=200)).isoformat()
    phone.fill("[name=valid_until]", until)
    phone.locator("[data-insurance-send] input[type=file]").set_input_files(
        {"name": "photo.jpg", "mimeType": "image/jpeg", "buffer": picture.getvalue()}
    )
    expect(phone.locator("[data-insurance-upload=pending]")).to_be_visible()
    _fits(phone)
    page.goto("/insurance")
    page.locator("[data-insurance-uploads] a", has_text="Запитенко").click()
    expect(page.locator("[name=valid_until]")).to_have_value(until)
    page.fill("[name=provider]", "Демо-Страх")
    page.get_by_role("button", name="Підтвердити поліс").click()
    page.wait_for_load_state()
    phone.goto("/my/insurance")
    expect(phone.locator("main")).to_contain_text("Чинна")

    # The tournaments of the own club at once, those of another one when asked for.
    phone.goto("/my/tournaments")
    _fits(phone)
    expect(phone.locator("[data-coming]", has_text="Кубок Запитного")).to_be_visible()
    foreign = phone.locator("[data-coming]", has_text="Кубок Сусіднього")
    expect(foreign).to_have_count(0)
    phone.get_by_label("Сусідній").check()
    phone.get_by_role("button", name="Зберегти").tap()
    expect(foreign).to_be_visible()

    # "I want to take part": a button, a few words, and the answer of the staff.
    cup = phone.locator("[data-coming]", has_text="Кубок Запитного")
    ask = cup.locator("[data-ask] summary")
    box = ask.bounding_box()
    assert box is not None and box["height"] >= 44
    ask.tap()
    cup.locator("[name=note]").fill("Приїдемо самі")
    _fits(phone)
    cup.get_by_role("button", name="Надіслати заявку").tap()
    expect(cup).to_contain_text("Заявку надіслано, чекає на тренера")
    _fits(phone)
    page.goto("/attention")
    page.locator("a[href*='#request-']").first.click()
    request = page.locator("[data-request]", has_text="Запитенко")
    expect(request).to_contain_text("Приїдемо самі")
    request.get_by_role("button", name="Додати до списку клубу").click()
    expect(request).to_have_count(0)
    phone.goto("/my/tournaments")
    expect(cup).to_contain_text("Заявлено")
    expect(cup).to_contain_text("Це ще не підтвердження від організатора")
    _fits(phone)
