"""Alembic wiring. Core revisions live in ``migrations/versions``; each module ships its
own ``app/modules/<name>/migrations`` directory (an independent branch labelled with the
module name that depends on the core base). Always run through ``python -m app.cli db``
so module version locations are included."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

from app.core.config import Settings
from app.core.modules.registry import registry

ROOT = Path(__file__).resolve().parents[2]


def alembic_config(settings: Settings) -> Config:
    registry.load(settings.modules)
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    locations = [str(ROOT / "migrations" / "versions")] + [
        str(m.migrations_dir) for m in registry.all() if m.migrations_dir is not None
    ]
    cfg.set_main_option("path_separator", "newline")
    cfg.set_main_option("version_locations", "\n".join(locations))
    cfg.set_main_option("sqlalchemy.url", settings.db_url)
    cfg.attributes["settings"] = settings
    return cfg


def upgrade(settings: Settings, target: str = "heads") -> None:
    settings.ensure_dirs()
    command.upgrade(alembic_config(settings), target)


def revision(settings: Settings, message: str, *, module: str | None = None) -> None:
    mig: Path | None = None
    if module:
        registry.load(settings.modules)
        spec = registry.get(module)
        if spec is None:
            raise SystemExit(f"Unknown module {module}")
        # Must exist before the config is built so it lands in version_locations.
        mig = spec.package_dir / "migrations"
        mig.mkdir(exist_ok=True)
    cfg = alembic_config(settings)
    kwargs: dict[str, object] = {"message": message, "autogenerate": True, "head": "core@head"}
    if module and mig is not None:
        kwargs["version_path"] = str(mig)
        if any(mig.glob("*.py")):
            kwargs["head"] = f"{module}@head"
        else:
            kwargs.update(head="base", branch_label=module, depends_on="core_0001")
    command.revision(cfg, **kwargs)  # type: ignore[arg-type]
