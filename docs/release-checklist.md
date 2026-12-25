# Release checklist (real hardware)

Run before tagging a release. Every check needs the repository owner's hardware
(Windows PC with Docker Desktop, Synology DS925+, a test Telegram bot, a real mailbox, a
Google account). Record the result, the date, the image tag / commit and who ran it. Do not
paste tokens, passwords or personal data into this file.

Legend: **pass** · **fail** (link the issue / fix) · **not run** (say why).

## Summary

| # | Check | Result | Date | Version (image tag / commit) | Ran by |
|---|-------|--------|------|------------------------------|--------|
| 1 | PC, Docker: clean start, admin, demo data, photo, backup | pass (athlete photo: see notes) | 2026-12-12 | local build of `feature/exchange-2fa` 2f14fb4 (`scm-d3:new`) | Claude Code (owner's PC) |
| 2 | PC, Docker ⇄ non-Docker backup restore, files open | pass (scans not checked) | 2026-12-12 | local build of `feature/exchange-2fa` 2f14fb4 (`scm-d3:new`) | Claude Code (owner's PC) |
| 3 | Synology DS925+ from scratch with [synology.md](synology.md) | not run (postponed by the owner) | — | — | — |
| 4 | Real Telegram and e-mail delivery | e-mail: pass; Telegram: partly | 2026-12-13 | `main` 5c39086 (mail), c02547e (Telegram) | Claude Code (owner's PCs) |
| 5 | Upgrade from the previous image with data | pass after the `core_0003` fix | 2026-12-12 | local builds: `main` 99dc55c (`scm-d3:old`) → 2f14fb4 (`scm-d3:new`) | Claude Code (owner's PC) |

**State on 2026-12-12 (branch `feature/exchange-2fa`, 2f14fb4):** checks 1, 2 and 5 were
run on the owner's Windows PC with Docker Desktop 4.102.0 (engine 29.x, WSL2), using images
**built locally** from the branch and from `main` 99dc55c (not the CI-published images).
Check 5 first found a data-loss bug in `core_0003` (fixed before the Docker runs, see
check 5).

**State at v1.0.0 (2026-12-13):** check 3 has not been run (the owner postponed the
DS925+). Check 4: mail and e-mail notifications passed against a real Gmail mailbox;
Telegram was checked partly against a real bot (see check 4). Also on 2026-12-13 the
Google Drive copy was tested against a real Google account
([cloud.md](cloud.md)).

**State at v1.1.0 (2026-12-17):** the hardware checks 1–5 were not re-run for this
release. Before tagging, an upgrade without Docker was checked on a copy: data made by
`v1.0.0` (`db upgrade`, `create-admin`, `seed-demo`) was upgraded by `db upgrade` of the
release tree, and sign-in and the athletes were intact.

**State at v1.5.0 (2026-12-25):** the hardware checks 1–5 were not re-run for this
release. The upgrade from `v1.4.1` passed the rehearsal below with synthetic data. Not
checked: live mail, Telegram and Google Drive, the owner's GEEKOM, a Synology, real phones
and their cameras, a screen reader, `linux/arm64`.

**State at v1.3.0 (2026-12-23):** the hardware checks 1–5 were not re-run for this
release. The upgrade from `v1.2.1` and both images (arm64 emulated) passed the rehearsal
below with synthetic data. Not checked: live mail, Telegram and Google Drive, the owner's
GEEKOM, a Synology, real phones and their cameras, a screen reader, a PostgreSQL server.

**State at v1.2.1 (2026-12-22):** Copilot verified the 1.2.0 upgrade and clean restore
with synthetic records, a photo, thumbnail and PDF. Local Docker images (amd64 and
emulated arm64) passed offline startup and restart checks. A fake SMTP endpoint
accepted one message and no repeats across two restarts. Live GEEKOM mail, Telegram
and Drive checks and the Synology installation were not run for this release.

**State at v1.2.0 (2026-12-21):** the hardware checks 1–5 were not re-run for this
release; the live checks on the owner's GEEKOM (club mail, Telegram, Google Drive, QR
attendance on a real phone) follow the release. Before tagging, all migrations,
`create-club`, `create-admin` and `seed-demo` were run against PostgreSQL 16 and 300 pages
were crawled with no errors.

The compose file defaults to `:latest`, which the image workflow publishes for the version
tag (`v*`) with the highest number: a fix of an older line (`v1.3.1` after `v1.4.0`) gets
`1.3.1` and `1.3` only (`scripts/release_tags.py`). To test `main` between releases set
`SCM_IMAGE=ghcr.io/ostap87/club-manager:edge`. A tag is published only after the full suite
has passed on the same files (job `tested` of the workflow "Docker image"). If that job
fails, look at the run of CI for the tag first, then use "Re-run failed jobs".

---

## Many people at once

```powershell
python scripts/load_test.py
```

Makes a temporary club of about 1000 invented athletes, starts the server as the image does
(`--workers 3` tries more processes) and prints how long the door, a coach and the families
wait when they come at the same moment. About a minute on a free computer, several on a busy
one; the numbers of a busy one say little, so the load is printed with them. No errors and
three lines `ok` are expected; "standstill" is the longest time in which the program did not
even answer `/healthz`.

---

## Upgrade rehearsal

Needs no owner's hardware and no real data; run it before every tag, on the commit to be
tagged. It takes a few minutes, depending on what else the computer is doing.

```powershell
python scripts/upgrade_rehearsal.py --old-ref v1.3.0 --work ..\rehearsal --report ..\rehearsal.md
```

`python` is the one of the project's environment (`uv run python ...`). Both versions run
with these installed packages; the image has its own.

`scripts/upgrade_rehearsal.py` checks out the released version next to this checkout
(`git worktree`, remove it afterwards with `git worktree remove <folder>`) and lets that
version make the data: at least one row in every table, photos, documents, a letter that
was sent, one still in the queue, and a backup. On copies of it the script then checks:

| Part | What must hold |
|------|----------------|
| Upgrade | every migration applied; every old row, value and file (SHA-256) unchanged |
| Downgrade | the old rows, tables, columns, indexes, references, conditions, triggers and views, nothing else |
| Downgrade after use | the same rows with data in the new tables first; the old version starts and shows its pages |
| Restore | the backup of the old version in the new one; in the old one over upgraded data |
| Run | health, sign-in, one page of each kind, a photo and two scans; again after a kill |
| Letters | every scheduled job three times: the queued letter once, no letter twice |

SQLite's `integrity_check` and `foreign_key_check` run on every result. The versions run
without the `SCM_*` and proxy settings of the computer, with connections to other hosts
refused; an existing folder with anything in it is refused as `--work`.

**A migration that changes old values on purpose** fails the first part. Look at it, then
name what is intended: `--allow-change table.column`, `--allow-new-rows table` (each may be
repeated; the report gives the number of values changed and of those gone). They are for
the way up only. What a downgrade cannot bring back fails its own parts until it is named
with `--allow-downgrade-loss table.column` (or `table` for rows it adds).

From 1.3.0 to 1.4.x name `--allow-change user_profile.preferred_channel`: `profiles_0002`
moves the one chosen way of contact into the ordered list `contact_ways`, and the downgrade
brings it back.

From 1.4.1 to 1.5.0 name `--allow-change athlete.sort_name`, `--allow-change
athlete.search_text` (`athletes_0011` fills the forms for sorting and search anew) and
`--allow-change shop_item.sizes` (`shop_0003` makes a row of every size). The part
"downgrade after use" still names one group of discounts: the script gives its only group a
percent, and `membership_0007` takes the discounts of families away on the way down, because
the old version would read them as something else. Groups joined by hand stay.

The report also names the old columns that had no value in any row (a loss there would go
unnoticed), the old parts of tables the upgrade made different, new links that lead
nowhere and old pages nothing links to any more. These are notes, not failures: read them.

**Going back.** The application has no downgrade command. The documented way back is the
backup made before the upgrade, restored by the old version (part "Restore"). The script
runs the `downgrade` of each new migration itself, to prove that they work (an Alembic
merge revision is refused: two branches with the same number are renumbered instead).

**The image**, with the data the first script left in `--work` (built locally, never
pushed; containers get no network):

```powershell
python scripts/docker_rehearsal.py --work ..\rehearsal --platform linux/amd64
python scripts/docker_rehearsal.py --work ..\rehearsal --platform linux/arm64
```

Migrations, Docker's own health check, two restarts, all jobs, the application's own
sending after each start, and the letters. On a PC
`linux/arm64` runs emulated and takes several times longer. `--image` tests an image that
is already there. Remove the images afterwards: `docker image rm scm-rehearsal:amd64
scm-rehearsal:arm64`.

Result / notes: **2026-12-23,** `v1.2.1` → b8a5146f, the code of 1.3.0; after it only this
file and `STATE.md` changed (Claude Code, owner's PC): pass, 126 s. 1366 rows in 110 tables
and 37 files, twelve new migrations. The note "no longer linked: `/athletes/*/consent-doc`"
is no loss: the link is in the profile as before, and the script opens one page of each kind.
Images built from the same commit, `linux/amd64` and `linux/arm64` (emulated): pass; healthy
without a network after 13 s and 167 s, the same after two restarts, no letter sent twice.
To test the script itself, an earlier state of it upgraded the commit
`0106ffe8` (17.12) over ten real migrations: tables and files came back exactly, and it named
the columns those migrations rewrite on purpose (`audit_log.changes`, `invitation.preset`,
the parents' confirmation moved to its own table).

---

## 1. PC, Docker

Clean folder, Windows PowerShell, Docker Desktop running.

- [ ] `mkdir scm; cd scm`; copy `docker-compose.yml` and `.env.example` → `.env`;
      `mkdir data`. In `.env`: `SCM_ENV=prod`, `SCM_COOKIE_SECURE=false` (plain HTTP on
      localhost), `SCM_IMAGE` (see the risk above).
- [ ] `docker compose up -d`; within ~1 min `docker compose ps` shows the app **healthy**.
- [ ] `docker compose exec app python -m app.cli create-admin` → club, admin.
- [ ] `http://localhost:8000` → login works.
- [ ] `docker compose exec app python -m app.cli seed-demo --count 40` → 40 athletes listed.
- [ ] Upload a photo to an athlete; it shows on the profile and in the list.
- [ ] Settings → Система → "Резервні копії" → **"Створити копію зараз"**; the zip appears in `data\backups`.
- [ ] Turn on 2FA for the admin, sign out, sign in with the app code.
- [ ] Exchange: export two athletes with a passphrase, download the `.gce`.

Result / notes: **pass, 2026-12-12.** `docker compose up -d` → healthy after 10 s, 17
migrations in the log; `create-admin` and `seed-demo --count 40` via `exec`; login over
HTTP; 40 athletes; photo uploaded and served (200); "Create backup now" (web form) → zip in
`data\backups` on the host; 2FA on, new login with the app code; `.gce` with 2 athletes
and a passphrase exported. The photo was the admin's **profile** photo (same upload and
storage path); a photo on an athlete card was not uploaded separately.

## 2. PC, Docker → non-Docker and back

- [ ] Take the zip from check 1. In a source checkout:
      `uv sync`, `$env:SCM_DATA_DIR="data-uv"`, `uv run python -m app.cli backup restore <zip> --yes`,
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

Result / notes: **pass with Docker, 2026-12-12** (scans not checked: the demo data has none).
- Docker → `uv`: backup of the check-1 container restored into a new data folder,
  `uvicorn ... --port 8001`: without the container's `.secret_key` the app code is rejected
  (400) and a recovery code works; 40 athletes, the photo opens. `.secret_key` copied →
  the app code works. The `.gce` from check 1: preview `duplicate / update` for both.
- `uv` → Docker: backup of the `uv` run copied to `data\backups`, `exec ... backup restore
  --yes`, `restart app` → healthy; the recovery code already used in the `uv` run is
  rejected (proves the data came from there); the app code works; 40 athletes, photo 200.

Earlier non-Docker run (same day). Two data folders, both on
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

- [ ] Follow [synology.md](synology.md) steps 0-6 from an empty `/volume1/docker/scm`;
      write down every place where DSM differs from the guide and fix the guide.
- [ ] Container **healthy**, `create-admin`, login from another PC in the LAN.
- [ ] Hyper Backup task created and run once.
- [ ] HTTPS through the DSM reverse proxy (step 7); login works with
      `SCM_COOKIE_SECURE` unset.
- [ ] Update to a newer image (step 8); data intact.

Result / notes: _not run_

## 4. Real Telegram and e-mail

Test bot from @BotFather and a test group; the token only in the local `.env`
(`SCM_NOTIFY_TELEGRAM_BOT_TOKEN`, `SCM_NOTIFY_TELEGRAM_BOT_USERNAME`), never
committed. SMTP: a Gmail app password or ukr.net (`SCM_NOTIFY_SMTP_*`), `SCM_NOTIFY_DRY_RUN=false`.

- [ ] `/me/notifications` → link Telegram → the bot receives `/start CODE` and the account
      shows as linked.
- [ ] Settings → Notifications → add the group → **send test message** arrives.
- [ ] A reminder rule (e.g. birthdays, 0 days ahead) delivers to the group at the set time
      (or run `python -m app.cli jobs run notifications.daily_scan` and
      `... jobs run notifications.dispatch`).
- [ ] Test e-mail to a real mailbox arrives, sender and Ukrainian text are correct.

Result / notes: **e-mail pass, Telegram partly, 2026-12-13.**
- E-mail (Gmail SMTP, STARTTLS): the test message and a custom reminder arrived once
  each, sender and Ukrainian text correct. The mail client was tested against the same
  mailbox ([mail.md](mail.md#tested-against-a-real-gmail-mailbox-2026-12-13)).
- Telegram (real test bot, channel and group): incoming private message, reply from the
  application (delivered once), `/chatid`, send / edit / pin / delete and invite links in
  the channel and the group, token not in the database and masked in the log.
- Not run with a real bot: linking by `/start CODE`, a reminder rule delivered to the
  group, attachments, broadcasts, the group commands, failure cases
  ([telegram.md](telegram.md#tested-against-a-real-bot-2026-12-13)).

## 5. Upgrade path

- [ ] Start the previous image (`edge` at `b1e2340`, or the previous version tag) with
      demo data, a photo and a backup.
- [ ] Switch `SCM_IMAGE` to the new image, `docker compose up -d`.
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
- **Docker run (after the fix): pass.** Compose folder on `scm-d3:old` (`main` 99dc55c):
  healthy, admin, `seed-demo --count 40`, photo, backup. `SCM_IMAGE` switched to
  `scm-d3:new`, `up -d` → healthy; log: `Running upgrade -> exchange_0001` and
  `core_0002 -> core_0003`; `user_club` intact; login, 40 athletes, photo 200, backups list
  intact.
- Docker rollback: `stop`, `SCM_IMAGE` back to the old image, `docker compose run --rm app
  python -m app.cli backup restore <pre-upgrade zip> --yes` (arguments skip the
  entrypoint's `db upgrade`, which the old code could not do on a newer database), `up -d`
  → healthy; login, 40 athletes, photo: pass.
