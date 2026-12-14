"""Draw the icons of the application for a phone's home screen.

The mark is the one of the sidebar: a white shield on the brand gradient. The PNG files
are committed; run this again only to change the picture.

Usage:
    python scripts/make_icons.py
"""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "static" / "img"
# linear-gradient(120deg, #3b82f6 0%, #7c3aed 48%, #ec4899 100%), as in static/src/app.css
STOPS = [(0.0, (0x3B, 0x82, 0xF6)), (0.48, (0x7C, 0x3A, 0xED)), (1.0, (0xEC, 0x48, 0x99))]
# The shield of static/img/favicon.svg, in a box of 32 units.
SHIELD = [
    (16, 6),
    (8, 9),
    (8, 15),
    (8.6, 18.2),
    (10.3, 21),
    (12.8, 23.4),
    (16, 25),
    (19.2, 23.4),
    (21.7, 21),
    (23.4, 18.2),
    (24, 15),
    (24, 9),
]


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


def icon(size: int, *, radius: float, scale: float) -> Image.Image:
    """``radius``: rounded corners as a share of the side (0: a full square).
    ``scale``: the size of the mark (1: as in the favicon)."""
    big = size * 4  # drawn large and shrunk: smooth edges
    base = gradient(big).convert("RGBA")
    if radius:
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            (0, 0, big - 1, big - 1), radius=int(big * radius), fill=255
        )
        base.putalpha(mask)
    unit = big * scale / 32
    off = (big - 32 * unit) / 2
    points = [(off + x * unit, off + y * unit) for x, y in SHIELD]
    ImageDraw.Draw(base).line(
        [*points, points[0], points[1]],
        fill=(255, 255, 255, 255),
        width=max(2, round(2.2 * unit)),
        joint="curve",
    )
    return base.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    icon(192, radius=0.22, scale=1.0).save(OUT / "icon-192.png", optimize=True)
    icon(512, radius=0.22, scale=1.0).save(OUT / "icon-512.png", optimize=True)
    # Maskable: the launcher cuts its own shape, so no transparent corners and the mark
    # inside the safe zone.
    maskable = icon(512, radius=0, scale=0.72).convert("RGB")
    maskable.save(OUT / "icon-maskable-512.png", optimize=True)
    # iOS rounds the corners itself and wants no transparency.
    icon(180, radius=0, scale=0.86).convert("RGB").save(OUT / "apple-touch-icon.png", optimize=True)


if __name__ == "__main__":
    main()
