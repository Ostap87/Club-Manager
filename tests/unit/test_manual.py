"""The user manual: the Markdown subset it is written in, and every chapter's file."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, cast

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
    # A browser reads "/\\host" as "//host".
    assert "<a" not in inline("[a](/\\evil.example)")


def test_stars_in_an_address_are_not_marks() -> None:
    assert inline("**a [t](/x**y) z") == '**a <a href="/x**y">t</a> z'
    assert inline("[a](/x*y) and [b](/z*w)") == ('<a href="/x*y">a</a> and <a href="/z*w">b</a>')
    # Marks around and inside a link still work.
    assert inline("**see [the *list*](/help/x)**") == (
        '<strong>see <a href="/help/x">the <em>list</em></a></strong>'
    )
    # What the renderer uses to keep links aside cannot be smuggled in by the text.
    assert inline("a\x000\x00b\x01 [t](/x)") == 'a0b <a href="/x">t</a>'


def test_indent_of_any_kind_and_deep_nesting_do_not_break() -> None:
    # Text pasted from an office program: a no-break space before a list mark.
    for text in ("\u00a0- item", "text\n\u00a01. item", "- a\n\u00a0- b", "\f- x"):
        render(text)  # used to fail with an IndexError
    assert "<li>a<ul>\n<li>b</li>\n</ul></li>" in render("- a\n\u00a0- b").html
    deep = "> " * 600 + "bottom"
    html = render(deep).html
    assert "bottom" in html and html.count("<aside") == html.count("</aside>") <= 12
    nested = "\n".join("  " * i + "- level" for i in range(300))
    html = render(nested).html
    assert html.count("<ul>") == html.count("</ul>") <= 12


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
        "block.webp": Picture("/static/manual/uk/block.webp", 672, 674),
    }
    text = "![Shown <here>](a.webp)\n\n![Missing](b.webp)\n\n![Phone](phone.webp)"
    done = render(text, picture=known.get)
    assert done.images == ["a.webp", "b.webp", "phone.webp"]
    assert (
        '<figure><img src="/static/manual/uk/a.webp?v=1" alt="Shown &lt;here&gt;"'
        ' width="1280" height="800" loading="lazy">'
    ) in done.html
    assert 'loading="lazy"' not in render(text, picture=known.get, lazy=False).html
    # A phone screen is shown narrow; a cut-out that is nearly square is not one.
    assert '<figure class="manual-tall"><img src="/static/manual/uk/phone.webp"' in done.html
    assert "manual-tall" not in render("![Block](block.webp)", picture=known.get).html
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
        ("a.md", "---\ntitle: T\nsection: start\npaths: //evil.example\n---\nx"),
        ("a.md", "---\ntitle: T\nsection: start\npaths: /\\evil.example\n---\nx"),
        ("a.md", "---\ntitle: T\nsection: start\n---\n" + "x" * 200_001),
    ],
)
def test_parse_refuses(tmp_path: Path, name: str, text: str) -> None:
    with pytest.raises(ValueError):
        parse(_file(tmp_path, name, text), None)


def test_parse_encodings(tmp_path: Path) -> None:
    text = "---\ntitle: Тема\nsection: start\n---\nТекст.\n"
    # Saved with a byte order mark (Notepad): still a chapter.
    marked = tmp_path / "bom.md"
    marked.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    assert parse(marked, None).title == "Тема"
    # Another encoding is a fault like any other, not a crash of its own kind.
    for name, encoding in (("ansi.md", "cp1251"), ("wide.md", "utf-16")):
        path = tmp_path / name
        path.write_bytes(text.encode(encoding))
        with pytest.raises(ValueError):
            parse(path, None)


class _NoModules:
    @staticmethod
    def all() -> list[object]:
        return []


@pytest.fixture
def manual_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A manual of its own: chapters in a temporary directory, no modules."""
    from app.core.help import chapters as module

    monkeypatch.setattr(module, "CONTENT_DIR", tmp_path)
    monkeypatch.setattr(module, "registry", _NoModules())
    monkeypatch.setattr(module, "_lists", {})
    monkeypatch.setattr(module, "_cache", {})
    monkeypatch.setattr(module, "_told", set())
    (tmp_path / "uk").mkdir()
    return tmp_path


def _write(directory: Path, name: str, title: str, order: int = 10) -> None:
    text = f"---\ntitle: {title}\nsummary: s\nsection: start\norder: {order}\n---\nBody.\n"
    (directory / name).write_text(text, encoding="utf-8")


def test_a_bad_file_is_left_out_and_reported_once(
    manual_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from app.core.context import Actor
    from app.core.help.chapters import all_chapters, page_help
    from app.core.models import Role

    uk = manual_dir / "uk"
    _write(uk, "10-good.md", "Good")
    _write(uk, "20-good.md", "Same address", 20)  # repeats /help/good
    (uk / "30-ansi.md").write_bytes("---\ntitle: Тема\nsection: start\n---\nx".encode("cp1251"))
    (uk / "40-broken.md").write_text("no header at all", encoding="utf-8")
    with caplog.at_level("ERROR", logger="scm.help"):
        for _ in range(5):
            assert [c.title for c in all_chapters(fresh=True)] == ["Good"]
        # The help button of every page asks too: it must not fail either.
        nobody = cast(Any, None)  # no chapter for the page: nothing to ask the database
        assert page_help(nobody, Actor("u", "u", None, Role.ADMIN), nobody, "/athletes") == "/help"
    assert len(caplog.records) == 3  # two unreadable files and one repeated address, once


def test_another_language_takes_what_it_lacks_from_the_default(manual_dir: Path) -> None:
    from app.core.help.chapters import all_chapters

    (manual_dir / "en").mkdir()
    _write(manual_dir / "uk", "10-first.md", "Перший")
    _write(manual_dir / "uk", "20-second.md", "Другий", 20)
    _write(manual_dir / "en", "10-first.md", "First")
    assert [c.title for c in all_chapters("en")] == ["First", "Другий"]
    assert [c.title for c in all_chapters("uk")] == ["Перший", "Другий"]
    assert [c.title for c in all_chapters("de")] == ["Перший", "Другий"]


def test_the_list_is_not_scanned_on_every_call(
    manual_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.help import chapters as module

    _write(manual_dir / "uk", "10-first.md", "First")
    assert len(module.all_chapters()) == 1
    _write(manual_dir / "uk", "20-second.md", "Second", 20)
    assert len(module.all_chapters()) == 1  # within the interval: the list of a moment ago
    assert len(module.all_chapters(fresh=True)) == 2
    monkeypatch.setattr(module, "RECHECK_SECONDS", 0.0)
    _write(manual_dir / "uk", "30-third.md", "Third", 30)
    assert len(module.all_chapters()) == 3


def test_the_picture_script_keeps_to_its_own_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A developer's own settings must never reach the temporary installation: with them
    the script would write demo people into a real club."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("manual_shots", ROOT / "scripts/manual_shots.py")
    assert spec is not None and spec.loader is not None
    shots = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "manual_shots", shots)  # dataclasses look it up
    spec.loader.exec_module(shots)
    monkeypatch.setenv("SCM_DATABASE_URL", "sqlite:///C:/real/club/scm.db")
    monkeypatch.setenv("SCM_PUBLIC_URL", "https://club.example.com")
    monkeypatch.setenv("scm_modules", "something")
    env = shots.child_env(tmp_path)
    assert env["SCM_DATABASE_URL"] == f"sqlite:///{(tmp_path / 'scm.db').as_posix()}"
    assert env["SCM_DATA_DIR"] == str(tmp_path) and env["SCM_PUBLIC_URL"] == ""
    assert "scm_modules" not in env and "PATH" in {k.upper() for k in env}
    # Every picture has a name of its own, and belongs to a chapter.
    names = [s.name for s in shots.SHOTS]
    assert len(names) == len(set(names))
    used = {
        name.removesuffix(".webp")
        for path, _module in _files()
        for name in PICTURE.findall(path.read_text("utf-8"))
    }
    assert set(names) == used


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


def test_a_star_in_a_path_is_one_part_of_the_address() -> None:
    people = _chapter("people", "P", "", ("/athletes",))
    csv = _chapter("csv", "C", "", ("/athletes/csv/family",))
    family = _chapter("family", "F", "", ("/athletes/*/family", "/family"))
    every = [people, family, csv]
    assert chapter_for_path(every, "/athletes/01ABC/family") is family
    assert chapter_for_path(every, "/athletes/01ABC/family/add") is family
    assert chapter_for_path(every, "/athletes/01ABC") is people
    assert chapter_for_path(every, "/athletes/family") is people
    assert chapter_for_path(every, "/athletes/csv/family") is csv  # the exact one wins
    # "Open this page" needs one address.
    assert family.page == "/family" and people.page == "/athletes"
    assert _chapter("x", "X", "", ("/athletes/*/family",)).page is None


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
