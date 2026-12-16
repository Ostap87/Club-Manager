"""Draw the icon of the program: the browser tab, the install card, the home screen.

The mark (docs/development/design/shell-and-home.md, section 2.6) is an octagon with a
check mark inside, white on the brand gradient: the mat seen from above and the
attendance mark. It is the program's, never a club's: a club's logo is uploaded on the
page of club options and shown inside the pages only. The same geometry is drawn by the
macro ``app_mark`` of ``app/core/templates/core/partials/_brand.html``.

The files are committed; run this again only to change the picture:

    python scripts/make_icons.py

| File                    | Size     | Content                                                 |
|-------------------------|----------|---------------------------------------------------------|
| favicon.svg             | vector   | rounded tile + mark                                     |
| favicon-32.png          | 32       | the same                                                |
| icon-192.png, -512.png  | 192, 512 | rounded tile (22 %), transparent corners; purpose "any" |
| icon-maskable-512.png   | 512      | full-bleed gradient, mark inside the safe zone          |
| icon-mono-512.png       | 512      | white mark on transparent, same safe zone; "monochrome" |
| apple-touch-icon.png    | 180      | full-bleed gradient, no transparency, mark at 86 %      |
"""

from __future__ import annotations

import math
from itertools import pairwise
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "static" / "img"
# linear-gradient(120deg, #3b82f6 0%, #7c3aed 48%, #ec4899 100%), as ``bg-brand`` in
# static/src/app.css.
STOPS = [(0.0, (0x3B, 0x82, 0xF6)), (0.48, (0x7C, 0x3A, 0xED)), (1.0, (0xEC, 0x48, 0x99))]
WHITE = (255, 255, 255, 255)

# The mark on a grid of 32 units: a regular octagon centred at (16, 16) with flat sides
# up and down, and a check inside it. Stroke 2.4, round joins and caps.
GRID = 32
STROKE = 2.4
RADIUS = 10.0
CHECK = [(11.2, 16.4), (14.6, 19.6), (20.8, 12.6)]
# The safe zone of a maskable icon: the mark's bounding circle (radius plus half the
# stroke) at most 56 % of the side.
SAFE = 0.56


def octagon(radius: float = RADIUS) -> list[tuple[float, float]]:
    """Corners of the octagon, clockwise from the left end of the top side."""
    centre = GRID / 2
    return [
        (
            round(centre + radius * math.cos(math.radians(a)), 2),
            round(centre + radius * math.sin(math.radians(a)), 2),
        )
        for a in (247.5, 292.5, 337.5, 22.5, 67.5, 112.5, 157.5, 202.5)
    ]


def safe_scale() -> float:
    """The largest scale of the mark that keeps it inside the maskable safe zone."""
    return SAFE * GRID / (2 * (RADIUS + STROKE / 2))


def svg() -> str:
    """static/img/favicon.svg: the tile carries its own background, so one file serves
    a light and a dark tab strip."""
    corners = " ".join(f"{x:g} {y:g}" for x, y in octagon())
    check = " ".join(f"{x:g} {y:g}" for x, y in CHECK)
    # The CSS angle of 120 degrees on a 32 x 32 box: a line through the centre along
    # (sin 120, -cos 120), as long as the box's projection on it.
    half = GRID * (math.sin(math.radians(120)) + abs(math.cos(math.radians(120)))) / 2
    dx, dy = math.sin(math.radians(120)) * half, -math.cos(math.radians(120)) * half
    c = GRID / 2
    stops = "".join(
        f'<stop offset="{offset:g}" stop-color="#{r:02x}{g:02x}{b:02x}"/>'
        for offset, (r, g, b) in STOPS
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        f'<defs><linearGradient id="g" gradientUnits="userSpaceOnUse" x1="{c - dx:.2f}" '
        f'y1="{c - dy:.2f}" x2="{c + dx:.2f}" y2="{c + dy:.2f}">{stops}</linearGradient></defs>'
        '<rect width="32" height="32" rx="8" fill="url(#g)"/>'
        '<g fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" '
        f'stroke-linejoin="round"><path d="M{corners}Z"/><path d="M{check}"/></g></svg>\n'
    )


def colour(t: float) -> tuple[int, int, int]:
    for (a, ca), (b, cb) in pairwise(STOPS):
        if t <= b:
            k = (t - a) / (b - a)
            return (
                round(ca[0] + (cb[0] - ca[0]) * k),
                round(ca[1] + (cb[1] - ca[1]) * k),
                round(ca[2] + (cb[2] - ca[2]) * k),
            )
    return STOPS[-1][1]


def gradient(size: int) -> Image.Image:
    img = Image.new("RGB", (size, size))
    px = img.load()
    assert px is not None
    for y in range(size):
        for x in range(size):  # 120 degrees: left to right, slightly downwards
            px[x, y] = colour((x * 0.866 + y * 0.5) / (size * 1.366))
    return img


def _stroke(draw: ImageDraw.ImageDraw, points: list[tuple[float, float]], width: float) -> None:
    """A polyline with round joins and, when it is open, round caps (Pillow draws no
    caps by itself). A closed one repeats its second point, so its first corner is
    joined like the others."""
    draw.line(points, fill=WHITE, width=max(1, round(width)), joint="curve")
    if len(points) > 2 and points[0] == points[-2]:
        return
    r = width / 2
    for x, y in (points[0], points[-1]):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=WHITE)


def mark(draw: ImageDraw.ImageDraw, side: int, scale: float) -> None:
    """The white mark, centred, ``scale`` times its size on the 32-unit tile."""
    unit = side * scale / GRID
    off = (side - GRID * unit) / 2

    def at(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
        return [(off + x * unit, off + y * unit) for x, y in points]

    corners = at(octagon())
    _stroke(draw, [*corners, corners[0], corners[1]], STROKE * unit)
    _stroke(draw, at(CHECK), STROKE * unit)


def icon(size: int, *, radius: float, scale: float, tile: bool = True) -> Image.Image:
    """``radius``: rounded corners as a share of the side (0: a full square).
    ``scale``: the size of the mark (1: as in the favicon). ``tile``: False draws the
    white mark alone on transparency (a monochrome icon)."""
    big = size * (8 if size <= 64 else 4)  # drawn large and shrunk: smooth edges
    if tile:
        base = gradient(big).convert("RGBA")
        if radius:
            mask = Image.new("L", (big, big), 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                (0, 0, big - 1, big - 1), radius=int(big * radius), fill=255
            )
            base.putalpha(mask)
    else:
        base = Image.new("RGBA", (big, big), (255, 255, 255, 0))
    mark(ImageDraw.Draw(base), big, scale)
    return base.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    (OUT / "favicon.svg").write_text(svg(), encoding="utf-8", newline="\n")
    # The tile of favicon.svg: rx 8 of 32 is a quarter of the side.
    icon(32, radius=0.25, scale=1.0).save(OUT / "favicon-32.png", optimize=True)
    icon(192, radius=0.22, scale=1.0).save(OUT / "icon-192.png", optimize=True)
    icon(512, radius=0.22, scale=1.0).save(OUT / "icon-512.png", optimize=True)
    # Maskable: the launcher cuts its own shape, so no transparent corners and the mark
    # inside the safe zone.
    safe = safe_scale()
    icon(512, radius=0, scale=safe).convert("RGB").save(
        OUT / "icon-maskable-512.png", optimize=True
    )
    icon(512, radius=0, scale=safe, tile=False).save(OUT / "icon-mono-512.png", optimize=True)
    # iOS rounds the corners itself and wants no transparency.
    icon(180, radius=0, scale=0.86).convert("RGB").save(OUT / "apple-touch-icon.png", optimize=True)


if __name__ == "__main__":
    main()
