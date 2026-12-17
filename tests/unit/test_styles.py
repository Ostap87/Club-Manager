"""Interface styles: which style a page is drawn in (``app.core.styles``)."""

from __future__ import annotations

import pytest

from app.core import i18n, styles

ALL = ("classic", "minimal", "business", "contrast")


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


def test_only_classic_is_offered_for_now() -> None:
    """Stage 1: the other styles have no CSS yet, so they are neither offered nor kept."""
    assert styles.offered() == ("classic",)
    assert [c.value for c in styles.choices()] == ["classic"]
    assert styles.resolve("business", "minimal", staff=True) == "classic"
    # One style: a page reads nothing to find it.
    assert styles.for_request(None, None, None, "/") == "classic"  # type: ignore[arg-type]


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
