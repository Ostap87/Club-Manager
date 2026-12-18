"""Forms and dialogs of the modules (stage 2, task S2.F; audit A19, M-2, A15, ST-3):
the required mark comes from the shared label macro, the athlete form saves from the
.save-bar, the payment dialog is a native, named <dialog>.
"""

from __future__ import annotations

import re
from datetime import date
from types import SimpleNamespace

from fastapi.testclient import TestClient

from tests.unit.test_i18n import ROOT
from tests.unit.test_page_behaviour import _render, _with

FORM = '{% from "core/partials/_form.html" import input, field_label with context %}'
MODULES = ROOT / "app" / "modules"


def test_a_required_field_has_one_hidden_star_from_the_label() -> None:
    page = _render(FORM + "{{ input('last_name', 'Прізвище', required=True) }}", errors={})
    marks = _with(page, "data-required-mark")
    assert len(marks) == 1
    assert marks[0]["aria-hidden"] == "true"
    assert "required" in _with(page, "name")[0]


def test_an_optional_field_has_no_star() -> None:
    page = _render(FORM + "{{ input('note', 'Нотатка') }}{{ field_label('x', 'X') }}", errors={})
    assert not _with(page, "data-required-mark")


def test_module_forms_draw_no_star_by_hand() -> None:
    forms = [
        MODULES / "athletes" / "templates" / "athletes" / "form.html",
        MODULES / "membership" / "templates" / "membership" / "_fields.html",
        MODULES / "medical" / "templates" / "medical" / "_fields.html",
        MODULES / "insurance" / "templates" / "insurance" / "_section.html",
    ]
    for path in forms:
        src = path.read_text(encoding="utf-8")
        assert not re.search(r">\s*\*\s*<", src), path.name


def test_the_athlete_form_saves_from_the_save_bar() -> None:
    src = (MODULES / "athletes" / "templates" / "athletes" / "form.html").read_text("utf-8")
    assert "save-bar" in src
    assert "sticky bottom-4" not in src


def test_the_payment_dialog_is_a_named_native_dialog(client: TestClient) -> None:
    # The client builds the app, which adds the module templates to the loader.
    page = _render(
        '{% from "membership/_macros.html" import pay_dialog with context %}'
        "{{ pay_dialog(m, ['cash'], today, '/membership', 'Оплата') }}",
        m=SimpleNamespace(id=7),
        today=date(2026, 12, 11),
        csrf_token="t",
    )
    dialogs = [a for tag, a in page.tags if tag == "dialog"]
    assert len(dialogs) == 1
    assert dialogs[0]["aria-labelledby"] == "pay-h-7"
    assert [tag for tag, a in page.tags if a.get("id") == "pay-h-7"] == ["h2"]
    assert not [a for _, a in page.tags if a.get("role") == "dialog"]
    # Focus goes back to the opener when the dialog closes, whatever closed it.
    assert "$refs.opener.focus()" in dialogs[0]["@close"]
