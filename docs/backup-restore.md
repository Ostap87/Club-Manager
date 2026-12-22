# Backup and restore

SCM keeps all of its state in one directory, `SCM_DATA_DIR` (`data/` by default,
`/data` in Docker). The built-in backup turns the important part of it into a single zip
file that can be restored on any installation: Docker or not, Windows, Linux, macOS,
amd64 or arm64.

## What is in a backup

`data/backups/scm-backup-YYYYMMDD-HHMMSS.zip` (time in UTC) contains:

| Entry           | Content                                                                    |
|-----------------|----------------------------------------------------------------------------|
| `scm.db`      | A consistent snapshot of the SQLite database, taken with the SQLite online backup API. Safe while the app is running and writing. |
| `uploads/...`   | The whole `uploads/` tree (photos, scans of documents).                    |
| `manifest.json` | Format version, app version, creation time (UTC), Alembic revisions of the database, number of uploaded files, database size. |

Not included, on purpose:

- `backups/` itself (no backups inside backups).
- `.secret_key`. It signs login/CSRF tokens and is the key from which the encryption key
  of two-factor (TOTP) secrets is derived. A restored instance with a different key works,
  users sign in again, but **two-factor authentication of every user who enabled it stops
  accepting app codes**: those users sign in with one of their recovery codes and set 2FA
  up again, or an admin resets it (page `/admin/2fa`, or
  `python -m app.cli reset-2fa --username <name>`). To avoid that, copy `data/.secret_key`
  (or keep the same `SCM_SECRET_KEY`) to the new installation yourself and store it as
  carefully as the backups.
- `restore-previous-*` folders (see below).

> A backup contains **all personal data** of the club, including documents. Store copies
> only on encrypted media you control (see "Encrypting data at rest" in
> [deployment.md](deployment.md)) and delete copies you no longer need.

## Schedule and retention

| Variable                       | Default | Meaning                                              |
|--------------------------------|---------|------------------------------------------------------|
| `SCM_BACKUP_ENABLED`         | `true`  | Run the daily backup inside the app.                 |
| `SCM_BACKUP_CRON_HOUR`       | `3`     | Hour of the day (0-23) in `SCM_TIMEZONE`.          |
| `SCM_BACKUP_RETENTION_COUNT` | `14`    | Keep this many newest zips; older ones are deleted.  |

- The scheduler runs inside the web process. The app must be running at that hour; if it
  is not (PC switched off, container stopped), that day's backup is skipped and the
  dashboard turns amber after 48 hours. Make a manual backup in that case.
- The scheduler is not started when `SCM_ENV=test` or when the database is not SQLite.
- With several uvicorn workers each worker schedules the job. A lock file
  (`data/backups/.lock`) prevents overlapping runs, and a run is skipped if a backup
  newer than 12 hours already exists, so you get one backup per day.
- Retention applies to every backup, manual ones included. Only files named
  `scm-backup-YYYYMMDD-HHMMSS.zip` are ever deleted.
- The result of the last attempt is written to `data/backups/status.json`
  (time, ok or error, file, size, duration, a short error text). The Backups page and
  the dashboard widget read this file: green = ok, amber = last success older than
  48 hours, red = error or no backup yet.

### Keep a copy somewhere else

`data/backups/` is on the same disk as the data. It protects against mistakes, not
against a lost disk, NAS or server. Keep the zips in a second place as well. The
application can do it itself (see [A second copy on another disk](#a-second-copy-on-another-disk)
below); Synology Hyper Backup, `rsync`/`restic` to another machine or an encrypted USB
disk work too. See [deployment.md](deployment.md).

## Who can see backups

The optional super-administrator dashboard widget shows the last successful local
archive's time, size and path relative to the data directory. Later failed attempts
preserve these details. A missing or size-mismatched archive, an old status without
enough information, or a failed secondary copy raises a warning. A size check is not
an integrity check; use the verification procedure below for that.

A backup contains the whole instance: every club and all personal documents. The
"Резервні копії" tab, the API, downloads and the dashboard widget are therefore available to the
**super-admin only** (the first administrator created with `create-admin`). Club admins
and coaches get 403 and do not see the tab. The CLI is available to whoever has shell
access to the host.

## Manual backup

- **Web:** Settings → Система → "Резервні копії" → "Створити копію зараз". The same page lists all
  backups with a download link.
- **API:** `POST /api/v1/admin/backups` (super-admin session + CSRF header);
  `GET /api/v1/admin/backups` returns the status and the list;
  `GET /api/v1/admin/backups/<file>/download` downloads a file.
- **CLI:**

  ```bash
  uv run python -m app.cli backup create
  uv run python -m app.cli backup list
  # Docker:
  docker compose exec app python -m app.cli backup create
  ```

Creating, restoring and downloading backups is recorded in the audit log
(action "backup").

## Restore, step by step

Restore replaces the live database and `uploads/` with the content of a backup. The
current data is **not deleted**: it is moved to `data/restore-previous-<timestamp>/`.

1. **Pick the backup.** `python -m app.cli backup list`, or copy a zip from elsewhere
   into the machine (any path works; a zip inside `data/backups/` can be given by its
   file name only).
2. **Stop the server.** The database must not be in use.
   - No Docker: stop uvicorn (Ctrl+C or your service manager).
   - Docker: `docker compose stop app`.
3. **Restore.**

   ```bash
   # No Docker
   uv run python -m app.cli backup restore data/backups/scm-backup-20261212-030000.zip --yes

   # Docker (one-off container with the same volume; the server stays stopped)
   docker compose run --rm app python -m app.cli backup restore scm-backup-20261212-030000.zip --yes
   ```

   Without `--yes` the command refuses and reminds you to stop the server. Before
   touching anything it checks the zip: `manifest.json` present, supported format,
   archive CRC, `PRAGMA integrity_check` on the database, no unsafe paths. If any check
   fails, nothing is changed.
4. **Migrate and start.** A backup from an older version is brought up to date by the
   normal migration step.
   - No Docker: `uv run python -m app.cli db upgrade`, then start uvicorn.
   - Docker: `docker compose up -d` (the container runs `db upgrade` on start).
5. **Check** that you can sign in and that athletes and photos are there. When you are
   sure, delete `data/restore-previous-*` (it contains personal data too).

To undo a restore, stop the server, move the files from `restore-previous-<timestamp>/`
back into `data/` and start again.

Restoring a backup made by a **newer** app version into an older one is not supported:
update the app first.

## Moving between Docker and non-Docker installs

The zip has no host paths in it, so it can be restored anywhere:

- Docker -> PC: download the zip from the Backups page (or copy it from `./data/backups/`),
  then follow the restore steps on the PC.
- PC -> Docker: copy the zip into `./data/backups/` next to `docker-compose.yml` (make
  sure the container user can read it: `PUID`/`PGID`), then follow the Docker steps.

Alternatively stop the app and copy the whole `data/` directory; see
[deployment.md](deployment.md#moving-to-another-host).

## Verifying a backup

A backup you have never restored is a hope, not a backup. Every few months:

1. Take a recent zip to a scratch location (another PC or a temporary folder).
2. Open it as a zip: `manifest.json`, `scm.db` and `uploads/` must be present.
3. Check the database:

   ```bash
   sqlite3 scm.db "PRAGMA integrity_check;"   # prints: ok
   ```

4. Best: do a full test restore into a throw-away install
   (`SCM_DATA_DIR=/tmp/scm-test`), run `db upgrade`, start it on another port and
   look at a few athlete profiles. Delete the test copy afterwards.

## PostgreSQL (later)

The built-in backup supports SQLite only. With `SCM_DATABASE_URL` pointing to
PostgreSQL, `backup create` fails with a clear message and the scheduler is not
started. Use the database's own tools instead, for example:

```bash
pg_dump --format=custom --file=scm-$(date +%Y%m%d).dump "$DATABASE_URL"
pg_restore --clean --if-exists --dbname="$DATABASE_URL" scm-20261212.dump
```

and back up `data/uploads/` separately.

## A second copy on another disk

A backup in `data/backups/` shares the disk with the data it protects. *Settings →
Сховище → "Де зберігаються дані"* (`/setup/storage`, installation owner) takes a second
place:

1. Enter the full path of an existing folder on the server: another disk (`D:\Backup`),
   a USB drive, a network share (`\\nas\club`, `/mnt/backup`) or a folder that Google
   Drive / OneDrive for desktop keeps in sync.
2. The application creates `<club> — Sport Club Manager/backups` in it, copies the
   backups it already has and, from then on, every new backup right after it is made.
   It keeps as many copies there as locally (`SCM_BACKUP_RETENTION_COUNT`) and does not
   touch other files in the folder. Copying runs in the background (in line for
   `python -m app.cli backup create`), after the backup is finished, so a slow share
   never delays or fails a backup.
3. The page shows the folder, the number of copies and the time of the last one. If the
   folder is not there (the disk is unplugged, the share is not mounted), the backup
   itself still succeeds and the page reports the failed copy; the folder is never made
   again in another place by itself. "Скопіювати зараз" brings the folder up to date;
   saving the path again creates the folder anew.

Notes:

- The copies are the same plain zips as in `data/backups/`: they contain personal data
  and are **not encrypted**. Choose a place only trusted people can read. The Google
  Drive copy made by the cloud module is encrypted (see [cloud.md](cloud.md)).
- In Docker the application sees only mounted volumes: mount the second disk into the
  container (for example `- /volume2/scm-copy:/copy`) and enter the path inside the
  container (`/copy`).
- Restore from a copy exactly like from a local backup:
  `python -m app.cli backup restore "<path to the zip>" --yes`.
- An empty field switches the second copy off; files already there stay.
- The folder keeps the name it was created with, also when the club is renamed.
- A place inside the data directory or the application's own folder is refused.
- The audit log records that the second copy was switched on, moved or off, not the
  path: the path is shown only to the installation's owner.
