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
  carefully as the backups. Other secrets in the database are sealed with keys derived from
  it too, so with a new key they are entered once more: the passwords of the mailboxes
  ([mail.md](mail.md)), the password of the club's own outgoing mail server
  ([notifications.md](notifications.md)) and the sign-in to Google Drive. The encrypted
  copies in the cloud need the
  [key of the cloud copies](cloud.md#encryption-and-the-key), saved beforehand.
- `.backup-keys.json`: the keys of [encrypted backups](#encrypted-backups).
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

- The scheduler runs inside the web process. If the app is not running at that hour (PC
  switched off or asleep, container stopped), the backup is made a few minutes after it
  starts, unless more than 20 hours have passed (then the next night's is near) or a
  backup newer than 6 hours exists.
- When a backup fails, or there has been none for 48 hours, the super-administrator is
  told in the application and by the channels he has set up.
- The scheduler is not started when `SCM_ENV=test` or when the database is not SQLite.
- With several uvicorn workers each worker schedules the job. A lock file
  (`data/backups/.lock`) prevents overlapping runs, and a run is skipped if a backup
  newer than 6 hours already exists, so you get one backup per day.
- Whoever holds the lock freshens it every 30 seconds. One not freshened for 5 minutes was
  left behind (the power went, the process was ended) and is taken over; until then a
  backup or a restore answers "already running". The nightly backup that meets a lock does
  not count as made: it is looked at again every 10 minutes.
- **A damaged database.** Every backup checks its copy of the database
  (`PRAGMA integrity_check`) before the archive is written. If the check fails, no backup
  is made and **no older one is deleted**, so the last good copies stay, however many nights
  pass. The page, the dashboard and "Потребує уваги" say "Базу даних пошкоджено"
  (`database_damaged` in `status.json`), and `backup create` ends with an error, which also
  stops `update.cmd` before it changes anything. Then: check the disk and
  [restore](#restore-step-by-step) the newest backup that `backup check` calls whole. A
  restore works over a damaged database, too: it is moved to `data/restore-previous-*`.
- Retention applies to every backup, manual ones included. Only files named
  `scm-backup-YYYYMMDD-HHMMSS.zip` or `.scmenc` are ever deleted. The newest ones by
  name are kept, and always the backup that was just made, whatever its name says.
- The result of the last attempt is written to `data/backups/status.json`
  (time, ok or error, file, size, duration, a short error text). The Backups page and
  the dashboard widget read this file: green = ok, amber = last success older than
  48 hours, red = error or no backup yet. "ok" is written only after the new file was
  found in its place.
- **A wrong clock.** A backup is named by the computer's clock (UTC). If the clock is
  behind (an empty battery, no network yet), the new backup is dated before older ones.
  It is kept all the same, in `data/backups/` and in the second place, one more than
  the retention count, and the page, the dashboard and "Потребує уваги" turn amber with
  "Перевірте годинник" until a backup is made with the right time (`clock_suspect` in
  `status.json`; `backup create` prints a warning). Set the date and time of the
  computer and make a backup. The same warning appears when the clock is right now and
  an older backup is dated in the future, made while the clock was ahead: it ends when
  that date has passed, or when that file is moved out of `data/backups/`.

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

## Encrypted backups

Off by default: without it nothing changes, and plain zips, old and new, stay readable
always. *Settings → Резервні копії → "Шифрування копій"* (`/admin/backups/encryption`,
super-admin) turns it on:

1. The page makes a random key and shows it as the **recovery key**: 14 groups of 4 letters
   and digits, with a checksum. Save it **outside the server** (paper, a password manager).
2. Type its last group back. Only then does encryption begin; until then backups are plain.

From then on each new backup is `scm-backup-YYYYMMDD-HHMMSS.scmenc`: the same zip, written
straight into an AES-256-GCM file (`app/core/sealed.py`). The second copy and the cloud
receive that file as it is. Older plain zips are not rewritten; the retention replaces them.

- **What it protects:** a backup file that left the server (a download, a USB disk, a
  network share). **What it does not:** the live database, `uploads/` and the key lie on the
  server unencrypted, in `data/`. For a stolen server use disk encryption
  ([deployment.md](deployment.md)). While a backup is made, a snapshot of the database lies
  in `data/.backup-tmp-*` beside the live one; what a crash leaves there is removed at the
  next start or backup.
- **The key on the server** is in `data/.backup-keys.json` (readable by the app's user), next
  to `.secret_key`. Copying the whole `data/` directory copies it too, with the backups it
  opens: keep such copies encrypted by other means.
- **Changing the key** keeps the old one on the server; older backups open with it. Each key
  has a number (`3F2A-91BC`), shown by the page, `backup list` and the errors. Do not throw
  an old key away while a backup made with it exists anywhere.
  The page shows any key again that stored backups still need, by its number.
- **If the server has lost the key** (moved, a damaged key file), backups are still made but
  plain, and the page and "Потребує уваги" say so. Type the recovery key on the page. When
  the key is on the server and only not in use (encryption was turned off, then an older
  backup was restored), the page offers to go on with it.
- **If the key file cannot be read for a moment** (held by another program, no rights), the
  backup is tried again shortly and then fails with an error: it never turns plain silently.
- **A damaged encrypted file** is named so by the page, `backup list`, `check` and `decrypt`.
- **PostgreSQL** has no built-in backups, so there is nothing to encrypt here: the page says
  so. Encrypt the output of `pg_dump` by other means.
- **A lost recovery key and a lost server** mean that the encrypted backups cannot be
  opened by anybody.

Commands (the key is asked and not shown, or read from a text file; it is never an
argument, which would stay in the shell's history):

```bash
python -m app.cli backup check   FILE [--key-file PATH]            # whole? does the key fit?
python -m app.cli backup restore FILE --yes [--key-file PATH]
python -m app.cli backup decrypt FILE [--out ZIP] [--key-file PATH] # a plain zip again
```

`check` may run while the server makes a backup. `decrypt` writes `NAME.plain.zip` into the
current folder (or to `--out`) and refuses the folder of the backups: a plain file there
would be copied on with the others. In Docker name a mounted folder, for example
`--out /data/plain.zip`, and delete the file afterwards.

A new computer needs only the file, the recovery key and the program of this version or a
newer one. After the restore the server keeps the key and goes on encrypting with it.
Delete the key file afterwards.

## Manual backup

- **Web:** Settings → Система → "Резервні копії" → "Створити копію зараз". The same page lists all
  backups with a download link.
- **API:** `POST /api/v1/admin/backups` (super-admin session + CSRF header);
  `GET /api/v1/admin/backups` returns the status and the list;
  `GET /api/v1/admin/backups/<file>/download` downloads a file.
- **CLI:**

  ```bash
  uv run --frozen python -m app.cli backup create
  uv run --frozen python -m app.cli backup list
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
   file name only). For an encrypted one (`.scmenc`) have its recovery key at hand.
2. **Stop the server.** The database must not be in use.
   - No Docker: stop uvicorn (Ctrl+C or your service manager).
   - Docker: `docker compose stop app`.

   The command checks it: when the program is still running, or another tool has the
   database open, it answers "The database is in use ... Stop the program first" and
   changes nothing. It asks SQLite for the database file for itself alone, which works
   the same on Windows, on Linux and between containers that share the data folder.
3. **Restore.**

   ```bash
   # No Docker
   uv run --frozen python -m app.cli backup restore data/backups/scm-backup-20261212-030000.zip --yes

   # Docker (one-off container with the same volume; the server stays stopped)
   docker compose run --rm app python -m app.cli backup restore scm-backup-20261212-030000.zip --yes
   ```

   Without `--yes` the command refuses and reminds you to stop the server. Before
   touching anything it checks the zip: `manifest.json` present, supported format,
   made by this version of the program or an older one, archive CRC,
   `PRAGMA integrity_check` on the database, no unsafe paths. If any check fails,
   nothing is changed and no `restore-previous-*` folder is left.
4. **Migrate and start.** A backup from an older version is brought up to date by the
   normal migration step.
   - No Docker: `uv run --frozen python -m app.cli db upgrade`, then start uvicorn.
   - Docker: `docker compose up -d` (the container runs `db upgrade` on start).
5. **Check** that you can sign in and that athletes and photos are there. When you are
   sure, delete `data/restore-previous-*` (it contains personal data too).

To undo a restore, stop the server, move the files from `restore-previous-<timestamp>/`
back into `data/` and start again.

Restoring a backup made by a **newer** app version into an older one is not supported
and is refused: `backup restore` and `backup check` compare the database revisions of
the backup (in `manifest.json` and in the database itself) with the migrations of the
installed program and answer "This backup was made by version X ... Update the program
first". Update the app, then restore. A backup of an **older** version is restored as
before and brought up to date by `db upgrade`.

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

1. Let the program check it. This works for plain and encrypted backups (for an
   encrypted one the server's key is used, or the recovery key is asked), changes
   nothing and may run while the server is working:

   ```bash
   uv run --frozen python -m app.cli backup check scm-backup-20261212-030000.zip
   # Docker:
   docker compose exec app python -m app.cli backup check scm-backup-20261212-030000.zip
   ```

   It reads the whole archive (every file's checksum), runs `PRAGMA integrity_check`
   on the database inside, makes sure the backup is not of a newer version than the
   program, and prints when and by which version it was made. `FILE` is a name from
   `backup list` or a path, for example to a copy on the second disk.
2. By hand, where the program is not installed: take a recent zip to a scratch
   location (another PC or a temporary folder). An encrypted backup has to be turned
   into a zip first, with `backup decrypt` on a computer that has the program.
3. Open it as a zip: `manifest.json`, `scm.db` and `uploads/` must be present.
4. Check the database:

   ```bash
   sqlite3 scm.db "PRAGMA integrity_check;"   # prints: ok
   ```

5. Best: do a full test restore into a throw-away install
   (`SCM_DATA_DIR=/tmp/scm-test`), run `db upgrade`, start it on another port and
   look at a few athlete profiles. Delete the test copy afterwards.

## PostgreSQL (later)

The built-in backup supports SQLite only. With `SCM_DATABASE_URL` pointing to
PostgreSQL, `backup create` fails with a clear message and the scheduler is not
started; the check of the database above does not apply either. Use the database's own tools instead, for example:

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
   backups it already has and, from then on, after every new backup, that backup and
   any other local one that is missing there: a night when the disk was away is made
   up for by the next copy that succeeds.
   It keeps as many copies there as locally (`SCM_BACKUP_RETENTION_COUNT`) and does not
   touch other files in the folder. Copying runs in the background (in line for
   `python -m app.cli backup create`), after the backup is finished, so a slow share
   never delays or fails a backup.
3. The page shows the folder, the number of copies and the time of the last one. If the
   folder is not there (the disk is unplugged, the share is not mounted), the backup
   itself still succeeds and the page reports the failed copy; the folder is never made
   again in another place by itself. "Скопіювати зараз" brings the folder up to date;
   saving the path again creates the folder anew.
4. "Потребує уваги" has an item for a failed copy, and another one when no failure is
   on record and still the newest local backup is not in the second place while what
   is there is more than a day older (or nothing is there). The second item is looked
   up each time the page is opened and goes away by itself once the copies are there.

Notes:

- The copies are the same files as in `data/backups/`: they contain personal data and are
  encrypted only when [encryption](#encrypted-backups) is on. Choose a place only trusted
  people can read. The Google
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
