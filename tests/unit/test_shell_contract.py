"""The contract of the application shell (stage 2): the names that the foundation task
fixed and that one task uses from another. Design:
docs/development/design/shell-and-home.md, "Contract between the tasks".

Only what crosses a boundary between two tasks is named here (a function one task calls
in another's module, a macro, a shared file), and nothing about behaviour, so these tests
stay true while the tasks fill the stubs. What belongs to one task alone, and where that
task starts, is in tests/api/test_shell_start_*.py. This file is the coordinator's; no
task edits it."""

from __future__ import annotations

import inspect
import math
import re
from collections.abc import Callable
from dataclasses import MISSING, fields
from pathlib import Path
from typing import Any

import pytest

from app.core import branding, hints, personal, search, usermenu
from app.core.i18n import Translator, load_catalog
from app.core.models import STAFF_ROLES
from app.core.modules.registry import HomeAction, ModuleSpec, NavItem
from app.core.web.templating import templates
from tests.unit.test_i18n import LOCALE_DIRS, ROOT

SRC = ROOT / "static" / "src"
JS = ROOT / "static" / "js"
BASE = ROOT / "app" / "core" / "templates" / "core" / "base.html"


def _params(fn: Callable[..., Any]) -> list[str]:
    return list(inspect.signature(fn).parameters)


def _defaults(cls: type) -> dict[str, Any]:
    """Field name -> default of a dataclass (``MISSING``: the field is required)."""
    return {f.name: f.default for f in fields(cls)}


# ---- Registry ----------------------------------------------------------------------------


def test_nav_item_has_a_place_and_it_changes_nothing_else() -> None:
    plain = NavItem("nav.me", "/me", "user", hideable=False)
    moved = NavItem("nav.me", "/me", "user", hideable=False, place="user")
    assert (plain.place, moved.place) == ("sidebar", "user")
    assert moved.ui_key == plain.ui_key == "nav:/me"

    # The entry stays a part of its module: hiding the other section does not close it.
    def keys(me: NavItem) -> tuple[str, ...]:
        spec = ModuleSpec("m", "module.m", Path("."), nav=[NavItem("nav.x", "/x", "users"), me])
        return spec.section_keys()

    assert keys(moved) == keys(plain)


def test_home_action_has_an_optional_caption_and_counter() -> None:
    bare = HomeAction("x.do", "/x/new", "plus")
    assert bare.caption_key is None and bare.count is None
    full = HomeAction("x.do", "/x/new", "plus", "x.create", 10, "x.do.caption", lambda db, ctx: 3)
    assert full.caption_key == "x.do.caption" and full.count is not None


# ---- What one task calls in another's module ---------------------------------------------


def test_search_extension_point() -> None:
    """Modules register entities with these names; the layout gets ``scopes_for``."""
    assert search.SEARCH_EXTENSION_POINT == "search.entity"
    row = _defaults(search.SearchRow)
    assert [name for name, default in row.items() if default is MISSING] == ["title", "href"]
    assert {"subtitle": "", "image": None, "initials": "", "icon": None}.items() <= row.items()
    assert {"color": None, "badge": ""}.items() <= row.items()
    page = _defaults(search.SearchPage)
    assert [name for name, default in page.items() if default is MISSING] == ["rows", "total"]
    assert page["more_href"] is None
    entity = _defaults(search.SearchEntity)
    assert [name for name, default in entity.items() if default is MISSING] == [
        "key",
        "label_key",
        "icon",
        "search",
    ]
    assert {"permission": None, "admin_only": False, "nav": None}.items() <= entity.items()
    assert {"min_chars": 2, "order": 100, "roles": STAFF_ROLES}.items() <= entity.items()
    assert {"placeholder_key", "hint_key", "empty_key"} <= set(entity)
    assert _params(search.scopes_for) == ["db", "actor", "perms"]


def test_branding_names() -> None:
    assert _params(branding.brand_for) == ["db", "club"]
    assert {"name", "logo_url", "plate", "letters", "color"} <= set(_defaults(branding.Brand))


def test_hints_names() -> None:
    assert _params(hints.enabled) == ["db", "actor"]
    assert _params(hints.set_enabled) == ["db", "actor", "on"]


def test_names_of_the_user_menu_and_the_theme() -> None:
    assert usermenu.USER_AVATAR_EXTENSION_POINT == "user.avatar"
    assert callable(usermenu.build) and callable(usermenu.photo)
    assert callable(personal.theme) and callable(personal.set_theme)


# ---- Macros and icons --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "macros"),
    [
        ("_brand.html", {"club_mark": ("size",), "app_mark": ("size",)}),
        ("_search.html", {"search_trigger": ("kind",), "search_dialog": ()}),
        ("_hint.html", {"hint": ("key", "about")}),
        ("_user_menu.html", {"user_menu": ()}),
        ("_tiles.html", {"tile_grid": ("actions",)}),
    ],
)
def test_macro_files_export_the_macros(name: str, macros: dict[str, tuple[str, ...]]) -> None:
    module = templates().env.get_template(f"core/partials/{name}").module
    for macro, arguments in macros.items():
        assert tuple(getattr(module, macro).arguments) == arguments, macro


def test_new_icons_are_drawn() -> None:
    icon = templates().env.get_template("core/partials/_icons.html").module.icon
    fallback = str(icon("no-such-icon"))
    drawn = {name: str(icon(name)) for name in ("chevron-down", "monitor", "sliders")}
    assert fallback not in drawn.values() and len(set(drawn.values())) == 3


# ---- Shared files: one style sheet and one script per owner ------------------------------


def test_style_sheets_are_merged_in_the_agreed_order() -> None:
    main = (SRC / "app.css").read_text(encoding="utf-8")
    names = re.findall(r'^@import "\./([\w-]+)\.css";$', main, re.M)
    assert names == [
        "shell",
        "search",
        "brand",
        "home",
        "filters",
        "athletes-list",
        "profile",
        "behaviour",
        "settings-nav",
        "functions",
        "matrix",
        "audit",
        "rows",
        "styles",
    ]
    # After everything else in app.css, so that a file of the shell can refine a component.
    assert main.index('@import "./shell.css"') > main.index("@media (pointer: coarse)")
    for name in names:
        assert (SRC / f"{name}.css").is_file(), name


def test_scripts_are_loaded_in_the_agreed_order() -> None:
    base = BASE.read_text(encoding="utf-8")
    loaded = re.findall(r"static\('js/([\w-]+)\.js'\)", base)
    assert loaded == [
        "theme-init",
        "app",
        "theme",
        "menu",
        "search",
        "hints",
        "tours",
        "pwa",
        "confirm-again",
        "settings",
    ]
    for name in loaded:
        assert (JS / f"{name}.js").is_file(), name
    # Moved out of app.js, not copied: a second handler would undo the first.
    common = (JS / "app.js").read_text(encoding="utf-8")
    assert "data-theme-toggle" not in common and "quick-search" not in common
    assert 'data-theme="{{ theme_pref }}"' in base


def test_icon_links_point_to_files() -> None:
    base = BASE.read_text(encoding="utf-8")
    icons = re.findall(
        r"<link rel=\"(?:icon|apple-touch-icon)\" href=\"{{ static\('([^']+)'\)", base
    )
    assert icons == ["img/favicon-32.png", "img/favicon.svg", "img/apple-touch-icon.png"]
    for path in icons:
        assert (ROOT / "static" / path).is_file(), path


# ---- Texts -------------------------------------------------------------------------------


def test_new_plural_texts_have_every_form() -> None:
    t = Translator("uk", load_catalog("uk", LOCALE_DIRS))
    for key in ("search.found", "athletes.search.clubs.count"):
        forms = {t.ngettext(key, n) for n in (1, 2, 5)}
        assert len(forms) == 3 and not any(key in form for form in forms), key


# ---- Sizes and contrast (the design, section 3) ------------------------------------------

# Tailwind's palette (oklch: lightness, chroma, hue) for the colours named below.
PALETTE = {
    "indigo-600": (0.511, 0.262, 276.966),
    "fuchsia-600": (0.591, 0.293, 322.896),
    "red-600": (0.577, 0.245, 27.325),
}


def _oklab(colour: tuple[float, float, float]) -> tuple[float, float, float]:
    lightness, chroma, hue = colour
    return (
        lightness,
        chroma * math.cos(math.radians(hue)),
        chroma * math.sin(math.radians(hue)),
    )


def _luminance(lab: tuple[float, float, float]) -> float:
    """Relative luminance (WCAG) of an Oklab colour, clipped to sRGB as a browser does."""
    lightness, a, b = lab
    l_ = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    red = 4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_
    green = -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_
    blue = -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_
    red, green, blue = (min(1.0, max(0.0, v)) for v in (red, green, blue))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_with_white(lab: tuple[float, float, float]) -> float:
    return 1.05 / (_luminance(lab) + 0.05)


def test_white_initials_are_readable_on_the_whole_avatar() -> None:
    css = (SRC / "app.css").read_text(encoding="utf-8")
    rule = re.search(r"^  \.avatar \{(.*?)^  \}", css, re.S | re.M)
    assert rule and "text-white" in rule.group(1)
    names = re.search(r"\bfrom-([a-z]+-\d+) to-([a-z]+-\d+)", rule.group(1))
    assert names, "the avatar's gradient"
    start, end = _oklab(PALETTE[names.group(1)]), _oklab(PALETTE[names.group(2)])
    # The gradient is mixed in Oklab: every point of it must carry the white letters.
    worst = min(
        contrast_with_white(
            (
                start[0] + (end[0] - start[0]) * step / 20,
                start[1] + (end[1] - start[1]) * step / 20,
                start[2] + (end[2] - start[2]) * step / 20,
            )
        )
        for step in range(21)
    )
    assert worst >= 4.5, worst


def test_touch_targets_are_44_px() -> None:
    css = (SRC / "app.css").read_text(encoding="utf-8")
    touch = css[css.index("/* ---- Touch ---- */") : css.index("/* ---- The shell")]
    for rule in (
        ".btn { min-height: 2.75rem; }",
        ".btn-sm { @apply px-3 text-sm; min-height: 2.75rem; }",
        ".btn-icon { @apply size-11; }",
        ".nav-link { min-height: 2.75rem; }",
        ".nav-pin { @apply size-11; }",
        ".nav-row > a { @apply pr-12; }",
    ):
        assert rule in touch, rule
    assert "html { scroll-padding-top: 4.5rem; }" in css


def test_count_badges_are_white_on_red_in_every_style() -> None:
    # --color-on-danger is red in «Контрастний» (its danger button is outlined), so the red
    # count dots on the bars carry plain white, readable on red-600.
    css = (SRC / "app.css").read_text(encoding="utf-8")
    for name in ("topbar-count", "bottom-nav-count"):
        rule = re.search(rf"^  \.{name} \{{(.*?)^  \}}", css, re.S | re.M)
        assert rule and "bg-red-600" in rule.group(1) and "text-white" in rule.group(1), name
    assert contrast_with_white(_oklab(PALETTE["red-600"])) >= 4.5
    layout = (ROOT / "app/core/templates/core/layout.html").read_text(encoding="utf-8")
    assert 'class="topbar-count"' in layout
