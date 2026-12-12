"""Telegram HTML for the Bot API: allowed tags kept, everything else escaped, tags
balanced; template placeholders filled; plain text for previews."""

from __future__ import annotations

import pytest

from app.modules.telegram_hub.bot import clean_html, esc, plain
from app.modules.telegram_hub.service import _Format


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Привіт", "Привіт"),
        ("<b>жирний</b> і <i>курсив</i>", "<b>жирний</b> і <i>курсив</i>"),
        ("1 < 2 & 3 > 2", "1 &lt; 2 &amp; 3 &gt; 2"),
        ("<script>alert(1)</script>", "&lt;script&gt;alert(1)&lt;/script&gt;"),
        (
            '<a href="https://club.example/x?a=1">тут</a>',
            '<a href="https://club.example/x?a=1">тут</a>',
        ),
        ('<a href="javascript:alert(1)">x</a>', '&lt;a href="javascript:alert(1)"&gt;x'),
        ('<a href="https://x" onclick="y">x</a>', '&lt;a href="https://x" onclick="y"&gt;x'),
        ("<b>не закрито", "<b>не закрито</b>"),
        ("зайве</i> закриття", "зайве закриття"),
        ('<img src=x onerror="y">', '&lt;img src=x onerror="y"&gt;'),
        ("<b><i>вкладені</i></b>", "<b><i>вкладені</i></b>"),
    ],
)
def test_clean_html(raw: str, expected: str) -> None:
    assert clean_html(raw) == expected


def test_esc_and_plain() -> None:
    assert esc('<b>"Кубок" & Co</b>') == "&lt;b&gt;&quot;Кубок&quot; &amp; Co&lt;/b&gt;"
    assert esc(None) == ""
    assert plain("<b>Збори</b> о 9:00 &amp; &lt;завтра&gt;") == "Збори о 9:00 & <завтра>"


def test_format_fills_known_fields_and_drops_empty_lines() -> None:
    tpl = "<b>Перенесено</b>\nЗамість {date} {time}\nМісце: {place}\n{note}\n{unknown}"
    out = _Format({"date": "1.1", "time": "", "place": "", "note": "&lt;b&gt;"}).render(tpl)
    assert "Замість 1.1" in out
    assert "Місце:" not in out  # every placeholder of the line is empty
    assert "&lt;b&gt;" in out and "{unknown}" in out
