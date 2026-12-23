"""The ways a person likes to be reached: their order, what the contacts allow, the links and
the question of the forms. The people and the numbers are invented."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.contact_ways import (
    MAX_WAYS,
    WAYS,
    available_ways,
    clean_ways,
    usable_ways,
    way_links,
    ways_from_form,
)
from app.core.i18n import Translator, load_catalog
from app.core.web.templating import templates
from tests.unit.test_i18n import LOCALE_DIRS

PHONE = "+380671112233"
LANDLINE = "+380442345678"
LINKS = '{% from "core/partials/_contact_ways.html" import contact_ways with context %}'
FIELD = '{% from "core/partials/_contact_ways.html" import ways_field with context %}'


def _render(source: str, **context: object) -> str:
    t = Translator("uk", load_catalog("uk", LOCALE_DIRS))
    return templates().env.from_string(source).render(_=t.gettext, **context)


def test_the_order_is_kept_and_what_is_empty_or_repeated_goes() -> None:
    assert clean_ways(["viber", "", "phone", "viber", None]) == ["viber", "phone"]
    assert clean_ways([]) is None and clean_ways(["", ""]) is None and clean_ways(None) is None


@pytest.mark.parametrize("raw", [["pigeon"], ["phone", "viber", "email", "telegram"], "phone", 3])
def test_what_is_not_a_choice_is_refused(raw: object) -> None:
    with pytest.raises(ValueError):
        clean_ways(raw)


def test_a_way_without_its_contact_is_not_offered_and_drops_out() -> None:
    assert available_ways(phone=None, email=None, telegram=None) == {"in_app"}
    assert available_ways(phone=LANDLINE, email=None, telegram=None) == {"in_app", "phone"}
    assert available_ways(phone=PHONE, email="a@example.com", telegram=None) == set(WAYS)
    assert "telegram" in available_ways(phone=None, email=None, telegram="a_person")
    chosen = ["viber", "email", "in_app"]
    assert usable_ways(chosen, phone=PHONE, email="a@example.com") == chosen
    # The number is taken away: its way goes, the rest move up.
    assert usable_ways(chosen, phone=None, email="a@example.com") == ["email", "in_app"]
    assert usable_ways(["phone"], phone="", email=None) is None


def test_the_links_are_numbered_anew_without_what_cannot_be_opened() -> None:
    links = way_links(["viber", "email", "phone"], phone=PHONE, email=None)
    assert [(w.key, w.n) for w in links] == [("viber", 1), ("phone", 2)]
    assert links[0].href == "viber://chat?number=%2B380671112233"
    assert links[1].href == "tel:+380671112233"
    assert way_links(["telegram"], phone=PHONE)[0].href == "https://t.me/+380671112233"
    assert way_links(["telegram"], phone=PHONE, telegram="a_person")[0].href.endswith("/a_person")
    assert way_links(["in_app"]) == []  # there is no chat here
    assert way_links(["in_app"], in_app="")[0].href == ""  # named only
    assert way_links(["in_app"], in_app="/messages/1")[0].href == "/messages/1"
    assert way_links(None, phone=PHONE) == []


def test_the_form_gives_three_places() -> None:
    sent = {"parent_0_contact_way_1": "phone", "parent_0_contact_way_3": "email"}
    assert ways_from_form(sent.get, "parent_0_") == ["phone", "", "email"]


def test_a_page_shows_the_order_and_highlights_the_first() -> None:
    html = _render(
        LINKS + "{{ contact_ways(way_links(['viber', 'email', 'in_app'], phone=phone,"
        " email='a@example.com', in_app=''), 'Олена') }}",
        phone=PHONE,
    )
    assert re.findall(r'data-way="(\w+)"', html) == ["viber", "email", "in_app"]
    assert re.findall(r'class="way-n" aria-hidden="true">(\d)<', html) == ["1", "2", "3"]
    assert html.count("way-first") == 1
    assert html.index("way-first") < html.index('data-way="viber"') < html.index('data-way="email"')
    assert "Найзручніше: відкрити чат у Viber" in html and "Олена" in html
    assert html.count("<a ") == 2  # the third one has nowhere to lead
    assert "style=" not in html


def test_the_question_works_without_scripts() -> None:
    html = _render(FIELD + "{{ ways_field(['telegram', 'phone'], phone='f-phone', prefix='p_') }}")
    selects = re.findall(r'<select[^>]*name="(\w+)">(.*?)</select>', html, flags=re.S)
    assert [n for n, _ in selects] == [f"p_contact_way_{n}" for n in range(1, MAX_WAYS + 1)]
    chosen = [re.findall(r'value="(\w+)" selected', body) for _, body in selects]
    assert chosen == [["telegram"], ["phone"], []]
    for name, _ in selects:
        assert f'for="f-{name}"' in html
    assert "Як з вами зручно зв'язатися?" in html.replace("&#39;", "'")
    # The buttons are for the script: hidden until it takes over.
    assert re.search(r"data-ways-buttons\s+hidden", html)
    assert html.count("data-way-pick=") == len(WAYS)


def test_the_icons_are_there() -> None:
    icons = (Path("app/core/templates/core/partials/_icons.html")).read_text(encoding="utf-8")
    for name in ("phone", "viber", "whatsapp", "telegram", "mail", "message"):
        assert f'"{name}":' in icons


def test_an_address_cannot_add_a_recipient_to_the_letter() -> None:
    for email, href in (
        ("coach@example.com", "mailto:coach@example.com"),
        ("a?bcc=b@example.com", "mailto:a%3Fbcc%3Db@example.com"),
        ("a&cc=b%40x@example.com", "mailto:a%26cc%3Db%2540x@example.com"),
    ):
        assert [w.href for w in way_links(["email"], email=email)] == [href]
        assert templates().env.from_string("{{ e|mailto }}").render(e=email) == href


def test_no_template_writes_a_letter_address_by_itself() -> None:
    root = Path(__file__).resolve().parents[2] / "app"
    found = [
        str(p.relative_to(root))
        for p in root.rglob("*.html")
        if re.search(r"""mailto:(\{\{|["'])""", p.read_text(encoding="utf-8"))
    ]
    assert found == []
