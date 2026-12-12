# Changelog

All notable changes to Sport Club Manager. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

Planned for v1.0.0:

- Exchange packages between clubs and optional TOTP 2FA for administrators.
- Competition teams (roster, staff, travel legs, CSV and printable list).
- Verification on real hardware (Synology DS925+, Docker on a PC).

### Changed

- The application is now called **Sport Club Manager (SCM)**. Settings use the
  `SCM_` prefix, the database file is `data/scm.db`, backups are named
  `scm-backup-*.zip`, exchange packages `scm-exchange-*.gce`. Development
  installations from before the rename: rename the variables in `.env`, rename
  the old database file in `data/` to `scm.db`, and set up 2FA again.

### Added

- First-run setup at `/setup`: a fresh installation asks for a one-time setup
  code (server log / `data/setup-code`), the club name and the club manager.
- "Перші кроки" checklist on the dashboard for new clubs (coaches,
  disciplines, athletes), dismissible by an administrator.
- Crawl test that visits every page with demo data and fails on server errors
  or missing translation keys.
- Guard test that forbids inline `on*=` event handlers in templates (they are
  blocked by the Content Security Policy).

### Fixed

- The "Мій профіль" menu item was highlighted on "Медицина" and "Абонементи"
  pages (prefix match on `/me`).
- Weight-category filters and the federation external link did nothing because
  the Content Security Policy blocked their inline handlers.
- The backup status showed a bare "с" for duration when no backup existed.

## Milestones delivered so far

### M1 — Core and athletes

- Modular monolith with a module registry, per-club and per-role module toggles,
  internal event bus and versioned JSON API (`/api/v1`, OpenAPI docs).
- Multi-club data model: every business table has `club_id`; tenant-scoped
  repositories.
- Authentication: session cookies, Argon2 hashing, CSRF protection, login rate
  limiting, `create-admin` CLI, password change.
- RBAC with explicit permission strings and the coach permission matrix
  (none / read / propose / write); change requests with before/after diff and
  admin approval.
- Soft delete for everything, admin restore and purge; append-only audit log
  with field-level changes.
- Athletes: profile, photo upload with square crop, EXIF stripping and
  thumbnails, documents, contacts, filters, card and table views, CSV export.
- Ukrainian UI through JSON i18n catalogs; light and dark themes.

### Club sharing

- Coaches see only athletes of their assigned member clubs; a club can share
  selected athletes and selected fields with other clubs, read-only, with an
  expiry date.

### Deployment and backups (PR #1)

- Online SQLite backups (zip with database, uploads and manifest), retention,
  scheduled daily job, admin tab, CLI `backup create | list | restore`.
- `/healthz`, multi-arch Docker image (amd64 and arm64), docker-compose with an
  optional Caddy HTTPS profile, deployment docs for PC, Synology and VPS.

### M3 — Sport records and insurance (PR #2)

- Disciplines, rank scales, weight categories, federations; tournaments and
  results with medal statistics; insurance policies.

### M4 — Attendance, membership, medical (PR #3)

- Training sessions and attendance, membership plans and payments, medical
  certificates, daily expiry checks publishing domain events.

### M5 — Print, import, e2e, docs (PR #4)

- Printable athlete sheet, CSV import with preview, Playwright smoke tests,
  user documentation.

### Profiles and notifications (PRs #5 and #6)

- Coach profiles and assignment history, `/me` page.
- Core job scheduler (`jobs list`, `jobs run`).
- Notification rules, Telegram / e-mail / in-app channels with de-duplication
  and retries; unread-notification bell in the top bar; permission re-check
  at send time.
