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
import re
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
    prepare_output,
    read_letters,
    snapshot,
    sqlite_problems,
)

PLATFORMS = ("linux/amd64", "linux/arm64")
LETTERS = "/data/letters.jsonl"
HELPER = "/data/rehearsal_inside.py"
# The application runs locked down the way docker-compose.yml runs it.
LOCKED = (
    *("--read-only", "--tmpfs", "/tmp:size=512m,mode=1777,noexec,nosuid,nodev"),  # noqa: S108
    *("--cap-drop", "ALL", "--security-opt", "no-new-privileges:true"),
)
HEALTH_SECONDS = 1200
# The application sends its queue every two minutes.
DISPATCH_SECONDS = 400
DISPATCH_MARK = "/data/jobs/notifications.dispatch.last"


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
            *("--platform", platform, "--volume", f"{self.name}:/data"),
            *("--env", "SCM_BACKUP_ENABLED=false", "--env", "SCM_STORAGE_MIN_FREE_MB=0"),
        ]

    def once(self, *args: str, user: str = "") -> str:
        """A command in a container of its own (arguments replace the server)."""
        who = ["--user", user] if user else []
        name = ("--name", f"{self.name}-once")
        settings = ("--network", "none", *self.settings)
        return docker("run", "--rm", *name, *settings, *who, self.image, *args)

    def load(self, data: Path) -> None:
        docker("volume", "create", self.name)
        docker("create", "--name", f"{self.name}-copy", *self.settings, self.image)
        try:
            docker("cp", f"{data}/.", f"{self.name}-copy:/data")
            docker("cp", str(INSIDE), f"{self.name}-copy:{HELPER}")
        finally:
            docker("rm", "--force", f"{self.name}-copy")
        self.once("chown", "-R", "1000:1000", "/data", user="0")

    def save(self, work: Path, name: str) -> Path:
        """A copy of the data in a new folder, taken while the application is stopped."""
        folder = work / f"{self.name}-{name}"  # new each time: ``cp`` would add to an old one
        docker("create", "--name", f"{self.name}-copy", *self.settings, self.image)
        try:
            docker("cp", f"{self.name}-copy:/data/.", str(folder))
        finally:
            docker("rm", "--force", f"{self.name}-copy")
        return folder

    def start(self, smtp_port: int) -> None:
        """The application in the network of a mail server that has no other: the server
        stays while the application restarts, so whatever it sends is written down."""
        mail = f"{self.name}-mail"
        docker(
            *("run", "--detach", "--name", mail, "--network", "none", "--no-healthcheck"),
            *(*self.settings, self.image, "python", HELPER),
            *("smtp", str(smtp_port), LETTERS, inside.MAIL_PASSWORD),
        )
        deadline = time.monotonic() + 120
        while "listening" not in docker("logs", mail):
            running = json.loads(docker("inspect", mail))[0]["State"]["Running"]
            if not running or time.monotonic() > deadline:
                last = docker("logs", "--tail", "3", mail).strip()
                raise RehearsalError(f"the mail server did not start: {last[-300:]}")
            time.sleep(1)
        network = ("--network", f"container:{mail}")
        run = ("run", "--detach", "--name", self.name, *network, *LOCKED)
        docker(*run, *self.settings, self.image)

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

    def run_jobs(self) -> list[str]:
        """Every job of the application, next to its own scheduler; those that failed. One
        the scheduler was running at that moment is refused, so a failed one is repeated."""
        failed: list[str] = []
        for _attempt in range(3):
            output = docker("exec", self.name, "python", HELPER, "jobs", *failed)
            failed = json.loads(output.strip().splitlines()[-1])["failed"]
            if not failed:
                break
            time.sleep(10)
        return failed

    def wait_for_dispatch(self) -> None:
        """Until the application itself, not this script, has sent its queue once more."""
        before = docker("exec", self.name, "cat", DISPATCH_MARK)
        deadline = time.monotonic() + DISPATCH_SECONDS
        while docker("exec", self.name, "cat", DISPATCH_MARK) == before:
            if time.monotonic() > deadline:
                raise RehearsalError("the application did not send its queue by itself")
            time.sleep(5)
        time.sleep(15)  # the mark is written when the job starts

    def letters(self) -> list[str]:
        return read_letters(docker("exec", f"{self.name}-mail", "cat", LETTERS).splitlines())

    def remove(self) -> None:
        for part in ("", "-mail", "-once", "-copy"):
            docker("rm", "--force", self.name + part, check=False)
        docker("volume", "rm", "--force", self.name, check=False)
        left = docker("ps", "--all", "--quiet", "--filter", f"name={self.name}", check=False)
        left += docker("volume", "ls", "--quiet", "--filter", f"name={self.name}", check=False)
        if left.strip():
            print(f"Left behind, remove by hand: {self.name}", file=sys.stderr)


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
    upgraded = container.save(work, "upgraded")
    excused: list[str] = []
    problems = compare_rows(
        before,
        snapshot(upgraded / DB),
        allow_changes=allowed.allow_change,
        allow_new_rows=allowed.allow_new_rows,
        allowed=excused,
    )
    problems += compare_files(checksums(old / "uploads"), checksums(upgraded / "uploads"))
    problems += sqlite_problems(upgraded / DB)
    detail = "; ".join([f"{before.total} rows", *(f"allowed: {e}" for e in excused)])
    report.check(part, "migrations keep rows and files, SQLite checks", problems, detail)

    container.start(next(iter(before.rows["club_mail"].values()))["port"])
    report.check(part, "healthy without a network", [], f"{container.wait_healthy():.0f} s")
    sent = read_letters((work / "letters.jsonl").read_text(encoding="utf-8").splitlines())
    rounds = [[letter for letter in sent if letter.startswith(inside.SENT_TITLE)]]
    failed: list[str] = []
    for start in range(3):
        if start:
            docker("restart", container.name)
            seconds = container.wait_healthy()
        failed += container.run_jobs()
        container.wait_for_dispatch()
        rounds.append(container.letters()[sum(map(len, rounds[1:])) :])
    docker("stop", container.name)
    # What the last start sent while it was being stopped; the mail server still runs.
    rounds[-1] += container.letters()[sum(map(len, rounds[1:])) :]
    report.check(part, "healthy after two restarts", [], f"{seconds:.0f} s")
    report.check(part, "every job runs", [f"job {j} failed" for j in sorted(set(failed))])
    detail = " + ".join(str(len(r)) for r in rounds[1:])
    report.check(part, "no letter repeated after a restart", letter_problems(rounds), detail)
    log = docker("logs", container.name)
    errors = ["an error in the log"] if "Traceback" in log else []
    errors += sorted(set(re.findall(r"Job \S+ failed", log)))
    after = container.save(work, "used")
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
    prepare_output(args.report)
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
