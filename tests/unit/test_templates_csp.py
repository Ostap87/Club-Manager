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
