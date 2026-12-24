"""«Сканер» on the phone of the person at the reception: the camera starts by itself and
reads one code after another. The camera is a canvas with a QR code drawn on it, so the
whole way is tested: the picture, our own reader (``qr-read.js``), the server, the answer."""

from __future__ import annotations

import re
from datetime import timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import segno
from playwright.sync_api import Browser, Page, Route, expect

from tests.e2e.conftest import SERVER_ZONE
from tests.e2e.test_attendance import _api
from tests.e2e.test_smoke import login

pytestmark = pytest.mark.e2e

PASSWORD = "Reception-pass-123456"

# ``window.hold(matrix, angle)`` holds a code before the camera; null takes it away.
CAMERA = """
delete window.BarcodeDetector;
(() => {
  const canvas = document.createElement("canvas");
  canvas.width = 640; canvas.height = 480;
  const ctx = canvas.getContext("2d");
  let held = null, turn = 0;
  window.hold = (matrix, angle) => { held = matrix; turn = (angle || 0) * Math.PI / 180; };
  window.draw = (c, matrix, turn) => {
    c.setTransform(1, 0, 0, 1, 0, 0);
    c.fillStyle = "#777"; c.fillRect(0, 0, 640, 480);
    if (!matrix) return;
    const n = matrix.length, size = 300 / (n + 6);
    c.translate(320, 240); c.rotate(turn); c.translate(-150, -150);
    c.fillStyle = "#fff"; c.fillRect(0, 0, 300, 300);
    c.fillStyle = "#000";
    matrix.forEach((row, y) => row.forEach((on, x) => {
      if (on) c.fillRect((x + 3) * size, (y + 3) * size, size + 0.4, size + 0.4);
    }));
  };
  setInterval(() => window.draw(ctx, held, turn), 60);
  const media = { getUserMedia: () => window.noCamera
    ? Promise.reject(new DOMException("denied", "NotAllowedError"))
    : Promise.resolve(canvas.captureStream(15)) };
  Object.defineProperty(navigator, "mediaDevices", { get: () => media });
})();
"""


def _matrix(code: str) -> list[list[int]]:
    return [list(row) for row in segno.make_qr(code, error="m").matrix]


def _join(browser: Browser, base: str, url: str, username: str, **options: Any) -> Page:
    phone = browser.new_context(base_url=base, **options)
    page = phone.new_page()
    page.goto(url)
    page.fill("[name=username]", username)
    if page.locator("[name=display_name]").count():
        page.fill("[name=display_name]", "Рецепція Тестова")
    page.fill("[name=password]", PASSWORD)
    if page.locator("[name=password2]").count():
        page.fill("[name=password2]", PASSWORD)
    page.locator("form button[type=submit]").first.click()
    page.wait_for_url(lambda u: "/invite" not in u)
    return page


def test_the_reception_reads_code_after_code(
    page: Page, browser: Browser, live_server: str, tmp_path: Path
) -> None:
    login(page)
    me = page.request.get("/api/v1/auth/me")
    headers = {"X-CSRF-Token": me.json()["csrf_token"]}
    now = parsedate_to_datetime(me.headers["date"]).astimezone(ZoneInfo(SERVER_ZONE))
    if now.hour == 23 and now.minute >= 50:
        pytest.skip("a training cannot run over midnight")
    start = max(now - timedelta(minutes=20), now.replace(hour=0, minute=0))
    page.request.post(
        "/admin/member-clubs",
        form={
            "name": "Рецепційний",
            "color": "blue",
            "sort_order": "8",
            "csrf_token": headers["X-CSRF-Token"],
        },
        max_redirects=0,
    )
    clubs = page.request.get("/api/v1/member-clubs").json()
    club_id = next(c["id"] for c in clubs if c["name"] == "Рецепційний")
    ids = []
    for last, first in (("Відвідувенко", "Ірина"), ("Гостюк", "Павло")):
        body = {
            "last_name": last,
            "first_name": first,
            "birth_date": "1999-09-09",
            "member_club": club_id,
        }
        ids.append(str(_api(page, "POST", "/api/v1/athletes", body)["id"]))
    group = _api(
        page,
        "POST",
        "/api/v1/groups",
        {"name": "Вхідна", "member_club_id": club_id, "coach_user_id": me.json()["id"]},
    )
    slot = {
        "weekday": now.isoweekday(),
        "starts_at": start.strftime("%H:%M"),
        "ends_at": "23:59",
        "started_on": (now.date() - timedelta(days=7)).isoformat(),
    }
    _api(page, "POST", f"/api/v1/groups/{group['id']}/slots", slot)
    joined = page.request.post(
        f"/api/v1/groups/{group['id']}/members", data={"athlete_ids": ids}, headers=headers
    )
    assert joined.ok, joined.text()
    codes = [str(page.request.get(f"/api/v1/attendance/codes/{i}").json()["code"]) for i in ids]
    invitation = _api(
        page,
        "POST",
        "/api/v1/admin/invitations",
        {
            "role": "reception",
            "display_name": "Рецепція Тестова",
            "options": {"member_clubs": [club_id]},
        },
    )
    desk = _join(
        browser,
        live_server,
        str(invitation["url"]),
        "retseptsiia",
        viewport={"width": 320, "height": 568},
        is_mobile=True,
        has_touch=True,
    )
    try:
        desk.context.add_init_script(CAMERA)
        # The scanner is where the person starts, and one tap away from any page.
        desk.goto("/schedule")
        desk.locator("[data-scanner-open]").tap()
        desk.wait_for_url("**/attendance/scan")
        assert desk.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
        expect(desk.locator("[data-scan-video]")).to_be_visible()

        result = desk.locator("[data-scan-result]")
        desk.evaluate("([m]) => hold(m, 12)", [_matrix(codes[0])])
        expect(desk.locator("[data-scan-name]")).to_have_text("Відвідувенко Ірина")
        expect(result).to_have_attribute("data-result", "marked")
        # Held on: it is read once. The next one needs no tap.
        desk.wait_for_timeout(1500)
        rows = desk.locator("[data-scan-recent-list] li")
        expect(rows).to_have_count(1)
        desk.evaluate("([m]) => hold(m, -100)", [_matrix(codes[1])])
        expect(desk.locator("[data-scan-name]")).to_have_text("Гостюк Павло")
        expect(result).to_have_attribute("data-result", "marked")
        expect(rows).to_have_count(2)
        expect(rows.first).to_contain_text("Вхідна")

        # A long code of somebody else is an unknown one.
        desk.evaluate("([m]) => hold(m, 0)", [_matrix("7" * 260)])
        expect(result).to_have_attribute("data-result", "unknown")
        # A slow network: the card held up all the while is sent once.
        sent: list[str] = []

        def slowly(route: Route) -> None:
            sent.append(str(route.request.post_data))
            desk.wait_for_timeout(6500)
            route.continue_()

        desk.route("**/api/v1/attendance/scan", slowly)
        desk.evaluate("([m]) => hold(m, 5)", [_matrix(codes[0])])
        expect(result).to_have_attribute("data-result", "already", timeout=15000)
        desk.wait_for_timeout(1500)
        assert len(sent) == 1
        desk.unroute("**/api/v1/attendance/scan")
        # No answer at all: it is said, and the scanner goes on.
        desk.route("**/api/v1/attendance/scan", lambda route: None)
        desk.evaluate("([m]) => hold(m, 5)", [_matrix(codes[1])])
        expect(result).to_have_attribute("data-result", "", timeout=20000)
        expect(result).to_have_class(re.compile("alert-error"))
        desk.unroute("**/api/v1/attendance/scan")
        expect(desk.locator("[data-scan-name]")).to_have_text("Гостюк Павло", timeout=20000)

        # Stripes across the whole picture take our reader about as long as an empty one.
        flat, stripes = desk.evaluate(
            """() => [() => 128, (x) => (x >> 2) & 1 ? 20 : 230].map((shade) => {
                const image = new ImageData(405, 720);
                for (let i = 0; i < 405 * 720; i++) {
                    image.data.fill(shade(i % 405), 4 * i, 4 * i + 3);
                    image.data[4 * i + 3] = 255;
                }
                let best = Infinity;
                for (let i = 0; i < 5; i++) {
                    const began = performance.now();
                    ScmQr.read(image);
                    best = Math.min(best, performance.now() - began);
                }
                return best;
            })"""
        )
        assert stripes < 7 * max(flat, 5), (flat, stripes)

        # Our reader on codes of other lengths and turns, and on a picture without a code.
        misread = desk.evaluate(
            """(cases) => {
                const c = document.createElement("canvas");
                c.width = 640; c.height = 480;
                const ctx = c.getContext("2d");
                return cases.filter(([matrix, angle, text]) => {
                    draw(ctx, matrix, angle * Math.PI / 180);
                    return ScmQr.read(ctx.getImageData(0, 0, 640, 480)) !== text;
                }).map(([, angle, text]) => [angle, text]);
            }""",
            [
                *(
                    [_matrix(text), angle, text]
                    for text in (
                        *codes,
                        "https://example.org/a?b=1",
                        "Привіт, зал",
                        "12345678" * 12,
                    )
                    for angle in (0, 7, 45, 90, 171, -60)
                ),
                [None, 0, None],
            ],
        )
        assert misread == []

        # The camera is refused: what to do is said, and a photo of the code is read.
        desk.context.add_init_script("window.noCamera = true;")
        desk.reload()
        expect(desk.locator("[data-scan-help]")).to_have_attribute("open", "")
        expect(desk.locator("[data-scan-idle-text]")).to_contain_text("Камера не вмикається")
        photo = tmp_path / "code.png"
        segno.make_qr(codes[0], error="m").save(str(photo), scale=9, border=4)
        desk.set_input_files("[data-scan-photo]", str(photo))
        expect(result).to_have_attribute("data-result", "already")
        # ... and so is a scanner that types.
        desk.locator("[data-scan-input]").fill(codes[1])
        desk.locator("[data-scan-input]").press("Enter")
        expect(desk.locator("[data-scan-name]")).to_have_text("Гостюк Павло")
        # The field is under the picture: the page goes to the answer, the focus stays.
        expect(result).to_be_in_viewport(ratio=1)
        expect(desk.locator("[data-scan-input]")).to_be_focused()
        assert desk.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    finally:
        desk.context.close()
        # Leave the shared server as it was found.
        for i in ids:
            gone = page.request.delete(f"/api/v1/athletes/{i}", headers=headers)
            assert gone.status == 204, gone.text()
