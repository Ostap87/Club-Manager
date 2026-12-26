"""The files an installation is made of: what they promise, without starting Docker."""

from __future__ import annotations

import contextlib
import importlib.util
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from alembic.util import CommandError
from uvicorn.middleware.proxy_headers import _TrustedHosts

from app.core import migrate
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def _read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _proxies() -> Any:
    spec = importlib.util.spec_from_file_location("proxies", ROOT / "deploy/trusted_proxies.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HEAD = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
# A container of compose: the way out through 172.18.0.1, and 172.18.0.0/16 itself.
COMPOSE = (
    HEAD
    + "eth0\t00000000\t010012AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
    + "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
)


def test_the_proxies_a_container_believes() -> None:
    proxies = _proxies()
    assert proxies.networks(COMPOSE) == ["172.18.0.0/16"]
    # Another address pool of Docker (a NAS): 192.168.16.0/20.
    pool = HEAD + "eth0\t0010A8C0\t00000000\t0001\t0\t0\t0\t00F0FFFF\t0\t0\t0\n"
    assert proxies.networks(pool) == ["192.168.16.0/20"]
    # The network of the host is the local network: nobody there is a proxy of ours.
    host = HEAD + "enp3s0\t0001A8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0\n"
    for nothing in (host, HEAD, "", "eth0 broken", HEAD + "eth0\tx\ty\tz\t0\t0\t0\tw\t0\t0\t0\n"):
        assert proxies.networks(nothing) == []


def test_who_may_name_the_address_of_a_visitor() -> None:
    trusted = _TrustedHosts(",".join(["127.0.0.1", "::1", *_proxies().networks(COMPOSE)]))
    assert "172.18.0.3" in trusted  # Caddy
    assert "172.18.0.1" in trusted  # the host: Tailscale, the proxy of a NAS
    assert "192.168.1.50" not in trusted  # a computer that Docker passes on as it is
    # A visitor who sends a header of their own through a proxy that adds to it.
    client, _port = trusted.get_trusted_client_address("10.0.0.1, 203.0.113.7")
    assert client == "203.0.113.7"


def test_an_open_port_without_a_proxy_is_told_to_believe_nobody() -> None:
    open_port, nobody = "APP_PORT=0.0.0.0:8000", "FORWARDED_ALLOW_IPS=127.0.0.1"
    for name in (".env.example", "docs/deployment.md", "docs/synology.md"):
        text = _read(name)
        assert open_port in text and nobody in text, name
        assert not re.search(r"APP_PORT=8000", text), name
    trusted = _TrustedHosts("127.0.0.1")
    assert "172.18.0.1" not in trusted  # the gateway


def test_the_entrypoint_never_trusts_everybody() -> None:
    script = _read("deploy/entrypoint.sh")
    assert "scm-trusted-proxies" in script and "${proxies:-127.0.0.1}" in script
    assert "*" not in "".join(line for line in script.splitlines() if "allow-ips" in line)


def _service(name: str) -> str:
    found = re.search(rf"^  {name}:\n((?:    .*\n|\n)+)", _read("docker-compose.yml"), re.M)
    assert found is not None
    return found.group(1)


@pytest.mark.parametrize("name", ["app", "caddy"])
def test_the_containers_are_locked_down(name: str) -> None:
    service = _service(name)
    for line in (
        "    read_only: true\n",
        '    cap_drop: ["ALL"]\n',
        '    security_opt: ["no-new-privileges:true"]\n',
        "    tmpfs:",
    ):
        assert line in service, line


def test_the_port_is_open_to_this_computer_only() -> None:
    assert '- "${APP_PORT:-127.0.0.1:8000}:8000"' in _service("app")


def test_images_and_actions_are_pinned() -> None:
    # Written out in every stage: Dependabot does not follow an ARG.
    images = re.findall(r"^FROM (?:--platform=\S+ )?(\S+)", _read("Dockerfile"), re.M)
    assert len(images) == 4
    assert all(re.fullmatch(r"[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}", i) for i in images)
    # The packages are installed with the very Python that runs them.
    assert len({i for i in images if i.startswith("python:")}) == 1
    assert len(WORKFLOWS) >= 3
    for path in WORKFLOWS:
        for line in re.findall(r"uses: (.+)", path.read_text(encoding="utf-8")):
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", line), (path.name, line)


def test_workflows_give_strangers_nothing() -> None:
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        assert "pull_request_target" not in text and "workflow_run" not in text, path.name
        # The rights of the whole file are at most "read"; a job asks for its own.
        rights = re.search(r"^permissions:(.*(?:\n  .+)*)", text, re.M)
        assert rights is not None and "write" not in rights.group(1), path.name
        if "pull_request" in text:
            assert "secrets." not in text and "packages: write" not in text, path.name
        assert text.count("actions/checkout@") == text.count("persist-credentials: false")


def test_a_release_is_published_only_after_its_tests() -> None:
    text = _read(".github/workflows/docker.yml")
    tested, image = text.partition("\n  tested:\n")[2].split("\n  image:\n")
    assert "if: ${{ startsWith(github.ref, 'refs/tags/') }}\n" in tested
    assert "python3 scripts/ci_plan.py --wait-for-full" in tested and "write" not in tested
    assert "    needs: tested\n" in image and "push: true" in image
    condition = re.search(r"    if: >-\n((?:      .+\n)+)", image)
    assert condition is not None
    assert " ".join(condition.group(1).split()) == (
        "${{ !cancelled() && (needs.tested.result == 'success' ||"
        " (needs.tested.result == 'skipped' && !startsWith(github.ref, 'refs/tags/'))) }}"
    )


def test_every_file_of_the_image_is_scanned_when_it_changes() -> None:
    paths = _read(".github/workflows/security.yml").partition("    paths:\n")[2]
    for name in ("uv.lock", "Dockerfile", ".dockerignore", "deploy/**"):
        assert f"      - {name}\n" in paths.partition("  workflow_dispatch")[0], name


def test_the_proxy_keeps_the_headers_of_the_app() -> None:
    caddy = _read("deploy/Caddyfile")
    # Pages that need the camera or a frame answer with a value of their own.
    for name in ("Permissions-Policy", "X-Frame-Options", "Referrer-Policy"):
        assert re.search(rf"^\t\t\?{name} ", caddy, re.M), name
    assert "Content-Security-Policy" not in caddy
    # The guide shows the file as it is.
    assert caddy[caddy.index("{$SCM_DOMAIN}") :] in _read("docs/deployment.md")


def test_the_proxy_lets_a_package_through_and_nothing_else_that_large() -> None:
    """One number for the size of an exchange package: the app's setting, which compose
    hands to Caddy; on every other path Caddy keeps its 25 MB."""
    from app.modules.exchange.settings import ExchangeSettings
    from app.modules.exchange.spec import module

    caddy = _read("deploy/Caddyfile")
    default = ExchangeSettings.model_fields["max_package_mb"].default
    paths = " ".join(limit.path for limit in module.body_limits)
    assert paths == "/exchange/import /api/v1/exchange/import/preview"
    # The two caps exclude each other: both would apply otherwise, and the smaller wins.
    assert f"\t@package path {paths}\n\trequest_body @package {{\n" in caddy
    assert f"\t@other not path {paths}\n\trequest_body @other {{\n\t\tmax_size 25MB\n" in caddy
    assert f"\t\tmax_size {{$SCM_EXCHANGE_MAX_PACKAGE_MB:{default}}}MiB\n" in caddy
    assert caddy.count("request_body") == 2 and caddy.count("max_size") == 2
    variable = f"      SCM_EXCHANGE_MAX_PACKAGE_MB: ${{SCM_EXCHANGE_MAX_PACKAGE_MB:-{default}}}\n"
    assert variable in _service("caddy")
    assert f"An exchange package may have {default} MB" in _service("app")


def _sections(script: str) -> dict[str, str]:
    """The lines of a batch file by the label they stand under ("" before the first)."""
    out: dict[str, list[str]] = {"": []}
    name = ""
    for line in script.splitlines():
        if line.startswith(":") and not line.startswith("::"):
            name = line[1:].strip()
            out[name] = []
        elif not line.lower().startswith("rem"):
            out[name].append(line)
    return {key: "\n".join(lines) for key, lines in out.items()}


def _failed(where: str) -> str:
    return f'if not "%ERRORLEVEL%"=="0" goto {where}'


def test_the_windows_update_never_calls_a_failure_fine() -> None:
    script = _read("deploy/windows/update.cmd")
    parts = _sections(script)
    # The way that installs: everything before the first way out of a failure.
    names = list(parts)
    way = names[: names.index("no_version")]
    main = "\n".join(parts[name] for name in way)
    # The commit that was running is remembered before anything changes.
    assert main.index("git rev-parse HEAD") < main.index("backup create") < main.index("git pull")
    # No step falls through to the start: each failure has its own way out.
    for step, where in (
        ("git fetch origin", "no_tag"),
        ("merge-base --is-ancestor", "not_ahead"),
        ("backup create", "backup_failed"),
        ("call :server stop", "stop_failed"),
        ("git pull --ff-only", "pull_failed"),
        ("git merge --ff-only", "pull_failed"),
        ("uv sync --frozen --no-dev", "back"),
        ("tailwind.py build", "back"),
        ("db upgrade", "migration_failed"),
        ("call :start", "new_silent"),
    ):
        after = main[main.index(step) :].splitlines()[1]
        assert after == _failed(where), step
    # "errorlevel 1" does not see the negative code of a program that crashed.
    for name in ("update.cmd", "run.cmd"):
        assert "if errorlevel" not in "\n".join(_sections(_read(f"deploy/windows/{name}")).values())
    # The task is off and the server gone before the code changes; looked at once more
    # before the database does. A release is checked before anything is touched.
    stop = main.index("call :server stop")
    assert main.index("wrong_commit") < main.index("backup create") < main.index(":server hold")
    assert main.index(":server hold") < stop < main.index("git pull")
    again = main.index("call :server stop", stop + 1)
    assert main.index("tailwind.py build") < again < main.index("db upgrade")
    assert main[again:].splitlines()[1] == _failed("back")
    # Where to go back to is on the disk before the server stops and before the database.
    assert main.index("call :save") < stop
    assert main[again:].index("SCMUP_DIRTY=1") < main[again:].index("call :save")
    assert main[again:].index("call :save") < main[again:].index("db upgrade")
    # "Server is up" is said on the way that installed what was meant, and only there.
    assert main.rstrip().endswith("exit /b 0") and main.count("exit /b 0") == 1
    assert all("Server is up" not in text for name, text in parts.items() if name not in way)
    helpers = {"start", "server", "save", "way_back", "switch_on"}
    failures = set(parts) - {*way, *helpers}
    assert failures >= {"pull_failed", "back", "back_failed", "migration_failed", "new_silent"}
    assert failures >= {"stop_failed", "hold_failed", "wrong_commit", "stays_off", "dirty"}
    for name in failures - {"not_marked"}:
        last = parts[name].rstrip().splitlines()[-1]
        assert last == "exit /b 1" or last.startswith("goto "), name
        assert "exit /b 0" not in parts[name], name
    # Dependencies or CSS: the code goes back, its dependencies with it, then the start; but
    # not when an earlier try had begun the migrations.
    back = parts["back"]
    assert (
        back.index("if defined SCMUP_DIRTY goto dirty")
        < back.index("git reset --keep %SCMUP_OLD%")
        < back.index("uv sync --frozen --no-dev")
        < back.index("tailwind.py build")
        < back.index("goto start_old")
    )
    # Migrations: nothing is started; the backup and the way back are only printed.
    for name in ("migration_failed", "dirty", "way_back", "switch_on"):
        lines = [line for line in parts[name].splitlines() if line]
        commands = [x for x in lines if not x.startswith(("echo", "exit", "if defined BACKUP"))]
        assert commands == ([] if name in helpers else ["call :way_back"]), name
    assert "NOT started" in parts["migration_failed"]
    failed = parts["way_back"]
    assert 'backup restore "%SCMUP_BACKUP%" --yes' in failed
    assert "git reset --keep %SCMUP_OLD%" in failed
    # Ready means /healthz says 200 (the server runs on a database of its own version) and
    # comes from a process that began after this start.
    assert "call :server confirm -Since %SINCE%" in parts["start"]
    confirm = _read("deploy/windows/server.ps1").partition("function Confirm-Start")[2]
    assert "Get-Health) -ne 200" in confirm and "-lt $Since" in confirm


def test_uv_on_windows_installs_what_the_lock_file_says() -> None:
    """Without ``--frozen`` uv may choose other versions and write them into ``uv.lock``,
    which then stands in the way of the next ``git pull``."""
    cmd = [f"deploy/windows/{name}.cmd" for name in ("run", "update", "reset-2fa")]
    for name in cmd:
        code = "\n".join(_sections(_read(name)).values())
        commands = re.findall(r"^(?:echo +)?uv (?:sync|run) .*", code, re.MULTILINE)
        assert commands, name
        for command in commands:  # those that are printed to be typed, too
            assert re.match(r"(?:echo +)?uv (?:sync|run) --frozen --no-dev\b", command), command
    # What people copy: every command for an installation (without the tools of tests).
    for name in (*cmd, "docs/deployment.md", "docs/security/incident.md"):
        text = _read(name)
        assert text.count("--no-dev") == text.count("--frozen --no-dev") > 0, name


def test_the_windows_stop_says_how_it_ended() -> None:
    parts = _sections(_read("deploy/windows/stop.cmd"))
    lines = parts[""].splitlines()
    call = next(n for n, line in enumerate(lines) if line.endswith('-File "%HELPER%" stop'))
    assert lines[call + 1] == "exit /b %ERRORLEVEL%" and "exit /b 0" not in parts[""]
    # Windows PowerShell 5.1 reads a file without a mark in the code page of the PC.
    assert _read("deploy/windows/server.ps1").isascii()
    assert "*.ps1 text eol=crlf" in _read(".gitattributes")


def test_the_windows_task_does_not_serve_after_failed_migrations() -> None:
    parts = _sections(_read("deploy/windows/run.cmd"))
    main = "\n".join(parts[name] for name in ("", "upgrade", "serve"))
    upgrade = main.index("db upgrade")
    assert main[upgrade:].splitlines()[1] == _failed("upgrade_failed")
    # Not under an old server that still holds the port.
    assert main.index("goto port_taken") < upgrade
    assert upgrade < main.index("uvicorn")
    # What the migrations said goes to a file of its own, written anew by every try; the
    # log that grows gets one line per try (the task tries again every minute).
    assert 'db upgrade > "%UPLOG%" 2>&1' in main
    # An old server that holds the port holds server.log too: nobody else can write there.
    for name, log in (("upgrade_failed", '>> "%LOG%"'), ("port_taken", '> "%UPLOG%"')):
        failed = [line for line in parts[name].splitlines() if line]
        assert len(failed) == 2 and failed[0].startswith("echo "), name
        assert failed[0].endswith(f" {log}") and failed[1] == "exit /b 1", name
    # The record of an unfinished update: marked before the migrations, put aside after them.
    assert (
        main.index("echo SCMUP_DIRTY=1")
        < main.index("db upgrade")
        < main.index('del /f "%PENDING%"')
    )
    assert main.index('del /f "%PENDING%"') < main.index("uvicorn")
    # The guide says that the copies outside the checkout must be made again.
    guide = _read("docs/deployment.md")
    assert "The scripts changed" in guide and "upgrade.log" in guide
    assert "server.ps1" in guide


@pytest.mark.sqlite_only("a copy of the file; the version table is the same on a server")
def test_an_older_program_refuses_a_newer_database(tmp_path: Path, template_db: Path) -> None:
    """What the task meets when the old code is put back without its data: ``db upgrade``
    fails, so ``run.cmd`` does not start the server, however often it tries."""
    database = tmp_path / "scm.db"
    database.write_bytes(template_db.read_bytes())
    with contextlib.closing(sqlite3.connect(database)) as db, db:
        changed = db.execute(
            "UPDATE alembic_version SET version_num = 'core_9999' WHERE version_num LIKE 'core_%'"
        )
        assert changed.rowcount == 1
        before = sorted(db.execute("SELECT version_num FROM alembic_version"))
    with pytest.raises(CommandError, match="core_9999"):
        migrate.upgrade(make_settings(tmp_path))
    with contextlib.closing(sqlite3.connect(database)) as db:
        assert sorted(db.execute("SELECT version_num FROM alembic_version")) == before
