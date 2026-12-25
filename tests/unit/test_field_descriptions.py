"""What a field says about itself (core/partials/_form.html): its hint, the password rules
and the error are named in one aria-describedby, by ids that are on the page once."""

from __future__ import annotations

import re
from types import SimpleNamespace

from tests.unit.test_page_behaviour import _Elements, _render, _with

FORM = (
    '{% from "core/partials/_form.html" import input, select, field_error, invalid_attrs'
    " with context %}"
)
ERRORS = {"note": "validation.required"}


def _draw(source: str, **context: object) -> _Elements:
    context.setdefault("errors", ERRORS)
    return _render(FORM + source, **context)


def _described(page: _Elements, ident: str) -> list[str]:
    field = next(a for _, a in page.tags if a.get("id") == ident)
    return field.get("aria-describedby", "").split()


def _each_once(page: _Elements) -> None:
    ids = [a["id"] for _, a in page.tags if a.get("id")]
    for field in _with(page, "aria-describedby"):
        names = field["aria-describedby"].split()
        assert names, field
        for ident in names:
            assert ids.count(ident) == 1, (ident, field)


def test_a_hint_is_read_with_its_field() -> None:
    page = _draw(
        "{{ input('name', 'Назва', hint='Коротко') }}"
        "{{ select('kind', 'Вид', [('a', 'А')], hint='Один') }}"
        "{{ input('plain', 'Без підказки') }}"
    )
    assert _described(page, "f-name") == ["f-name-hint"]
    assert page.text["f-name-hint"] == "Коротко"
    assert _described(page, "f-kind") == ["f-kind-hint"]
    assert page.text["f-kind-hint"] == "Один"
    assert _described(page, "f-plain") == []
    _each_once(page)


def test_an_invalid_field_keeps_its_hint_and_rules() -> None:
    page = _draw(
        "{{ input('note', 'Пароль', type='password', rules=True, hint='Підказка', errors=errors) }}"
    )
    assert _described(page, "f-note") == ["f-note-hint", "f-note-rules", "note-error"]
    _each_once(page)
    page = _draw("{{ select('note', 'Вид', [], hint='Підказка', errors=errors) }}")
    assert _described(page, "f-note") == ["f-note-hint", "note-error"]
    _each_once(page)


def test_two_forms_with_the_same_field_have_ids_of_their_own() -> None:
    page = _draw(
        "{% for form in ('one', 'two') %}<form>"
        "{{ input('note', 'Нотатка', errors=errors, hint='Коротко', id=form ~ '-note') }}"
        "{{ select('note', 'Вид', [], errors=errors, hint='Один', id=form ~ '-kind') }}"
        "<textarea id='{{ form }}-text'{{ invalid_attrs(errors, 'note', id=form ~ '-text') }}>"
        "</textarea>{{ field_error(errors, 'note', id=form ~ '-text') }}"
        "</form>{% endfor %}"
    )
    assert _described(page, "one-note") == ["one-note-hint", "one-note-error"]
    assert _described(page, "two-text") == ["two-text-error"]
    assert "Обов" in page.text["two-kind-error"]
    _each_once(page)


def test_a_field_without_an_id_keeps_the_known_error_id() -> None:
    page = _draw(
        "{{ input('note', 'Нотатка', errors=errors) }}"
        "<textarea id='t'{{ invalid_attrs(errors, 'other', 'h') }}></textarea>"
    )
    assert _described(page, "f-note") == ["note-error"] and "note-error" in page.text
    assert _described(page, "t") == ["h"]


def test_a_description_of_the_caller_is_joined_not_repeated() -> None:
    for attrs in (
        """{"aria-describedby": "extra", "min": 1}""",
        """'min="1" aria-describedby="extra" data-x="2"'""",
        """'aria-describedby="extra" min="1"'""",
        '''"aria-describedby='extra' min='1'"''',
    ):
        source = (
            "{{ input('note', 'Нотатка', hint='Коротко', errors=errors, attrs=ATTRS) }}"
            "<p id='extra'>Ще</p>"
        ).replace("ATTRS", attrs)
        page = _draw(source)
        assert _described(page, "f-note") == ["extra", "f-note-hint", "note-error"], attrs
        field = next(a for _, a in page.tags if a.get("id") == "f-note")
        assert field["min"] == "1"
        _each_once(page)
        html = _html(source)
        assert len(re.findall("aria-describedby", html)) == 1, html


def _html(source: str) -> str:
    from app.core.web.templating import templates

    env = templates().env
    return env.from_string(FORM + source).render(
        _=lambda key, **_kw: key,
        errors=ERRORS,
        settings=SimpleNamespace(password_min_length=12),
    )
