"""create-admin --password-stdin: BOM and line endings from Windows shells."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from app import cli
from tests.conftest import make_settings

PASSWORD = "Stdin-Pass-2026!"
BOM = b"\xef\xbb\xbf"


def byte_stdin(data: bytes, encoding: str = "cp1251") -> io.TextIOWrapper:
    """A piped stdin whose text layer uses a non-UTF-8 code page, as on Windows."""
    return io.TextIOWrapper(io.BytesIO(data), encoding=encoding)


@pytest.mark.parametrize(
    "raw",
    [
        PASSWORD.encode() + b"\n",
        PASSWORD.encode() + b"\r\n",
        BOM + PASSWORD.encode() + b"\n",  # Windows PowerShell pipe, UTF-8 $OutputEncoding
        BOM + PASSWORD.encode() + b"\r\n",  # file written by PowerShell 5.1 Out-File
        PASSWORD.encode(),  # no trailing newline
    ],
)
def test_password_stdin_strips_bom_and_line_ending(
    raw: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", byte_stdin(raw))
    assert cli._read_password(make_settings(tmp_path), "admin", True) == PASSWORD


def test_password_stdin_decodes_utf8_regardless_of_code_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    password = "Чайник-Лелеки-2026!"
    monkeypatch.setattr("sys.stdin", byte_stdin(BOM + password.encode() + b"\r\n"))
    assert cli._read_password(make_settings(tmp_path), "admin", True) == password


def test_password_stdin_text_stream_without_buffer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(f"﻿{PASSWORD}\n"))
    assert cli._read_password(make_settings(tmp_path), "admin", True) == PASSWORD


def test_password_stdin_rejects_invalid_utf8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", byte_stdin(b"\xff\xfe-not-utf8\n"))
    with pytest.raises(SystemExit, match="not valid UTF-8"):
        cli._read_password(make_settings(tmp_path), "admin", True)


def test_password_stdin_still_applies_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.stdin", byte_stdin(b" " + PASSWORD.encode() + b" \r\n"))
    with pytest.raises(SystemExit, match=r"auth\.password\.whitespace"):
        cli._read_password(make_settings(tmp_path), "admin", True)
