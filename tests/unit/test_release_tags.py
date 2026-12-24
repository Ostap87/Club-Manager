"""Which image is ``latest`` (``scripts/release_tags.py``): the highest release, whenever
it was built."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _script() -> Any:
    spec = importlib.util.spec_from_file_location("release_tags", ROOT / "scripts/release_tags.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tags = _script()
EXISTING = ["v1.0.0", "v1.3.0", "v1.4.0", "v1.10.0-rc.1", "vnext", "v2"]


@pytest.mark.parametrize(
    ("ref", "latest"),
    [
        ("refs/tags/v1.4.1", True),  # the next fix of the newest line
        ("refs/tags/v1.5.0", True),
        ("refs/tags/v1.4.0", True),  # the tag itself is in the list: built again
        ("refs/tags/v1.3.1", False),  # a fix of an older line
        ("refs/tags/v1.3.10", False),  # numbers, not letters: 1.3.10 is below 1.4.0
        ("refs/tags/v0.9.0", False),
        ("refs/tags/v1.5.0-rc.1", False),  # not a release
        ("refs/tags/v1.5", False),
        ("refs/tags/vnext", False),
        ("refs/heads/main", False),  # "edge"
        ("refs/heads/v9.9.9", False),  # a branch with the name of a version
    ],
)
def test_latest_is_the_highest_release(ref: str, latest: bool) -> None:
    assert tags.is_latest(ref, EXISTING) is latest


def test_numbers_are_compared_as_numbers() -> None:
    assert tags.is_latest("refs/tags/v1.10.0", ["v1.9.9", "v1.10.0"]) is True
    assert tags.is_latest("refs/tags/v1.9.9", ["v1.9.9", "v1.10.0"]) is False
    assert tags.is_latest("refs/tags/v1.0.0", []) is True  # the first release


def test_every_page_of_tags_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = {
        1: [{"ref": f"refs/tags/v0.0.{n}"} for n in range(100)],
        2: [{"ref": "refs/tags/v3.0.0"}],
    }
    asked: list[str] = []

    def github(path: str) -> Any:
        asked.append(path)
        found = re.search(r"[?&]page=(\d+)", path)
        assert found is not None
        return pages[int(found[1])]

    monkeypatch.setattr(tags, "_github", github)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    names = tags.repository_tags()
    assert len(names) == 101 and names[-1] == "v3.0.0" and len(asked) == 2
    assert asked[0].startswith("/repos/owner/repo/git/matching-refs/tags/v?")
    assert tags.is_latest("refs/tags/v1.3.1", names) is False


def test_the_workflow_asks_and_passes_the_answer_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(tags, "repository_tags", lambda: EXISTING)
    for ref, line in (
        ("refs/tags/v1.3.1", "latest=false\n"),
        ("refs/tags/v1.4.1", "latest=true\n"),
    ):
        out.write_text("")
        monkeypatch.setenv("GITHUB_REF", ref)
        assert tags.main() == 0 and out.read_text() == line

    # A branch asks nobody for the tags.
    def nobody() -> list[str]:
        raise AssertionError("asked")

    monkeypatch.setattr(tags, "repository_tags", nobody)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    out.write_text("")
    assert tags.main() == 0 and out.read_text() == "latest=false\n"

    text = (ROOT / ".github/workflows/docker.yml").read_text(encoding="utf-8")
    image = text.partition("\n  image:\n")[2]
    asks, _, rest = image.partition("run: python3 scripts/release_tags.py")
    assert "- id: newest\n" in asks and "docker/metadata-action@" in rest
    # The action's own rule is off; an answer that is missing stops the job there
    # ("latest=" is not a value the action takes).
    assert "          flavor: |\n            latest=${{ steps.newest.outputs.latest }}\n" in rest
    assert rest.count("latest=") == 1 and "type=raw,value=latest" not in rest
