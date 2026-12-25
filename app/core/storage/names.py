"""The name a file is saved under: readable, and safe in a header and on a disk.

Phones and computers keep Cyrillic names; a header carries them as ``filename*`` (RFC 6266)
with a plain ``filename`` beside it for a program that does not know the first."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import quote

from app.core.config import get_settings
from app.core.i18n import get_translator

# Android and Linux keep at most 255 bytes of a name, and a Cyrillic letter is two; the rest
# is left for what a browser adds: «(1)», «.crdownload».
MAX_NAME_BYTES = 200
_UNSAFE = re.compile(r'[<>:"/\\|?*]+')
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,10}$")


def _cut(text: str, size: int) -> str:
    return text.encode("utf-8")[: max(size, 0)].decode("utf-8", "ignore")


def clean_name(name: str, default: str = "file") -> str:
    """``name`` without what a disk refuses and without invisible characters (one that turns
    the direction of the text makes a program look like a document). A long name is cut
    before its extension: without it the file opens with nothing."""
    name = re.sub(r"[\x00-\x1f\x7f]+", "_", unicodedata.normalize("NFC", name))
    name = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cf", "Cs", "Cc"))
    name = _UNSAFE.sub("_", name).strip(" .")
    found = _EXTENSION.search(name)
    ext = found.group() if found else ""
    stem = name[: len(name) - len(ext)]
    return (_cut(stem, MAX_NAME_BYTES - len(ext)).rstrip(" .") + ext) or default


def content_disposition(name: str, plain: str | None = None) -> str:
    """``Content-Disposition`` that saves the file as ``name``. ``plain``: the name for a
    program that reads only Latin letters (without it they are taken from ``name``)."""
    name = clean_name(name)
    ascii_name = re.sub(r"[^\w.\-]+", "_", plain or name, flags=re.ASCII)
    if not re.search(r"[A-Za-z0-9]", ascii_name.rsplit(".", 1)[0]):
        found = _EXTENSION.search(ascii_name)
        ascii_name = "file" + (found.group() if found else "")
    header = f'attachment; filename="{ascii_name}"'
    if name != ascii_name:
        header += f"; filename*=UTF-8''{quote(name, safe='')}"
    return header


def document_name(key: str | None, label_key: str, *parts: object) -> str:
    """The name of a stored document in the installation's language: «Чек 10.02.2026.pdf»."""
    label = get_translator(get_settings().default_locale).gettext(label_key)
    ext = (key or "").rsplit(".", 1)[-1]
    return " ".join(str(p) for p in (label, *parts) if p) + f".{ext}"
