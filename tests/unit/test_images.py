"""Upload image pipeline: EXIF stripping, square crop, type validation."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.core.errors import ValidationFailed
from app.core.storage.images import document, square_photo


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
