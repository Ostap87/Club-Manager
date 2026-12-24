"""A father shows a code, his son's cabinet reads it with the camera, the staff confirms.
The camera is a canvas with the QR code (``test_attendance_scanner.CAMERA``)."""

from __future__ import annotations

import re

import pytest
import segno
from playwright.sync_api import Browser, Page, expect

from tests.conftest import club_day
from tests.e2e.test_attendance import _api
from tests.e2e.test_attendance_scanner import CAMERA, _join
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PHONE = {"viewport": {"width": 360, "height": 740}, "is_mobile": True, "has_touch": True}


def _person(page: Page, last: str, years: int, sex: str) -> str:
    body: dict[str, object] = {
        "last_name": last,
        "first_name": "Тест",
        "sex": sex,
        "birth_date": f"{club_day().year - years}-01-01",
        "emergency_name": "Рідні Приклад",
        "emergency_phone": "+380671112233",
    }
    return str(_api(page, "POST", "/api/v1/athletes", body)["id"])


def _cabinet(
    page: Page, browser: Browser, base: str, athlete_id: str, relation: str, username: str
) -> Page:
    body = {"relation": relation, "display_name": "Гість"}
    path = f"/api/v1/athletes/{athlete_id}/account/invitations"
    return _join(browser, base, str(_api(page, "POST", path, body)["url"]), username, **PHONE)


def _fits(page: Page) -> None:
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0


def test_code_camera_answer_confirmation(page: Page, browser: Browser, live_server: str) -> None:
    login(page)
    father = _person(page, "Родинний", 41, "male")
    son = _person(page, "Родинненко-Старокостянтинівський", 12, "male")
    dad = _cabinet(page, browser, live_server, father, "self", "tato.r")
    mum = _cabinet(page, browser, live_server, son, "parent", "mama.r")
    try:
        with dad.expect_response(lambda r: r.url.endswith(f"/family/code?a={father}")):
            dad.goto("/my/family")
            dad.get_by_label("Син чи донька").check()
            dad.get_by_role("button", name="Показати QR-код").tap()
        expect(dad.locator("[data-family-qr] svg")).to_be_visible()
        _fits(dad)
        # What the picture says is read by our own reader on the other phone, so the test
        # draws a code of its own way in: the address the API gives.
        path = f"/api/v1/my/athletes/{father}/family/code"
        url = str(_api(dad, "POST", path, {"choice": "child"})["url"])

        mum.context.add_init_script(CAMERA)
        mum.goto("/my/family/scan")
        expect(mum.locator("[data-scan-video]")).to_be_visible()
        _fits(mum)
        matrix = [list(row) for row in segno.make_qr(url, error="m").matrix]
        mum.evaluate("m => window.hold(m)", matrix)
        mum.wait_for_url(re.compile(r"/my/family/join/"))
        expect(mum.locator("[data-family-asker-word]")).to_have_text("Батько")
        _fits(mum)
        mum.get_by_role("button", name="Так, це правда").tap()
        mum.wait_for_url(re.compile(r"/my/family\?a="))
        expect(mum.locator("[data-family-waiting]")).to_contain_text("Родинний")

        page.goto(f"/athletes/{son}/family")
        expect(page.locator("[data-family-access]")).to_be_visible()
        page.get_by_role("button", name="Підтвердити", exact=True).click()
        expect(page.locator("[data-family-rows]")).to_contain_text("Підтверджено")

        # The son's cabinet is now one of the father's.
        dad.goto("/my/family")
        expect(dad.locator("[data-portal-switch]")).to_contain_text("Родинненко")
        _fits(dad)
        dad.goto("/my/profile")
        expect(dad.locator("[data-family-portal]")).to_contain_text("Син")
        _fits(dad)
    finally:
        dad.context.close()
        mum.context.close()
