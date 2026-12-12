"""The CSP forbids inline scripts, so inline event handlers in templates silently do nothing."""

import re
from pathlib import Path

INLINE_HANDLER = re.compile(r"""\son[a-z]+\s*=\s*["']""")


def test_templates_have_no_inline_event_handlers() -> None:
    root = Path(__file__).resolve().parents[2] / "app"
    offenders = [
        f"{p.relative_to(root)}:{n}"
        for p in root.rglob("*.html")
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if INLINE_HANDLER.search(line)
    ]
    assert not offenders, "use Alpine (@click, @change) instead: " + ", ".join(offenders)
