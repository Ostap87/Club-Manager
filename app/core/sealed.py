"""Encrypted files: AES-256-GCM in chunks. The one format of the cloud copies
(``app.modules.cloud.crypto``) and of the encrypted local backups (``app.core.backup``).

::

    magic (5 bytes) | key id (8 bytes) | nonce prefix (8 bytes) | chunk*
    chunk = length (4 bytes, big endian) | AES-GCM(ciphertext + 16-byte tag)

A chunk holds 4 MiB of the content (the last one less), so a large file is never held in
memory. Each chunk's nonce is the prefix plus the chunk's index; the additional data binds
the header, the index and a "last chunk" flag, so chunks cannot be reordered, dropped or cut
off without detection. The key id (the first 8 bytes of the key's SHA-256) tells "another
key" from "a damaged file". The magic says what the file is and is a part of what the tags
protect: a cloud copy cannot be passed off as a local backup.

``SealedWriter`` and ``SealedReader`` are file objects over the same format: a zip is
written straight into an encrypted file and read back at any position, so that its plain
bytes never touch the disk.
"""

from __future__ import annotations

import hashlib
import io
import os
import struct
from collections.abc import Iterator
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CHUNK = 4 * 1024 * 1024
MAGIC_LEN = 5
KEY_ID_LEN = 8
PREFIX_LEN = 8
HEADER_LEN = MAGIC_LEN + KEY_ID_LEN + PREFIX_LEN
KEY_LEN = 32
_LENGTH = 4
_TAG = 16


class CryptoError(Exception):
    """Base class; messages are safe to show."""


class WrongKey(CryptoError):
    pass


class Corrupted(CryptoError):
    pass


def key_id(key: bytes) -> bytes:
    return hashlib.sha256(key).digest()[:KEY_ID_LEN]


def _aad(header: bytes, index: int, last: bool) -> bytes:
    return header + struct.pack(">IB", index, 1 if last else 0)


def _nonce(prefix: bytes, index: int) -> bytes:
    return prefix + struct.pack(">I", index)


def _new_header(magic: bytes, key: bytes) -> bytes:
    if len(magic) != MAGIC_LEN:
        raise ValueError("the magic must have 5 bytes")
    return magic + key_id(key) + os.urandom(PREFIX_LEN)


def _check_header(header: bytes, magic: bytes, key: bytes) -> bytes:
    """The nonce prefix of a header that fits ``magic`` and ``key``."""
    if len(header) != HEADER_LEN or not header.startswith(magic):
        raise Corrupted("not an encrypted file of this kind")
    if header[MAGIC_LEN : MAGIC_LEN + KEY_ID_LEN] != key_id(key):
        raise WrongKey("the file was encrypted with another key")
    return header[MAGIC_LEN + KEY_ID_LEN :]


# ---- streams ------------------------------------------------------------------------------


def _chunks(src: BinaryIO) -> Iterator[tuple[bytes, bool]]:
    current = src.read(CHUNK)
    while True:
        nxt = src.read(CHUNK)
        yield current, not nxt
        if not nxt:
            return
        current = nxt


def encrypt_stream(src: BinaryIO, dst: BinaryIO, key: bytes, magic: bytes) -> None:
    aes = AESGCM(key)
    header = _new_header(magic, key)
    prefix = header[-PREFIX_LEN:]
    dst.write(header)
    for index, (block, last) in enumerate(_chunks(src)):
        sealed = aes.encrypt(_nonce(prefix, index), block, _aad(header, index, last))
        dst.write(struct.pack(">I", len(sealed)))
        dst.write(sealed)


def decrypt_stream(src: BinaryIO, dst: BinaryIO, key: bytes, magic: bytes) -> None:
    header = src.read(HEADER_LEN)
    prefix = _check_header(header, magic, key)
    aes = AESGCM(key)
    index = 0
    raw_len = src.read(_LENGTH)
    if len(raw_len) != _LENGTH:
        raise Corrupted("truncated")
    while True:
        (length,) = struct.unpack(">I", raw_len)
        if length > CHUNK + _TAG:
            raise Corrupted("bad chunk length")
        sealed = src.read(length)
        if len(sealed) != length:
            raise Corrupted("truncated")
        raw_len = src.read(_LENGTH)
        last = not raw_len
        try:
            dst.write(aes.decrypt(_nonce(prefix, index), sealed, _aad(header, index, last)))
        except InvalidTag as e:
            raise Corrupted("authentication failed") from e
        if last:
            return
        if len(raw_len) != _LENGTH:
            raise Corrupted("truncated")
        index += 1


# ---- file objects -------------------------------------------------------------------------


class SealedWriter(io.RawIOBase):
    """Encrypts what is written to it into ``dst``. The file is complete only after
    ``finish()``: one left without it (an error, a crash) is refused by every reader."""

    def __init__(self, dst: BinaryIO, key: bytes, magic: bytes) -> None:
        self._dst = dst
        self._aes = AESGCM(key)
        self._header = _new_header(magic, key)
        self._index = 0
        self._buffer = bytearray()
        dst.write(self._header)

    def writable(self) -> bool:
        return True

    def write(self, data: object) -> int:
        view = memoryview(data)  # type: ignore[arg-type]
        self._buffer += view
        # One full chunk is held back: only ``finish`` knows which one is the last.
        while len(self._buffer) > CHUNK:
            self._emit(bytes(self._buffer[:CHUNK]), last=False)
            del self._buffer[:CHUNK]
        return view.nbytes

    def _emit(self, block: bytes, *, last: bool) -> None:
        nonce = _nonce(self._header[-PREFIX_LEN:], self._index)
        sealed = self._aes.encrypt(nonce, block, _aad(self._header, self._index, last))
        self._dst.write(struct.pack(">I", len(sealed)))
        self._dst.write(sealed)
        self._index += 1

    def finish(self) -> None:
        self._emit(bytes(self._buffer), last=True)
        self._buffer.clear()
        self._dst.flush()


class SealedReader(io.RawIOBase):
    """The content of an encrypted file, readable at any position; one chunk is kept in
    memory. Closes ``src``. Every byte it gives was authenticated; ``Corrupted`` and
    ``WrongKey`` otherwise."""

    def __init__(self, src: BinaryIO, key: bytes, magic: bytes) -> None:
        self._src = src
        self._header = src.read(HEADER_LEN)
        self._prefix = _check_header(self._header, magic, key)
        self._aes = AESGCM(key)
        body = src.seek(0, os.SEEK_END) - HEADER_LEN
        whole = _LENGTH + CHUNK + _TAG
        self._count = -(-body // whole)
        self._last = body - (self._count - 1) * whole - _LENGTH  # sealed bytes of the last one
        if self._count < 1 or self._last < _TAG:
            raise Corrupted("truncated")
        self._size = (self._count - 1) * CHUNK + self._last - _TAG
        self._position = 0
        self._cached: tuple[int, bytes] | None = None

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self._position, os.SEEK_END: self._size}[whence]
        if base + offset < 0:
            raise OSError("negative position")
        self._position = base + offset
        return self._position

    def _chunk(self, index: int) -> bytes:
        if self._cached is not None and self._cached[0] == index:
            return self._cached[1]
        last = index == self._count - 1
        length = self._last if last else CHUNK + _TAG
        self._src.seek(HEADER_LEN + index * (_LENGTH + CHUNK + _TAG))
        raw = self._src.read(_LENGTH + length)
        if len(raw) != _LENGTH + length or raw[:_LENGTH] != struct.pack(">I", length):
            raise Corrupted("bad chunk length")
        try:
            block = self._aes.decrypt(
                _nonce(self._prefix, index), raw[_LENGTH:], _aad(self._header, index, last)
            )
        except InvalidTag as e:
            raise Corrupted("authentication failed") from e
        self._cached = (index, block)
        return block

    def readinto(self, buffer: object) -> int:
        view = memoryview(buffer).cast("B")  # type: ignore[arg-type]
        if self._position >= self._size:
            return 0
        index, start = divmod(self._position, CHUNK)
        part = self._chunk(index)[start : start + len(view)]
        view[: len(part)] = part
        self._position += len(part)
        return len(part)

    def close(self) -> None:
        if not self.closed:
            self._cached = None
            self._src.close()
        super().close()
