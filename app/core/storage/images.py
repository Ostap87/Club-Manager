"""Upload validation and image processing.

Every image is decoded and re-encoded by Pillow: this strips EXIF/GPS metadata,
neutralises polyglot files and normalises orientation. Type detection uses magic bytes
(``filetype``), never the client-provided name or content type.

No more than ``MAX_PIXELS`` are ever decoded, and that is checked from the file's header,
before the pixels are read: a picture of a few kilobytes can unpack into gigabytes. A
large JPEG (a 50-megapixel phone photo) is decoded at a half, a quarter or an eighth of
its size, which is all a profile photo or a scan needs; anything still over the limit is
refused with a message of its own.
"""

from __future__ import annotations

import io
import warnings
from dataclasses import dataclass

import filetype
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import ValidationFailed

IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
DOCUMENT_TYPES = IMAGE_TYPES | {"application/pdf"}
MAX_PIXELS = 40_000_000
# A JPEG is not decoded smaller than this on its short side.
DRAFT_SIDE = 2400

# Pillow itself refuses a header of more than twice this.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


@dataclass(frozen=True, slots=True)
class CropBox:
    """Crop in source-pixel coordinates (after EXIF orientation is applied)."""

    x: int
    y: int
    size: int


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    full: bytes
    thumb: bytes


def sniff(data: bytes) -> str | None:
    kind = filetype.guess(data[:4096])
    return str(kind.mime) if kind else None


def check_size(data: bytes, max_mb: int, field: str = "file") -> None:
    if not data:
        raise ValidationFailed({field: "error.upload.empty"})
    if len(data) > max_mb * 1024 * 1024:
        raise ValidationFailed({field: "error.upload.too_large"})


def _open(data: bytes, field: str) -> tuple[Image.Image, float]:
    """The picture as RGB, and how much smaller than the file it was decoded (1.0 or
    0.5, 0.25, 0.125 for a large JPEG): coordinates given for the file are multiplied
    by it."""
    if sniff(data) not in IMAGE_TYPES:
        raise ValidationFailed({field: "error.upload.not_image"})
    try:
        with warnings.catch_warnings():
            # Between the limit and twice the limit Pillow only warns; the check is below.
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            src = Image.open(io.BytesIO(data))
        width = src.width
        src.draft(None, (DRAFT_SIDE, DRAFT_SIDE))  # JPEG only; others stay as they are
        if src.width * src.height > MAX_PIXELS:
            raise ValidationFailed({field: "error.upload.too_many_pixels"})
        scale = src.width / width if width else 1.0
        src.load()
    except Image.DecompressionBombError as e:
        raise ValidationFailed({field: "error.upload.too_many_pixels"}) from e
    except (UnidentifiedImageError, OSError) as e:
        raise ValidationFailed({field: "error.upload.not_image"}) from e
    img: Image.Image = ImageOps.exif_transpose(src) or src
    if img.mode not in ("RGB", "L"):
        background = Image.new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        background.paste(rgba, mask=rgba.getchannel("A"))
        img = background
    return img.convert("RGB"), scale


def _encode(img: Image.Image, quality: int = 86) -> bytes:
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality, optimize=True, progressive=True)
    return out.getvalue()


def square_photo(
    data: bytes,
    *,
    crop: CropBox | None = None,
    size: int = 800,
    thumb: int = 200,
    max_mb: int = 15,
    field: str = "photo",
) -> ProcessedImage:
    """Validate, crop to a square (client box or centre), resize and re-encode as JPEG."""
    check_size(data, max_mb, field)
    img, scale = _open(data, field)
    w, h = img.size
    if crop is not None and crop.size > 0:
        # The box is in the pixels of the file; a large JPEG was decoded smaller.
        side = max(1, min(round(crop.size * scale), w, h))
        x = min(max(0, round(crop.x * scale)), w - side)
        y = min(max(0, round(crop.y * scale)), h - side)
        img = img.crop((x, y, x + side, y + side))
    else:
        side = min(w, h)
        img = img.crop(((w - side) // 2, (h - side) // 2, (w + side) // 2, (h + side) // 2))
    full = img.resize((min(size, img.width),) * 2, Image.Resampling.LANCZOS)
    small = img.resize((min(thumb, img.width),) * 2, Image.Resampling.LANCZOS)
    return ProcessedImage(full=_encode(full), thumb=_encode(small, 82))


def document(data: bytes, *, max_mb: int = 15, field: str = "file") -> tuple[bytes, str]:
    """Validate a scanned document. Images are re-encoded (EXIF stripped); PDFs are kept.

    Returns ``(bytes, extension)``.
    """
    check_size(data, max_mb, field)
    mime = sniff(data)
    if mime not in DOCUMENT_TYPES:
        raise ValidationFailed({field: "error.upload.bad_type"})
    if mime == "application/pdf":
        return data, "pdf"
    img, _scale = _open(data, field)
    img.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
    return _encode(img, 88), "jpg"
