# Release checklist (real hardware)

Run before tagging a release. Every check needs the repository owner's hardware
(Windows PC with Docker Desktop, Synology DS925+, a test Telegram bot, a real SMTP
account). Record the result, the date, the image tag / commit and who ran it. Do not
paste tokens, passwords or personal data into this file.

Legend: **pass** · **fail** (link the issue / fix) · **not run** (say why).

## Summary

| # | Check | Result | Date | Version (image tag / commit) | Ran by |
|---|-------|--------|------|------------------------------|--------|
| 1 | PC, Docker: clean start, admin, demo data, photo, backup | not run | — | — | — |
| 2 | PC, Docker ⇄ non-Docker backup restore, files open | partial: non-Docker part pass | 2026-12-12 | `feature/exchange-2fa` | Claude Code (dev PC, no Docker) |
| 3 | Synology DS925+ from scratch with [synology.md](synology.md) | not run | — | — | — |
| 4 | Real Telegram and e-mail delivery | not run | — | — | — |
| 5 | Upgrade from the previous image with data | partial: non-Docker pass after fix | 2026-12-12 | `main` 99dc55c → `feature/exchange-2fa` | Claude Code (dev PC, no Docker) |

**State on 2026-12-12 (branch `feature/exchange-2fa`):** checks 1, 3 and 4 have not been
run: they need the owner's Docker Desktop, the DS925+, a real bot and a real mailbox
(Docker is not installed on the development machine). The parts of checks 2 and 5 that do
not need Docker were run with `uv`-style processes on two separate data folders, see the
notes under each check. Check 5 found a data-loss bug in `core_0003` (fixed, see below);
the Docker variants of 2 and 5 must still be run.

Known risk to check first: the compose file defaults to `:latest`, which the image
workflow publishes only for version tags (`v*`). Before the first tag, set
`GARDA_IMAGE=ghcr.io/ostap87/club-manager:edge` (built from `main`).

---

## 1. PC, Docker

Clean folder, Windows PowerShell, Docker Desktop running.

- [ ] `mkdir garda; cd garda`; copy `docker-compose.yml` and `.env.example` → `.env`;
      `mkdir data`. In `.env`: `GARDA_ENV=prod`, `GARDA_COOKIE_SECURE=false` (plain HTTP on
      localhost), `GARDA_IMAGE` (see the risk above).
- [ ] `docker compose up -d`; within ~1 min `docker compose ps` shows the app **healthy**.
- [ ] `docker compose exec app python -m app.cli create-admin` → club, admin.
- [ ] `http://localhost:8000` → login works.
- [ ] `docker compose exec app python -m app.cli seed-demo --count 40` → 40 athletes listed.
- [ ] Upload a photo to an athlete; it shows on the profile and in the list.
- [ ] Administration → Backups → **Create backup now**; the zip appears in `data\backups`.
- [ ] Turn on 2FA for the admin, sign out, sign in with the app code.
- [ ] Exchange: export two athletes with a passphrase, download the `.gce`.

Result / notes: _not run_

## 2. PC, Docker → non-Docker and back

- [ ] Take the zip from check 1. In a source checkout:
      `uv sync`, `$env:GARDA_DATA_DIR="data-uv"`, `uv run python -m app.cli backup restore <zip> --yes`,
      `uv run uvicorn app.main:create_app --factory --port 8001`.
- [ ] Sign in; the uploaded photo and a medical / insurance scan open.
- [ ] 2FA: if `data\.secret_key` was **not** copied, the app code is rejected and a
      recovery code works (expected, see [backup-restore.md](backup-restore.md#what-is-in-a-backup)).
      Copy `.secret_key` and the app code works again.
- [ ] Make a backup in the `uv` run; restore it into the Docker install
      (`docker compose exec app python -m app.cli backup restore /data/backups/<zip> --yes`,
      then `docker compose restart app`); photos and documents open.
- [ ] Import the `.gce` from check 1 into the `uv` run: preview shows the athletes as
      duplicates; import works. (A restored backup keeps the source installation id, so
      the match is by the earlier link; a fresh installation would match by name + birth
      date.)

Result / notes: **non-Docker part pass, 2026-12-12.** Two data folders, both on
`feature/exchange-2fa` code (A = upgraded from `main`, B = empty), no Docker:
- A: 2FA on for the admin, `.gce` with 2 athletes and a passphrase exported, backup made.
- B: `backup restore <zip> --yes` → login with the password, then the **app code is
  rejected** (400) without A's `.secret_key`, a **recovery code works** (expected); the
  profile photo opens (200), 30 athletes listed.
- A's `.secret_key` copied into B → the app code works again.
- `.gce` into B: preview `duplicate / update` for both; commit with unchanged data →
  `skipped: 2, errors: 0` (nothing to change).
- Not run: the Docker install and restoring into it; a medical / insurance scan (the
  demo data has none).

## 3. Synology DS925+

- [ ] Follow [synology.md](synology.md) steps 0-6 from an empty `/volume1/docker/garda`;
      write down every place where DSM differs from the guide and fix the guide.
- [ ] Container **healthy**, `create-admin`, login from another PC in the LAN.
- [ ] Hyper Backup task created and run once.
- [ ] HTTPS through the DSM reverse proxy (step 7); login works with
      `GARDA_COOKIE_SECURE` unset.
- [ ] Update to a newer image (step 8); data intact.

Result / notes: _not run_

## 4. Real Telegram and e-mail

Test bot from @BotFather and a test group; the token only in the local `.env`
(`GARDA_NOTIFY_TELEGRAM_BOT_TOKEN`, `GARDA_NOTIFY_TELEGRAM_BOT_USERNAME`), never
committed. SMTP: a Gmail app password or ukr.net (`GARDA_NOTIFY_SMTP_*`), `GARDA_NOTIFY_DRY_RUN=false`.

- [ ] `/me/notifications` → link Telegram → the bot receives `/start CODE` and the account
      shows as linked.
- [ ] Administration → Notifications → add the group → **send test message** arrives.
- [ ] A reminder rule (e.g. birthdays, 0 days ahead) delivers to the group at the set time
      (or run `python -m app.cli jobs run notifications.daily_scan` and
      `... jobs run notifications.dispatch`).
- [ ] Test e-mail to a real mailbox arrives, sender and Ukrainian text are correct.

Only `app/modules/notifications/channels.py` may be changed for bugs found here; other
notification issues are reported to the lead.

Result / notes: _not run_

## 5. Upgrade path

- [ ] Start the previous image (`edge` at `b1e2340`, or the previous version tag) with
      demo data, a photo and a backup.
- [ ] Switch `GARDA_IMAGE` to the new image, `docker compose up -d`.
- [ ] Container log shows `Running upgrade ...` for the new revisions (`core_0003`,
      `exchange_0001`, ...), the container becomes healthy.
- [ ] Data intact: athletes, photos, results, backups list; existing sessions may need a
      new login.
- [ ] Rollback test (optional): previous image + restore of the backup made before the
      upgrade.

Result / notes: **non-Docker variant pass after a fix, 2026-12-12.** Data made on `main`
99dc55c (`db upgrade`, `create-admin`, `seed-demo --count 30`, profile photo, backup), then
`db upgrade` with this branch:
- **First run: FAIL, data loss.** `core_0003` rebuilt the `user` table in SQLite batch
  mode (to widen `totp_secret`); with foreign keys on, dropping the old table cascaded to
  every `ON DELETE CASCADE` child: `user_club` and `user_session` were emptied (also
  grants, profiles, coach assignments...), so nobody could sign in.
- **Fix:** on SQLite `core_0003` now only does a native `ADD COLUMN` (SQLite does not
  enforce `VARCHAR` length); PostgreSQL still alters the type. Regression test
  `tests/unit/test_twofactor_migration.py` (fails on the old migration, passes now).
- **Second run: pass.** Log shows `Running upgrade -> exchange_0001` and
  `core_0002 -> core_0003`; login works, 30 athletes, the photo opens, the backups list is
  intact.
- Rollback: `main` code + `backup restore` of the pre-upgrade zip → login, 30 athletes,
  photo: pass.
- Not run: the same with Docker images (`edge` → new tag).
