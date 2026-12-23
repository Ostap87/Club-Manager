"""The phone number of a page (number, copy button, messengers) and the vCard with its QR
code. The people and the numbers are invented."""

from __future__ import annotations

import io
import re
from pathlib import Path

import pytest
import segno

from app.core.phones import compact_phone, messenger_links
from app.core.vcard import Contact, qr_svg, vcard
from tests.unit.test_page_behaviour import _render, _with

PHONE = '{% from "core/partials/_phone.html" import phone_value with context %}'
TEMPLATES = Path(__file__).resolve().parents[2] / "app"


def unfold(card: str) -> list[str]:
    assert card.endswith("\r\n") and "\n" not in card.replace("\r\n", "")
    return card.replace("\r\n ", "").split("\r\n")[:-1]


def test_the_links_have_the_format_of_each_messenger() -> None:
    expected = [
        "https://t.me/+380671112233",
        "https://wa.me/380671112233",
        "viber://chat?number=%2B380671112233",
    ]
    for shown in (
        "+380671112233",
        "+380 67 111 22 33",
        "067 111-22-33",
        "00380671112233",
        "+380(0)671112233",
    ):
        assert [m.href for m in messenger_links(shown)] == expected, shown


@pytest.mark.parametrize(
    "value",
    [
        "",
        None,
        "12345",
        "+38067",
        "+380 44 123 45 67",
        "+380671112233 x5",
        "+38067111",
        "+380671112",
        "+38067111223344",
        "0 800 123 456",
        '+380"><b>1112233',
    ],
)
def test_no_messengers_without_a_full_number_or_for_a_landline(value: str | None) -> None:
    assert messenger_links(value) == []


def test_the_phone_macro_names_every_link_and_sends_no_referer() -> None:
    page = _render(
        PHONE + "{{ phone_value('+380671112233', 'Телефон', text='+380 67 111 22 33') }}"
    )
    links = _with(page, "data-messenger")
    assert [m["data-messenger"] for m in links] == ["telegram", "whatsapp", "viber"]
    for link, name in zip(links, ("Telegram", "WhatsApp", "Viber"), strict=True):
        assert link["aria-label"] == f"{name}: відкрити чат за номером +380 67 111 22 33"
        assert "noreferrer" in str(link["rel"]) and "noopener" in str(link["rel"])
    assert [link.get("target") for link in links] == ["_blank", "_blank", None]
    assert _with(page, "data-copy")[0]["data-copy"] == "+380671112233"
    assert [a["href"] for _, a in page.tags if str(a.get("href", "")).startswith("tel:")] == [
        "tel:+380671112233"
    ]
    assert not _render(PHONE + "{{ phone_value('') }}").tags
    # A number without messengers keeps the call and the copy button.
    landline = _render(PHONE + "{{ phone_value('+380441234567') }}")
    assert _with(landline, "data-copy") and not _with(landline, "data-messengers")


@pytest.mark.parametrize(
    ("written", "dialled"),
    [
        ("+380 (0) 67 111 22 33", "+380671112233"),
        ("+380 067 111 22 33", "+380671112233"),
        ("00380 (0) 67 111 22 33", "+380671112233"),
        ("067 111 22 33", "+380671112233"),
        ("+39 06 698 12345", "+390669812345"),  # in Italy the zero belongs to the number
        ("+380 67 111", "+38067111"),
        ("067 111 22 33 (Вайбер)", "0671112233Вайбер"),
        ("112", "112"),
        (None, ""),
    ],
)
def test_the_number_to_dial_and_to_copy(written: str | None, dialled: str) -> None:
    assert compact_phone(written) == dialled
    page = _render(PHONE + "{{ phone_value(value) }}", value=written)
    for tag in _with(page, "data-copy"):
        assert tag["data-copy"] == dialled
    links = [str(a["href"]) for _, a in page.tags if str(a.get("href", "")).startswith("tel:")]
    assert links == ([f"tel:{dialled}"] if written else [])


def test_free_text_wraps_and_a_number_does_not() -> None:
    long = _render(PHONE + "{{ phone_value('067 111 22 33 (050 222 33 44) 093 111 22') }}")
    short = _render(PHONE + "{{ phone_value('+380 67 111 22 33') }}")
    assert "whitespace-nowrap" not in str([a.get("class") for _, a in long.tags])
    assert "whitespace-nowrap" in str([a.get("class") for _, a in short.tags])


def test_every_phone_link_of_the_application_comes_from_the_shared_macro() -> None:
    allowed = {"_phone.html", "profile.html"}  # profile.html: the button «Зателефонувати»
    offenders = [
        p.name
        for p in TEMPLATES.rglob("*.html")
        if 'href="tel:' in p.read_text(encoding="utf-8") and p.name not in allowed
    ]
    assert offenders == []


def test_a_landline_is_not_saved_as_a_mobile() -> None:
    assert "TEL;TYPE=VOICE:+380441234567\r\n" in vcard(Contact(name="Зал", phone="+380441234567"))
    assert "TEL;TYPE=CELL:+380671112233\r\n" in vcard(Contact(name="Зал", phone="+380671112233"))


def test_the_vcard_is_escaped_folded_and_complete() -> None:
    contact = Contact(
        name="Щербак; Олександра, «Саша» \\ Богданівна-Володимирівна",
        family="Щербак; Довгопрізвищенко-Перевальська",
        given="Олександра, Саша",
        middle="Богданівна\\Володимирівна",
        phone="+380671112233",
        email="demo@example.com",
        organization="Зал «Схід»; корпус 2",
        title="Адміністратор\r\nEND:VCARD\r\nTEL:+100",
    )
    card = vcard(contact)
    for line in card.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75
    assert "\r\n " in card  # something was long enough to be folded
    assert unfold(card) == [
        "BEGIN:VCARD",
        "VERSION:3.0",
        "N:Щербак\\; Довгопрізвищенко-Перевальська;Олександра\\, Саша;"
        "Богданівна\\\\Володимирівна;;",
        "FN:Щербак\\; Олександра\\, «Саша» \\\\ Богданівна-Володимирівна",
        "TEL;TYPE=CELL:+380671112233",
        "EMAIL;TYPE=INTERNET:demo@example.com",
        "ORG:Зал «Схід»\\; корпус 2",
        # A line break in a value cannot start a property of its own.
        "TITLE:Адміністратор\\nEND:VCARD\\nTEL:+100",
        "END:VCARD",
    ]


def test_a_contact_of_one_name_or_of_none() -> None:
    lines = unfold(vcard(Contact(name="Олена Демо", phone="+380501112233")))
    assert lines[2:4] == ["N:;Олена Демо;;;", "FN:Олена Демо"]
    assert not [x for x in lines if x.startswith(("EMAIL", "ORG", "TITLE"))]
    assert "FN:+380501112233" in vcard(Contact(name=" ", phone="+380501112233"))


def test_the_qr_code_holds_the_contact_without_the_work_part() -> None:
    contact = Contact(name="Олена Демо", phone="+380501112233", organization="Зал", title="Лікар")
    text = vcard(contact, work=False)
    assert "ORG" not in text and "TITLE" not in text and "TEL;TYPE=CELL:+380501112233" in text
    svg = qr_svg(contact)
    assert svg.lstrip().startswith("<svg") and "http://www.w3.org/2000/svg" in svg
    out = io.BytesIO()
    segno.make_qr(text.encode("utf-8"), error="m").save(
        out, kind="svg", border=4, dark="#000", light="#fff", omitsize=True, xmldecl=False
    )
    assert re.findall(r' d="([^"]+)"', svg) == re.findall(r' d="([^"]+)"', out.getvalue().decode())


def test_the_longest_contact_still_fits_a_qr_code() -> None:
    name = "Щ" * 100
    longest = Contact(
        name=f"{name} {name} {name}",
        family=name,
        given=name,
        middle=name,
        phone="+380501112233",
        email="d" * 242 + "@example.com",
        organization="О" * 200,
        title="П" * 150,
    )
    assert "<svg" in qr_svg(longest)
