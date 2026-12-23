"""What CI runs for a commit (``scripts/ci_plan.py``): never less than was proved."""

from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _plan() -> Any:
    spec = importlib.util.spec_from_file_location("ci_plan", ROOT / "scripts/ci_plan.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


plan = _plan()
MAIN = "refs/heads/main"
CI = plan.WORKFLOW


@pytest.mark.parametrize(
    ("paths", "light"),
    [
        (["docs/deployment.md", "README.md"], True),
        (["Dockerfile", "deploy/Caddyfile", "docker-compose.yml"], True),
        ([".github/workflows/security.yml", ".github/dependabot.yml"], True),
        (["docs/manual.md", "app/main.py"], False),
        (["app/modules/athletes/help/uk/10-list.md"], False),  # shown by the application
        (["static/manual/uk/list.webp"], False),
        ([".github/workflows/ci.yml"], False),
        (["scripts/ci_plan.py"], False),
        (["uv.lock"], False),
        (["pyproject.toml"], False),
        (["tests/unit/test_i18n.py"], False),
        (["mydocs/a.md"], False),
        ([], False),
    ],
)
def test_only_files_outside_the_application_are_light(paths: list[str], light: bool) -> None:
    assert plan.is_light(paths) is light


def _decide(event: str, ref: str, changed: list[str] | None, **known: Any) -> tuple[str, bool]:
    recorded = known.get("recorded", ())
    return plan.decide(
        event=event,
        ref=ref,
        changed=changed,
        passed=lambda modes: any(m in recorded for m in modes),
        base_passed=lambda: known.get("base", False),
    )


def test_a_pull_request() -> None:
    pr = ("pull_request", "refs/pull/7/merge")
    assert _decide(*pr, ["app/main.py"]) == ("full", True)
    assert _decide(*pr, None) == ("full", True)
    assert _decide(*pr, ["docs/a.md"], base=True) == ("light", True)
    # Light, but it proves nothing about a base that has not passed.
    assert _decide(*pr, ["docs/a.md"], base=False) == ("light", False)


def test_main_and_a_release_tag() -> None:
    assert _decide("push", MAIN, ["app/main.py"], recorded=("full",)) == ("done", False)
    assert _decide("push", MAIN, ["docs/a.md"], recorded=("light",)) == ("done", False)
    assert _decide("push", MAIN, ["app/main.py"]) == ("full", True)
    assert _decide("push", MAIN, None) == ("full", True)
    assert _decide("push", MAIN, ["docs/a.md"], base=True) == ("light", True)
    # The run of the commit before was cancelled or failed: its code is tested now.
    assert _decide("push", MAIN, ["docs/a.md"], base=False) == ("full", True)
    tag = "refs/tags/v9.9.9"
    assert _decide("push", tag, None, recorded=("full",)) == ("done", False)
    assert _decide("push", tag, ["docs/a.md"], recorded=("light",), base=True) == ("full", True)


def _github(artifact: dict[str, Any], run: dict[str, Any]) -> Any:
    def answer(path: str) -> Any:
        if "/actions/artifacts?" in path:
            assert "name=ci-full-abc" in path
            return {"artifacts": [artifact]}
        assert path.endswith("/actions/runs/5")
        return run

    return answer


OWN = {"expired": False, "workflow_run": {"id": 5, "repository_id": 1, "head_repository_id": 1}}
GREEN = {"path": CI, "event": "pull_request", "conclusion": "success"}


def test_a_record_counts_only_from_our_own_run() -> None:
    fork = {"expired": False, "workflow_run": {**OWN["workflow_run"], "head_repository_id": 2}}  # type: ignore[dict-item]

    def passed(artifact: dict[str, Any], run: dict[str, Any]) -> bool:
        return plan.has_passed(_github(artifact, run), "o/r", "abc", ("full",))

    assert passed(OWN, GREEN)
    assert passed(OWN, {**GREEN, "conclusion": None})  # the last job is finishing
    assert not passed(fork, GREEN)
    assert not passed({**OWN, "expired": True}, GREEN)
    assert not passed({"expired": False, "workflow_run": None}, GREEN)
    assert not passed(OWN, {**GREEN, "conclusion": "failure"})
    assert not passed(OWN, {**GREEN, "path": ".github/workflows/other.yml"})
    assert not passed(OWN, {**GREEN, "event": "workflow_dispatch"})
    assert not plan.has_passed(lambda _path: {"artifacts": []}, "o/r", "abc", ("full", "light"))


def test_a_release_waits_for_the_full_run() -> None:
    asked: list[tuple[str, ...]] = []
    slept: list[float] = []

    def after(times: int) -> Any:
        def recorded(modes: Any) -> bool:
            asked.append(tuple(modes))
            return len(asked) > times

        return recorded

    assert plan.wait_for_full(after(0), sleep=slept.append) and not slept
    asked.clear()
    assert plan.wait_for_full(after(2), sleep=slept.append) and slept == [60, 60]
    asked.clear()
    assert not plan.wait_for_full(after(99), minutes=3, sleep=slept.append)
    assert asked == [("full",)] * 3  # a light run never counts


def test_a_release_without_a_record_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan, "_git", lambda *_args: "abc\n")
    for found, code in ((True, 0), (False, 1)):
        monkeypatch.setattr(plan, "wait_for_full", lambda _recorded, found=found: found)
        assert plan.release() == code


# A path of the light set written in a test: ``ROOT / "docs"``, "deploy/Caddyfile".
NAMED = re.compile(
    r"(docs|deploy)(/[\w./-]+)?|Dockerfile|docker-compose[\w.]*\.yml|\.dockerignore|\.github"
    r"|\.env\.example|LICENSE|[A-Z]+\.md|\.github/.+"
)


def test_the_light_run_has_every_test_that_reads_those_files() -> None:
    readers = set()
    for path in (ROOT / "tests").rglob("test_*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and NAMED.fullmatch(node.value)
            for node in ast.walk(tree)
        ):
            readers.add(path.relative_to(ROOT).as_posix())
    assert readers == set(plan.LIGHT_TESTS)


def test_the_workflow_keeps_the_required_checks() -> None:
    text = (ROOT / CI).read_text(encoding="utf-8")
    jobs = dict(re.findall(r"^  (\w+):\n((?:    .*\n|\n)+)", text.partition("\njobs:\n")[2], re.M))
    for name in ("check", "e2e"):  # branch protection asks for these two
        assert "    if: always()\n" in jobs[name], name
        assert "matrix" not in jobs[name]
    # When the plan is not known, everything runs.
    for name in ("lint", "tests", "browser"):
        assert "!cancelled() && needs.plan.outputs.mode != 'done'" in jobs[name]
