"""How much of CI a commit needs (``.github/workflows/ci.yml``, job "plan").

* ``done``: the very same tree (every file, byte for byte) has already passed. That is
  what a merge gives when main did not move since the pull request was tested.
* ``light``: only documents and files the application never reads have changed. Lint and
  ``LIGHT_TESTS`` run, the parts of the suite and the browser do not.
* ``full``: everything else, and every case where one of the above cannot be proved.

A run that passed leaves an artifact named after the tree (job "record"). It counts only
when it comes from a run of ci.yml on a branch of this repository, never from a fork. A
light run says nothing about the code under the documents, so it is recorded, and allowed
on main, only when the tree it started from had passed too.

``--wait-for-full`` is for a release (``docker.yml``): it ends well once a full run has
been recorded for the tree that is checked out, and with an error when none comes.
Standard library only: it runs before anything is installed.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from typing import Any

FULL, LIGHT, DONE = "full", "light", "done"
WORKFLOW = ".github/workflows/ci.yml"
NO_COMMIT = "0" * 40

# Nothing here reaches the application or its test suite. The help pages of the modules
# (app/**/help/*.md) are part of the application, so Markdown in general is not enough.
LIGHT_PATHS = re.compile(
    r"docs/.+"
    r"|[^/]+\.md"
    r"|LICENSE"
    r"|\.env\.example"
    r"|deploy/.+"
    r"|Dockerfile|\.dockerignore|docker-compose[^/]*\.yml"
    r"|\.github/dependabot\.yml"
    r"|\.github/workflows/(docker|security)\.yml"
)

# The tests that read those files (kept complete by tests/unit/test_ci_plan.py).
LIGHT_TESTS = (
    "tests/unit/test_ci_plan.py",
    "tests/unit/test_deploy_files.py",
    "tests/unit/test_merge_leftovers.py",
    "tests/unit/test_release_tags.py",
    "tests/unit/test_windows_scripts.py",
    "tests/api/test_shop_import_review.py",
)

Api = Callable[[str], Any]


def is_light(paths: Iterable[str]) -> bool:
    """True when something changed and all of it is outside the application."""
    changed = list(paths)
    return bool(changed) and all(LIGHT_PATHS.fullmatch(p) for p in changed)


def record_name(mode: str, tree: str) -> str:
    return f"ci-{mode}-{tree}"


def has_passed(api: Api, repo: str, tree: str, modes: Iterable[str]) -> bool:
    """Whether a trusted run has recorded this tree as passed in one of the modes."""
    for mode in modes:
        name = urllib.parse.quote(record_name(mode, tree))
        found = api(f"/repos/{repo}/actions/artifacts?name={name}&per_page=20")
        for artifact in found.get("artifacts", []):
            run = artifact.get("workflow_run") or {}
            own = run.get("repository_id")
            if artifact.get("expired") or not own or run.get("head_repository_id") != own:
                continue
            details = api(f"/repos/{repo}/actions/runs/{run['id']}")
            # The record is the last job, so its run may still be finishing.
            if (
                details.get("path", "").partition("@")[0] == WORKFLOW
                and details.get("event") in {"pull_request", "push"}
                and details.get("conclusion") in {None, "success"}
            ):
                return True
    return False


def decide(
    *,
    event: str,
    ref: str,
    changed: list[str] | None,
    passed: Callable[[Iterable[str]], bool],
    base_passed: Callable[[], bool],
) -> tuple[str, bool]:
    """The mode, and whether a green run proves the whole tree (then it is recorded).
    ``changed`` is None when the list of files is not known."""
    light = changed is not None and is_light(changed)
    if event == "pull_request":
        return (LIGHT, base_passed()) if light else (FULL, True)
    # A release tag asks for the whole suite on this very tree.
    if passed((FULL,) if ref.startswith("refs/tags/") else (FULL, LIGHT)):
        return DONE, False
    if ref == "refs/heads/main" and light and base_passed():
        return LIGHT, True
    return FULL, True


def _git(*args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout


def _base(event: str, before: str) -> str | None:
    """The commit to compare with, present in this shallow clone."""
    if event == "pull_request":
        return "HEAD^1"  # what is checked out is the merge with the base branch
    if not before or before == NO_COMMIT:
        return None
    try:
        _git("fetch", "--quiet", "--depth=1", "origin", before)
    except subprocess.CalledProcessError as e:
        print(f"the commit before this one is not there: {e.stderr}")
        return None
    return before


def _changed(base: str | None) -> list[str] | None:
    """The files the commit changes; both sides of a rename are named."""
    if base is None:
        return None
    try:
        out = _git("diff", "--name-only", "--no-renames", "-z", base, "HEAD")
    except subprocess.CalledProcessError as e:
        print(f"the list of files is not known: {e.stderr}")
        return None
    return [p for p in out.split("\0") if p]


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


def _recorded(tree: str, modes: Iterable[str]) -> bool:
    try:
        return has_passed(_github, os.environ["GITHUB_REPOSITORY"], tree, modes)
    except (OSError, ValueError, KeyError) as e:
        print(f"the records cannot be read: {e}")
        return False


def wait_for_full(
    recorded: Callable[[Iterable[str]], bool],
    *,
    minutes: int = 80,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Asks once a minute whether the whole suite has passed; a light run is not enough."""
    for minute in range(minutes):
        if minute:
            sleep(60)
        if recorded((FULL,)):
            return True
    return False


def release() -> int:
    tree = _git("rev-parse", "HEAD^{tree}").strip()
    print(f"waiting for the full run of CI on tree {tree}", flush=True)
    if wait_for_full(lambda modes: _recorded(tree, modes)):
        print("it has passed")
        return 0
    print("::error::CI has no full run that passed on these files: nothing is published")
    return 1


def main() -> int:
    event = os.environ["GITHUB_EVENT_NAME"]
    tree = _git("rev-parse", "HEAD^{tree}").strip()
    base = _base(event, os.environ.get("BEFORE", ""))

    def passed(modes: Iterable[str]) -> bool:
        wanted = tuple(modes)
        for attempt in range(3):  # a merge right after the last check: the record follows
            if attempt:
                time.sleep(20)
            if _recorded(tree, wanted):
                return True
        return False

    def base_passed() -> bool:
        return base is not None and _recorded(
            _git("rev-parse", f"{base}^{{tree}}").strip(), (FULL, LIGHT)
        )

    changed = _changed(base)
    mode, proves = decide(
        event=event,
        ref=os.environ["GITHUB_REF"],
        changed=changed,
        passed=passed,
        base_passed=base_passed,
    )
    print(f"tree {tree}: {mode} ({'?' if changed is None else len(changed)} files changed)")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write(f"mode={mode}\nrecord={record_name(mode, tree) if proves else ''}\n")
        out.write(f"light_tests={' '.join(LIGHT_TESTS)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(release() if sys.argv[1:] == ["--wait-for-full"] else main())
