"""Forms and dialogs of the modules (stage 2, task S2.F; audit A19, M-2, A15, ST-3):
the required mark comes from the shared label macro, the athlete form saves from the
.save-bar, the payment dialog is a native, named <dialog>.
"""

from __future__ import annotations

import re
from datetime import date
from types import SimpleNamespace

from fastapi.testclient import TestClient
from jinja2 import ChoiceLoader, DictLoader

from app.core.i18n import Translator, load_catalog
from app.core.web.templating import templates
from tests.unit.test_i18n import LOCALE_DIRS, ROOT
from tests.unit.test_page_behaviour import _Elements, _parse, _render, _with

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


def _content(name: str, **context: object) -> _Elements:
    """The `content` block of a page template alone: the layout is swapped for a bare one."""
    t = Translator("uk", load_catalog("uk", LOCALE_DIRS))
    env = templates().env
    assert env.loader is not None
    bare = DictLoader({"core/layout.html": "{% block content %}{% endblock %}"})
    env = env.overlay(loader=ChoiceLoader([bare, env.loader]))
    settings = SimpleNamespace(password_min_length=12, max_upload_mb=10)
    html = env.get_template(name).render(
        _=t.gettext, ngettext=t.ngettext, settings=settings, csrf_token="t", **context
    )
    page = _parse(html)
    page.html = html  # type: ignore[attr-defined]
    return page


def _summary_targets(page: _Elements) -> dict[str, dict[str, str]]:
    """Each link of the error summary -> the element it points at (focusable)."""
    by_id = {a["id"]: a for _, a in page.tags if a.get("id")}
    tags = {a["id"]: tag for tag, a in page.tags if a.get("id")}
    found = {}
    for link in _with(page, "data-error-link"):
        target = link["href"].removeprefix("#")
        assert target in by_id, target
        focusable = tags[target] in {"input", "select", "textarea"} or "tabindex" in by_id[target]
        assert focusable, target
        found[target] = by_id[target]
    return found


def test_a_preset_athlete_is_the_target_of_its_error(client: TestClient) -> None:
    athlete = SimpleNamespace(id="A1", full_name="????? ?????????")
    errors = {"athlete_id": "validation.required"}
    common = {
        "errors": errors,
        "v": {},
        "athlete": athlete,
        "athletes": [],
        "will_propose": False,
        "today": date(2026, 12, 11),
    }
    for name, target in (
        ("membership/form.html", "ms-athlete"),
        ("medical/form.html", "md-athlete"),
    ):
        page = _content(name, plans=[], **common)
        assert target in _summary_targets(page), name
        assert [tag for tag, a in page.tags if a.get("id") == target] == ["p"]


def _athlete_form(errors: dict[str, str], club_required: bool = False) -> _Elements:
    groups = dict.fromkeys(
        (
            "athlete.core",
            "athlete.contacts",
            "athlete.notes",
            "athlete.documents",
            "athlete.weight",
            "athlete.identity",
        ),
        "allow",
    )
    return _content(
        "athletes/form.html",
        athlete=None,
        groups=groups,
        any_propose=False,
        errors=errors,
        v={},
        today="2026-12-11",
        adult_cutoff="2008-12-11",
        photo_url=None,
        clubs=[SimpleNamespace(id="C1", label="????")],
        club_required=club_required,
        sexes=["male", "female"],
        statuses=["active"],
        disciplines=[SimpleNamespace(id="D1", name="????????", color="sky")],
        relations=["mother"],
        max_parents=2,
        id_doc_types=["passport"],
    )


def test_the_athlete_form_marks_every_invalid_field(client: TestClient) -> None:
    names = ("sex", "status", "id_doc_type", "member_club", "disciplines")
    page = _athlete_form(dict.fromkeys(names, "validation.required"))
    targets = _summary_targets(page)
    for name in names:
        field = targets["f-" + name]
        assert field["aria-invalid"] == "true", name
        assert name + "-error" in field["aria-describedby"].split(), name
    assert "f-disciplines-hint" in targets["f-disciplines"]["aria-describedby"].split()


def test_the_emergency_contacts_are_starred_only_for_a_minor(client: TestClient) -> None:
    page = _athlete_form({})
    for name in ("emergency_name", "emergency_phone"):
        field = next(a for _, a in page.tags if a.get("id") == "f-" + name)
        assert field[":required"] == "minor" and "required" not in field
        html: str = page.html  # type: ignore[attr-defined]
        label = re.search(rf'<label class="label" for="f-{name}">(.*?)</label>', html, re.S)
        star = r'<span x-show="minor" x-cloak> <span[^>]*data-required-mark>'
        assert label and re.search(star, label[1]), name


def test_every_required_athlete_field_has_its_star(client: TestClient) -> None:
    page = _athlete_form({}, club_required=True)
    html: str = page.html  # type: ignore[attr-defined]
    required = [
        a["id"]
        for tag, a in page.tags
        if tag in {"input", "select", "textarea"} and "required" in a and a.get("type") != "hidden"
    ]
    assert "f-member_club" in required
    for fid in required:
        label = re.search(rf'<label[^>]*for="{fid}"[^>]*>(.*?)</label>', html, re.S)
        assert label and "data-required-mark" in label[1], fid
