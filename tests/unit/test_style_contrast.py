"""Contrast of the three selectable styles (docs/development/design/ui-styles.md, section 5;
ui-styles-spec.md, sections 2 and 7). static/src/styles.css gives each style a light block
and a dark block of tokens; every text pair measured here reaches WCAG 4.5:1, every edge of
a control, icon, status dot and focus ring 3:1. Translucent colours are laid over the
surface they sit on. Run this file as a script to print the table."""

import itertools
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "static" / "src"
FONTS = ROOT / "static" / "fonts"
STYLES = ("minimal", "business", "contrast")
MODES = ("light", "dark")
STATUSES = ("success", "warning", "danger", "info")
BADGES = ("success", "warning", "danger")
PHOTO = ":is(.profile-photo, .athlete-card-badges)"
# The neutral scales: in the [data-style] reset, and the same in both modes of a style.
SCALES = ("--color-ink-", "--color-surface-")

_BLOCK = re.compile(r"([^{}]+)\{([^{}]*)\}")
_DECL = re.compile(r"(--[\w-]+)\s*:\s*([^;]+);")

Rgba = tuple[float, float, float, float]


def _selectors(style: str, tail: str = "") -> dict[str, str]:
    light = f'[data-style="{style}"]{tail}'
    dark = f'[data-style="{style}"].dark{tail}, .dark [data-style="{style}"]{tail}'
    # The token blocks also serve a light swatch (data-mode="light") inside a dark page.
    pane = f'.dark [data-style="{style}"][data-mode="light"]{tail}, {light}'
    return {light: "light", pane: "light", dark: "dark"}


def _blocks() -> tuple[dict, dict]:
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = css.replace("@layer base {", "")
    roots: dict[tuple[str, str], dict[str, str]] = {}
    photos: dict[tuple[str, str], dict[str, str]] = {}
    for match in _BLOCK.finditer(css):
        selector = " ".join(match.group(1).split())
        decls = dict(_DECL.findall(match.group(2)))
        for style in STYLES:
            if selector in _selectors(style):
                roots[(style, _selectors(style)[selector])] = decls
            if selector in _selectors(style, f" {PHOTO}"):
                photos[(style, _selectors(style, f" {PHOTO}")[selector])] = decls
    return roots, photos


BLOCKS, PHOTO_BLOCKS = _blocks()


def _reset_block() -> dict[str, str]:
    css = re.sub(r"/\*.*?\*/", "", (SRC / "styles.css").read_text(encoding="utf-8"), flags=re.S)
    css = css.replace("@layer base {", "")
    for match in _BLOCK.finditer(css):
        if " ".join(match.group(1).split()) == "[data-style]":
            return dict(_DECL.findall(match.group(2)))
    raise AssertionError("styles.css has no [data-style] reset block")


def tokens(style: str, mode: str) -> dict[str, str]:
    """The values in force: the light block, and in dark the dark block over it."""
    merged = dict(BLOCKS[(style, "light")])
    if mode == "dark":
        merged.update(BLOCKS[(style, "dark")])
    return merged


def _rules() -> dict[str, dict[str, str]]:
    css = re.sub(r"/\*.*?\*/", "", (SRC / "styles.css").read_text(encoding="utf-8"), flags=re.S)
    css = re.sub(r"@layer \w+ \{", "", css)
    rules: dict[str, dict[str, str]] = {}
    for match in _BLOCK.finditer(css):
        selector = " ".join(match.group(1).split())
        rules.setdefault(selector, {}).update(_DECL.findall(match.group(2)))
    return rules


RULES = _rules()
# The re-scopes of a style in order: the panel colours kept on <body>, then the top bar,
# then the user menu that opens from it (styles.css, the bars of «Контрастний»).
TOPBAR = (" body", " .topbar")
USER_MENU = (" .user-menu",)
_VAR = re.compile(r"var\((--[\w-]+)\)")


def resolve(value: str, t: dict[str, str]) -> str:
    while _VAR.search(value):
        value = _VAR.sub(lambda m: t[m.group(1)], value)
    return value


def scoped(style: str, mode: str, tails: tuple[str, ...]) -> dict[str, str]:
    """The tokens inside the elements a style re-scopes (each rule read against the one
    before it)."""
    t = tokens(style, mode)
    for tail in tails:
        decls = RULES.get(f'[data-style="{style}"]{tail}', {})
        t.update({name: resolve(value, t) for name, value in decls.items()})
    return t


def colours(t: dict[str, str]) -> dict[str, "Rgba"]:
    return {k.removeprefix("--color-"): parse(v) for k, v in t.items() if k.startswith("--color-")}


def _args(value: str) -> list[str]:
    """The top-level arguments of a function such as linear-gradient(...)."""
    inner = value[value.index("(") + 1 : value.rindex(")")]
    out, depth, start = [], 0, 0
    for i, ch in enumerate(inner):
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            out.append(inner[start:i].strip())
            start = i + 1
    out.append(inner[start:].strip())
    return out


def stops(value: str) -> list[str]:
    """The colours of a gradient (angles and positions dropped)."""
    colours = []
    for arg in _args(value):
        if re.match(r"^[\d.]+deg$", arg):
            continue
        colours.append(re.sub(r"\s+[\d.]+(%|rem|px)?$", "", arg) if arg.startswith("#") else arg)
    return colours


def parse(value: str) -> Rgba:
    value = value.strip().lower()
    if value.startswith("linear-gradient("):
        colours = set(stops(value))
        assert len(colours) == 1, f"not a solid fill: {value!r}"
        value = colours.pop()
    if re.fullmatch(r"#[0-9a-f]{6}", value):
        return (int(value[1:3], 16), int(value[3:5], 16), int(value[5:7], 16), 1.0)
    rgb = re.fullmatch(r"rgb\(\s*(\d+)\s+(\d+)\s+(\d+)\s*(?:/\s*([\d.]+)\s*)?\)", value)
    assert rgb, f"not a colour this test can read: {value!r}"
    alpha = float(rgb.group(4)) if rgb.group(4) else 1.0
    return (float(rgb.group(1)), float(rgb.group(2)), float(rgb.group(3)), alpha)


def over(top: Rgba, bottom: Rgba) -> Rgba:
    a = top[3]
    return (*(t * a + b * (1 - a) for t, b in zip(top[:3], bottom[:3], strict=True)), 1.0)


def luminance(c: Rgba) -> float:
    def channel(v: float) -> float:
        s = v / 255
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in c[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(fg: Rgba, bg: Rgba) -> float:
    hi, lo = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


WHITE = parse("#ffffff")
BLACK = parse("#000000")


def pairs(style: str, mode: str) -> list[tuple[str, float, float]]:
    """(label, contrast, required minimum) for one style in one mode."""
    t = tokens(style, mode)
    c = colours(t)
    page = c["page"]
    card = over(c["card"], page)
    surfaces = {
        "page": page,
        "card": card,
        "raised": over(c["raised"], page),
        "field": over(c["field"], card),
    }
    chrome = over(c["chrome"], page)
    chrome_active = over(parse(t["--chrome-active-bg"]), chrome)
    selected = over(c["selected"], over(c["tint"], card))
    primary = parse(t["--btn-primary-bg"])
    danger_bg = t["--btn-danger-bg"]
    danger_fill = card if danger_bg == "none" else over(parse(danger_bg), card)

    out = [
        ("on-primary / primary button", ratio(c["on-primary"], primary), 4.5),
        ("on-accent / accent", ratio(c["on-accent"], c["accent"]), 4.5),
        ("on-danger / danger button", ratio(c["on-danger"], danger_fill), 4.5),
        ("white / accent-600", ratio(WHITE, c["accent-600"]), 4.5),
        ("fg-on-tint / tint on page", ratio(c["fg-on-tint"], over(c["tint"], page)), 4.5),
        ("fg-on-tint / tint on card", ratio(c["fg-on-tint"], over(c["tint"], card)), 4.5),
        ("fg / selected", ratio(c["fg"], selected), 4.5),
        ("fg-muted / selected", ratio(c["fg-muted"], selected), 4.5),
        ("link / accent-soft on card", ratio(c["link"], over(c["accent-soft"], card)), 4.5),
        ("line-strong / card (edge)", ratio(c["line-strong"], card), 3.0),
    ]
    for ink in ("fg", "fg-soft", "fg-muted", "fg-faint", "link"):
        for name, surface in surfaces.items():
            out.append((f"{ink} / {name}", ratio(c[ink], surface), 4.5))
    for name, surface in surfaces.items():
        if name != "field":
            out.append((f"field-line / {name} (edge)", ratio(c["field-line"], surface), 3.0))
            out.append((f"focus / {name} (ring)", ratio(c["focus"], surface), 3.0))
            out.append((f"icon / {name}", ratio(c["icon"], surface), 3.0))
    for stop in stops(t["--gradient-text"]):
        out.append((f"gradient-text {stop} / page", ratio(parse(stop), page), 4.5))
    for status in STATUSES:
        soft = over(c[f"{status}-soft"], card)
        out.append((f"{status}-fg / {status}-soft", ratio(c[f"{status}-fg"], soft), 4.5))
        out.append((f"{status}-dot / card", ratio(c[f"{status}-dot"], card), 3.0))
    for status in BADGES:
        badge = over(c[f"{status}-badge"], card)
        fg = c[f"{status}-on-badge"]
        out.append((f"{status}-on-badge / {status}-badge", ratio(fg, badge), 4.5))

    # The side menu: its own text, icon, hover, divider and focus colours (app.css .sidebar).
    hover = over(c["chrome-hover"], chrome)
    out += [
        ("chrome-fg / chrome", ratio(c["chrome-fg"], chrome), 4.5),
        ("chrome-fg-muted / chrome", ratio(c["chrome-fg-muted"], chrome), 4.5),
        ("chrome-fg / chrome-hover", ratio(c["chrome-fg"], hover), 4.5),
        ("chrome-active-fg / active-bg", ratio(c["chrome-active-fg"], chrome_active), 4.5),
        ("chrome-active-icon / active-bg", ratio(c["chrome-active-icon"], chrome_active), 3.0),
        ("chrome-icon / chrome", ratio(c["chrome-icon"], chrome), 3.0),
        ("chrome-focus / chrome (ring)", ratio(c["chrome-focus"], chrome), 3.0),
    ]

    # The top bar (shell.css .topbar) and its search box (search.css): the label and the
    # Ctrl K hint in fg-soft, the icon in icon; with the style's re-scope of the bar, if any.
    bar = colours(scoped(style, mode, TOPBAR))
    topbar = over(c["topbar"], page)
    search = over(c["topbar-field"], topbar)
    search_hover = over(c["topbar-field-hover"], topbar)
    out += [
        ("fg / topbar", ratio(bar["fg"], topbar), 4.5),
        ("fg-faint / topbar (role)", ratio(bar["fg-faint"], topbar), 4.5),
        ("icon / topbar", ratio(bar["icon"], topbar), 3.0),
        ("fg / topbar hover", ratio(bar["fg"], over(bar["tint"], topbar)), 4.5),
        ("focus / topbar (ring)", ratio(bar["focus"], topbar), 3.0),
        ("fg-soft / topbar-field", ratio(bar["fg-soft"], search), 4.5),
        ("fg-soft / topbar-field-hover", ratio(bar["fg-soft"], search_hover), 4.5),
        ("icon / topbar-field", ratio(bar["icon"], search), 3.0),
    ]
    # The user menu opens from the bar as a raised panel, with its entries as menu links.
    menu_t = scoped(style, mode, TOPBAR + USER_MENU)
    menu = colours(menu_t)
    raised = surfaces["raised"]
    menu_active = over(parse(menu_t["--chrome-active-bg"]), raised)
    out += [
        ("fg / user menu", ratio(menu["fg"], raised), 4.5),
        ("fg-faint / user menu", ratio(menu["fg-faint"], raised), 4.5),
        ("chrome-fg / user menu", ratio(menu["chrome-fg"], raised), 4.5),
        ("chrome-fg-muted / user menu", ratio(menu["chrome-fg-muted"], raised), 4.5),
        ("chrome-active-fg / user menu active", ratio(menu["chrome-active-fg"], menu_active), 4.5),
        ("icon / user menu", ratio(menu["icon"], raised), 3.0),
    ]

    # A status badge on a photo stands on its own backing, over any picture (black..white).
    if (style, "light") not in PHOTO_BLOCKS and (style, mode) not in PHOTO_BLOCKS:
        return out
    photo = {**t, **PHOTO_BLOCKS.get((style, "light"), {})}
    if mode == "dark":
        photo.update(PHOTO_BLOCKS.get((style, "dark"), {}))
    for status in BADGES:
        fg = parse(photo[f"--color-{status}-on-badge"])
        badge = parse(photo[f"--color-{status}-badge"])
        worst = min(ratio(fg, over(badge, BLACK)), ratio(fg, over(badge, WHITE)))
        out.append((f"{status}-on-badge / badge on a photo", worst, 4.5))
    return out


CASES = [(s, m) for s in STYLES for m in MODES]


@pytest.mark.parametrize(("style", "mode"), CASES)
def test_every_pair_reaches_wcag_aa(style: str, mode: str) -> None:
    failing = [f"{label}: {v:.2f} < {need}" for label, v, need in pairs(style, mode) if v < need]
    assert not failing, failing


def test_the_owner_approved_fixes() -> None:
    minimal_dark = tokens("minimal", "dark")
    assert parse(minimal_dark["--color-accent"]) == parse("#0066cc")
    assert parse(minimal_dark["--btn-primary-bg"]) == parse("#0066cc")
    assert ratio(WHITE, parse("#0066cc")) >= 5.5
    contrast_light = tokens("contrast", "light")
    assert parse(contrast_light["--color-success-badge"]) == parse("#197a5b")
    assert ratio(WHITE, parse("#197a5b")) >= 5.2


def test_each_style_has_a_light_and_a_dark_block() -> None:
    assert set(BLOCKS) == {(s, m) for s in STYLES for m in MODES}


def test_a_swatch_inherits_no_token_from_the_page_style() -> None:
    # An element with its own data-style must not pick up the page style's values: every
    # non-colour token a style sets is reset to classic for all of them, or set by every
    # style itself (the tokens that change with the mode cannot sit in the shared reset).
    reset = _reset_block()
    every = set.intersection(*(set(BLOCKS[(s, "light")]) for s in STYLES))
    for (style, mode), decls in BLOCKS.items():
        loose = {n for n in decls if not n.startswith("--color-")} - set(reset) - every
        assert not loose, (style, mode, sorted(loose))
    app = (SRC / "app.css").read_text(encoding="utf-8")
    classic = dict(_DECL.findall(re.sub(r"/\*.*?\*/", "", app, flags=re.S)))
    for name, value in reset.items():
        assert " ".join(value.split()) == " ".join(classic[name].split()), name


def test_the_classic_block_repeats_app_css() -> None:
    # A classic swatch inside a page of another style must show the classic values.
    css = re.sub(r"/\*.*?\*/", "", (SRC / "styles.css").read_text(encoding="utf-8"), flags=re.S)
    css = css.replace("@layer base {", "")
    found = {}
    for match in _BLOCK.finditer(css):
        selector = " ".join(match.group(1).split())
        if selector in _selectors("classic"):
            found[_selectors("classic")[selector]] = dict(_DECL.findall(match.group(2)))
    app = re.sub(r"/\*.*?\*/", "", (SRC / "app.css").read_text(encoding="utf-8"), flags=re.S)
    light = dict(_DECL.findall(app[app.index("@theme {") : app.index("\n  .dark {")]))
    dark = dict(_DECL.findall(re.search(r"\n  \.dark \{(.*?)\n  \}", app, re.S).group(1)))
    for mode, want in (("light", light), ("dark", dark)):
        assert found[mode], mode
        for name, value in found[mode].items():
            assert " ".join(value.split()) == " ".join(want[name].split()), (mode, name)
    assert set(dark) <= set(found["dark"])
    colours = {n for n in light if n.startswith("--color-") and not n.startswith(SCALES)}
    assert colours <= set(found["light"])


def test_solid_badges_get_a_readable_backing_on_photos() -> None:
    # The photo rules (profile.css, athletes-list.css) put a badge's text on a white or
    # near-black backing; where a style's badge text is white, the style re-scopes it there.
    for style, mode in CASES:
        t = tokens(style, mode)
        if any(parse(t[f"--color-{s}-on-badge"]) == WHITE for s in BADGES):
            assert (style, mode) in PHOTO_BLOCKS, (style, mode)


@pytest.mark.parametrize("style", STYLES)
def test_dark_redeclares_every_colour(style: str) -> None:
    # The light block comes after the classic ".dark" with the same specificity: a colour
    # the dark block left out would show its light value in dark mode.
    app = (SRC / "app.css").read_text(encoding="utf-8")
    classic_dark = re.search(r"\n  \.dark \{(.*?)\n  \}", app, re.S)
    assert classic_dark
    needed = {name for name, _ in _DECL.findall(classic_dark.group(1))}
    needed |= {name for name in BLOCKS[(style, "light")] if name.startswith("--color-")}
    # The accent, ink and surface scales are the same in both modes.
    needed -= {name for name in needed if name.startswith(("--color-accent-", *SCALES))}
    missing = needed - set(BLOCKS[(style, "dark")])
    assert not missing, sorted(missing)


@pytest.mark.parametrize(("style", "mode"), CASES)
def test_dividers_stay_translucent(style: str, mode: str) -> None:
    # Templates use tint and line-soft for dividers too (divide-tint, border-tint).
    t = tokens(style, mode)
    for name in ("tint", "line-soft", "chrome-hover", "chrome-line-soft"):
        assert 0 < parse(t[f"--color-{name}"])[3] <= 0.25, name


def band_at(value: str, rem: float) -> Rgba:
    """The colour of a fixed-length gradient (stops in rem) at a distance along its line."""
    points = []
    for arg in _args(value):
        m = re.fullmatch(r"(#[0-9a-fA-F]{6})\s+([\d.]+)(rem)?", arg)
        if m:
            points.append((float(m.group(2)), parse(m.group(1))))
    for (a, ca), (b, cb) in itertools.pairwise(points):
        if a <= rem <= b:
            k = (rem - a) / (b - a)
            return (*(x + (y - x) * k for x, y in zip(ca[:3], cb[:3], strict=True)), 1.0)
    raise AssertionError(f"{rem}rem is outside {value!r}")


# The header text column: 34rem of text and 2rem of padding, along a 115deg line it reaches
# about 40rem into the band at the height of a two-line header.
BAND_TEXT_REACH = 40.0


@pytest.mark.parametrize("mode", MODES)
def test_white_text_on_the_band(mode: str) -> None:
    t = tokens("business", mode)
    on_band = parse(t["--color-on-band"])
    page = parse(t["--color-page"])
    opacity = float(t["--band-opacity"])
    failing = []
    for tenth in range(int(BAND_TEXT_REACH * 10) + 1):
        band = band_at(t["--band-image"], tenth / 10)
        value = ratio(on_band, over((*band[:3], opacity), page))
        if value < 4.5:
            failing.append(f"{tenth / 10}rem: {value:.2f}")
    assert not failing, failing


def test_roboto_is_bundled_for_the_contrast_style() -> None:
    css = (SRC / "styles.css").read_text(encoding="utf-8")
    assert "Roboto Variable" in tokens("contrast", "light")["--font-sans"]
    for name in ("roboto-latin.woff2", "roboto-cyrillic.woff2", "OFL-Roboto.txt"):
        assert (FONTS / name).is_file(), name
    for subset in ("latin", "cyrillic"):
        assert f'url("/static/fonts/roboto-{subset}.woff2") format("woff2")' in css
    assert css.count("font-display: swap;") == 2


if __name__ == "__main__":
    for style, mode in CASES:
        for label, value, need in pairs(style, mode):
            mark = "" if value >= need else "  FAIL"
            print(f"{style:9} {mode:5} {label:38} {value:5.2f} (>= {need}){mark}")
