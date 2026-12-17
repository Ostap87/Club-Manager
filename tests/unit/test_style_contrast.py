"""Contrast of the three selectable styles (docs/development/design/ui-styles.md, section 5;
ui-styles-spec.md, sections 2 and 7). static/src/styles.css gives each style a light block
and a dark block of tokens; every text pair measured here reaches WCAG 4.5:1, every edge of
a control and every focus ring 3:1. Translucent colours are laid over the surface they sit
on. Run this file as a script to print the table."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "static" / "src"
FONTS = ROOT / "static" / "fonts"
STYLES = ("minimal", "business", "contrast")
MODES = ("light", "dark")

_BLOCK = re.compile(r'(\[data-style="(\w+)"\](\.dark)?[^{]*)\{([^{}]*)\}')
_DECL = re.compile(r"(--[\w-]+)\s*:\s*([^;]+);")
_SOLID = re.compile(r"^linear-gradient\(\s*(#[0-9a-f]{6})\s*,\s*\1\s*\)$")

Rgba = tuple[float, float, float, float]


def _blocks() -> dict[tuple[str, str], dict[str, str]]:
    css = re.sub(r"/\*.*?\*/", "", (SRC / "styles.css").read_text(encoding="utf-8"), flags=re.S)
    found: dict[tuple[str, str], dict[str, str]] = {}
    for match in _BLOCK.finditer(css):
        mode = "dark" if match.group(3) else "light"
        found[(match.group(2), mode)] = dict(_DECL.findall(match.group(4)))
    return found


BLOCKS = _blocks()


def tokens(style: str, mode: str) -> dict[str, str]:
    """The values in force: the light block, and in dark the dark block over it."""
    merged = dict(BLOCKS[(style, "light")])
    if mode == "dark":
        merged.update(BLOCKS[(style, "dark")])
    return merged


def parse(value: str) -> Rgba:
    value = value.strip().lower()
    solid = _SOLID.match(value)
    if solid:
        value = solid.group(1)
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


def pairs(style: str, mode: str) -> list[tuple[str, float, float]]:
    """(label, contrast, required minimum) for one style in one mode."""
    t = tokens(style, mode)
    c = {
        name.removeprefix("--color-"): parse(v)
        for name, v in t.items()
        if name.startswith("--color-")
    }
    page = c["page"]
    card = over(c["card"], page)
    raised = over(c["raised"], page)
    chrome = over(c["chrome"], page)
    white = parse("#ffffff")
    primary = parse(t["--btn-primary-bg"])
    danger_fill = (
        card if t["--btn-danger-bg"] == "none" else over(parse(t["--btn-danger-bg"]), card)
    )

    out = [
        ("on-primary / primary button", ratio(c["on-primary"], primary), 4.5),
        ("on-accent / accent", ratio(c["on-accent"], c["accent"]), 4.5),
        ("on-danger / danger button", ratio(c["on-danger"], danger_fill), 4.5),
        ("white / accent-600", ratio(white, c["accent-600"]), 4.5),
        ("fg-on-tint / tint on page", ratio(c["fg-on-tint"], over(c["tint"], page)), 4.5),
        ("fg-on-tint / tint on card", ratio(c["fg-on-tint"], over(c["tint"], card)), 4.5),
        ("link / accent-soft on card", ratio(c["link"], over(c["accent-soft"], card)), 4.5),
        ("chrome-fg / chrome", ratio(c["chrome-fg"], chrome), 4.5),
        ("chrome-fg-muted / chrome", ratio(c["chrome-fg-muted"], chrome), 4.5),
        ("chrome-active-fg / chrome", ratio(c["chrome-active-fg"], chrome), 4.5),
        ("field-line / card (edge)", ratio(c["field-line"], card), 3.0),
        ("focus / page (ring)", ratio(c["focus"], page), 3.0),
    ]
    for ink in ("fg", "fg-soft", "fg-muted", "fg-faint", "link"):
        for name, surface in (("page", page), ("card", card), ("raised", raised)):
            out.append((f"{ink} / {name}", ratio(c[ink], surface), 4.5))
    for status in ("success", "warning", "danger", "info"):
        out.append(
            (
                f"{status}-fg / {status}-soft",
                ratio(c[f"{status}-fg"], over(c[f"{status}-soft"], card)),
                4.5,
            )
        )
    for status in ("success", "warning", "danger"):
        badge = over(c[f"{status}-badge"], card)
        out.append(
            (f"{status}-on-badge / {status}-badge", ratio(c[f"{status}-on-badge"], badge), 4.5)
        )
    return out


CASES = [(s, m) for s in STYLES for m in MODES]


@pytest.mark.parametrize(("style", "mode"), CASES)
def test_every_pair_reaches_wcag_aa(style: str, mode: str) -> None:
    failing = [
        f"{label}: {value:.2f} < {need}"
        for label, value, need in pairs(style, mode)
        if value < need
    ]
    assert not failing, failing


def test_the_owner_approved_fixes() -> None:
    white = parse("#ffffff")
    minimal_dark = tokens("minimal", "dark")
    assert parse(minimal_dark["--color-accent"]) == parse("#0066cc")
    assert parse(minimal_dark["--btn-primary-bg"]) == parse("#0066cc")
    assert ratio(white, parse("#0066cc")) >= 5.5
    contrast_light = tokens("contrast", "light")
    assert parse(contrast_light["--color-success-badge"]) == parse("#197a5b")
    assert ratio(white, parse("#197a5b")) >= 5.2


def test_each_style_has_a_light_and_a_dark_block() -> None:
    assert set(BLOCKS) == {(s, m) for s in STYLES for m in MODES}


@pytest.mark.parametrize("style", STYLES)
def test_dark_redeclares_every_colour(style: str) -> None:
    # The light block comes after the classic ".dark" with the same specificity: a colour
    # the dark block left out would show its light value in dark mode.
    app = (SRC / "app.css").read_text(encoding="utf-8")
    classic_dark = re.search(r"\n  \.dark \{(.*?)\n  \}", app, re.S)
    assert classic_dark
    needed = {name for name, _ in _DECL.findall(classic_dark.group(1))}
    needed |= {name for name in BLOCKS[(style, "light")] if name.startswith("--color-")}
    needed -= {name for name in needed if name.startswith("--color-accent-")}
    missing = needed - set(BLOCKS[(style, "dark")])
    assert not missing, sorted(missing)


@pytest.mark.parametrize(("style", "mode"), CASES)
def test_dividers_stay_translucent(style: str, mode: str) -> None:
    # Templates use tint and line-soft for dividers too (divide-tint, border-tint).
    t = tokens(style, mode)
    for name in ("--color-tint", "--color-line-soft"):
        assert 0 < parse(t[name])[3] <= 0.25, name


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
            print(f"{style:9} {mode:5} {label:36} {value:5.2f} (>= {need})")
