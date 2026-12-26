"""i18n: plural rules, and guards that keep every UI string in the catalogs."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.i18n import Translator, load_catalog, plural_category

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIRS = [
    ROOT / "app" / "core" / "templates",
    *(ROOT / "app" / "modules").glob("*/templates"),
]
LOCALE_DIRS = [p.parent for p in (ROOT / "app").glob("*/*/locale/uk.json")]

KEY_CALL = re.compile(r"""\b(?:_|ngettext|has_t)\(\s*["']([a-z0-9_.]+)["']""")
LABEL_KEY = re.compile(r"""["']([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)["']""")
# Cyrillic or Latin words between tags / in common text attributes = hardcoded text.
TEXT_NODE = re.compile(r">\s*([^<>{}\s][^<>{}]*?)\s*<")
TEXT_ATTR = re.compile(r"""\b(?:title|placeholder|aria-label|alt)="([^"{]+)\"""")
LETTERS = re.compile(r"[A-Za-z\u0400-\u04ff]{2,}")


@pytest.mark.parametrize(
    ("n", "cat"),
    [
        (1, "one"),
        (21, "one"),
        (2, "few"),
        (24, "few"),
        (5, "many"),
        (11, "many"),
        (12, "many"),
        (14, "many"),
        (0, "many"),
        (111, "many"),
        (101, "one"),
    ],
)
def test_ukrainian_plurals(n: int, cat: str) -> None:
    assert plural_category("uk", n) == cat


def test_ngettext_and_missing_key() -> None:
    t = Translator("uk", {"x.one": "{n} рядок", "x.few": "{n} рядки", "x.many": "{n} рядків"})
    assert t.ngettext("x", 3) == "3 рядки"
    assert t.ngettext("x", 25) == "25 рядків"
    assert t.gettext("nope.key") == "nope.key"


def _templates() -> list[Path]:
    return [p for d in TEMPLATE_DIRS for p in d.rglob("*.html")]


def _known(key: str, catalog: dict[str, str]) -> bool:
    if key.endswith("."):  # dynamic suffix, e.g. _("level." ~ value)
        return any(k.startswith(key) for k in catalog)
    return key in catalog or any(k.startswith(key + ".") for k in catalog)


def test_every_template_key_exists_in_catalog() -> None:
    catalog = load_catalog("uk", LOCALE_DIRS)
    missing = {
        f"{p.relative_to(ROOT)}: {key}"
        for p in _templates()
        for key in KEY_CALL.findall(p.read_text(encoding="utf-8"))
        if not _known(key, catalog)
    }
    assert not missing, sorted(missing)


def test_no_hardcoded_text_in_templates() -> None:
    offenders = []
    for p in _templates():
        src = p.read_text(encoding="utf-8")
        src = re.sub(r"\{#.*?#\}", "", src, flags=re.S)  # Jinja comments
        src = re.sub(r"<(script|style|svg)\b.*?</\1>", "", src, flags=re.S | re.I)
        for m in [*TEXT_NODE.finditer(src), *TEXT_ATTR.finditer(src)]:
            text = re.sub(r"&#?\w+;", "", m.group(1))
            if "{%" in text or "{{" in text:
                continue
            if LETTERS.search(text):
                offenders.append(f"{p.relative_to(ROOT)}: {text.strip()[:60]!r}")
    assert not offenders, offenders


def test_python_label_keys_exist() -> None:
    """Label keys declared in module specs and core code must exist in the catalog."""
    catalog = load_catalog("uk", LOCALE_DIRS)
    prefixes = ("nav.", "module.", "perm.", "widget.", "auth.", "admin.", "error.", "common.")
    files = [*(ROOT / "app").rglob("*.py")]
    missing = set()
    for f in files:
        for key in LABEL_KEY.findall(f.read_text(encoding="utf-8")):
            if key.startswith(prefixes) and key not in catalog and not key.endswith("."):
                if any(k.startswith(key + ".") for k in catalog):
                    continue
                missing.add(f"{f.relative_to(ROOT)}: {key}")
    assert not missing, sorted(missing)


def test_csrf_macro_is_imported_with_context() -> None:
    """Without ``with context`` the macro cannot see the request's token and renders an
    empty field: every form in that template is then refused with 403."""
    pattern = re.compile(r"{%\s*from\s[^%]*\bimport\b[^%]*\bcsrf\b[^%]*%}")
    offenders = [
        str(p.relative_to(ROOT))
        for p in _templates()
        for m in pattern.finditer(p.read_text(encoding="utf-8"))
        if "with context" not in m.group(0)
    ]
    assert not offenders, offenders


def test_input_macro_keeps_attributes_apart() -> None:
    """With trim_blocks, attributes on separate ``{% if %}`` lines ran together
    (``requiredmaxlength="..."``) and the browser dropped both."""
    from app.core.web.templating import templates

    env = templates().env
    tpl = env.from_string(
        '{% from "core/partials/_form.html" import input with context %}'
        '{{ input("x", "L", required=True, maxlength=5, autocomplete="off") }}'
    )
    html = tpl.render(_=lambda k, **kw: k, settings=None, errors={})
    assert ' required maxlength="5" autocomplete="off">' in html


@pytest.mark.parametrize(
    ("hours", "words"), [(1, "1 годину"), (21, "21 годину"), (72, "72 години"), (48, "48 годин")]
)
def test_how_long_an_invitation_works(hours: int, words: str) -> None:
    t = Translator("uk", load_catalog("uk", LOCALE_DIRS))
    for key in ("invite.admin.lead", "invite.admin.renew_hint", "portal.account.link_note"):
        assert re.search(rf"\b{words}\b", t.ngettext(key, hours)), key
