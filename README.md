# Garda Club Manager

Self-hosted athlete database for combat sports clubs (MMA, grappling, BJJ Gi / No-Gi,
pankration). FastAPI + SQLAlchemy + SQLite, server-rendered Jinja2 + HTMX + Alpine.js +
Tailwind. Runs fully offline on a PC, a Synology NAS (Docker) or a VPS; all state lives
in one `data/` directory. UI in Ukrainian (all strings go through i18n catalogs).

> **Status: work in progress (Milestone 2 of 5).** The repository contains no real
> personal data; the demo generator creates fake athletes only. Full documentation
> (architecture diagram, module tutorial, deployment to PC / Synology / VPS, backup &
> restore) arrives in Milestone 5.

## Features

Done:

- **Core:** modular monolith with pluggable modules and per-club / per-role module
  toggles, multi-club tenancy, session auth (Argon2, CSRF, login rate limiting),
  admin CLI (no default credentials), append-only audit log, domain event bus,
  versioned JSON API (`/api/v1`) with OpenAPI docs, light and dark themes.
- **Permissions:** admin-controlled matrix per coach and resource with four levels:
  none / read / propose / write. "Propose" creates a change request with a before/after
  diff for admin approval. Only admins can delete (soft delete, restore, purge).
- **Athletes:** one-page profile with a large photo (drag-and-drop upload, square
  crop, EXIF stripped, thumbnails), disciplines including BJJ Gi / No-Gi, weight
  history with a chart, emergency contact required for minors, guardian consent,
  card and table views, fast search, filters, sorting, pagination.
- **Report builder:** filter athletes by any field, choose the columns, preview the
  table, save templates and download CSV (Excel-friendly, formula-injection safe).

Planned: member clubs and personal documents (in progress), belts / stripes / sport
ranks / federations, competition results and tournaments, attendance, memberships and
payments, medical certificates and insurance, backups, data exchange between clubs,
Telegram / email reminders.

## Quick start (no Docker)

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                                   # install dependencies
python scripts/tailwind.py build          # build CSS (downloads the standalone Tailwind CLI)
uv run python -m app.cli db upgrade       # create / migrate data/garda.db
uv run python -m app.cli create-admin     # first super-admin; on first run also asks for the club name
uv run python -m app.cli seed-demo        # optional: fake demo athletes
GARDA_ENV=dev uv run uvicorn app.main:create_app --factory --reload
```

Open http://127.0.0.1:8000. API docs: `/api/docs` (after login). JSON API: `/api/v1`.

## Deployment

Runs on a PC (with or without Docker), a Synology NAS (Container Manager) or a cloud VPS
behind Caddy with HTTPS. Multi-arch images (amd64, arm64) are published to
`ghcr.io/ostap87/club-manager`. See [docs/deployment.md](docs/deployment.md).

```bash
cp .env.example .env && mkdir data
docker compose up -d
docker compose exec app python -m app.cli create-admin
```

## Backups

Daily automatic backup of `data/` (SQLite snapshot + uploads) into `data/backups/`,
manual backups from Administration -> Backups or `python -m app.cli backup create`,
and restore with `python -m app.cli backup restore <zip> --yes`. See
[docs/backup-restore.md](docs/backup-restore.md).

## Attendance

`/attendance` marks a training session in a few clicks: pick the club, date and
discipline, tick athletes (large checkboxes, "all present" / "clear", keyboard: arrows,
Space, E for excused) and save; opening the same club / date / discipline re-opens the
session. History with filters is at `/attendance/sessions`. The athlete profile shows the
last three months (count, %, per-month bars); reports get "visits in 30 days", "last
visit" and a "no visits for N days" filter. Coaches with *propose* mark today directly,
while edits of past sessions go to the admin as change requests. API:
`/api/v1/attendance`.

## Memberships

Plans (price, months or number of sessions) are managed in Administration -> Plans.
`/membership` lists current memberships by tab (active, expiring within 7 days, expired,
debtors) with club and plan filters, a payment dialog and "renew", which pre-fills the
next period. Debt = price − sum of payments (cash, card, transfer, other; no payment
gateway). Payments have their own permission (`membership.payment`). Reports get status,
valid-until and debt columns and a debtors / expired filter. API: `/api/v1/membership`.

## Medical certificates

`/medical` shows certificates by tab (expiring within 30 days, expired, missing, all)
with a club filter. Scans are uploaded by drag and drop: images are re-encoded without
metadata, PDFs are kept, and files are served only to users who may read the athlete.
Coaches with *propose* send new certificates for approval; a rejected proposal's scan is
deleted. Reports get status and valid-until columns and a status filter. API:
`/api/v1/medical`.

The membership and medical modules provide `jobs.daily_check(session)`, which publishes
`MembershipExpiring` / `MedicalCertExpiring` once per item; it is not yet attached to a
scheduler.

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

## License

Copyright (c) 2026 Oleksandr Ostapchuk. All rights reserved. The source is published
for viewing only; see [LICENSE](LICENSE). Bundled third-party components keep their
own licenses.
