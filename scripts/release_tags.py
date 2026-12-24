"""Whether the image of a release tag is also ``latest`` (.github/workflows/docker.yml).

``latest`` is the newest release, by its number and not by the day it was built: a fix
of an older line (``v1.3.1`` after ``v1.4.0``) is published under its own tags and must
not move ``latest`` back. docker/metadata-action gives ``latest`` to every version tag
(``flavor: latest=auto``), so the workflow asks here and passes the answer on as
``latest=true`` or ``latest=false``.

A tag counts when it is ``vMAJOR.MINOR.PATCH`` and nothing else; a pre-release
(``v2.0.0-rc.1``) is never ``latest`` and does not stand in the way of one. Only the
standard library, as in ``scripts/ci_plan.py``: the job has no project installed.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from collections.abc import Iterable
from typing import Any

RELEASE = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
TAG_REF = "refs/tags/"
PAGE = 100


def release_number(tag: str) -> tuple[int, int, int] | None:
    found = RELEASE.fullmatch(tag)
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def is_latest(ref: str, tags: Iterable[str]) -> bool:
    """``ref`` is what was pushed (``refs/tags/v1.4.0``, ``refs/heads/main``); ``tags``
    are the names of all tags of the repository, the pushed one among them or not."""
    if not ref.startswith(TAG_REF):
        return False
    mine = release_number(ref.removeprefix(TAG_REF))
    if mine is None:
        return False
    others = (release_number(tag) for tag in tags)
    return all(mine >= other for other in others if other is not None)


def _github(path: str) -> Any:
    request = urllib.request.Request(  # noqa: S310
        os.environ["GITHUB_API_URL"] + path,
        headers={
            "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
        return json.load(response)


def repository_tags() -> list[str]:
    """Every tag that begins with "v". An error here stops the job: nothing is published
    rather than published under a guess."""
    repo = os.environ["GITHUB_REPOSITORY"]
    names: list[str] = []
    page = 1
    while True:
        refs = _github(f"/repos/{repo}/git/matching-refs/tags/v?per_page={PAGE}&page={page}")
        names += [str(item["ref"]).removeprefix(TAG_REF) for item in refs]
        if len(refs) < PAGE:
            return names
        page += 1


def main() -> int:
    ref = os.environ["GITHUB_REF"]
    # A branch ("edge") asks nobody.
    latest = ref.startswith(TAG_REF) and is_latest(ref, repository_tags())
    print(f"{ref}: latest={'true' if latest else 'false'}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write(f"latest={'true' if latest else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
