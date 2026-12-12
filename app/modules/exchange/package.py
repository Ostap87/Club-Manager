"""The ``.gce`` exchange package: build, encrypt, decrypt and validate.

Layout (format version 1), see ``docs/exchange.md``::

    manifest.json   format, app version, source installation, exporter, field keys,
                    file categories, counts, sha256 of every other entry
    athletes.json   one record per athlete: source id, reference values, handler data, files
    files/<n>.<ext> selected photos and scans

A plain package is that zip. An encrypted package is::

    b"GCE1" | u16 header length | header JSON (kdf params, salt, nonce) | AES-256-GCM(zip)

The key is derived from the passphrase with scrypt (n=2**15, r=8, p=1). AES-GCM
authenticates the whole zip, so a wrong passphrase and any change to the file are both
detected. The passphrase is never stored.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import struct
import zipfile
from dataclasses import dataclass, field
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

FORMAT = "garda-exchange"
FORMAT_VERSION = 1
MAGIC = b"GCE1"
MIN_PASSPHRASE = 10
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**15, 8, 1
MAX_ENTRIES = 5000
MAX_RATIO = 200  # compressed -> uncompressed; zip bombs are far above this
ENTRY_RE = re.compile(r"^(manifest\.json|athletes\.json|files/[A-Za-z0-9_-]{1,64}\.(jpg|pdf))$")


class PackageError(Exception):
    """The file is not a valid package; ``key`` is an i18n key safe to show."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


@dataclass
class Package:
    manifest: dict[str, Any]
    athletes: list[dict[str, Any]]
    files: dict[str, bytes] = field(default_factory=dict)

    @property
    def encrypted(self) -> bool:
        return bool(self.manifest.get("encrypted"))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _key(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode("utf-8"))


def is_encrypted(data: bytes) -> bool:
    return data[:4] == MAGIC


# ---- build -----------------------------------------------------------------------------------


def build(
    manifest: dict[str, Any],
    athletes: list[dict[str, Any]],
    files: dict[str, bytes],
    passphrase: str | None,
) -> bytes:
    """Zip (and optionally encrypt) a package. ``files`` maps ``files/<name>`` to bytes."""
    entries: dict[str, bytes] = {
        "athletes.json": json.dumps(athletes, ensure_ascii=False, sort_keys=True).encode(),
        **files,
    }
    for name in entries:
        if not ENTRY_RE.match(name):
            raise ValueError(f"bad entry name {name!r}")
    manifest = {
        **manifest,
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "encrypted": passphrase is not None,
        "entries": {name: _sha(data) for name, data in sorted(entries.items())},
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for name, data in sorted(entries.items()):
            zf.writestr(name, data)
    raw = buf.getvalue()
    return raw if passphrase is None else encrypt(raw, passphrase)


def encrypt(raw: bytes, passphrase: str) -> bytes:
    if len(passphrase) < MIN_PASSPHRASE:
        raise PackageError("exchange.error.passphrase_short")
    salt, nonce = os.urandom(16), os.urandom(12)
    header = json.dumps(
        {
            "kdf": "scrypt",
            "n": SCRYPT_N,
            "r": SCRYPT_R,
            "p": SCRYPT_P,
            "salt": salt.hex(),
            "nonce": nonce.hex(),
            "cipher": "aes-256-gcm",
        }
    ).encode()
    key = _key(passphrase, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    body = AESGCM(key).encrypt(nonce, raw, MAGIC + header)
    return MAGIC + struct.pack(">H", len(header)) + header + body


def decrypt(data: bytes, passphrase: str) -> bytes:
    try:
        (length,) = struct.unpack(">H", data[4:6])
        header_raw = data[6 : 6 + length]
        header = json.loads(header_raw)
        n, r, p = int(header["n"]), int(header["r"]), int(header["p"])
        salt, nonce = bytes.fromhex(header["salt"]), bytes.fromhex(header["nonce"])
    except (struct.error, ValueError, KeyError, TypeError) as e:
        raise PackageError("exchange.error.corrupt") from e
    # Bound the work an attacker-supplied header can demand (scrypt memory ~ 128*n*r).
    if header.get("kdf") != "scrypt" or not (2**14 <= n <= 2**17 and r <= 16 and p <= 4):
        raise PackageError("exchange.error.corrupt")
    key = _key(passphrase, salt, n, r, p)
    try:
        return AESGCM(key).decrypt(nonce, data[6 + length :], MAGIC + header_raw)
    except InvalidTag as e:
        raise PackageError("exchange.error.passphrase_wrong") from e


# ---- read + validate -------------------------------------------------------------------------


def read(data: bytes, passphrase: str | None, *, max_total_bytes: int) -> Package:
    """Decrypt (if needed), check limits, paths and hashes, and parse a package."""
    if is_encrypted(data):
        if not passphrase:
            raise PackageError("exchange.error.passphrase_needed")
        data = decrypt(data, passphrase)
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise PackageError("exchange.error.not_package") from e
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise PackageError("exchange.error.too_many_entries")
        names: set[str] = set()
        total = 0
        for info in infos:
            name = info.filename
            # Zip-slip: only the fixed layout is accepted (no "..", "/", "\\", drive letters).
            if not ENTRY_RE.match(name) or name in names or info.is_dir():
                raise PackageError("exchange.error.bad_entry")
            names.add(name)
            total += info.file_size
            if total > max_total_bytes:
                raise PackageError("exchange.error.too_large")
            if info.compress_size and info.file_size / info.compress_size > MAX_RATIO:
                raise PackageError("exchange.error.too_large")
        if "manifest.json" not in names or "athletes.json" not in names:
            raise PackageError("exchange.error.not_package")
        contents: dict[str, bytes] = {}
        for info in infos:
            with zf.open(info) as fh:  # never trust the declared size alone
                chunk = fh.read(info.file_size + 1)
            if len(chunk) != info.file_size:
                raise PackageError("exchange.error.corrupt")
            contents[info.filename] = chunk
    try:
        manifest = json.loads(contents.pop("manifest.json"))
    except ValueError as e:
        raise PackageError("exchange.error.corrupt") from e
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise PackageError("exchange.error.not_package")
    if manifest.get("format_version") != FORMAT_VERSION:
        raise PackageError("exchange.error.version")
    expected = manifest.get("entries")
    if not isinstance(expected, dict) or set(expected) != set(contents):
        raise PackageError("exchange.error.tampered")
    for name, blob in contents.items():
        if expected[name] != _sha(blob):
            raise PackageError("exchange.error.tampered")
    try:
        athletes = json.loads(contents.pop("athletes.json"))
    except ValueError as e:
        raise PackageError("exchange.error.corrupt") from e
    if not isinstance(athletes, list) or not all(isinstance(a, dict) for a in athletes):
        raise PackageError("exchange.error.corrupt")
    return Package(manifest, athletes, contents)
