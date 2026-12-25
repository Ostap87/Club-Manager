"""scripts/load_test.py beside a working installation: its ``.env`` is never read."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import load_test


def test_the_settings_of_an_installation_stay_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCM_DATABASE_URL", "sqlite:///working.db")
    env = load_test._env(tmp_path)
    assert "SCM_DATABASE_URL" not in env and env["SCM_DATA_DIR"] == str(tmp_path)
    # The settings read ".env" of the working folder: it has to be the empty new one.
    places: list[Path] = []

    def note(command: list[str], *, cwd: str, **rest: Any) -> subprocess.CompletedProcess[bytes]:
        places.append(Path(cwd))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(load_test.subprocess, "run", note)
    load_test._cli(env, "db", "upgrade")

    def refuse(command: list[str], *, cwd: str, **rest: Any) -> None:
        places.append(Path(cwd))
        raise OSError("not started")

    monkeypatch.setattr(load_test.subprocess, "Popen", refuse)
    with pytest.raises(OSError, match="not started"), load_test.server(env, tmp_path / "log"):
        pass
    assert places == [tmp_path, tmp_path]
