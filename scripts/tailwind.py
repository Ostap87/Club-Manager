"""Tailwind CSS helper: download the standalone CLI (no Node required), build or watch.

Usage:
    python scripts/tailwind.py download   # fetch bin/tailwindcss[.exe] for this platform
    python scripts/tailwind.py build      # minified static/css/app.css (downloads if missing)
    python scripts/tailwind.py watch      # rebuild on template/CSS changes
"""

from __future__ import annotations

import http.client
import os
import platform
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = os.environ.get("TAILWIND_VERSION", "v4.3.5")
ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = ROOT / "bin"
INPUT = ROOT / "static" / "src" / "app.css"
OUTPUT = ROOT / "static" / "css" / "app.css"
PAUSES = (5, 15, 30)  # seconds before each new try of the download


def _asset_name() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = "arm64" if machine in {"arm64", "aarch64"} else "x64"
    if system == "windows":
        return f"tailwindcss-windows-{arch}.exe"
    if system == "darwin":
        return f"tailwindcss-macos-{arch}"
    # musl (Alpine) builds exist too; the Docker image uses Debian slim (glibc).
    return f"tailwindcss-linux-{arch}"


def binary_path() -> Path:
    return BIN_DIR / ("tailwindcss.exe" if platform.system() == "Windows" else "tailwindcss")


def _fetch(url: str) -> bytes:
    """The file; a fault of the network or of the server is tried again a few times."""
    for pause in (*PAUSES, None):
        try:
            with urllib.request.urlopen(url, timeout=120) as resp:  # noqa: S310 - fixed https address
                return bytes(resp.read())
        except (OSError, http.client.HTTPException) as e:
            wrong_address = isinstance(e, urllib.error.HTTPError) and e.code < 500 and e.code != 429
            if pause is None or wrong_address:
                raise
            print(f"Download failed ({e}), trying again in {pause} s")
            time.sleep(pause)
    raise AssertionError("unreachable")


def download() -> Path:
    target = binary_path()
    url = f"https://github.com/tailwindlabs/tailwindcss/releases/download/{VERSION}/{_asset_name()}"
    BIN_DIR.mkdir(exist_ok=True)
    print(f"Downloading {url}")
    data = _fetch(url)  # whole first: a broken download leaves no broken program behind
    target.write_bytes(data)
    target.chmod(target.stat().st_mode | stat.S_IEXEC)
    return target


def run(*extra: str) -> int:
    exe = binary_path()
    if not exe.exists():
        exe = download()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(exe), "-i", str(INPUT), "-o", str(OUTPUT), *extra]
    return subprocess.call(cmd, cwd=ROOT)  # noqa: S603 - local trusted binary


def main(argv: list[str]) -> int:
    action = argv[1] if len(argv) > 1 else "build"
    if action == "download":
        download()
        return 0
    if action == "build":
        return run("--minify")
    if action == "watch":
        return run("--watch")
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
