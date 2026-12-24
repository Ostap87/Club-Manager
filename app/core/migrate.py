"""Alembic wiring. Core revisions live in ``migrations/versions``; each module ships its
own ``app/modules/<name>/migrations`` directory (an independent branch labelled with the
module name that depends on the core base). Always run through ``python -m app.cli db``
so module version locations are included."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.core.db import get_db
from app.core.modules.registry import registry

ROOT = Path(__file__).resolve().parents[2]


def _locations() -> list[str]:
    return [str(ROOT / "migrations" / "versions")] + [
        str(m.migrations_dir) for m in registry.all() if m.migrations_dir is not None
    ]


def _config(settings: Settings) -> Config:
    """For the modules that are loaded now."""
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("path_separator", "newline")
    cfg.set_main_option("version_locations", "\n".join(_locations()))
    cfg.set_main_option("sqlalchemy.url", settings.db_url)
    cfg.attributes["settings"] = settings
    return cfg


def alembic_config(settings: Settings) -> Config:
    registry.load(settings.modules)
    return _config(settings)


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


# ---- is the database at the version of the code? -------------------------------------


@lru_cache(maxsize=16)
def _all_applied(locations: tuple[str, ...], applied_heads: frozenset[str]) -> bool:
    """Whether every head of the code in ``locations`` is in a database whose version
    table holds ``applied_heads``. Reading the revision files takes a moment, so the
    answer is kept for the process: a server asks once, the tests ask for the same
    database again and again."""
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("path_separator", "newline")
    cfg.set_main_option("version_locations", "\n".join(locations))
    script = ScriptDirectory.from_config(cfg)
    known = {r.revision: r for r in script.walk_revisions()}
    # The applied heads with everything they come after or depend on. A revision the
    # code does not know is passed over: it belongs to a module that was taken out.
    applied: set[str] = set()
    waiting = [name for name in applied_heads if name in known]
    while waiting:
        revision = known[waiting.pop()]
        if revision.revision in applied:
            continue
        applied.add(revision.revision)
        for before in (revision.down_revision, revision.dependencies):
            names = [before] if isinstance(before, str) else list(before or ())
            for name in names:
                waiting += [r.revision for r in script.get_revisions(name)]
    return set(script.get_heads()) <= applied


def database_current(settings: Settings) -> bool:
    """True when the database has every migration of the installed code: the core's and
    each installed module's. False for a database behind the code (``db upgrade`` did not
    run or failed), for an empty one, and for one from a newer version than the code
    (its core revision is unknown here, so the core's own head is not found in it).

    Asked once, when the application starts (``app.main``), for the modules loaded then
    and through the engine the application uses."""
    try:
        with get_db().engine.connect() as conn:
            heads = frozenset(MigrationContext.configure(conn).get_current_heads())
    except SQLAlchemyError:
        return False
    return _all_applied(tuple(_locations()), heads)
