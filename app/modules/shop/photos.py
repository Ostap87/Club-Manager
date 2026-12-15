"""Where the photos of a catalogue import come from: a zip (the page, the API) or a
folder (the command line), read by file name.

A zip is read safely: entry names are never used as paths; anything that climbs out of
the archive, a link, an encrypted entry or a file that is not a photo refuses the whole
archive; what Finder and Explorer add by themselves is skipped. The number of entries is
checked from the record at the end of the archive before its table of contents is read,
and the archive is read from the file it is in, never copied into memory.
"""

from __future__ import annotations

import contextlib
import io
import lzma
import struct
import unicodedata
import zipfile
import zlib
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import BinaryIO

MB = 1024 * 1024
# The archive as uploaded. With the table and the form around it the request stays under
# the 25 MB the shipped reverse proxy lets through (deploy/Caddyfile).
ZIP_MAX_BYTES = 20 * MB
ZIP_MAX_FILES = 500  # photos
# Everything in the archive: the photos, their folders and what the computer added by
# itself (macOS puts a "._" twin next to every file).
ZIP_MAX_ENTRIES = 4 * ZIP_MAX_FILES
# The table of contents of such an archive is far smaller; a larger one is not read.
ZIP_MAX_DIRECTORY = ZIP_MAX_ENTRIES * 512
ZIP_MAX_TOTAL = 100 * MB  # all photos unpacked
PHOTO_TYPES = (".jpg", ".jpeg", ".png", ".webp")
# What Finder and Explorer put into an archive on their own: skipped, not refused.
JUNK_FOLDER = "__MACOSX"
JUNK_NAMES = frozenset({".ds_store", "thumbs.db", "ehthumbs.db", "desktop.ini"})
JUNK_PREFIX = "._"


class ZipRefused(Exception):
    """The archive as a whole is refused; ``key`` says why (an i18n key)."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


class PhotoRefused(Exception):
    """One photo file cannot be used; ``key`` says why (an i18n key)."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def photo_key(name: str) -> str:
    """The form in which photo names are compared: letters composed (an archive made on
    macOS stores a letter with a mark as two characters) and no difference between upper
    and lower case."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def photo_name_ok(name: str) -> bool:
    return (
        bool(name)
        and "/" not in name
        and "\\" not in name
        and name not in (".", "..")
        and not name.startswith(".")
        and name.casefold().endswith(PHOTO_TYPES)
    )


def _junk(path: PurePosixPath) -> bool:
    return (
        JUNK_FOLDER in path.parts
        or path.name.casefold() in JUNK_NAMES
        or path.name.startswith(JUNK_PREFIX)
    )


_END = struct.Struct("<4s4H2LH")  # end of central directory
_END_SIGNATURE = b"PK\x05\x06"
_END64_LOCATOR = struct.Struct("<4sLQL")
_END64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_END64 = struct.Struct("<4sQ2H2L4Q")
_END64_SIGNATURE = b"PK\x06\x06"
_COMMENT_MAX = 0xFFFF


def _declared_directory(fp: BinaryIO, size: int) -> tuple[int, int] | None:
    """How many entries the archive says it has and how many bytes its table of contents
    takes, from the record at its end (found the way ``zipfile`` finds it), without
    reading the table itself. None: no such record, not a zip."""
    if size < _END.size:
        return None
    fp.seek(size - _END.size)
    record = fp.read(_END.size)
    at = size - _END.size
    if record[:4] != _END_SIGNATURE or record[-2:] != b"\x00\x00":
        # An archive with a comment: the record is somewhere in the last 64 KB.
        first = max(size - _COMMENT_MAX - _END.size, 0)
        fp.seek(first)
        tail = fp.read(_COMMENT_MAX + _END.size)
        found = tail.rfind(_END_SIGNATURE)
        record = tail[found : found + _END.size] if found >= 0 else b""
        if len(record) != _END.size:
            return None
        at = first + found
    fields = _END.unpack(record)
    entries, directory = fields[4], fields[5]
    if at >= _END64_LOCATOR.size:
        fp.seek(at - _END64_LOCATOR.size)
        locator = fp.read(_END64_LOCATOR.size)
        if len(locator) == _END64_LOCATOR.size and locator[:4] == _END64_LOCATOR_SIGNATURE:
            # A zip64 archive: the real numbers are in its own record.
            where = _END64_LOCATOR.unpack(locator)[2]
            if where > size:
                return None
            fp.seek(where)
            wide = fp.read(_END64.size)
            if len(wide) != _END64.size or wide[:4] != _END64_SIGNATURE:
                return None
            fields64 = _END64.unpack(wide)
            entries, directory = fields64[7], fields64[8]
    return entries, directory


# What reading a damaged or odd archive raises: a bad checksum or structure, a broken
# deflate or LZMA stream, a stream that ends early, a method Python cannot unpack, and
# what its parser lets through on numbers that make no sense.
_DAMAGED = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    OSError,
    ValueError,
    RuntimeError,
    NotImplementedError,
    struct.error,
    OverflowError,
    IndexError,
)

Reader = Callable[[int], bytes]


class Photos:
    """Photo files by name (compared as ``photo_key`` says). ``read`` gives the bytes of
    one file, up to the limit plus one. Reading is counted: an archive that unpacks into
    more than ``total_limit`` bytes is not read further."""

    def __init__(
        self,
        readers: Mapping[str, Reader],
        *,
        aliases: Mapping[str, Reader] | None = None,
        total_limit: int | None = None,
        closer: Callable[[], None] | None = None,
    ) -> None:
        self._readers = {photo_key(k): v for k, v in readers.items()}
        self._count = len(self._readers)
        for name, read in (aliases or {}).items():
            self._readers.setdefault(photo_key(name), read)
        self._total_limit = total_limit
        self._closer = closer
        self.bytes_read = 0

    @property
    def supplied(self) -> bool:
        return True

    def __len__(self) -> int:
        return self._count

    def __enter__(self) -> Photos:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._closer is not None:
            self._closer()
            self._closer = None

    def read(self, name: str, limit: int) -> bytes | None:
        """The file's first ``limit + 1`` bytes; None: no such file; ``PhotoRefused``:
        it cannot be read."""
        read = self._readers.get(photo_key(name))
        if read is None:
            return None
        data = read(limit + 1)
        self.bytes_read += len(data)
        if self._total_limit is not None and self.bytes_read > self._total_limit:
            raise PhotoRefused("shop.import.zip.unpacked")
        return data

    @classmethod
    def from_zip(cls, source: bytes | Path | BinaryIO) -> Photos:
        """Read a zip safely: plain file names only (folders inside are allowed, the
        names must not climb out of it), images only, a cap on the count and the size.
        ``source`` is the archive's bytes, its path or an open file (which stays the
        caller's to close); the archive is never copied into memory."""
        fp: BinaryIO
        if isinstance(source, Path):
            fp = source.open("rb")
        elif isinstance(source, bytes):
            fp = io.BytesIO(source)
        else:
            return cls._from_zip(source, None)
        try:
            return cls._from_zip(fp, fp.close)
        except BaseException:
            fp.close()
            raise

    @classmethod
    def _from_zip(cls, fp: BinaryIO, closer: Callable[[], None] | None) -> Photos:
        try:
            size = fp.seek(0, 2)
            if size > ZIP_MAX_BYTES:
                raise ZipRefused("shop.import.zip.too_large")
            declared = _declared_directory(fp, size)
        except OSError:
            declared = None
        if declared is None:
            raise ZipRefused("shop.import.zip.bad")
        # Before the table of contents is read: it is what a huge archive of empty
        # entries is made of.
        if declared[0] > ZIP_MAX_ENTRIES or declared[1] > ZIP_MAX_DIRECTORY:
            raise ZipRefused("shop.import.zip.too_many")
        try:
            archive = zipfile.ZipFile(fp)
            infos = archive.infolist()
        except _DAMAGED:
            raise ZipRefused("shop.import.zip.bad") from None
        if len(infos) > ZIP_MAX_ENTRIES:
            raise ZipRefused("shop.import.zip.too_many")
        readers: dict[str, Reader] = {}
        aliases: dict[str, Reader] = {}
        unpacked = 0
        for info in infos:
            raw = info.filename
            path = PurePosixPath(raw.replace("\\", "/"))
            if (
                raw.startswith(("/", "\\"))
                or ":" in raw
                or ".." in path.parts
                or "\x00" in raw
                or info.flag_bits & 0x1  # encrypted
                or (info.external_attr >> 16) & 0o170000 == 0o120000  # a symbolic link
            ):
                raise ZipRefused("shop.import.zip.unsafe")
            if info.is_dir() or _junk(path):
                continue
            name = path.name
            if not photo_name_ok(name):
                raise ZipRefused("shop.import.zip.not_images")
            if photo_key(name) in readers:
                raise ZipRefused("shop.import.zip.duplicate")
            if len(readers) >= ZIP_MAX_FILES:
                raise ZipRefused("shop.import.zip.too_many")
            unpacked += info.file_size
            if unpacked > ZIP_MAX_TOTAL:
                raise ZipRefused("shop.import.zip.unpacked")

            def read(limit: int, info: zipfile.ZipInfo = info) -> bytes:
                try:
                    with archive.open(info) as handle:
                        return handle.read(limit)
                except _DAMAGED:
                    raise PhotoRefused("shop.import.error.photo_damaged") from None

            readers[photo_key(name)] = read
            if not info.flag_bits & 0x800 and not name.isascii():
                # No "the name is UTF-8" mark: Python read it as cp437, while an older
                # Windows here writes Cyrillic names in cp866. Known by both readings.
                with contextlib.suppress(UnicodeError):
                    aliases[name.encode("cp437").decode("cp866")] = read
        return cls(readers, aliases=aliases, total_limit=ZIP_MAX_TOTAL, closer=closer)

    @classmethod
    def from_dir(cls, folder: Path) -> Photos:
        """The photos of a folder (the command line): its image files, not subfolders."""
        readers: dict[str, Reader] = {}
        for p in sorted(folder.iterdir()):
            if p.is_file() and not p.is_symlink() and photo_name_ok(p.name):

                def read(limit: int, p: Path = p) -> bytes:
                    try:
                        with p.open("rb") as handle:
                            return handle.read(limit)
                    except OSError:
                        raise PhotoRefused("shop.import.error.photo_damaged") from None

                readers[p.name] = read
        return cls(readers)


class NoPhotos(Photos):
    """No archive was given: rows keep the photo they have."""

    def __init__(self) -> None:
        super().__init__({})

    @property
    def supplied(self) -> bool:
        return False
