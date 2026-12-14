"""Upload image pipeline: EXIF stripping, square crop, type validation."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.core.errors import ValidationFailed
from app.core.storage import images
from app.core.storage.images import CropBox, document, square_photo


def _jpeg_with_gps(w: int = 640, h: int = 480) -> bytes:
    img = Image.new("RGB", (w, h), (200, 30, 30))
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"  # Make
    exif[0x8825] = {2: (50.0, 27.0, 0.0)}  # GPS IFD
    out = io.BytesIO()
    img.save(out, "JPEG", exif=exif)
    return out.getvalue()


def test_square_photo_strips_exif_and_crops() -> None:
    result = square_photo(_jpeg_with_gps(), size=300, thumb=100)
    full = Image.open(io.BytesIO(result.full))
    thumb = Image.open(io.BytesIO(result.thumb))
    assert full.size == (300, 300)
    assert thumb.size == (100, 100)
    assert len(full.getexif()) == 0
    assert b"SecretCam" not in result.full


def test_document_reencodes_images_and_rejects_other_types() -> None:
    data, ext = document(_jpeg_with_gps())
    assert ext == "jpg"
    assert b"SecretCam" not in data
    with pytest.raises(ValidationFailed):
        document(b"MZ\x90\x00not a document at all" * 10)


def _big(fmt: str, w: int, h: int, *, progressive: bool = False) -> bytes:
    """Left half black, right half white."""
    img = Image.new("L", (w, h), 0)
    img.paste(255, (w // 2, 0, w, h))
    out = io.BytesIO()
    if fmt == "PNG":
        img.save(out, fmt, compress_level=1)
    else:
        img.save(out, fmt, quality=60, progressive=progressive)
    return out.getvalue()


def test_picture_over_the_pixel_limit_is_refused_before_it_is_decoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Between the limit and twice the limit Pillow only warns and decodes the picture:
    a file of a few hundred kilobytes then takes seconds and hundreds of megabytes."""
    data = _big("PNG", 7000, 6000)  # 42 megapixels
    assert len(data) < 1024 * 1024

    def no_decoding(self: Image.Image) -> None:
        raise AssertionError("the pixels were read")

    monkeypatch.setattr("PIL.ImageFile.ImageFile.load", no_decoding)
    for call in (square_photo, document):
        with pytest.raises(ValidationFailed) as e:
            call(data)
        assert set(e.value.errors.values()) == {"error.upload.too_many_pixels"}


def test_large_jpeg_is_decoded_smaller_and_the_crop_follows() -> None:
    """A 50-megapixel phone photo is accepted: decoded at half the size, and the crop box,
    given in the pixels of the file, still cuts the same part of the picture."""
    data = _big("JPEG", 8160, 6120)
    img, scale = images._open(data, "photo")
    assert scale == 0.5 and img.size == (4080, 3060)

    right = square_photo(data, crop=CropBox(x=4080, y=0, size=4080), size=200, thumb=50)
    left = square_photo(data, crop=CropBox(x=0, y=0, size=4080), size=200, thumb=50)
    assert Image.open(io.BytesIO(right.full)).size == (200, 200)
    assert Image.open(io.BytesIO(right.full)).convert("L").getpixel((100, 100)) > 240
    assert Image.open(io.BytesIO(left.full)).convert("L").getpixel((100, 100)) < 15

    scan, ext = document(data)
    assert ext == "jpg" and max(Image.open(io.BytesIO(scan)).size) == 2400


def test_jpeg_that_cannot_be_decoded_smaller_is_refused() -> None:
    long = _big("JPEG", 21000, 2000)  # 42 megapixels, short side under the draft size
    # A progressive JPEG is held in memory whole, whatever size comes out.
    progressive = _big("JPEG", 8160, 6120, progressive=True)
    for data in (long, progressive):
        with pytest.raises(ValidationFailed) as e:
            square_photo(data)
        assert e.value.errors == {"photo": "error.upload.too_many_pixels"}


def test_picture_under_the_limit_is_decoded_whole_and_absurd_crops_are_clamped() -> None:
    data = _big("JPEG", 6000, 5000)  # 30 megapixels: could be halved, but is not
    img, scale = images._open(data, "photo")
    assert scale == 1.0 and img.size == (6000, 5000)
    # A tight crop keeps its detail: 1000 pixels of the file make the 800 of the photo.
    tight = square_photo(data, crop=CropBox(x=4000, y=0, size=1000))
    assert Image.open(io.BytesIO(tight.full)).size == (800, 800)
    # Numbers no picture has do not break the arithmetic.
    for crop in (CropBox(10**400, 0, 100), CropBox(0, 10**400, 100), CropBox(0, 0, 10**400)):
        assert Image.open(io.BytesIO(square_photo(data, crop=crop, size=64).full)).size == (64, 64)


def test_png_with_an_oversized_text_chunk_is_not_an_image() -> None:
    import zlib
    from struct import pack

    def chunk(kind: bytes, body: bytes) -> bytes:
        return pack(">I", len(body)) + kind + body + pack(">I", zlib.crc32(kind + body))

    out = io.BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(out, "PNG")
    png = out.getvalue()
    bomb = chunk(b"zTXt", b"note\x00\x00" + zlib.compress(b"A" * 2_000_000))
    data = png[:33] + bomb + png[33:]  # right after the header chunk
    with pytest.raises(ValidationFailed) as e:
        document(data)
    assert e.value.errors == {"file": "error.upload.not_image"}
