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
import stat
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the scripts are for Windows")

SCRIPTS = Path(__file__).resolve().parents[2] / "deploy" / "windows"
GUIDE = SCRIPTS.parents[1] / "docs" / "deployment.md"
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
# database), "disabled" (the task), "bk1", "bk2"... (the schema each backup holds), and
# switches the tests set: "kill" (denied, never, slow), "fail" and "crash" (a step of uv ends
# with 1, or as a program that crashed), "once" (only the first time), "slow" (a step of uv),
# "silent" (the server ends at once), "revive" (the task starts the server again once).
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
    subprocess.Popen('cmd.exe /d /s /c ""' + os.environ["SCM_OPS"] + '\\run.cmd""',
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
elif name == "uv" and "uvicorn" in args:
    # "uv run" starts the program of the environment, by its full path.
    if switch("silent"):
        sys.exit(1)
    at = args.index("uvicorn")
    sys.exit(subprocess.call([sys.executable, sys.argv[0], "served",
        str(APP / ".venv" / "Scripts" / "uvicorn.exe"), *args[at + 1:]]))
elif name == "served":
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
    if switch("slow") and switch("slow") in line:
        time.sleep(15)
    for how in ("fail", "crash"):
        step = switch(how)
        if step and step in line:
            if "upgrade" in step:
                (S / "schema").write_text("half")
            if switch("once"):
                (S / how).unlink()
            if how == "crash":
                import ctypes
                ctypes.windll.kernel32.ExitProcess(0xC0000005)
            sys.exit(1)
    if "upgrade" in args:
        have = switch("schema")
        if have not in ("", "half") and have > version:
            sys.exit(1)  # alembic: Can't locate revision
        (S / "schema").write_text(version)
    if "backup" in args:
        n = len(list(S.glob("bk*"))) + 1
        (S / f"bk{n}").write_text(switch("schema"))
        print(f"Created C:\\made up\\backup{n}.zip (1 KB, 0.1 s)")
"""

MODULE = r"""
$off = Join-Path $env:STUB_STATE 'disabled'
function Get-ScheduledTask($TaskName) {
    [pscustomobject]@{ State = $(if (Test-Path $off) { 'Disabled' } else { 'Ready' }) } }
function Disable-ScheduledTask($TaskName) {
    if (Test-Path (Join-Path $env:STUB_STATE 'deny-task')) { throw 'Access is denied.' }
    Set-Content $off 1 }
function Start-ScheduledTask($TaskName) { schtasks /Run /TN $TaskName }
function Enable-ScheduledTask($TaskName) {
    Add-Content (Join-Path $env:STUB_STATE 'log') 'Enable-ScheduledTask'
    Remove-Item $off -ErrorAction SilentlyContinue }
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
        (self.origin / "uv.lock").write_text(f"packages of {version}\n")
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
        with (out := self.state / "out").open("wb") as file:
            done = subprocess.run(
                self.line(name, *args),
                env=self.env,
                cwd=self.ops,
                stdin=subprocess.DEVNULL,
                stdout=file,
                stderr=subprocess.STDOUT,
                timeout=300,
            )
        text = out.read_text(errors="replace")
        print(text)
        return done.returncode, text

    def line(self, name: str, *args: str) -> str:
        return f'cmd.exe /d /s /c ""{self.ops / name}" {" ".join(args)}"'

    @property
    def pending(self) -> str:
        path = self.ops / "update-pending.txt"
        return path.read_text() if path.exists() else ""

    def popen(self, *args: str, cwd: Path | None = None) -> subprocess.Popen[bytes]:
        quiet = subprocess.DEVNULL
        command = args if len(args) > 1 else args[0]
        process = subprocess.Popen(
            command, env=self.env, cwd=cwd or self.ops, stdin=quiet, stdout=quiet, stderr=quiet
        )
        self.others.append(process)
        return process

    def serve(self) -> None:
        self.popen(self.line("run.cmd"))
        self.wait_for("1")
        (self.state / "log").unlink()

    def stranger(self) -> subprocess.Popen[bytes]:
        # Not the launcher of a virtual environment: its child would hold the port.
        python = getattr(sys, "_base_executable", sys.executable)
        process = self.popen(python, "-m", "http.server", str(self.port), "--bind", "127.0.0.1")
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return process
        raise AssertionError("the stranger did not start")

    def wait_for(self, version: str) -> None:
        deadline = time.monotonic() + 90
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


def _real_uvicorn(pc: Pc, folder: Path) -> subprocess.Popen[bytes]:
    """The processes as ``uv run`` makes them in an installation: uvicorn.exe of its
    environment, python of the environment, and the python below it that holds the port."""
    scripts = folder / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    shutil.copy(Path(sys.executable).with_name("uvicorn.exe"), scripts)
    (folder / "app").mkdir()
    (folder / "app" / "__init__.py").touch()
    (folder / "app" / "main.py").write_text(
        "async def serve(scope, receive, send):\n"
        "    if scope['type'] != 'http': return\n"
        "    await send({'type': 'http.response.start', 'status': 200, 'headers': []})\n"
        "    await send({'type': 'http.response.body', 'body': b'1'})\n"
        "def create_app(): return serve\n"
    )
    command = (str(scripts / "uvicorn.exe"), "app.main:create_app", "--factory")
    # In its folder: uvicorn imports "app" from the current one, never the real program.
    started = pc.popen(*command, "--port", str(pc.port), cwd=folder)
    pc.wait_for("1")
    return started


def test_stop_knows_a_real_uvicorn(pc: Pc) -> None:
    started = _real_uvicorn(pc, pc.app)
    assert pc.script("stop.cmd")[0] == 0
    assert pc.answer() is None
    assert started.wait(10) is not None


def test_stop_leaves_the_same_program_of_another_folder_alone(pc: Pc) -> None:
    started = _real_uvicorn(pc, pc.app.parent / "other")
    code, out = pc.script("stop.cmd")
    assert code != 0 and "another program" in out
    assert started.poll() is None and pc.answer() == "1"
    assert pc.read("log") == ""


def test_a_process_this_user_may_not_end_is_known_before(pc: Pc) -> None:
    """The function alone, asked about a process of Windows: nothing is ended."""
    ask = (
        "$ast = [Management.Automation.Language.Parser]::ParseFile("
        f"'{pc.ops / 'server.ps1'}', [ref]$null, [ref]$null);"
        "$f = $ast.Find({ $args[0].Name -eq 'Test-Denied' -and $args[0].Body }, $true);"
        "Invoke-Expression $f.Extent.Text; function Test-Elevated { $false };"
        "Test-Denied 4; Test-Denied $PID; Test-Denied 999999;"
        # An administrator may end more than this question shows: taskkill decides.
        "function Test-Elevated { $true }; Test-Denied 4"
    )
    done = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ask], env=pc.env, capture_output=True, text=True
    )
    assert done.stdout.split() == ["True", "False", "False", "False"], done.stderr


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
    assert pc.read("log") == ""  # the task that runs them was not ended either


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
    assert not pc.disabled and pc.pending == ""
    assert "do not close this window" in out


def test_update_in_a_folder_with_an_ampersand(tmp_path: Path, stub_exe: Path) -> None:
    pc = Pc(tmp_path / "Tom & Co", stub_exe)
    try:
        pc.serve()
        assert pc.script("update.cmd", "v2.0.0", pc.v2)[0] == 0
        assert pc.answer() == "2"
        pc.switch("fail", "db upgrade")
        code, out = pc.script("update.cmd")
        assert code == 1 and "not recognized" not in out
        # The printed commands work where they are pasted, in cmd and in PowerShell.
        lines = [line.strip() for line in out.splitlines() if line.startswith("  ")]
        stop = next(line for line in lines if line.endswith(" stop"))
        folder = next(line for line in lines if line.startswith("pushd"))
        for shell in (["cmd.exe", "/d"], ["powershell", "-NoProfile", "-Command", "-"]):
            done = subprocess.run(
                shell,
                input=f"{folder}\ngit rev-parse HEAD\n{stop}\n",
                env=pc.env,
                cwd=pc.ops,
                capture_output=True,
                text=True,
            )
            assert pc.head in done.stdout, done.stderr
            assert "The server is stopped." in done.stdout, done.stderr
    finally:
        pc.close()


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
    assert "Enable-ScheduledTask" not in pc.read("log")  # it was not this run's to switch on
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
    # The next tries fail too: nothing starts on such a database, no old code is put back,
    # and the way back is still the version and the backup from before the first try.
    for step in ("db upgrade", "sync"):
        pc.switch("fail", step)
        code, out = pc.script("update.cmd")
        assert code == 1 and "NOT started" in out
        assert f"git reset --keep {pc.v1}" in out and f"--keep {pc.v2}" not in out
        assert 'restore "backup1.zip"' in out
        assert "No migration was applied" not in out
        assert pc.answer() is None and pc.disabled and pc.head == pc.v2
    assert (pc.read("bk1"), pc.read("bk2")) == ("1", "half")
    # The cause is gone: the update ends as it should.
    (pc.state / "fail").unlink()
    assert pc.script("update.cmd")[0] == 0
    assert pc.answer() == "2" and not pc.disabled and pc.pending == ""


def test_a_crash_is_a_failure(pc: Pc) -> None:
    """The code of a program that crashed is negative; "if errorlevel 1" is false then."""
    pc.serve()
    pc.switch("crash", "backup create")
    code, out = pc.script("update.cmd")
    assert code == 1 and "the backup failed" in out and pc.answer() == "1"
    pc.switch("crash", "db upgrade")
    code, out = pc.script("update.cmd")
    assert code == 1 and "migrations did not finish" in out
    assert pc.answer() is None and pc.disabled and "schtasks /Run" not in pc.read("log")


def test_the_task_does_not_serve_after_a_crash_of_the_migrations(pc: Pc) -> None:
    pc.switch("crash", "db upgrade")
    assert pc.script("run.cmd")[0] == 1
    assert "serve" not in pc.read("log")


def test_a_failed_step_brings_the_old_version_back(pc: Pc) -> None:
    pc.serve()
    pc.switch("once", "1")
    pc.switch("crash", "sync")
    code, out = pc.script("update.cmd")
    assert code == 1 and "is running again" in out
    assert (pc.head, pc.answer(), pc.pending) == (pc.v1, "1", "") and not pc.disabled


def test_an_update_whose_window_was_closed_goes_back_to_the_first_version(pc: Pc) -> None:
    pc.serve()
    _close_the_window(pc)
    assert pc.head == pc.v2 and pc.disabled and pc.v1 in pc.pending
    # The next try fails before the migrations: version 1 and its task are back.
    pc.switch("once", "1")
    pc.switch("fail", "sync")
    code, out = pc.script("update.cmd")
    assert code == 1 and "is running again" in out
    assert (pc.head, pc.answer(), pc.pending) == (pc.v1, "1", "") and not pc.disabled


def test_a_silent_new_version_comes_with_the_way_back(pc: Pc) -> None:
    pc.serve()
    pc.env["SCM_START_WAIT"] = "5"
    pc.switch("silent", "1")
    code, out = pc.script("update.cmd")
    assert code == 1 and "NOT CONFIRMED" in out and "no longer in the program" in out
    assert f"git reset --keep {pc.v1}" in out and "backup1.zip" in out
    # A second try of the same version: it is not offered as the way back to itself.
    code, out = pc.script("update.cmd")
    assert code == 1 and "NOT CONFIRMED" in out and "update-last.txt" in out
    assert "git reset" not in out
    last = (pc.ops / "update-last.txt").read_text()
    assert last.index(pc.v1) < last.index(pc.v2) and "SCMUP_BACKUP=backup1.zip" in last
    # It answers in the end and is used: that update is over. The next one, even with the
    # server stopped by hand before it, does not offer the backup from before the use.
    (pc.state / "silent").unlink()
    (pc.state / "log").unlink()
    pc.popen(pc.line("run.cmd"))
    pc.wait_for("2")
    pc.release("3")
    assert pc.script("stop.cmd")[0] == 0
    pc.switch("fail", "db upgrade")
    code, out = pc.script("update.cmd")
    assert code == 1 and f"git reset --keep {pc.v2}" in out and "backup3.zip" in out
    assert "backup1.zip" not in out and pc.v1 not in out


def _close_the_window(pc: Pc) -> None:
    """End update.cmd after git pull, before the migrations."""
    pc.switch("slow", "sync")
    closed = pc.popen(pc.line("update.cmd"))
    deadline = time.monotonic() + 90
    while "uv sync" not in pc.read("log"):
        assert time.monotonic() < deadline
        time.sleep(0.2)
    taskkill = Path(os.environ["SYSTEMROOT"], "System32", "taskkill.exe")
    subprocess.run([taskkill, "/PID", str(closed.pid), "/T", "/F"], capture_output=True)
    (pc.state / "slow").unlink()


@pytest.mark.parametrize("how", ["stop.cmd", "power"])
def test_old_code_never_goes_onto_a_database_a_newer_one_migrated(pc: Pc, how: str) -> None:
    """The window was closed before the migrations, the task was started by hand: run.cmd
    migrated and the club worked on version 2. Then the server was stopped, or the power
    went, and the update to version 3 fails: back to 2, never to 1."""
    pc.serve()
    _close_the_window(pc)
    (pc.state / "disabled").unlink()
    started = pc.popen(pc.line("run.cmd"))
    pc.wait_for("2")
    pc.release("3")
    if how == "power":
        taskkill = Path(os.environ["SYSTEMROOT"], "System32", "taskkill.exe")
        subprocess.run([taskkill, "/PID", str(started.pid), "/T", "/F"], capture_output=True)
        assert pc.answer() is None
    else:
        assert pc.script("stop.cmd")[0] == 0
    pc.switch("once", "1")
    pc.switch("fail", "sync")
    code, out = pc.script("update.cmd")
    assert code == 1 and pc.v1 not in out and "backup1.zip" not in out
    assert (pc.head, pc.answer(), pc.read("schema")) == (pc.v2, "2", "2")


def test_migrations_begun_by_the_task_are_remembered(pc: Pc) -> None:
    """As above, but the migrations of run.cmd failed: nothing old is put back."""
    pc.serve()
    _close_the_window(pc)
    pc.switch("fail", "db upgrade")
    assert pc.script("run.cmd")[0] == 1
    assert pc.read("log").count("db upgrade") == 1
    assert pc.script("run.cmd")[0] == 1
    assert pc.pending.count("SCMUP_DIRTY=1") == 1
    pc.switch("fail", "sync")
    code, out = pc.script("update.cmd")
    assert code == 1 and "NOT started" in out and 'restore "backup1.zip"' in out
    assert pc.head == pc.v2 and pc.answer() is None and pc.disabled


def test_a_slow_start_is_asked_once_more(pc: Pc) -> None:
    pc.serve()
    (pc.ops / "server.ps1").rename(pc.ops / "real.ps1")
    (pc.ops / "server.ps1").write_text(
        "param($Action, [long]$Since = 0)\n"
        '& "$PSScriptRoot\\real.ps1" $Action -Since $Since\n'
        "$code = $LASTEXITCODE\n"
        "$first = Join-Path $env:STUB_STATE 'asked'\n"
        "if ($Action -eq 'confirm' -and -not (Test-Path $first)) { Set-Content $first 1; exit 1 }\n"
        "exit $code\n"
    )
    code, out = pc.script("update.cmd")
    assert code == 0 and "needed longer" in out and "Server is up" in out
    assert "restore" not in out and pc.pending == ""


@pytest.mark.parametrize("name", ["update-pending.txt", "update-last.txt"])
def test_a_read_only_record_does_not_keep_the_club_off(pc: Pc, name: str) -> None:
    for file in ("update-pending.txt", "update-last.txt"):
        (pc.ops / file).write_text(f"SCMUP_BACKUP=b.zip\nSCMUP_HELD=1\nSCMUP_OLD={pc.v1}\n")
    (pc.ops / name).chmod(stat.S_IREAD)
    pc.popen(pc.line("run.cmd"))
    pc.wait_for("1")
    assert pc.pending == ""
    last = (pc.ops / "update-last.txt").read_text()
    assert last.count("SCMUP_OLD") == 2 and "migrations applied" in last


def test_a_history_that_cannot_be_written_does_not_keep_the_club_off(pc: Pc) -> None:
    (pc.ops / "update-last.txt").mkdir()
    (pc.ops / "update-pending.txt").write_text(f"SCMUP_OLD={pc.v1}\n")
    pc.popen(pc.line("run.cmd"))
    pc.wait_for("1")
    assert pc.pending == ""


def test_a_log_that_cannot_be_opened_is_not_a_success(pc: Pc) -> None:
    """cmd does not run a command whose "> file" fails, and keeps the code from before."""
    (pc.ops / "logs" / "upgrade.log").mkdir(parents=True)
    (pc.ops / "update-pending.txt").write_text(f"SCMUP_DIRTY=1\nSCMUP_OLD={pc.v1}\n")
    assert pc.popen(pc.line("run.cmd")).wait(60) == 1
    assert pc.read("log") == "" and pc.v1 in pc.pending
    assert "NOT STARTED" in (pc.ops / "logs" / "server.log").read_text()


def test_a_server_that_was_not_run_is_a_failure(pc: Pc) -> None:
    """With 0 the task would not try again in a minute."""
    (pc.ops / "logs" / "server.log").mkdir(parents=True)
    assert pc.popen(pc.line("run.cmd")).wait(60) == 1
    assert "serve" not in pc.read("log")


def test_a_backup_whose_answer_cannot_be_kept_is_a_failure(pc: Pc) -> None:
    (pc.ops / "update-backup.txt").mkdir()
    code, out = pc.script("update.cmd")
    assert code == 1 and "the backup failed" in out and pc.read("log") == ""


def test_a_record_that_cannot_be_written_is_named_in_both_logs(pc: Pc) -> None:
    (pc.ops / "update-pending.txt").mkdir()
    assert pc.script("run.cmd")[0] == 1
    assert "serve" not in pc.read("log")
    for name in ("server.log", "upgrade.log"):
        assert "cannot write or delete" in (pc.ops / "logs" / name).read_text()


@pytest.mark.parametrize("copied", [True, False])
def test_the_block_of_the_guide(pc: Pc, copied: bool) -> None:
    """From old scripts to a release: docs/deployment.md, "The scripts changed"."""
    shutil.copytree(SCRIPTS, pc.origin / "deploy" / "windows")
    release = pc.release("3")
    pc.release("4")  # main is further than the release
    text = GUIDE.read_text(encoding="utf-8")
    block = text[text.index("**The scripts changed") :].partition("```powershell\n")[2]
    block = block.partition("```")[0]
    for theirs, ours in (
        ("$env:USERPROFILE\\club-manager-ops", str(pc.ops)),
        ("$env:USERPROFILE\\club-manager", str(pc.app)),
        ("v1.5.1", "v3.0.0"),
        ("ClubManager", TASK),
    ):
        assert theirs in block
        block = block.replace(theirs, ours)
    (pc.state / "block.ps1").write_text(block)
    pc.env["TEMP"] = pc.env["TMP"] = str(pc.state)
    pc.serve()
    # An old update.cmd, which knows no tags, on a file that is not replaced when read-only.
    old = "@echo off\r\ncd /d %SCM_APP%\r\ngit pull --ff-only\r\n"
    (pc.ops / "update.cmd").write_bytes(old.encode())
    if not copied:
        (pc.ops / "update.cmd").chmod(stat.S_IREAD)
    command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
    with (pc.state / "block.txt").open("wb") as file:
        done = subprocess.run(
            [*command, str(pc.state / "block.ps1")],
            env=pc.env,
            cwd=pc.ops,
            stdin=subprocess.DEVNULL,
            stdout=file,
            stderr=subprocess.STDOUT,
            timeout=300,
        )
    print((pc.state / "block.txt").read_text(errors="replace"))
    if copied:
        assert done.returncode == 0
        assert (pc.head, pc.answer()) == (release, "3")
    else:
        assert done.returncode != 0
        pc.wait_for("1")
        assert pc.head == pc.v1


def test_an_unreadable_record_says_how_to_start(pc: Pc) -> None:
    (pc.ops / "update-pending.txt").write_text("SCMUP_BACKUP=x\n")
    code, out = pc.script("update.cmd")
    assert code == 1 and "cannot be read" in out and "/ENABLE" in out and "/Run" in out
    assert pc.read("log") == ""


def test_two_updates_do_not_run_at_once(pc: Pc) -> None:
    pc.serve()
    pc.switch("slow", "backup")
    first = pc.popen(pc.line("update.cmd"))
    deadline = time.monotonic() + 90
    while "backup" not in pc.read("log"):
        assert time.monotonic() < deadline
        time.sleep(0.2)
    code, out = pc.script("update.cmd")
    assert code == 1 and "another update.cmd is working" in out
    assert first.wait(200) == 0
    assert pc.answer() == "2" and pc.read("log").count("backup create") == 1


def test_a_task_that_was_off_stays_off(pc: Pc) -> None:
    pc.switch("disabled", "1")
    pc.switch("once", "1")
    pc.switch("fail", "sync")
    code, out = pc.script("update.cmd")
    assert code == 1 and f'schtasks /Change /TN "{TASK}" /ENABLE' in out
    assert pc.head == pc.v1 and pc.disabled and pc.answer() is None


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


def test_a_rewritten_package_list_does_not_stop_the_update(pc: Pc) -> None:
    pc.serve()
    (pc.app / "uv.lock").write_text("written again by uv\n")
    code, out = pc.script("update.cmd")
    assert code == 0, out
    assert pc.head == pc.v2 and (pc.app / "uv.lock").read_text() == "packages of 2\n"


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
