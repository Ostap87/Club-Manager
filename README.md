# Garda Club Manager

Internal athlete database for combat sports clubs (MMA, grappling, BJJ Gi / No-Gi).
FastAPI + SQLAlchemy + SQLite, server-rendered Jinja2 + HTMX + Alpine.js + Tailwind.

> Status: **Milestone 1** — skeleton, config, module registry, auth, RBAC, audit log,
> admin CLI, base layout and theme. Full documentation (architecture diagram, module
> tutorial, deployment to PC / Synology / VPS, backup & restore) arrives in Milestone 5.

## Quick start (no Docker)

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                                   # install dependencies
python scripts/tailwind.py build          # build CSS (downloads the standalone Tailwind CLI)
uv run python -m app.cli db upgrade       # create / migrate data/garda.db
uv run python -m app.cli create-admin     # first super-admin; on first run also asks for the club name
GARDA_ENV=dev uv run uvicorn app.main:create_app --factory --reload
```

Open http://127.0.0.1:8000. API docs: `/api/docs` (after login). JSON API: `/api/v1`.

## Development

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
python scripts/tailwind.py watch
```

## Layout

```
app/core/        framework: config, db, auth, rbac, audit, events, i18n, module registry, admin
app/modules/     pluggable feature modules (each: models, service, router, templates, locale, migrations)
locale/          core UI strings (Ukrainian); modules ship their own locale/ folders
migrations/      Alembic (core branch; modules add their own version dirs)
static/          CSS source/build, JS, vendored htmx/Alpine/Swagger, fonts
data/            ALL runtime state (DB, uploads, backups) — the only thing to back up / move
```
