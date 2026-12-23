"""The download of the Tailwind program survives a short fault of the network."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from scripts import tailwind


def _fault(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.test", code, "fault", Message(), None)


def _answers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *answers: Any) -> list[str]:
    asked: list[str] = []
    left = list(answers)

    def urlopen(url: str, timeout: float) -> io.BytesIO:
        asked.append(url)
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(tailwind.time, "sleep", lambda _s: None)
    monkeypatch.setattr(tailwind, "BIN_DIR", tmp_path)
    return asked


def test_a_short_fault_is_tried_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    asked = _answers(monkeypatch, tmp_path, _fault(504), TimeoutError(), b"program")
    assert tailwind.download().read_bytes() == b"program"
    assert len(asked) == 3


def test_it_gives_up_and_leaves_no_broken_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _answers(monkeypatch, tmp_path, *[_fault(504)] * 4)
    with pytest.raises(urllib.error.HTTPError):
        tailwind.download()
    assert len(asked) == 4 and list(tmp_path.iterdir()) == []


def test_a_wrong_address_is_not_tried_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = _answers(monkeypatch, tmp_path, _fault(404))
    with pytest.raises(urllib.error.HTTPError):
        tailwind.download()
    assert len(asked) == 1
