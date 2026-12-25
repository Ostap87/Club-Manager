"""The real scripts of ``deploy/windows`` on a real Windows, with stand-ins for what they call.

Only on Windows (CI runs on Linux; ``test_deploy_files.py`` reads the scripts there):

    python -m pytest tests/unit/test_windows_scripts.py

Nothing of an installation on this computer is used: a temporary checkout and its origin, a
temporary profile, a free port, a task name of the test. ``uv``, ``schtasks`` and ``taskkill``
are a small program (built once by the C# compiler of Windows) that runs ``STUB`` below;
``Get-ScheduledTask`` and its like come from a module of the test. ``git`` is the real one.
"""

# ruff: noqa: S603, S607 - the commands and the address are the test's own

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the scripts are for Windows")

SCRIPTS = Path(__file__).resolve().parents[2] / "deploy" / "windows"
TASK = "ScmTestTaskThatDoesNotExist"
OLD_STOP = "@echo off\r\nexit /b 0\r\n"  # what the stop.cmd before 1.5.1 said in the end

EXE = r"""
using System; using System.Diagnostics; using System.IO; using System.Reflection;
class P { static int Main(string[] a) {
  string me = Assembly.GetExecutingAssembly().Location;
  string line = "\"" + Environment.GetEnvironmentVariable("STUB_PY") + "\" "
    + Path.GetFileNameWithoutExtension(me);
  foreach (string x in a) line += " \"" + x + "\"";
  var i = new ProcessStartInfo(Environment.GetEnvironmentVariable("STUB_PYTHON"), line);
  i.UseShellExecute = false;
  var p = Process.Start(i); p.WaitForExit(); return p.ExitCode; } }
"""

# State is files in STUB_STATE: "log" (what was called), "schema" (the version of the
# database), "disabled" (the task), and switches the tests set: "kill" (denied, never, slow),
# "fail" (a step of uv), "revive" (the task starts the server again once after it ended).
STUB = r"""
import http.server, json, os, subprocess, sys, time
from pathlib import Path
S = Path(os.environ["STUB_STATE"])
APP = Path(os.environ["SCM_APP"])
name, args = sys.argv[1], sys.argv[2:]
line = " ".join([name, *args])
def switch(n):
    f = S / n
    return f.read_text() if f.exists() else ""
def log(text):
    with open(S / "log", "a") as f:
        f.write(text + "\n")
def start_task():
    subprocess.Popen(["cmd.exe", "/d", "/c", os.environ["SCM_OPS"] + "\\run.cmd"],
        creationflags=0x08000000 | 0x200, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
version = (APP / "VERSION").read_text().strip()
if name == "schtasks":
    log(line)
    if args[0] == "/Run":
        if (S / "disabled").exists():
            sys.exit(1)
        start_task()
elif name == "taskkill":
    log("taskkill")
    how = switch("kill")
    if how == "denied":
        print("ERROR: Access is denied.", file=sys.stderr); sys.exit(1)
    if how == "never":
        sys.exit(0)
    if how == "slow":
        time.sleep(4)
    done = subprocess.run([os.environ["SystemRoot"] + "\\System32\\taskkill.exe", *args],
        capture_output=True)
    if switch("revive"):
        (S / "revive").unlink()
        if not (S / "disabled").exists():
            start_task()
    sys.exit(done.returncode)
elif "uvicorn" in args:
    log("serve " + version)
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            fits = switch("schema") == version
            self.send_response(200 if fits else 503); self.end_headers()
            self.wfile.write(version.encode())
        def log_message(self, *a): pass
    class Srv(http.server.ThreadingHTTPServer):
        allow_reuse_address = False
    Srv(("127.0.0.1", int(args[args.index("--port") + 1])), H).serve_forever()
else:
    log(line)
    fail = switch("fail")
    if fail and fail in line:
        if "upgrade" in fail:
            (S / "schema").write_text("half")
        sys.exit(1)
    if "upgrade" in args:
        have = switch("schema")
        if have not in ("", "half") and have > version:
            sys.exit(1)  # alembic: Can't locate revision
        (S / "schema").write_text(version)
    if "backup" in args:
        print("Created C:\\made up\\backup.zip (1 KB, 0.1 s)")
"""

MODULE = r"""
$off = Join-Path $env:STUB_STATE 'disabled'
function Get-ScheduledTask($TaskName) {
    [pscustomobject]@{ State = $(if (Test-Path $off) { 'Disabled' } else { 'Ready' }) } }
function Disable-ScheduledTask($TaskName) {
    if (Test-Path (Join-Path $env:STUB_STATE 'deny-task')) { throw 'Access is denied.' }
    Set-Content $off 1 }
function Enable-ScheduledTask($TaskName) { Remove-Item $off -ErrorAction SilentlyContinue }
"""


def _git(where: Path, *args: str) -> str:
    who = ("-c", "user.name=Test", "-c", "user.email=test@example.org")
    done = subprocess.run(
        ["git", *who, *args], cwd=where, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


@pytest.fixture(scope="module")
def stub_exe(tmp_path_factory: pytest.TempPathFactory) -> Path:
    where = tmp_path_factory.mktemp("exe")
    (where / "stub.cs").write_text(EXE)
    csc = Path(os.environ["SYSTEMROOT"], r"Microsoft.NET\Framework64\v4.0.30319\csc.exe")
    subprocess.run([csc, "/nologo", "stub.cs"], cwd=where, check=True, capture_output=True)
    return where / "stub.exe"


class Pc:
    """A made-up PC: version 1 is installed and runs, version 2 is on main of the origin."""

    def __init__(self, tmp: Path, exe: Path) -> None:
        self.state, self.app, self.ops = tmp / "state", tmp / "app", tmp / "ops"
        self.origin, profile, modules = tmp / "origin", tmp / "profile", tmp / "modules"
        bin_ = profile / ".local" / "bin"  # update.cmd puts this folder first
        for folder in (self.state, self.ops, self.origin, bin_, modules / "ScheduledTasks"):
            folder.mkdir(parents=True)
        for name in ("uv", "schtasks", "taskkill"):
            shutil.copy(exe, bin_ / f"{name}.exe")
        (tmp / "stub.py").write_text(STUB)
        (modules / "ScheduledTasks" / "ScheduledTasks.psm1").write_text(MODULE)
        for script in SCRIPTS.iterdir():
            shutil.copy(script, self.ops)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        assert self.port != 8100
        self.env = os.environ | {
            "USERPROFILE": str(profile),
            "PATH": f"{bin_};{os.environ['PATH']}",
            "PSMODULEPATH": f"{modules};{os.environ.get('PSMODULEPATH', '')}",
            # With a made-up profile PowerShell would keep this beside the tests.
            "PSMODULEANALYSISCACHEPATH": str(tmp / "modules-cache"),
            "SCM_APP": str(self.app),
            "SCM_OPS": str(self.ops),
            "SCM_PORT": str(self.port),
            "SCM_TASK": TASK,
            "SCM_STOP_WAIT": "12",
            "SCM_START_WAIT": "25",
            "STUB_PY": str(tmp / "stub.py"),
            "STUB_PYTHON": sys.executable,
            "STUB_STATE": str(self.state),
        }
        _git(self.origin, "init", "-q", "-b", "main")
        self.v1 = self.release("1")
        _git(tmp, "clone", "-q", str(self.origin), str(self.app))
        self.v2 = self.release("2")
        self.switch("schema", "1")
        self.others: list[subprocess.Popen[bytes]] = []

    def release(self, version: str) -> str:
        (self.origin / "VERSION").write_text(version)
        _git(self.origin, "add", "-A")
        _git(self.origin, "commit", "-q", "-m", version)
        _git(self.origin, "tag", f"v{version}.0.0")
        return _git(self.origin, "rev-parse", "HEAD")

    def switch(self, name: str, value: str) -> None:
        (self.state / name).write_text(value)

    def read(self, name: str) -> str:
        path = self.state / name
        return path.read_text() if path.exists() else ""

    @property
    def head(self) -> str:
        return _git(self.app, "rev-parse", "HEAD")

    @property
    def disabled(self) -> bool:
        return (self.state / "disabled").exists()

    def answer(self) -> str | None:
        """The version that answers on the port."""
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/healthz", timeout=3) as r:
                return r.read().decode()
        except OSError:
            return None

    def script(self, name: str, *args: str) -> tuple[int, str]:
        done = subprocess.run(
            ["cmd.exe", "/d", "/c", str(self.ops / name), *args],
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=(out := self.state / "out").open("wb"),
            stderr=subprocess.STDOUT,
            timeout=200,
        )
        text = out.read_text(errors="replace")
        print(text)
        return done.returncode, text

    def popen(self, *args: str) -> subprocess.Popen[bytes]:
        quiet = subprocess.DEVNULL
        process = subprocess.Popen(args, env=self.env, stdin=quiet, stdout=quiet, stderr=quiet)
        self.others.append(process)
        return process

    def serve(self) -> None:
        self.popen("cmd.exe", "/d", "/c", str(self.ops / "run.cmd"))
        self.wait_for("1")
        (self.state / "log").unlink()

    def stranger(self) -> subprocess.Popen[bytes]:
        # Not the launcher of a virtual environment: its child would hold the port.
        python = getattr(sys, "_base_executable", sys.executable)
        process = self.popen(python, "-m", "http.server", str(self.port), "--bind", "127.0.0.1")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return process
        raise AssertionError("the stranger did not start")

    def wait_for(self, version: str) -> None:
        deadline = time.monotonic() + 20
        while self.answer() != version:
            assert time.monotonic() < deadline, self.read("log")
            time.sleep(0.2)

    def untouched(self) -> bool:
        return (
            self.head == self.v1
            and self.read("schema") == "1"
            and not any(step in self.read("log") for step in ("sync", "upgrade", "tailwind"))
        )

    def close(self) -> None:
        """End what this test started, and only that: it knows its folder."""
        me = json.dumps(str(self.state.parent))[1:-1].replace("\\\\", "\\").replace("'", "''")
        find = (
            "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and "
            f"$_.CommandLine -and $_.CommandLine.Contains('{me}') }} | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", find], capture_output=True)
        for process in self.others:
            process.kill()
            process.wait(10)


@pytest.fixture
def pc(tmp_path: Path, stub_exe: Path) -> Iterator[Pc]:
    made = Pc(tmp_path, stub_exe)
    try:
        yield made
    finally:
        made.close()


# ---- stop.cmd --------------------------------------------------------------------------


def test_stop_ends_the_server_and_says_zero_when_there_is_none(pc: Pc) -> None:
    pc.serve()
    assert pc.script("stop.cmd")[0] == 0
    assert pc.answer() is None
    assert f"schtasks /End /TN {TASK}" in pc.read("log")
    assert pc.script("stop.cmd")[0] == 0


def test_stop_knows_a_real_uvicorn(pc: Pc) -> None:
    """The processes as ``uv run`` makes them: uvicorn.exe, python of the environment, and
    the python below it that holds the port."""
    package = pc.app / "app"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "main.py").write_text(
        "async def serve(scope, receive, send):\n"
        "    if scope['type'] != 'http': return\n"
        "    await send({'type': 'http.response.start', 'status': 200, 'headers': []})\n"
        "    await send({'type': 'http.response.body', 'body': b'1'})\n"
        "def create_app(): return serve\n"
    )
    uvicorn = str(Path(sys.executable).with_name("uvicorn.exe"))
    port = ("--port", str(pc.port), "--app-dir", str(pc.app))
    started = pc.popen(uvicorn, "app.main:create_app", "--factory", *port)
    pc.wait_for("1")
    assert pc.script("stop.cmd")[0] == 0
    assert pc.answer() is None
    assert started.wait(10) is not None


def test_stop_waits_for_a_slow_end(pc: Pc) -> None:
    pc.serve()
    pc.switch("kill", "slow")
    assert pc.script("stop.cmd")[0] == 0
    assert pc.answer() is None


@pytest.mark.parametrize(("kill", "said"), [("denied", "administrator"), ("never", "still there")])
def test_stop_does_not_say_stopped_about_a_server_that_runs(pc: Pc, kill: str, said: str) -> None:
    pc.serve()
    pc.switch("kill", kill)
    code, out = pc.script("stop.cmd")
    assert code != 0 and "NOT STOPPED" in out and said in out
    assert pc.answer() == "1"


def test_stop_leaves_another_program_alone(pc: Pc) -> None:
    stranger = pc.stranger()
    code, out = pc.script("stop.cmd")
    assert code != 0 and "another program" in out and str(stranger.pid) in out
    assert stranger.poll() is None
    assert pc.read("log") == ""  # neither the task nor the process was ended


def test_stop_also_ends_what_the_task_started_meanwhile(pc: Pc) -> None:
    pc.serve()
    pc.switch("revive", "1")
    assert pc.script("stop.cmd")[0] == 0
    time.sleep(3)
    assert pc.answer() is None


def test_stop_never_cuts_migrations_short(pc: Pc) -> None:
    code = "import time; time.sleep(600)"
    running = pc.popen(
        sys.executable, "-c", code, str(pc.app / ".venv"), "-m", "app.cli", "db", "upgrade"
    )
    result, out = pc.script("stop.cmd")
    assert result != 0 and "migrations" in out
    assert running.poll() is None


def test_stop_finds_the_helper_in_the_checkout(pc: Pc) -> None:
    """The guide of older versions copied *.cmd only."""
    (pc.ops / "server.ps1").unlink()
    code, out = pc.script("stop.cmd")
    assert code != 0 and "server.ps1 is missing" in out
    (pc.app / "deploy" / "windows").mkdir(parents=True)
    shutil.copy(SCRIPTS / "server.ps1", pc.app / "deploy" / "windows")
    assert pc.script("stop.cmd")[0] == 0


# ---- update.cmd ------------------------------------------------------------------------


def test_update_installs_the_new_version(pc: Pc) -> None:
    pc.serve()
    (pc.ops / "stop.cmd").write_bytes(OLD_STOP.encode())  # an old copy does not matter
    code, out = pc.script("update.cmd")
    assert code == 0 and "Server is up" in out
    assert (pc.head, pc.read("schema"), pc.answer()) == (pc.v2, "2", "2")
    assert not pc.disabled


@pytest.mark.parametrize("kill", ["denied", "never"])
def test_update_changes_nothing_when_the_server_does_not_stop(pc: Pc, kill: str) -> None:
    pc.serve()
    pc.switch("kill", kill)
    code, out = pc.script("update.cmd")
    assert code == 1 and "Nothing changed" in out and "still runs and answers" in out
    assert "Server is up" not in out
    assert pc.untouched() and pc.answer() == "1" and not pc.disabled


def test_update_leaves_another_program_alone(pc: Pc) -> None:
    stranger = pc.stranger()
    code, out = pc.script("update.cmd")
    assert code == 1 and "another program" in out and "not confirmed to be" in out
    assert stranger.poll() is None
    assert pc.untouched() and not pc.disabled and "schtasks" not in pc.read("log")


def test_update_does_not_start_without_rights_on_the_task(pc: Pc) -> None:
    pc.serve()
    pc.switch("deny-task", "1")
    code, out = pc.script("update.cmd")
    assert code == 1 and "administrator" in out and "still runs" in out
    assert pc.untouched() and pc.answer() == "1"


def test_update_waits_for_a_slow_stop_and_the_task_stays_down(pc: Pc) -> None:
    pc.serve()
    pc.switch("kill", "slow")
    pc.switch("revive", "1")
    code, _ = pc.script("update.cmd")
    assert code == 0 and pc.answer() == "2"
    assert pc.read("log").count("serve") == 1  # the new one; the old did not come back


def test_failed_migrations_leave_the_server_and_the_task_off(pc: Pc) -> None:
    pc.serve()
    pc.switch("fail", "db upgrade")
    code, out = pc.script("update.cmd")
    assert code == 1 and "migrations did not finish" in out and "/ENABLE" in out
    assert pc.answer() is None and pc.disabled
    assert "schtasks /Run" not in pc.read("log")
    # A failure of the next run does not start the server on such a database either.
    pc.switch("fail", "sync")
    code, out = pc.script("update.cmd")
    assert code == 1 and "NOT started" in out
    assert pc.answer() is None and pc.disabled
    # The cause is gone: the update ends as it should.
    (pc.state / "fail").unlink()
    assert pc.script("update.cmd")[0] == 0
    assert pc.answer() == "2" and not pc.disabled


def test_failed_dependencies_bring_the_old_version_back(pc: Pc) -> None:
    pc.serve()
    pc.switch("fail", "tailwind")
    # The way back builds the CSS too: it fails as well, and the script says so.
    code, out = pc.script("update.cmd")
    assert code == 1 and "could not be put back" in out
    assert pc.head == pc.v1 and pc.read("schema") == "1"


def test_a_failed_pull_starts_the_old_version_again(pc: Pc) -> None:
    pc.serve()
    (pc.app / "VERSION").write_text("1\n")  # a change by hand: git refuses to overwrite it
    code, out = pc.script("update.cmd")
    assert code == 1 and "is running again" in out
    assert pc.untouched() is False and pc.head == pc.v1  # run.cmd did its own "db upgrade"
    assert pc.read("schema") == "1" and pc.answer() == "1" and not pc.disabled


def test_an_old_server_is_not_taken_for_the_new_one(pc: Pc) -> None:
    """The start is confirmed by the process, not only by a 200."""
    pc.serve()
    pc.env["SCM_START_WAIT"] = "3"
    helper = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
    ask = [*helper, str(pc.ops / "server.ps1"), "confirm", "-Since"]
    old = subprocess.run([*ask, "0"], env=pc.env, capture_output=True, text=True)
    assert old.returncode == 0, old.stdout
    ticks = "[DateTime]::UtcNow.Ticks"
    now = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ticks], capture_output=True, text=True
    ).stdout.strip()
    new = subprocess.run([*ask, now], env=pc.env, capture_output=True, text=True)
    assert new.returncode == 1 and "from before this start" in new.stdout


# ---- a release by its tag --------------------------------------------------------------


def test_update_to_a_tag_and_its_commit(pc: Pc) -> None:
    pc.serve()
    pc.release("3")  # main is further than the release
    code, out = pc.script("update.cmd", "v2.0.0", pc.v2)
    assert code == 0 and "v2.0.0" in out
    assert (pc.head, pc.answer()) == (pc.v2, "2")
    # Back to the tag of an older version: refused, its code does not fit the database.
    code, out = pc.script("update.cmd", "v1.0.0", pc.v1)
    assert code == 1 and "does not come after" in out
    assert pc.head == pc.v2 and pc.answer() == "2"
    # Without arguments: main, as always.
    assert pc.script("update.cmd")[0] == 0
    assert pc.answer() == "3"


def test_a_wrong_tag_or_commit_touches_nothing(pc: Pc) -> None:
    pc.serve()
    for args, said in (
        (("v2.0.0", pc.v1), "another commit"),
        (("v2.0.0", pc.v2[:12]), "Usage"),
        (("main",), "Usage"),
        (("v9.9.9",), "could not be fetched"),
    ):
        code, out = pc.script("update.cmd", *args)
        assert code == 1 and said in out, args
    assert pc.read("log") == ""  # not even a backup
    assert pc.untouched() and pc.answer() == "1"


# ---- run.cmd ---------------------------------------------------------------------------


def test_the_task_does_not_migrate_under_an_old_server(pc: Pc) -> None:
    pc.serve()
    assert pc.script("run.cmd")[0] == 1
    assert "upgrade" not in pc.read("log")
    assert "NOT STARTED: port" in (pc.ops / "logs" / "upgrade.log").read_text()
    assert pc.answer() == "1"
