"""Upload validation and image processing.

Every image is decoded and re-encoded by Pillow: this strips EXIF/GPS metadata,
neutralises polyglot files and normalises orientation. Type detection uses magic bytes
(``filetype``), never the client-provided name or content type.

No more than ``MAX_PIXELS`` are decoded, and that is checked from the file's header,
before the pixels are read: a picture of a few kilobytes can unpack into gigabytes. One
exception is made for what phones produce: a baseline JPEG of up to twice the limit (a
50-megapixel photo) is decoded at half its size, which is all a profile photo or a scan
needs. A progressive JPEG gets no such favour (its decoder keeps the whole picture in
memory whatever the output size), nor does a picture too narrow to be halved. What is
over the limit is refused with a message of its own.
"""

from __future__ import annotations

import io
import re
import warnings
from dataclasses import dataclass

import filetype
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.errors import ValidationFailed

IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
DOCUMENT_TYPES = IMAGE_TYPES | {"application/pdf"}
MAX_PIXELS = 40_000_000

# A picture opened by itself is shown on a page the browser makes, with styles inside it.
# Nothing else is allowed there, and only a real picture gets this policy.
PICTURE_POLICY = (
    "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'; sandbox"
)

# A JPEG is not decoded smaller than this on its short side.
DRAFT_SIDE = 2400

# The largest crop coordinate worth looking at; far above any picture that is accepted.
MAX_COORDINATE = 1 << 24

# Pillow itself refuses a header of more than twice this. Between the limit and twice the
# limit it only warns; ``_open`` does that check, so the warning is noise.
Image.MAX_IMAGE_PIXELS = MAX_PIXELS
warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)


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


def picture_headers(data: bytes, media_type: str) -> dict[str, str]:
    """The headers for showing a stored picture. Whatever is not one of ``IMAGE_TYPES`` by
    its name and by its content (SVG, HTML) keeps the policy of the pages."""
    if media_type in IMAGE_TYPES and sniff(data) == media_type:
        return {"Content-Security-Policy": PICTURE_POLICY}
    return {}


def check_size(data: bytes, max_mb: int, field: str = "file") -> None:
    if not data:
        raise ValidationFailed({field: "error.upload.empty"})
    if len(data) > max_mb * 1024 * 1024:
        raise ValidationFailed({field: "error.upload.too_large"})


def _decode(data: bytes, field: str) -> tuple[Image.Image, float]:
    """The picture upright and in its own mode (transparency kept), and how much smaller
    than the file it was decoded (1.0, or 0.5 for a JPEG over the limit)."""
    if sniff(data) not in IMAGE_TYPES:
        raise ValidationFailed({field: "error.upload.not_image"})
    try:
        src = Image.open(io.BytesIO(data))
        width = src.width
        if width * src.height > MAX_PIXELS and not src.info.get("progressive"):
            # JPEG only (others stay as they are). A picture under the limit is never
            # decoded smaller: a tight crop of it would lose detail for nothing.
            src.draft(None, (DRAFT_SIDE, DRAFT_SIDE))
        if src.width * src.height > MAX_PIXELS:
            raise ValidationFailed({field: "error.upload.too_many_pixels"})
        scale = src.width / width if width else 1.0
        src.load()
    except Image.DecompressionBombError as e:
        raise ValidationFailed({field: "error.upload.too_many_pixels"}) from e
    except ValueError as e:
        # Pillow's own limits on the text and colour-profile chunks of a PNG.
        raise ValidationFailed({field: "error.upload.not_image"}) from e
    except (UnidentifiedImageError, OSError, SyntaxError) as e:
        # It began as a picture. SyntaxError: a PNG with a broken chunk in the middle.
        raise ValidationFailed({field: "error.upload.damaged"}) from e
    img: Image.Image = ImageOps.exif_transpose(src) or src
    return img, scale


def _open(data: bytes, field: str) -> tuple[Image.Image, float]:
    """The picture as RGB, and how much smaller than the file it was decoded (1.0, or 0.5
    for a JPEG over the limit): coordinates given for the file are multiplied by it."""
    img, scale = _decode(data, field)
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
        # Clamped first: the numbers come from the client and may be absurdly large.
        box = [min(max(0, v), MAX_COORDINATE) for v in (crop.x, crop.y, crop.size)]
        side = max(1, min(round(box[2] * scale), w, h))
        x = min(round(box[0] * scale), w - side)
        y = min(round(box[1] * scale), h - side)
        img = img.crop((x, y, x + side, y + side))
    else:
        side = min(w, h)
        img = img.crop(((w - side) // 2, (h - side) // 2, (w + side) // 2, (h + side) // 2))
    full = img.resize((min(size, img.width),) * 2, Image.Resampling.LANCZOS)
    small = img.resize((min(thumb, img.width),) * 2, Image.Resampling.LANCZOS)
    return ProcessedImage(full=_encode(full), thumb=_encode(small, 82))


def _whole_pdf(data: bytes) -> bool:
    """A PDF ends with ``%%EOF``: one cut short on its way (a download that stopped, a
    message that lost its end) has none and opens as an empty page or not at all. One made
    for the web has a mark at its start too, but also says how long it is. Some programs
    add something after the mark; what is inside is not judged."""
    head = data[:1024]
    if b"/Linearized" in head:
        length = re.search(rb"/L\s+(\d{1,12})\b", head)
        if length and len(data) < int(length.group(1)):
            return False
    return b"%%EOF" in data


def document(data: bytes, *, max_mb: int = 15, field: str = "file") -> tuple[bytes, str]:
    """Validate a scanned document. Images are re-encoded (EXIF stripped); PDFs are kept.

    Returns ``(bytes, extension)``.
    """
    check_size(data, max_mb, field)
    mime = sniff(data)
    if mime not in DOCUMENT_TYPES:
        raise ValidationFailed({field: "error.upload.bad_type"})
    if mime == "application/pdf":
        if not _whole_pdf(data):
            raise ValidationFailed({field: "error.upload.damaged"})
        return data, "pdf"
    img, _scale = _open(data, field)
    img.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
    return _encode(img, 88), "jpg"


# The club's logo (app/core/branding.py): the largest side kept and the smallest accepted.
LOGO_SIDE = 512
LOGO_MIN_SIDE = 128


def logo(data: bytes, *, max_mb: int = 15, field: str = "file") -> bytes:
    """Validate a club's logo and fit it, whole, into a square: never cropped.

    The picture is scaled down (never up) until its longer side is at most ``LOGO_SIDE``
    and centred on a transparent square canvas as wide as that side. A picture whose
    longer side is under ``LOGO_MIN_SIDE`` is refused. The answer is a PNG: transparency
    kept, metadata (EXIF, GPS, text chunks, colour profiles) gone.
    """
    check_size(data, max_mb, field)
    img, _scale = _decode(data, field)
    if max(img.size) < LOGO_MIN_SIDE:
        raise ValidationFailed({field: "branding.logo.error.too_small"})
    rgba = _rgba(img)
    rgba.thumbnail((LOGO_SIDE, LOGO_SIDE), Image.Resampling.LANCZOS)
    side = max(rgba.size)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(rgba, ((side - rgba.width) // 2, (side - rgba.height) // 2))
    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


def _rgba(img: Image.Image) -> Image.Image:
    """Any decoded mode as RGBA; a palette's transparent colour becomes transparent."""
    if img.mode == "P" and "transparency" in img.info:
        return img.convert("RGBA")
    if img.mode in ("I", "I;16", "I;16B", "I;16L", "F"):
        # 16-bit and float greys: down to 8 bits first, Pillow has no direct path.
        img = img.convert("I").point(lambda v: v * (1 / 256)).convert("L")
    try:
        return img.convert("RGBA")
    except ValueError:
        return img.convert("RGB").convert("RGBA")
