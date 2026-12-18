"""Interface styles: which style a page is drawn in (``app.core.styles``)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core import i18n, styles

ALL = ("classic", "minimal", "business", "contrast")
CSS = Path(__file__).resolve().parents[2] / "static" / "src"


@pytest.fixture
def every_style(monkeypatch: pytest.MonkeyPatch) -> None:
    """As after stage 2: every style has its CSS and may be chosen."""
    monkeypatch.setattr(styles, "OFFERED", ALL)


@pytest.mark.usefixtures("every_style")
@pytest.mark.parametrize(
    ("club", "personal", "staff", "expected"),
    [
        ("business", None, True, "business"),  # the club's style
        ("business", "minimal", True, "minimal"),  # a member of the staff chose their own
        ("business", "minimal", False, "business"),  # an athlete always sees the club's
        ("business", "neon", True, "business"),  # an unknown own choice is passed over
        ("neon", None, True, "classic"),  # an unknown club value: the default
        (None, None, True, "classic"),  # the club chose nothing
        (None, "contrast", True, "contrast"),
        (42, ["minimal"], True, "classic"),  # not even a string: never an error
    ],
)
def test_resolve(club: object, personal: object, staff: bool, expected: str) -> None:
    assert styles.resolve(club, personal, staff=staff) == expected


def test_every_style_is_offered() -> None:
    """Stage 3: every style has its CSS and may be chosen."""
    assert styles.offered() == ALL
    assert [c.value for c in styles.choices()] == list(ALL)
    assert styles.resolve("business", "minimal", staff=True) == "minimal"


def test_with_one_style_offered_a_page_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(styles, "OFFERED", ("classic",))
    assert styles.resolve("business", "minimal", staff=True) == "classic"
    assert styles.for_request(None, None, None, "/") == "classic"  # type: ignore[arg-type]
    assert styles.for_club(object(), "club-id") == {}  # type: ignore[arg-type]


@pytest.mark.usefixtures("every_style")
def test_the_setup_wizard_is_classic() -> None:
    assert styles.for_request(None, None, None, "/setup") == "classic"  # type: ignore[arg-type]


def test_every_style_has_its_texts_and_bar_colours() -> None:
    t = i18n.get_translator("uk")
    assert styles.STYLES == ALL and styles.DEFAULT in styles.OFFERED
    for key in styles.STYLES:
        assert t.has(f"style.name.{key}") and t.has(f"style.about.{key}"), key
        assert key in styles.THEME_COLORS, key
    assert styles.theme_colors("neon") == styles.THEME_COLORS["classic"]


@pytest.mark.usefixtures("every_style")
def test_the_chooser_entries() -> None:
    t = i18n.get_translator("uk")
    personal = styles.chooser(t.gettext, club="business")
    assert [e["value"] for e in personal] == ["club", *ALL]
    assert personal[0]["label"] == "Як у клубі (Діловий)" and personal[0]["swatch"] == "business"
    assert [e["value"] for e in styles.chooser(t.gettext)] == list(ALL)


def _colour(css: str, selector: str, token: str) -> str:
    """The first value of `token` after `selector` in `css`."""
    start = css.index(selector)
    match = re.search(token + r":\s*(#[0-9a-fA-F]{6})", css[start:])
    assert match, f"no {token} after {selector}"
    return match.group(1).lower()


@pytest.mark.parametrize("style", ALL)
def test_the_browser_bar_has_the_colour_of_the_css(style: str) -> None:
    """THEME_COLORS repeats a colour of the CSS for every style and mode: the page
    background, but the top bar for contrast, whose top bar is dark in both modes."""
    token = "--color-chrome" if style == "contrast" else "--color-page"
    if style == "classic":
        app = (CSS / "app.css").read_text(encoding="utf-8")
        light, dark = _colour(app, "@theme {", token), _colour(app, "  .dark {", token)
    else:
        values = (CSS / "styles.css").read_text(encoding="utf-8")
        light = _colour(values, f'[data-style="{style}"] {{', token)
        dark = _colour(values, f'[data-style="{style}"].dark', token)
    bar = styles.THEME_COLORS[style]
    assert (bar.light.lower(), bar.dark.lower()) == (light, dark)
