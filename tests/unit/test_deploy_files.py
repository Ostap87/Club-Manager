"""The files an installation is made of: what they promise, without starting Docker."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any

import pytest
from uvicorn.middleware.proxy_headers import _TrustedHosts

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
