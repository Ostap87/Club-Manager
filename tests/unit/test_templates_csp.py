"""The CSP forbids inline scripts, so inline event handlers in templates silently do nothing."""

import re
from pathlib import Path

INLINE_HANDLER = re.compile(r"""\son[a-z]+\s*=\s*["']""")
# ``tojson`` output contains double quotes: inside a double-quoted attribute it ends the
# attribute and breaks the Alpine expression unless ``forceescape`` follows.
RAW_JSON_IN_ATTR = re.compile(r'="[^"]*\|\s*tojson\s*}}')


def test_templates_have_no_inline_event_handlers() -> None:
    root = Path(__file__).resolve().parents[2] / "app"
    offenders = [
        f"{p.relative_to(root)}:{n}"
        for p in root.rglob("*.html")
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if INLINE_HANDLER.search(line)
    ]
    assert not offenders, "use Alpine (@click, @change) instead: " + ", ".join(offenders)


def test_templates_escape_json_inside_attributes() -> None:
    root = Path(__file__).resolve().parents[2] / "app"
    offenders = [
        f"{p.relative_to(root)}:{n}"
        for p in root.rglob("*.html")
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if RAW_JSON_IN_ATTR.search(line)
    ]
    assert not offenders, "add |forceescape after |tojson: " + ", ".join(offenders)


# ``style-src 'self'``: the browser drops a style attribute and a <style> of a page. The
# offline page is the only one with styles of its own (its answer names their hash).
INLINE_STYLE = re.compile(r"""<style\b|(?<![\w:-])style\s*=\s*["']""")
STANDS_ALONE = "core/templates/core/offline.html"


def test_templates_have_no_inline_styles() -> None:
    root = Path(__file__).resolve().parents[2] / "app"
    offenders = [
        f"{p.relative_to(root)}:{n}"
        for p in root.rglob("*.html")
        if p.relative_to(root).as_posix() != STANDS_ALONE
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if INLINE_STYLE.search(line)
    ]
    assert not offenders, "use a class (a bar: w-[{{ share|percent }}%]): " + ", ".join(offenders)


def test_shares_become_whole_percents() -> None:
    from decimal import Decimal

    from app.core.web.templating import whole_percent

    values = [None, 0, -3, 0.2, Decimal("33.5"), 99.7, 140]
    assert [whole_percent(v) for v in values] == [0, 0, 0, 1, 34, 100, 100]
