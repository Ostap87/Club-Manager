"""No file of the project keeps the marks that git leaves in an unfinished merge."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PARTS = ("app", "docs", "scripts", "tests", ".github")
TEXT = {".css", ".html", ".ini", ".js", ".json", ".md", ".mako", ".py", ".toml", ".txt", ".yml"}
# The line of equal signs between the two sides is left out: Markdown may use it.
MARK = re.compile(r"^(?:<{7}|>{7}|[|]{7})(?: |$)", re.M)


def _files() -> list[Path]:
    inside = [p for part in PARTS for p in (ROOT / part).rglob("*")]
    return [p for p in [*ROOT.glob("*"), *inside] if p.suffix in TEXT and p.is_file()]


def test_no_marks_of_an_unfinished_merge() -> None:
    files = _files()
    assert len(files) > 500  # the walk itself works
    found = [
        f"{path.relative_to(ROOT).as_posix()}:{text.count(chr(10), 0, hit.start()) + 1}"
        for path in files
        for text in [path.read_text(encoding="utf-8", errors="replace")]
        for hit in MARK.finditer(text)
    ]
    assert found == []


def test_the_marks_are_recognised() -> None:
    assert MARK.search("text\n" + "<" * 7 + " HEAD\n")
    assert MARK.search("text\n" + ">" * 7 + " abc1234 (title)\n")
    assert not MARK.search("Heading\n" + "=" * 7 + "\n")
