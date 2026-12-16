"""``app.core.storage.images.logo``: the club's logo fitted whole into a square PNG.

Every picture is drawn here by Pillow; none is a real logo or photo."""

from __future__ import annotations

import io

import pytest
from PIL import Image, PngImagePlugin

from app.core.errors import ValidationFailed
from app.core.storage.images import LOGO_MIN_SIDE, LOGO_SIDE, logo


def _png(size: tuple[int, int], mode: str = "RGBA", **save: object) -> bytes:
    img = Image.new(mode, size, 0)
    # An opaque block in the middle, so that the picture's place can be found.
    w, h = size
    img.paste(
        Image.new(
            mode, (w // 2, h // 2), 200 if mode in ("L", "P") else (200, 30, 30, 255)[: len(mode)]
        ),
        (w // 4, h // 4),
    )
    out = io.BytesIO()
    img.save(out, "PNG", **save)
    return out.getvalue()


def _open(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    assert img.format == "PNG"
    return img


def test_wide_picture_is_centred_in_a_square_and_never_cropped() -> None:
    img = _open(logo(_png((300, 120))))
    assert img.mode == "RGBA" and img.size == (300, 300)
    # The picture stands between rows 90 and 210; above and below it is transparent.
    assert img.getpixel((150, 89))[3] == 0 and img.getpixel((150, 211))[3] == 0
    # Its own transparent margin is kept, its block is all there: nothing was cut.
    assert img.getpixel((150, 100))[3] == 0
    assert img.getpixel((76, 150))[3] == 255 and img.getpixel((224, 150))[3] == 255


def test_tall_picture_is_centred_too() -> None:
    img = _open(logo(_png((130, 400))))
    assert img.size == (400, 400)
    assert img.getpixel((134, 200))[3] == 0 and img.getpixel((200, 200))[3] == 255


def test_large_picture_is_scaled_down_small_one_is_not_scaled_up() -> None:
    assert _open(logo(_png((2000, 1000)))).size == (LOGO_SIDE, LOGO_SIDE)
    assert _open(logo(_png((LOGO_MIN_SIDE, 60)))).size == (LOGO_MIN_SIDE, LOGO_MIN_SIDE)


@pytest.mark.parametrize("size", [(100, 100), (127, 127), (90, 120)])
def test_picture_whose_longer_side_is_under_128_is_refused(size: tuple[int, int]) -> None:
    with pytest.raises(ValidationFailed) as e:
        logo(_png(size))
    assert e.value.errors == {"file": "branding.logo.error.too_small"}


def test_metadata_is_gone_and_transparency_stays() -> None:
    info = PngImagePlugin.PngInfo()
    info.add_text("Author", "SecretCam")
    data = _png((200, 200), pnginfo=info, icc_profile=b"\x00" * 16)
    assert b"SecretCam" in data
    out = logo(data)
    assert b"SecretCam" not in out
    img = _open(out)
    assert "icc_profile" not in img.info and "Author" not in img.info
    assert img.getpixel((0, 0))[3] == 0


def test_jpeg_exif_and_gps_are_dropped() -> None:
    img = Image.new("RGB", (400, 300), (10, 120, 200))
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"
    exif[0x8825] = {2: (50.0, 27.0, 0.0)}
    out = io.BytesIO()
    img.save(out, "JPEG", exif=exif)
    result = logo(out.getvalue())
    assert b"SecretCam" not in result
    fitted = _open(result)
    assert len(fitted.getexif()) == 0 and fitted.size == (400, 400)
    # A JPEG has no transparency of its own: the margins added around it are transparent.
    assert fitted.getpixel((200, 10))[3] == 0 and fitted.getpixel((200, 200))[3] == 255


def test_palette_transparency_is_kept() -> None:
    img = Image.new("P", (200, 200), 0)
    img.putpalette([255, 255, 255, 200, 30, 30] + [0] * 762)
    img.paste(1, (50, 50, 150, 150))
    out = io.BytesIO()
    img.save(out, "PNG", transparency=0)
    fitted = _open(logo(out.getvalue()))
    assert fitted.getpixel((10, 10))[3] == 0 and fitted.getpixel((100, 100))[3] == 255


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (b"", "error.upload.empty"),
        (
            b"<svg xmlns='http://www.w3.org/2000/svg' width='300' height='300'/>",
            "error.upload.not_image",
        ),
        (b"GIF89a" + b"\x00" * 64, "error.upload.not_image"),
        (b"plain text, renamed to .png" * 10, "error.upload.not_image"),
    ],
)
def test_other_files_are_refused(data: bytes, error: str) -> None:
    with pytest.raises(ValidationFailed) as e:
        logo(data)
    assert e.value.errors == {"file": error}


def test_size_limit_and_field_name() -> None:
    with pytest.raises(ValidationFailed) as e:
        logo(b"\x89PNG" + b"\x00" * (1024 * 1024), max_mb=1, field="logo")
    assert e.value.errors == {"logo": "error.upload.too_large"}
