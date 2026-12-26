"""Cloud encryption: chunked AES-GCM round trip, wrong key, tampering, token sealing."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from app.core.backup import keys
from app.modules.cloud import crypto

KEY = crypto.file_key("app-secret-for-tests")


@pytest.mark.parametrize("size", [0, 1, 1000, 3 * 1024 + 7])
def test_round_trip(size: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crypto, "CHUNK", 1024)  # several chunks for the larger sizes
    data = bytes(range(256)) * (size // 256) + b"x" * (size % 256)
    sealed = crypto.encrypt_bytes(data, KEY)
    assert crypto.is_encrypted(sealed)
    if len(data) >= 16:  # a tiny plaintext can occur in random ciphertext by chance
        assert data not in sealed
    assert crypto.decrypt_bytes(sealed, KEY) == data


def test_wrong_key_is_reported_as_such() -> None:
    sealed = crypto.encrypt_bytes(b"medical scan", KEY)
    with pytest.raises(crypto.WrongKey):
        crypto.decrypt_bytes(sealed, crypto.file_key("another-secret"))


def test_tampering_and_truncation_are_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crypto, "CHUNK", 16)
    sealed = bytearray(crypto.encrypt_bytes(b"0123456789abcdef" * 3, KEY))
    flipped = bytes(sealed[:-1]) + bytes([sealed[-1] ^ 1])
    with pytest.raises(crypto.Corrupted):
        crypto.decrypt_bytes(flipped, KEY)
    # drop the last chunk: the previous one was not sealed as "last"
    last_chunk = 4 + 16 + 16
    with pytest.raises(crypto.Corrupted):
        crypto.decrypt_bytes(bytes(sealed[:-last_chunk]), KEY)
    with pytest.raises(crypto.Corrupted):
        crypto.decrypt_bytes(b"not encrypted", KEY)


def test_files_round_trip(tmp_path: Path) -> None:
    src, enc, out = tmp_path / "a.zip", tmp_path / "a.enc", tmp_path / "b.zip"
    src.write_bytes(b"PK" + b"\x00" * 5000)
    crypto.encrypt_file(src, enc, KEY)
    crypto.decrypt_file(enc, out, KEY)
    assert out.read_bytes() == src.read_bytes()


def test_the_key_from_the_page_reads_old_copies() -> None:
    copy = crypto.encrypt_bytes(b"scan", KEY)
    shown = keys.recovery_text(keys.BackupKey(KEY))
    for typed in (shown, shown.lower().replace("-", " "), shown.replace("-", "")):
        assert crypto.decrypt_bytes(copy, crypto.file_key("another secret", typed)) == b"scan"
    slip = ("B" if shown[0] == "A" else "A") + shown[1:]
    for wrong in (slip, shown[:-5]):  # never another key instead
        with pytest.raises(crypto.CryptoError):
            crypto.file_key("another secret", wrong)


def test_exported_key_reads_old_copies() -> None:
    exported = crypto.export_key(KEY)
    assert crypto.file_key("a different app secret", exported) == KEY
    with pytest.raises(crypto.CryptoError):
        crypto.file_key("x", "too-short")


def test_tokens_are_sealed_with_the_app_secret() -> None:
    sealed = crypto.seal_token('{"r":"refresh-123"}', "secret-1")
    assert "refresh-123" not in sealed
    assert crypto.open_token(sealed, "secret-1") == '{"r":"refresh-123"}'
    with pytest.raises(crypto.WrongKey):
        crypto.open_token(sealed, "secret-2")


def test_stream_api_accepts_file_objects() -> None:
    out = io.BytesIO()
    crypto.encrypt_stream(io.BytesIO(b"abc"), out, KEY)
    back = io.BytesIO()
    crypto.decrypt_stream(io.BytesIO(out.getvalue()), back, KEY)
    assert back.getvalue() == b"abc"
