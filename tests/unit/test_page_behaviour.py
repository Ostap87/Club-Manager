"""The behaviour of every page (stage 2, task T2; docs/interface.md, "Page behaviour"):
the confirm dialog is named and starts on «Скасувати», its texts come from the trigger,
the error summary names the invalid fields as links, the loading bar is on every page.
What the script does with them is proved in the browser: tests/e2e/test_page_behaviour.py.
"""

from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core.i18n import Translator, load_catalog
from app.core.web.templating import templates
from tests.conftest import Seed
from tests.unit.test_i18n import LOCALE_DIRS, ROOT

CORE_TEMPLATES = ROOT / "app" / "core" / "templates"


class _Elements(HTMLParser):
    """Every start tag of a page with its attributes, and the text inside each id."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str]]] = []
        self.text: dict[str, str] = {}
        self._open: list[tuple[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: v or "" for k, v in attrs}
        self.tags.append((tag, values))
        if tag not in {"input", "br", "img", "meta", "link", "path", "rect", "circle"}:
            self._open.append((tag, values.get("id")))
            if values.get("id"):
                self.text.setdefault(values["id"], "")

    def handle_endtag(self, tag: str) -> None:
        while self._open:
            name, _ = self._open.pop()
            if name == tag:
                break

    def handle_data(self, data: str) -> None:
        for _, ident in self._open:
            if ident:
                self.text[ident] += data


def _parse(html: str) -> _Elements:
    parser = _Elements()
    parser.feed(html)
    return parser


def _with(parsed: _Elements, attr: str) -> list[dict[str, str]]:
    return [a for _, a in parsed.tags if attr in a]


def test_the_confirm_dialog_is_named_and_starts_on_cancel(client: TestClient) -> None:
    page = _parse(client.get("/login").text)
    dialog = next(a for tag, a in page.tags if tag == "dialog" and a.get("id") == "confirm-dialog")
    title, message = dialog["aria-labelledby"], dialog["aria-describedby"]
    assert page.text[title].strip() == "Підтвердіть дію"
    assert message in page.text  # filled by the script with the trigger's question
    cancel = _with(page, "data-confirm-dialog-cancel")
    ok = _with(page, "data-confirm-dialog-ok")
    assert len(cancel) == len(ok) == 1
    # Enter on the dialog must not run the destructive action.
    assert "autofocus" in cancel[0] and "autofocus" not in ok[0]
    assert (cancel[0]["value"], ok[0]["value"]) == ("cancel", "ok")


def test_every_page_has_the_loading_bar(client: TestClient) -> None:
    bars = _with(_parse(client.get("/login").text), "data-page-progress")
    assert len(bars) == 1 and bars[0]["aria-hidden"] == "true"


def test_a_soft_delete_names_its_action(admin_client: TestClient, seed: Seed) -> None:
    page = _parse(admin_client.get(f"/admin/users/{seed.coach.id}").text)
    forms = {a["action"]: a for tag, a in page.tags if tag == "form" and "data-confirm" in a}
    delete = forms[f"/admin/users/{seed.coach.id}/delete"]
    assert delete["data-confirm-label"] == "Перемістити у видалені"
    assert delete["data-confirm-title"] == "Видалення користувача"
    sessions = forms[f"/admin/users/{seed.coach.id}/sessions/revoke"]
    assert sessions["data-confirm-label"] == "Завершити всі сеанси"
    assert "data-confirm-title" not in sessions  # the dialog's own title stays


def test_every_confirm_of_the_core_names_its_button() -> None:
    """Core templates: «Підтвердити» is only the fallback (W-15). Module templates follow
    in their own tasks, so they are not checked here."""
    missing = []
    for path in CORE_TEMPLATES.rglob("*.html"):
        src = path.read_text(encoding="utf-8")
        for tag in re.findall(r"<(?:form|button)\b[^>]*\b(?:data-confirm|hx-confirm)=[^>]*>", src):
            if "data-confirm-label=" not in tag:
                missing.append(f"{path.relative_to(ROOT)}: {tag[:80]}")
        # The browser's own confirm() would ask a second time after the dialog.
        if re.search(r"\bconfirm\(", src):
            missing.append(f"{path.relative_to(ROOT)}: confirm()")
    assert not missing, missing


# ---- The error summary macro ---------------------------------------------------------


def _render(source: str, **context: object) -> _Elements:
    t = Translator("uk", load_catalog("uk", LOCALE_DIRS))
    html = (
        templates()
        .env.from_string(source)
        .render(_=t.gettext, settings=SimpleNamespace(password_min_length=12), **context)
    )
    return _parse(html)


SUMMARY = '{% from "core/partials/_form.html" import error_summary with context %}'


def test_the_error_summary_links_every_invalid_field() -> None:
    errors = {
        "last_name": "validation.required",
        "phone": "validation.required",
        "_": "common.error",
    }
    page = _render(
        SUMMARY + "{{ error_summary(errors, labels, {'phone': 'f-contact-phone'}) }}",
        errors=errors,
        labels={"last_name": "Прізвище"},
    )
    box = _with(page, "data-error-summary")
    assert len(box) == 1
    assert (box[0]["role"], box[0]["tabindex"]) == ("alert", "-1")
    links = [a["href"] for _, a in page.tags if "data-error-link" in a]
    # A field links to its input; "_" is the form as a whole and links nowhere.
    assert links == ["#f-last_name", "#f-contact-phone"]


def test_the_error_summary_texts() -> None:
    t = Translator("uk", load_catalog("uk", LOCALE_DIRS))
    source = SUMMARY + "{{ error_summary(errors, labels) }}"
    html = (
        templates()
        .env.from_string(source)
        .render(
            _=t.gettext,
            settings=SimpleNamespace(password_min_length=12),
            errors={"last_name": "validation.required"},
            labels={"last_name": "Прізвище"},
        )
    )
    text = unescape(html)
    assert "Перевірте поля, позначені червоним." in text
    assert f"Прізвище: {t.gettext('validation.required')}" in text


def test_no_errors_no_summary() -> None:
    empty: tuple[object, ...] = ({}, [], None)
    for errors in empty:
        page = _render(SUMMARY + "{{ error_summary(errors) }}", errors=errors)
        assert not _with(page, "data-error-summary"), errors


def test_password_errors_link_to_the_new_password() -> None:
    page = _render(
        '{% from "core/partials/_password.html" import password_errors with context %}'
        "{{ password_errors(errors) }}",
        errors=["auth.password.mismatch", "auth.password.too_short"],
    )
    assert len(_with(page, "data-error-summary")) == 1
    assert [a["href"] for _, a in page.tags if "data-error-link" in a] == ["#f-new", "#f-new"]


def test_behaviour_styles_are_merged_after_the_shell() -> None:
    main = (ROOT / "static" / "src" / "app.css").read_text(encoding="utf-8")
    assert main.count('@import "./behaviour.css";') == 1
    assert main.index('@import "./behaviour.css";') > main.index('@import "./home.css";')
    css = (ROOT / "static" / "src" / "behaviour.css").read_text(encoding="utf-8")
    assert "prefers-reduced-motion" in css  # the loading bar stands still then


# ---- Copying a value ------------------------------------------------------------------

COPY = '{% from "core/partials/_copy.html" import copy_btn, copy_value with context %}'


def test_the_copy_button_is_named_and_carries_the_value() -> None:
    page = _render(COPY + "{{ copy_btn('ABC-123', 'код') }}{{ copy_btn('') }}")
    buttons = [a for tag, a in page.tags if tag == "button"]
    assert len(buttons) == 1  # nothing to copy, no button
    b = buttons[0]
    assert (b["type"], b["data-copy"]) == ("button", "ABC-123")
    assert b["aria-label"] == b["title"] == "Копіювати: код"


def test_a_copy_value_is_selected_whole_and_keeps_its_link() -> None:
    page = _render(
        COPY + "{{ copy_value('+380671112233', 'телефон', text='067 111 22 33', "
        "href='tel:+380671112233') }}"
    )
    link = next(a for tag, a in page.tags if tag == "a")
    assert link["href"] == "tel:+380671112233" and "copy-value" in link["class"]
    assert _with(page, "data-copy")[0]["data-copy"] == "+380671112233"
    css = (ROOT / "static" / "src" / "app.css").read_text(encoding="utf-8")
    assert re.search(r"\.copy-value\s*\{\s*@apply select-all;", css)


def test_copy_phone_compacts_local_and_international_values_only_when_requested() -> None:
    page = _render(
        COPY
        + "{% for value in numbers %}{{ copy_btn(value|clipboard_phone) }}{% endfor %}"
        + "{{ copy_btn('067 111 22 33') }}",
        numbers=["(067) 111-22-33", "380671112233", "+48 123 456 789", "0044 20 1234 5678", None],
    )
    assert [button["data-copy"] for button in _with(page, "data-copy")] == [
        "+380671112233",
        "+380671112233",
        "+48123456789",
        "+442012345678",
        "067 111 22 33",
    ]


def test_the_copy_script_works_without_the_clipboard_api() -> None:
    """Over plain HTTP on the club's network navigator.clipboard is missing."""
    js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert "isSecureContext" in js and 'execCommand("copy")' in js
