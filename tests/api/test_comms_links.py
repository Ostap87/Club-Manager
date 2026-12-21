"""Ordinary letters («Електронна пошта», /mail) and the letters the program sends by
itself («Автоматичні листи», /admin/club-mail) explain themselves and link to each other
for whoever may open the other page."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.api.conftest_b import disable_module
from tests.api.test_admin import set_level
from tests.conftest import Seed

AUTO = "Тут налаштовуються листи, які програма надсилає сама: відновлення пароля та нагадування."
MAIL = "Тут можна читати й надсилати звичайні листи через підключену скриньку."


def test_automatic_letters_page(admin_client: TestClient) -> None:
    page = admin_client.get("/admin/club-mail")
    assert page.status_code == 200
    html = page.text
    assert "Автоматичні листи" in html.split("</title>")[0]
    assert ">Автоматичні листи</h1>" in html.replace("\n", "")
    assert AUTO in html
    link = html.split("data-mailbox-link")[1].split("</p>")[0]
    assert 'href="/mail"' in link and "Електронна пошта (звичайні листи)" in link
    assert "перевіряється окремо" in link
    assert "Пошта клубу" not in html
    # Without the mail module there is nothing to link to.
    disable_module(admin_client, "mail")
    assert "data-mailbox-link" not in admin_client.get("/admin/club-mail").text


def test_mail_page_links_to_automatic_letters_for_the_administrator(
    admin_client: TestClient, coach_client: TestClient, seed: Seed
) -> None:
    html = admin_client.get("/mail").text
    assert ">Електронна пошта</h1>" in html and MAIL in html
    link = html.split("data-auto-letters-link")[1].split("</p>")[0]
    assert 'href="/admin/club-mail"' in link and "Автоматичні листи" in link
    # A coach with the mail but without the settings reads the same line, without the link.
    assert set_level(admin_client, seed, "mail", "write") == 204
    coach = coach_client.get("/mail")
    assert coach.status_code == 200
    assert MAIL in coach.text and "/admin/club-mail" not in coach.text
    # The old addresses still answer.
    for path in ("/messages", "/mail", "/telegram", "/admin/club-mail", "/help/club-mail"):
        assert admin_client.get(path).status_code == 200, path
