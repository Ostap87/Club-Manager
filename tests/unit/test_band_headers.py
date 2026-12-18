"""The header blocks of pages with the band of «Діловий» (ui-styles-spec.md, section 5).

On the band the header text column sets the text tokens (fg, fg-soft, fg-muted, fg-faint,
link, icon) to white; a raw shade such as ``text-ink-500`` or ``text-accent-700`` would stay
grey or blue on indigo. Badges and chips there get a plate of the field colour, but a linked
one cannot (its ::after is its touch area), so the header blocks have none."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
_BLOCK = re.compile(
    r"\{%-? block (breadcrumbs|heading|subheading)\s*-?%\}(.*?)\{%-? endblock", re.S
)
_CLASS = re.compile(r'class="([^"]*)"')
_PALETTE = (
    "ink|accent|surface|slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|"
    "emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose"
)
_RAW = re.compile(rf"(?:[\w-]+:)*(?:text|bg|border|decoration)-(?:{_PALETTE})-\d+(?:/\d+)?")
# Pages owned by other streams that still use raw ink shades; styles.css keeps their text
# white with one rule outside the layers until they move to text-fg-faint.
LEFT = {
    "app/modules/athletes/templates/athletes/csv.html",
    "app/modules/athletes/templates/athletes/import.html",
    "app/modules/athletes/templates/athletes/list.html",
    "app/modules/athletes/templates/athletes/sharing.html",
    "app/modules/mail/templates/mail/access.html",
}
# Modules on unmerged branches of another stream: their header blocks keep the raw shades of
# main and rely on the same rule outside the layers. Empty this once those branches merge and
# move the headers to text-fg-faint and text-link.
PENDING = ("attendance", "groups", "trials", "summary")


def _pending(name: str) -> bool:
    return any(name.startswith(f"app/modules/{m}/") for m in PENDING)


def _band_pages() -> dict[str, str]:
    pages = {}
    for path in sorted(APP.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        if "{% set band = false %}" in text or "{% block header %}" in text:
            continue
        blocks = "\n".join(m.group(2) for m in _BLOCK.finditer(text))
        if blocks:
            pages[path.relative_to(ROOT).as_posix()] = blocks
    return pages


PAGES = _band_pages()


def test_there_are_band_pages_to_check() -> None:
    assert "app/modules/teams/templates/teams/team.html" in PAGES
    assert "app/modules/groups/templates/groups/group.html" in PAGES


def test_header_blocks_use_the_text_tokens() -> None:
    found = []
    for name, blocks in PAGES.items():
        for classes in _CLASS.findall(blocks):
            raw = [c for c in classes.split() if _RAW.fullmatch(c)]
            if raw and name not in LEFT and not _pending(name):
                found.append((name, raw))
    assert not found, found


def test_the_pages_left_still_need_the_fallback() -> None:
    # Once a page in LEFT is on tokens, drop it from the list (and the rule with the list).
    css = (ROOT / "static" / "src" / "styles.css").read_text(encoding="utf-8")
    assert ":is(.text-ink-500, .text-ink-600, .text-accent-700)" in css
    for name in LEFT:
        assert "text-ink-" in PAGES[name], name


def test_badges_on_the_band_stand_on_a_plate() -> None:
    css = (ROOT / "static" / "src" / "styles.css").read_text(encoding="utf-8")
    assert "[data-band] .page-head-text :is(.badge, .chip):not(a)::after" in css
    linked = []
    for name, blocks in PAGES.items():
        for tag in re.findall(r"<a\b[^>]*>", blocks):
            classes = (_CLASS.search(tag) or [None, ""])[1].split()
            if {"badge", "chip"} & set(classes):
                linked.append((name, tag))
    assert not linked, linked
