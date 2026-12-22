"""Release metadata shared by the UI, API and archives."""

import tomllib
from pathlib import Path

with (Path(__file__).resolve().parents[2] / "pyproject.toml").open("rb") as project:
    APP_VERSION: str = tomllib.load(project)["project"]["version"]
