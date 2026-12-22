"""Rehearse the upgrade in the image itself, without a network.

    python scripts/upgrade_rehearsal.py --work <folder>       # makes the data
    python scripts/docker_rehearsal.py --work <folder> [--platform linux/arm64]

Builds the image of this checkout for one platform (on this computer only: it is never
pushed), gives a container without any network the ``old`` data of the released version
in a new volume, and checks: the migrations keep every row and file; the entrypoint
starts and Docker's own health check passes; the same after a restart; a letter queued by
the old version goes out once and none is repeated after the restart. The container and
the volume are removed at the end, the image stays (``--image`` tests an existing one).
An image for another processor runs emulated and is many times slower.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rehearsal_inside as inside
from upgrade_rehearsal import (
    DB,
    INSIDE,
    ROOT,
    RehearsalError,
    Report,
    checksums,
    compare_files,
    compare_rows,
    git,
    letter_problems,
    snapshot,
    sqlite_problems,
)

PLATFORMS = ("linux/amd64", "linux/arm64")
LETTERS = "/data/letters.jsonl"
HELPER = "/data/rehearsal_inside.py"
HEALTH_SECONDS = 1200


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and done.returncode:
        last = (done.stderr.strip() or done.stdout.strip()).splitlines()[-1:]
        raise RehearsalError(f"docker {args[0]}: {last[0][:300] if last else done.returncode}")
    return done.stdout + done.stderr if args[0] == "logs" else done.stdout


class Container:
    """One container of the image under test on its own volume, with no network."""

    def __init__(self, image: str, platform: str) -> None:
        self.image, self.platform = image, platform
        self.name = f"scm-rehearsal-{uuid.uuid4().hex[:8]}"
        self.settings = [
            *("--platform", platform, "--network", "none", "--volume", f"{self.name}:/data"),
            *("--env", "SCM_BACKUP_ENABLED=false", "--env", "SCM_STORAGE_MIN_FREE_MB=0"),
        ]

    def once(self, *args: str, user: str = "") -> str:
        """A command in a container of its own (arguments replace the server)."""
        who = ["--user", user] if user else []
        name = ("--name", f"{self.name}-once")
        return docker("run", "--rm", *name, *self.settings, *who, self.image, *args)

    def load(self, data: Path) -> None:
        docker("volume", "create", self.name)
        docker("create", "--name", f"{self.name}-copy", *self.settings, self.image)
        try:
            docker("cp", f"{data}/.", f"{self.name}-copy:/data")
            docker("cp", str(INSIDE), f"{self.name}-copy:{HELPER}")
        finally:
            docker("rm", "--force", f"{self.name}-copy")
        self.once("chown", "-R", "1000:1000", "/data", user="0")

    def save(self, folder: Path) -> Path:
        """A copy of the data, taken while nothing writes to it."""
        docker("create", "--name", f"{self.name}-copy", *self.settings, self.image)
        try:
            docker("cp", f"{self.name}-copy:/data/.", str(folder))
        finally:
            docker("rm", "--force", f"{self.name}-copy")
        return folder

    def start(self) -> None:
        docker("run", "--detach", "--name", self.name, *self.settings, self.image)

    def wait_healthy(self) -> float:
        """Until Docker itself calls it healthy; the seconds that took."""
        started = time.monotonic()
        while True:
            state = json.loads(docker("inspect", self.name))[0]["State"]
            if not state["Running"]:
                last = docker("logs", "--tail", "3", self.name).strip()
                raise RehearsalError(f"the container stopped: {last[-300:]}")
            if state["Health"]["Status"] == "healthy":
                return time.monotonic() - started
            if time.monotonic() - started > HEALTH_SECONDS:
                raise RehearsalError(f"not healthy after {HEALTH_SECONDS} s")
            time.sleep(2)

    def run_jobs(self, smtp_port: int) -> dict[str, list[str]]:
        """Every job of the application with a mail server inside the container."""
        docker(
            *("exec", "--detach", self.name, "python", HELPER),
            *("smtp", str(smtp_port), LETTERS, inside.MAIL_PASSWORD),
        )
        output = docker("exec", self.name, "python", HELPER, "jobs")
        found: dict[str, list[str]] = json.loads(output.strip().splitlines()[-1])
        return found

    def letters(self) -> list[str]:
        lines = docker("exec", self.name, "cat", LETTERS).splitlines()
        return [str(json.loads(line)["subject"]) for line in lines]

    def remove(self) -> None:
        names = (self.name, f"{self.name}-once", f"{self.name}-copy")
        docker("rm", "--force", *names, check=False)
        docker("volume", "rm", "--force", self.name, check=False)


def build(platform: str) -> str:
    tag = f"scm-rehearsal:{platform.rpartition('/')[2]}"
    commit = git("rev-parse", "--short=8", "HEAD")
    args = ("--platform", platform, "--load", "--tag", tag)
    docker("buildx", "build", *args, "--build-arg", f"VERSION={commit}", str(ROOT))
    return tag


def rehearse(container: Container, work: Path, report: Report, allowed: argparse.Namespace) -> None:
    part = container.platform
    old = work / "old"
    before = snapshot(old / DB)
    architecture = json.loads(docker("image", "inspect", container.image))[0]["Architecture"]
    wrong = [] if part.endswith(architecture) else [f"the image is for {architecture}"]
    report.check(part, "image for this processor", wrong)
    container.load(old)

    container.once("python", "-m", "app.cli", "db", "upgrade")
    upgraded = container.save(work / f"docker-{architecture}-upgraded")
    problems = compare_rows(
        before,
        snapshot(upgraded / DB),
        allow_changes=allowed.allow_change,
        allow_new_rows=allowed.allow_new_rows,
    )
    problems += compare_files(checksums(old / "uploads"), checksums(upgraded / "uploads"))
    problems += sqlite_problems(upgraded / DB)
    detail = f"{before.total} rows"
    report.check(part, "migrations keep rows and files, SQLite checks", problems, detail)

    container.start()
    report.check(part, "healthy without a network", [], f"{container.wait_healthy():.0f} s")
    smtp_port = next(iter(before.rows["club_mail"].values()))["port"]
    sent = [json.loads(x)["subject"] for x in (work / "letters.jsonl").open(encoding="utf-8")]
    rounds = [[s for s in sent if s == inside.SENT_TITLE]]
    failed: list[str] = []
    for _start in range(3):
        failed += container.run_jobs(smtp_port)["failed"]
        rounds.append(container.letters()[sum(map(len, rounds[1:])) :])
        docker("restart", container.name)
        seconds = container.wait_healthy()
    report.check(part, "healthy after three restarts", [], f"{seconds:.0f} s")
    report.check(part, "every job runs", [f"job {j} failed" for j in sorted(set(failed))])
    detail = " + ".join(str(len(r)) for r in rounds[1:])
    report.check(part, "no letter repeated after a restart", letter_problems(rounds), detail)
    log = docker("logs", container.name)
    errors = ["an error in the log"] if "Traceback" in log else []
    docker("stop", container.name)
    after = container.save(work / f"docker-{architecture}-used")
    errors += sqlite_problems(after / DB)
    errors += compare_files(checksums(old / "uploads"), checksums(after / "uploads"))
    report.check(part, "clean log, data and files after the restarts", errors)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rehearse the upgrade in the Docker image.")
    parser.add_argument("--work", type=Path, required=True, help="of upgrade_rehearsal.py")
    parser.add_argument("--platform", choices=PLATFORMS, default=PLATFORMS[0])
    parser.add_argument("--image", help="test this image instead of building one")
    parser.add_argument("--report", type=Path, help="write the result as Markdown")
    parser.add_argument("--allow-change", action="append", default=[], metavar="TABLE.COLUMN")
    parser.add_argument("--allow-new-rows", action="append", default=[], metavar="TABLE")
    args = parser.parse_args(argv)
    report = Report()
    container = None
    try:
        if not (args.work / "old" / DB).is_file():
            raise RehearsalError(f"no data of upgrade_rehearsal.py in {args.work}")
        container = Container(args.image or build(args.platform), args.platform)
        rehearse(container, args.work, report, args)
    except RehearsalError as e:
        report.check(args.platform, "ran to its end", [str(e)])
    finally:
        if container is not None:
            container.remove()
    if args.report:
        title = f"Docker rehearsal, {args.platform}"
        args.report.write_text(report.markdown(title), encoding="utf-8")
    print("PASS" if report.ok else "FAIL")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
