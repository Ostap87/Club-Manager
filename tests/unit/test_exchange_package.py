"""Exchange package format: integrity, encryption and hostile-archive guards."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from app.modules.exchange import package as pkg

LIMIT = 10 * 1024 * 1024
PASS = "correct horse battery"
ATHLETES = [{"source_id": "01A", "data": {"athletes.core": {"last_name": "Коваль"}}, "files": {}}]


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _entries(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def test_round_trip_plain_and_encrypted() -> None:
    files = {"files/00001.pdf": b"%PDF-1.4 demo"}
    plain = pkg.build({"exporter": "Тренер"}, ATHLETES, files, None)
    assert plain[:2] == b"PK" and not pkg.is_encrypted(plain)
    p = pkg.read(plain, None, max_total_bytes=LIMIT)
    assert p.athletes == ATHLETES and p.files == files and p.manifest["exporter"] == "Тренер"
    assert p.encrypted is False

    enc = pkg.build({}, ATHLETES, files, PASS)
    assert pkg.is_encrypted(enc) and b"Koval" not in enc and "Коваль".encode() not in enc
    p = pkg.read(enc, PASS, max_total_bytes=LIMIT)
    assert p.athletes == ATHLETES and p.encrypted is True


@pytest.mark.parametrize(
    ("passphrase", "key"),
    [
        (None, "exchange.error.passphrase_needed"),
        ("wrong passphrase", "exchange.error.passphrase_wrong"),
    ],
)
def test_wrong_passphrase(passphrase: str | None, key: str) -> None:
    enc = pkg.build({}, ATHLETES, {}, PASS)
    with pytest.raises(pkg.PackageError) as e:
        pkg.read(enc, passphrase, max_total_bytes=LIMIT)
    assert e.value.key == key


def test_short_passphrase_refused() -> None:
    with pytest.raises(pkg.PackageError):
        pkg.build({}, ATHLETES, {}, "short")


def test_tampered_ciphertext_and_header() -> None:
    enc = bytearray(pkg.build({}, ATHLETES, {}, PASS))
    enc[-1] ^= 1
    with pytest.raises(pkg.PackageError) as e:
        pkg.read(bytes(enc), PASS, max_total_bytes=LIMIT)
    assert e.value.key == "exchange.error.passphrase_wrong"
    # A header asking for absurd scrypt work is refused before any key derivation.
    enc = pkg.build({}, ATHLETES, {}, PASS)
    (length,) = (int.from_bytes(enc[4:6], "big"),)
    header = json.loads(enc[6 : 6 + length])
    header["n"] = 2**24
    raw = json.dumps(header).encode()
    bad = enc[:4] + len(raw).to_bytes(2, "big") + raw + enc[6 + length :]
    with pytest.raises(pkg.PackageError) as e:
        pkg.read(bad, PASS, max_total_bytes=LIMIT)
    assert e.value.key == "exchange.error.corrupt"


def test_tampered_content_detected() -> None:
    entries = _entries(pkg.build({}, ATHLETES, {}, None))
    entries["athletes.json"] = json.dumps([{"source_id": "evil"}]).encode()
    with pytest.raises(pkg.PackageError) as e:
        pkg.read(_zip(entries), None, max_total_bytes=LIMIT)
    assert e.value.key == "exchange.error.tampered"
    # An extra file that the manifest does not list.
    entries = _entries(pkg.build({}, ATHLETES, {}, None))
    entries["files/00009.jpg"] = b"\xff\xd8\xff"
    with pytest.raises(pkg.PackageError) as e:
        pkg.read(_zip(entries), None, max_total_bytes=LIMIT)
    assert e.value.key == "exchange.error.tampered"


@pytest.mark.parametrize(
    "name",
    [
        "../evil.txt",
        "files/../../x.jpg",
        "/etc/passwd",
        "C:/x.jpg",
        "files\\..\\x.jpg",
        "files/a.exe",
        "other.json",
    ],
)
def test_zip_slip_and_unknown_entries(name: str) -> None:
    entries = _entries(pkg.build({}, ATHLETES, {}, None))
    entries[name] = b"x"
    with pytest.raises(pkg.PackageError) as e:
        pkg.read(_zip(entries), None, max_total_bytes=LIMIT)
    assert e.value.key == "exchange.error.bad_entry"


def test_size_limits() -> None:
    big = {"files/00001.jpg": b"\xff" * 4096}
    data = pkg.build({}, ATHLETES, big, None)
    with pytest.raises(pkg.PackageError) as e:
        pkg.read(data, None, max_total_bytes=2048)
    assert e.value.key == "exchange.error.too_large"
    # Zip bomb: a tiny archive that inflates hugely.
    bomb = {"files/00001.jpg": b"\x00" * (5 * 1024 * 1024)}
    with pytest.raises(pkg.PackageError) as e:
        pkg.read(pkg.build({}, ATHLETES, bomb, None), None, max_total_bytes=LIMIT)
    assert e.value.key == "exchange.error.too_large"


def test_too_many_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pkg, "MAX_ENTRIES", 3)
    files = {f"files/{i:05d}.jpg": b"\xff\xd8" for i in range(5)}
    with pytest.raises(pkg.PackageError) as e:
        pkg.read(pkg.build({}, ATHLETES, files, None), None, max_total_bytes=LIMIT)
    assert e.value.key == "exchange.error.too_many_entries"


def test_not_a_package_and_newer_version() -> None:
    for data in (b"hello", _zip({"manifest.json": b"{}", "athletes.json": b"[]"})):
        with pytest.raises(pkg.PackageError) as e:
            pkg.read(data, None, max_total_bytes=LIMIT)
        assert e.value.key == "exchange.error.not_package"
    entries = _entries(pkg.build({}, ATHLETES, {}, None))
    manifest = json.loads(entries["manifest.json"])
    manifest["format_version"] = pkg.FORMAT_VERSION + 1
    entries["manifest.json"] = json.dumps(manifest).encode()
    with pytest.raises(pkg.PackageError) as e:
        pkg.read(_zip(entries), None, max_total_bytes=LIMIT)
    assert e.value.key == "exchange.error.version"
