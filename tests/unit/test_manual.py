"""The user manual: the Markdown subset it is written in, and every chapter's file."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.help.chapters import (
    DEFAULT_LANG,
    Chapter,
    chapter_for_path,
    parse,
    search,
    snippet,
)
from app.core.help.markdown import Picture, inline, plain, render
from app.core.web.templating import STATIC_DIR

ROOT = Path(__file__).resolve().parents[2]
LINK = re.compile(r"\]\((/help/([a-z0-9-]+))\)")
PICTURE = re.compile(r"^!\[[^\]]*\]\(([^)]+)\)\s*$", re.M)
# What the readers of a chapter may also read: a link must not lead to a closed door.
MAY_READ = {
    "all": {"all"},
    "cabinet": {"all", "cabinet"},
    "staff": {"all", "staff", "cabinet"},
    "admin": {"all", "staff", "cabinet", "admin"},
}


# ---- The Markdown subset -----------------------------------------------------------------


def test_inline_marks_and_escaping() -> None:
    assert inline("**a** *b* `c<d>` e") == "<strong>a</strong> <em>b</em> <code>c&lt;d&gt;</code> e"
    assert inline('<script>x</script> & "q"') == (
        "&lt;script&gt;x&lt;/script&gt; &amp; &quot;q&quot;"
    )
    # A star with spaces around is a star; a backtick without a pair stays.
    assert inline("2 * 3 * 4 and `one") == "2 * 3 * 4 and `one"


def test_links_only_to_safe_addresses() -> None:
    assert inline("[a](/help/x)") == '<a href="/help/x">a</a>'
    assert 'target="_blank" rel="noopener noreferrer"' in inline(
        "[a](https://example.com/?a=1&b=2)"
    )
    assert "&amp;b=2" in inline("[a](https://example.com/?a=1&b=2)")
    for bad in ("javascript:alert(1)", "data:text/html,x", "//evil.example", "help/x"):
        assert "<a" not in inline(f"[a]({bad})"), bad


def test_blocks() -> None:
    text = """Intro line
goes on.

## Task one

1. First
   more of first
2. Second
   - inner a
   - inner b

- bullet

> [!TIP]
> Try **this**.

| A | B |
|---|---|
| 1 | <b> |

---
"""
    done = render(text, note_label=lambda kind: kind.upper())
    html = done.html
    assert "<p>Intro line goes on.</p>" in html
    assert '<h2 id="s1">Task one</h2>' in html
    assert [h.text for h in done.headings] == ["Task one"]
    assert "<ol>\n<li>First more of first</li>" in html
    assert "<li>Second<ul>\n<li>inner a</li>\n<li>inner b</li>\n</ul></li>" in html
    assert "<ul>\n<li>bullet</li>\n</ul>" in html
    assert '<aside class="manual-note manual-note-tip"><p class="manual-note-label">TIP</p>' in html
    assert "<p>Try <strong>this</strong>.</p></aside>" in html
    assert "<th>A</th><th>B</th>" in html and "<td>1</td><td>&lt;b&gt;</td>" in html
    assert html.rstrip().endswith("<hr>")


def test_pictures() -> None:
    known = {
        "a.webp": Picture("/static/manual/uk/a.webp?v=1", 1280, 800),
        "phone.webp": Picture("/static/manual/uk/phone.webp", 780, 1688),
    }
    text = "![Shown <here>](a.webp)\n\n![Missing](b.webp)\n\n![Phone](phone.webp)"
    done = render(text, picture=known.get)
    assert done.images == ["a.webp", "b.webp", "phone.webp"]
    assert (
        '<figure><img src="/static/manual/uk/a.webp?v=1" alt="Shown &lt;here&gt;"'
        ' width="1280" height="800" loading="lazy">'
    ) in done.html
    assert 'loading="lazy"' not in render(text, picture=known.get, lazy=False).html
    # A phone screen is shown narrow.
    assert '<figure class="manual-tall"><img src="/static/manual/uk/phone.webp"' in done.html
    assert "<figcaption>Shown &lt;here&gt;</figcaption>" in done.html
    assert "b.webp" not in done.html  # not made yet: the text stands without it


def test_raw_html_never_gets_through() -> None:
    nasty = '<img src=x onerror=alert(1)>\n\n- <script>alert(1)</script>\n\n> <iframe src="//x">'
    html = render(nasty).html
    assert "<img" not in html and "<script" not in html and "<iframe" not in html


def test_plain_text_for_search() -> None:
    text = plain("## Head\n\n1. **Bold** and [link](/help/x)\n\n> [!TIP]\n> tip\n\n![Alt](a.webp)")
    assert "Head" in text and "Bold and link" in text and "tip" in text and "Alt" in text
    assert not re.search(r"[*#\[\]>`]", text)


# ---- Reading a chapter file --------------------------------------------------------------


def _file(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_parse_header(tmp_path: Path) -> None:
    path = _file(
        tmp_path,
        "30-some-topic.md",
        "---\ntitle: Topic\nsummary: About: it\nsection: athletes\norder: 30\n"
        "audience: admin\npaths: /a, /b/c\n---\n\nBody **text**.\n",
    )
    c = parse(path, "athletes")
    assert (c.slug, c.title, c.summary) == ("some-topic", "Topic", "About: it")
    assert (c.section, c.order, c.audience, c.module) == ("athletes", 30, "admin", "athletes")
    assert c.paths == ("/a", "/b/c") and c.href == "/help/some-topic"
    assert c.body.strip() == "Body **text**." and "body text." in c.text


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Bad Name.md", "---\ntitle: T\nsection: start\n---\nx"),
        ("a.md", "title: T\nsection: start\n\nx"),
        ("a.md", "---\nsection: start\n---\nx"),
        ("a.md", "---\ntitle: T\nsection: nowhere\n---\nx"),
        ("a.md", "---\ntitle: T\nsection: start\naudience: everyone\n---\nx"),
        ("a.md", "---\ntitle: T\nsection: start\norder: first\n---\nx"),
        ("a.md", "---\ntitle: T\nsection: start\npaths: athletes\n---\nx"),
        ("a.md", "---\ntitle: T\nsection: start\ncolour: red\n---\nx"),
    ],
)
def test_parse_refuses(tmp_path: Path, name: str, text: str) -> None:
    with pytest.raises(ValueError):
        parse(_file(tmp_path, name, text), None)


def _chapter(slug: str, title: str, body: str, paths: tuple[str, ...] = ()) -> Chapter:
    text = f"{title} {plain(body)}".casefold()
    return Chapter(slug, title, "", "start", 1, "staff", None, body, paths, text)


def test_search_and_snippet() -> None:
    a = _chapter("a", "Membership", "How to record a payment for a month.")
    b = _chapter("b", "Payments", "A membership is paid here. " + "Filler. " * 40 + "Refund rules.")
    assert search([a, b], "  ") == []
    assert [c.slug for c in search([a, b], "membership")] == ["a", "b"]  # title first
    assert [c.slug for c in search([a, b], "PAYMENTS")] == ["b"]
    assert [c.slug for c in search([a, b], "refund membership")] == ["b"]
    piece = snippet(b, "refund")
    assert "Refund rules" in piece and piece.startswith("…") and len(piece) < 200


def test_chapter_for_path_takes_the_longest_prefix() -> None:
    a = _chapter("a", "A", "", ("/athletes",))
    b = _chapter("b", "B", "", ("/athletes/import",))
    assert chapter_for_path([a, b], "/athletes/import") is b
    assert chapter_for_path([a, b], "/athletes/import/preview") is b
    assert chapter_for_path([a, b], "/athletes/01ABC") is a
    assert chapter_for_path([a, b], "/athletesx") is None
    home = _chapter("home", "Home", "", ("/",))
    assert chapter_for_path([a, home], "/") is home
    assert chapter_for_path([a, home], "/athletes") is a
    assert chapter_for_path([a, home], "/help") is None


# ---- Every chapter of the manual ---------------------------------------------------------


def _files() -> list[tuple[Path, str | None]]:
    core = (ROOT / "app" / "core" / "help" / "content" / DEFAULT_LANG).glob("*.md")
    modules = (ROOT / "app" / "modules").glob(f"*/help/{DEFAULT_LANG}/*.md")
    return [*((p, None) for p in sorted(core)), *((p, p.parents[2].name) for p in sorted(modules))]


@pytest.fixture(scope="module")
def chapters() -> list[Chapter]:
    """Every chapter file, read the way the application reads it (a file that cannot be
    read as a chapter fails here; the application would leave it out)."""
    return [parse(path, module) for path, module in _files()]


def test_every_file_is_a_chapter(chapters: list[Chapter]) -> None:
    assert len(chapters) >= 10
    slugs = [c.slug for c in chapters]
    assert len(set(slugs)) == len(slugs), sorted(s for s in slugs if slugs.count(s) > 1)
    for c in chapters:
        assert c.summary, c.slug
        assert c.body.strip(), c.slug


def test_links_lead_to_chapters_the_reader_may_open(chapters: list[Chapter]) -> None:
    by_slug = {c.slug: c for c in chapters}
    problems = []
    for c in chapters:
        for _href, slug in LINK.findall(c.body):
            target = by_slug.get(slug)
            if target is None:
                problems.append(f"{c.slug}: no chapter {slug}")
            elif target.audience not in MAY_READ[c.audience]:
                problems.append(f"{c.slug} ({c.audience}) links to {slug} ({target.audience})")
    assert not problems, problems


def test_pictures_exist(chapters: list[Chapter]) -> None:
    missing = []
    for c in chapters:
        for name in PICTURE.findall(c.body):
            if not (STATIC_DIR / "manual" / DEFAULT_LANG / name).is_file():
                missing.append(f"{c.slug}: {name}")
    assert not missing, missing


def test_text_follows_the_rules(chapters: list[Chapter]) -> None:
    problems = []
    for c in chapters:
        body = re.sub(r"`[^`]*`", "", c.body)
        if re.search(r"<[a-zA-Z/!]", body):
            problems.append(f"{c.slug}: raw HTML")
        if re.search(r"^# ", body, re.M):
            problems.append(f"{c.slug}: a '# ' heading (the title is in the header)")
        if "!" in re.sub(r"!\[|\[!", "", body):
            problems.append(f"{c.slug}: an exclamation mark")
        words = len(plain(c.body).split())
        if not 120 <= words <= 700:
            problems.append(f"{c.slug}: {words} words")
    assert not problems, problems
