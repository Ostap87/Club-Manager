"""Secondary text on a solid tint (a chat bubble, a code box) is ``text-fg-on-tint``.

``fg-muted`` reaches 4.5:1 on the card, not on the tint laid over it (in «Контрастний»
light it is 4.4:1); ``fg-on-tint`` is the token measured for it (test_style_contrast.py),
and a raw grey such as ``text-ink-500`` misses it in the dark. The element with ``bg-tint``
is read from its opening line down to its closing tag at the same indentation."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
_TINT = re.compile(r"(?<![\w:/-])bg-tint(?![\w/-])")
_SECONDARY = re.compile(r"(?<![\w:/-])(?:text-muted|text-ink-\d+)(?![\w/-])")
# Modules of other streams (their own branches move them to the tokens).
PENDING = ("attendance", "groups", "mail", "trials", "summary")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _tinted_blocks(text: str) -> list[tuple[int, str]]:
    lines = text.splitlines()
    blocks = []
    for i, line in enumerate(lines):
        if not _TINT.search(line):
            continue
        body = [line[_TINT.search(line).end() :]]
        depth = _indent(line)
        for nxt in lines[i + 1 :]:
            if nxt.strip() and _indent(nxt) <= depth:
                break
            body.append(nxt)
        blocks.append((i + 1, "\n".join(body)))
    return blocks


def test_secondary_text_on_a_tint_uses_fg_on_tint() -> None:
    found = []
    for path in sorted(APP.rglob("*.html")):
        name = path.relative_to(ROOT).as_posix()
        if any(name.startswith(f"app/modules/{m}/") for m in PENDING):
            continue
        for line, block in _tinted_blocks(path.read_text(encoding="utf-8")):
            for cls in _SECONDARY.findall(block):
                found.append(f"{name}:{line}: {cls}")
    assert not found, "\n".join(found)
