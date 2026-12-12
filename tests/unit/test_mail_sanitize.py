"""Mail HTML sanitizer with malicious samples, remote image blocking and the frame CSP."""

from __future__ import annotations

import pytest

from app.modules.mail.sanitize import (
    MAX_HTML,
    block_remote_images,
    frame_csp,
    frame_document,
    has_remote_images,
    sanitize,
    text_to_html,
)

MALICIOUS = [
    ("<script>alert(1)</script><p>ok</p>", ["<script", "alert(1)"]),
    ('<img src="https://x.example/a.png" onerror="alert(1)">', ["onerror", "alert"]),
    ('<a href="javascript:alert(1)">x</a>', ["javascript:"]),
    ('<a href="JaVaScRiPt:alert(1)">x</a>', ["javascript", "JaVaScRiPt"]),
    ('<a href="&#106;avascript:alert(1)">x</a>', ["avascript"]),
    ('<a href="vbscript:msgbox(1)">x</a>', ["vbscript"]),
    ('<div style="width: expression(alert(1))">x</div>', ["expression"]),
    ('<div style="background:url(https://t.example/p.gif)">x</div>', ["url(", "t.example"]),
    ('<div style="background:url&#40;https://t.example/p.gif)">x</div>', ["t.example"]),
    ("<style>@import 'https://evil.example/x.css';</style><p>t</p>", ["@import", "evil"]),
    ('<link rel="stylesheet" href="https://evil.example/x.css">', ["<link", "evil"]),
    ('<iframe src="https://evil.example"></iframe>', ["<iframe", "evil"]),
    ('<object data="x.swf"></object><embed src="x.swf">', ["<object", "<embed"]),
    ('<form action="https://evil.example"><input name="p"></form>', ["<form", "<input"]),
    ('<svg onload="alert(1)"><circle/></svg>', ["<svg", "onload"]),
    ('<img src="data:image/svg+xml;base64,PHN2Zz4=">', ["svg+xml"]),
    ('<a href="data:text/html;base64,PHNjcmlwdD4=">x</a>', ["data:text"]),
    ('<meta http-equiv="refresh" content="0;url=https://evil.example">', ["<meta", "refresh"]),
    ('<base href="https://evil.example/">', ["<base", "evil"]),
    ('<p onclick="x()" onmouseover="y()">t</p>', ["onclick", "onmouseover"]),
    ('<img src="//tracker.example/p.gif">', ["tracker"]),
    ('<a href="/logout">x</a><a href="//evil.example">y</a>', ["/logout", "evil"]),
    ("<math><mtext><table><mglyph><style><img src=x onerror=alert(1)>", ["onerror"]),
    ("<!--<img src=x onerror=alert(1)>--><p>t</p>", ["onerror", "<!--"]),
]


@pytest.mark.parametrize(("raw", "forbidden"), MALICIOUS)
def test_malicious_html_is_neutralised(raw: str, forbidden: list[str]) -> None:
    out = sanitize(raw)
    for bad in forbidden:
        assert bad.lower() not in out.lower(), (raw, out)


def test_safe_formatting_and_links_survive() -> None:
    out = sanitize(
        '<p style="color:#c00;font-weight:bold">Привіт</p>'
        '<table border="1"><tr><td colspan="2">клітинка</td></tr></table>'
        '<a href="https://example.org/a?b=1">посилання</a> <a href="mailto:a@example.org">m</a>'
    )
    assert "color:#c00" in out.replace(" ", "") and "Привіт" in out and 'colspan="2"' in out
    assert 'href="https://example.org/a?b=1"' in out
    assert 'target="_blank"' in out and 'rel="noopener noreferrer"' in out
    assert 'href="mailto:a@example.org"' in out


def test_remote_images_blocked_until_asked() -> None:
    clean = sanitize(
        '<p>x</p><img src="https://track.example/pixel.gif?u=1" width="1">'
        '<img src="data:image/png;base64,iVBORw0KGgo=">'
    )
    assert has_remote_images(clean)
    blocked = block_remote_images(clean)
    assert "track.example" not in blocked and 'data-blocked="1"' in blocked
    assert "data:image/png;base64,iVBORw0KGgo=" in blocked  # inline images stay
    doc = frame_document(clean, None, images=False)
    assert "track.example" not in doc
    assert "track.example" in frame_document(clean, None, images=True)


def test_frame_csp() -> None:
    strict = frame_csp(images=False)
    assert "default-src 'none'" in strict and "img-src data:;" in strict + ";"
    assert "script-src" not in strict and "allow-scripts" not in strict
    assert "sandbox" in strict and "frame-ancestors 'self'" in strict
    assert "https:" in frame_csp(images=True)


def test_text_body_is_escaped_and_linkified() -> None:
    out = text_to_html("<b>не тег</b> https://example.org/x?a=1&b=2")
    assert "<b>" not in out and "&lt;b&gt;" in out
    assert '<a href="https://example.org/x?a=1&amp;b=2" target="_blank"' in out
    doc = frame_document(None, "<script>alert(1)</script>", images=False)
    assert "<script>" not in doc


def test_oversized_html_is_cut() -> None:
    raw = "<p>" + "а" * (MAX_HTML + 10_000) + "</p><script>x</script>"
    out = sanitize(raw)
    assert len(out) <= MAX_HTML + 100 and "<script" not in out
