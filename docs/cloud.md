# Cloud copies (Google Drive) and storage space

Two modules work together:

- **`storage_monitor`**: free disk space of `data/`, what uses it, warnings. It works
  without any cloud.
- **`cloud`**: extra copies of stored files (scans, photos) and backups in Google Drive.

The **local copy always stays the source of truth.** The cloud keeps an additional copy.
SCM never deletes or replaces a local file because it is in the cloud.

## Storage space

*Administration → Сховище* (`/admin/storage`, admins only) shows:

- the disk that holds `data/`: total, used, free and the free percentage;
- what uses the space: the database (with `-wal`/`-shm`), uploaded files, backups and
  everything else under `data/`;
- the club's files by area (athlete photos, consents, medical, insurance, user photos),
  largest first;
- the connected cloud's quota.

API: `GET /api/v1/storage` (admins).

### Thresholds

| Setting                    | Default | Effect                                                     |
|----------------------------|---------|------------------------------------------------------------|
| `SCM_STORAGE_WARN_PERCENT` | `15`    | Below this share of free disk space the admins get warned.  |
| `SCM_STORAGE_MIN_FREE_MB`  | `1024`  | Below this, **new uploads are refused** (0 turns it off).   |

When free space is low:

- **Banner.** Admins see a warning banner on every page. It is cached for about
  5 minutes, so there is no disk scan per request.
- **Dashboard widget.** The "Місце на диску" widget turns amber or red.
- **Notification.** The `storage_monitor.check` job (daily at 07:10) sends a "Мало місця"
  notification to the club admins through their notification channels: in-app, and
  Telegram or e-mail if they chose those. It is sent at most once per admin, channel and
  day. It needs the notifications module.
- **Hard minimum.** Below `SCM_STORAGE_MIN_FREE_MB`, every upload (photos, scans,
  documents) is refused centrally in the storage layer. The user sees "На диску
  закінчується місце: файл не збережено…". Everything else keeps working.
- **Backups.** A backup needs roughly as much free space as the data. While the banner
  shows "critical", free space before pressing "Create backup now".
- **Cloud quota.** The same warnings appear when the connected Google Drive has less than
  5% free.

**How to free space:**

- lower `SCM_BACKUP_RETENTION_COUNT` (old backups are deleted after the next backup);
- move old backup zips to another disk;
- move `data/` to a larger disk (see [deployment.md](deployment.md#moving-to-another-host)).

## Google Drive: one-time setup (server administrator)

SCM connects with the **OAuth 2.0 device flow**: the admin types a short code on
`google.com/device`. This works on a PC, a NAS on the LAN and a VPS without a public
callback URL. The app asks for one scope only: `https://www.googleapis.com/auth/drive.file`.
With it, the app sees **only the files it created itself**, never the rest of the Drive.

Each installation uses **its own** Google Cloud OAuth client. It is free.

1. Open <https://console.cloud.google.com/> and sign in with the Google account that will
   own the project (the club account is fine).
2. **Create a project.** Use the project picker at the top → "New project" → name it, for
   example, `Sport Club Manager` → "Create".
3. **Enable the Drive API.** Go to "APIs & Services" → "Library", search "Google Drive
   API", open it and click "Enable".
4. **Set up the consent screen.** Go to "APIs & Services" → "OAuth consent screen" (in the
   new console: "Google Auth Platform" → "Branding" / "Audience").
   - User type **External**.
   - App name `Sport Club Manager`, your support e-mail, and the developer contact e-mail.
   - Scopes: none are needed here; the app requests `drive.file` itself.
5. **Set the publishing status to "In production".** Under "Audience", "Publishing
   status", click "Publish app" and confirm.
   - **Important:** while the status is **"Testing"**, Google issues refresh tokens that
     **expire after 7 days**. The cloud tab would then ask to reconnect every week.
   - `drive.file` is not a sensitive or restricted scope, so publishing does not require
     Google's app verification.
   - An unverified app may show "Google hasn't verified this app" on the consent page.
     Click "Advanced" → "Go to … (unsafe)". This is your own app.
   - These rules were checked against Google's documentation in December 2026; Google
     changes the console from time to time.
6. **Create the OAuth client.** Go to "APIs & Services" → "Credentials" → "Create
   credentials" → "OAuth client ID", choose application type **"TVs and Limited Input
   devices"**, name it and click "Create".
7. **Copy the client ID and the client secret** into the server environment (`.env` or
   the container environment), then restart:

   ```env
   SCM_CLOUD_GOOGLE_CLIENT_ID=1234567890-abc.apps.googleusercontent.com
   SCM_CLOUD_GOOGLE_CLIENT_SECRET=GOCSPX-...
   ```

   Both values are server configuration, never stored in the database or shown in the UI.

Even in production, Google can still invalidate a refresh token. This happens when:

- it is unused for six months;
- the user revokes access at <https://myaccount.google.com/permissions>;
- the user changes the password (for some account types).

The cloud tab then shows "Потрібно підключити знову".

## Connecting (club admin)

1. *Administration → Хмара → Підключити Google Диск.*
2. The page shows a link (`https://www.google.com/device`) and a code like `ABCD-EFGH`.
   Open the link on any device (a phone is fine), enter the code, sign in with the club's
   Google account and allow access.
3. The page refreshes by itself when Google confirms (within a few seconds). The tab then
   shows the account e-mail, the Drive quota and the per-area table.

The web request only records "connecting". A background thread asks Google for the code
and waits for the approval; the `cloud.sync` job finishes it if the server restarted in
between. **Disconnect** deletes the tokens locally at once and revokes them at Google in
the background. Files already in the Drive stay there.

## What is uploaded

For each area choose a mode:

| Mode           | Meaning                                                            |
|----------------|--------------------------------------------------------------------|
| Вимкнено (off) | nothing is uploaded (default for every area)                       |
| Вручну         | a cloud button next to each file; "Надіслати наявні" queues all     |
| Автоматично    | every new file of the area is queued as soon as it is stored        |

Areas and default encryption:

| Area        | Contents                                         | Encrypted by default |
|-------------|--------------------------------------------------|----------------------|
| `medical`   | medical certificate scans                        | **yes** (sensitive)  |
| `insurance` | insurance policy scans                           | **yes** (sensitive)  |
| `consents`  | signed consents and documents of an athlete      | **yes** (sensitive)  |
| `athletes`  | athlete photos                                   | no                   |
| `profiles`  | user photos                                      | no                   |
| (backups)   | backup zips                                      | **always**           |

Any area SCM does not know yet (added by a future module) counts as sensitive.

- **Turning off encryption.** For a sensitive area, the admin must tick the warning "I
  understand…" first. The change is audited.
- **File names in Drive.** Files are named by their opaque id (`01J….jpg`, or `….jpg.enc`
  when encrypted). They never carry names of people.
- **Folder layout.** Files go to `Sport Club Manager/<club name>/<area>/`; backups go to
  `Sport Club Manager/backups/`.

### Status and retries

- **Badges.** Next to each stored file (medical certificates, insurance scans, athlete
  consent documents) a small badge shows "У черзі", "Надсилається", "У хмарі" (with a
  lock when encrypted) or "Помилка хмари". Users who may upload also get a cloud button.
- **The `cloud.sync` job (every 3 minutes).** It uploads queued files, 50 per run. A
  temporary failure (no Internet, Google 5xx, 429 rate limit) is retried after 1, 5, 30,
  120 and 720 minutes, respecting `Retry-After`. After `SCM_CLOUD_MAX_ATTEMPTS` (default
  8) attempts the file is marked "error". "Повторити" in the tab re-queues it.
- **Drive is full.** The file gets the error "На Google Диску закінчилося місце", and the
  storage warnings appear.
- **Revoked access.** The account switches to "Потрібно підключити знову"; the queue is
  kept.
- **The `cloud.verify` job (daily at 04:30).** It checks that every uploaded copy still
  exists in Drive. A copy removed from Drive is uploaded again. It also queues files of
  "automatic" areas that have no copy yet, for example files stored while the cloud was
  disconnected.
- **Without a cloud or Internet.** The app works exactly the same; the queue simply waits.

### Deletions

When a file is removed in the app for good (purge, or a replaced scan), the cloud copy is
**kept** by default. With "Видаляти копію в хмарі…" switched on, the copy is moved to the
Drive trash, where Google keeps it for 30 days. Soft-deleted records keep their files and
their copies.

## Who can do what

| Action                                               | Who                                       |
|------------------------------------------------------|-------------------------------------------|
| Connect / disconnect, area settings, bulk upload, retry, restore | club admins                   |
| Backup upload settings                               | the super-admin only (a backup holds every club's data) |
| See cloud badges                                     | admins; coaches with `cloud` = read or write |
| Press "upload to cloud" for one file                 | admins; coaches with `cloud` = write, only for files they may read |

- **Coaches start at `none`.** Granting `write` in the permission matrix is how an admin
  "enables manual uploads for coaches".
- **Access is checked through the owning record.** A coach's request for a key of an
  athlete they cannot see returns 404, exactly like the file itself.
- **Audit.** These actions are audited by area and count only, never with file names,
  tokens or personal data:
  - connecting and disconnecting;
  - settings changes;
  - manual and bulk uploads;
  - retry;
  - restore requests and restores.

## Encryption and the key

Sensitive files and backups are encrypted **before** they leave the server:

- **Cipher.** AES-256-GCM in 4 MiB chunks, with an authenticated header and chunk order.
  Tampering or a truncated copy is detected.
- **Restore check.** A restore also checks the SHA-256 of the original file.
- **The key.** It is derived with HKDF from the app secret key (`data/.secret_key` or
  `SCM_SECRET_KEY`).

**If the key is lost, the encrypted cloud copies are unreadable, and nobody can recover
them.**

- **The backup zip does not include `.secret_key`.** Losing the disk means losing the key
  unless you saved it.
- **Export the key once** after connecting, and store it in a password manager or on
  paper, away from the server:

  ```powershell
  uv run python -m app.modules.cloud key-export
  ```

  (Docker: `docker compose exec app python -m app.modules.cloud key-export`.)
- **On a new installation** set the exported value as `SCM_CLOUD_ENCRYPTION_KEY`. It
  takes precedence over the derived key. The exported key protects only the cloud copies:
  it does not reveal sessions or 2FA secrets.
- **Rotating the key.** If you set a new `SCM_CLOUD_ENCRYPTION_KEY` later, copies made
  with the old key show "Копію зашифровано іншим ключем" on restore.

**OAuth tokens** are stored in the database sealed with Fernet, using a key derived from
the app secret key (the same approach as 2FA secrets). They are never logged, never
returned by the API and never written to the audit log.

## Restoring

- **One missing file.** If a file disappeared from the disk, it is listed under "Файли,
  яких немає на диску" on the cloud tab. Press "Відновити з хмари". The next
  `cloud.sync` run then:
  1. downloads the copy;
  2. decrypts it;
  3. checks the SHA-256;
  4. writes the file through the normal storage layer.
- **Disaster recovery after a disk loss.**
  1. Install SCM on the new disk the usual way. Set `SCM_SECRET_KEY` (or copy the old
     `.secret_key`), or set `SCM_CLOUD_ENCRYPTION_KEY` to the exported key, and set the
     same `SCM_CLOUD_GOOGLE_CLIENT_*`.
  2. Restore the latest backup:
     - **Local copy (preferred).** If you still have the zip, run `python -m app.cli
       backup restore <zip> --yes`.
     - **Only in the cloud.** If the backup exists only in Drive, start the app, go
       through the first-run setup, connect Google Drive (same Google account, same
       OAuth client) and run:

       ```powershell
       uv run python -m app.modules.cloud fetch-backup
       uv run python -m app.cli backup restore scm-backup-YYYYMMDD-HHMMSS.zip --yes
       ```

       A fresh installation has no list of uploaded copies, so `fetch-backup` looks in
       the Drive folder `Sport Club Manager/backups` and takes the newest
       `scm-backup-*.zip.enc` (or the one named with `--name`). This path was tested
       with a simulated Drive only.
     - **Downloaded by hand.** You can also download the `.zip.enc` file from the Drive
       web site and decrypt it:

       ```powershell
       uv run python -m app.modules.cloud decrypt scm-backup-YYYYMMDD-HHMMSS.zip.enc
       ```

       It needs the same key (step 1) and refuses to overwrite an existing file. The
       same command decrypts any other `.enc` copy.
     The restored database brings back the cloud account and the list of copies.
  3. Download every uploaded file that is missing locally:

     ```powershell
     uv run python -m app.modules.cloud restore-missing
     ```

  4. Start the server and check *Administration → Хмара* for errors.

## Backups in the cloud

The super-admin chooses on the cloud tab:

| Option         | Effect                                                      |
|----------------|-------------------------------------------------------------|
| Не надсилати   | backups stay local only (default)                           |
| Лише останню   | only the newest backup is kept in Drive                      |
| Усі            | the newest *N* backups are kept in Drive                     |

After each backup (scheduled, "Create backup now" or `backup create`), the zip is queued.
The next `cloud.sync` run encrypts it and uploads it in 8 MiB chunks (resumable upload).
Older copies beyond the retention are moved to the Drive trash.

## Jobs and commands

| Job / command                                   | What it does                                    |
|-------------------------------------------------|-------------------------------------------------|
| `cloud.sync` (every 3 min)                      | upload, retry, restore, mirror deletions, quota |
| `cloud.verify` (daily 04:30)                    | re-upload copies missing in Drive               |
| `storage_monitor.check` (daily 07:10)           | "storage low" notification                      |
| `python -m app.cli jobs run cloud.sync`         | run a sync now                                  |
| `python -m app.modules.cloud key-export`        | print the cloud encryption key                  |
| `python -m app.modules.cloud fetch-backup`      | download the latest backup from Drive           |
| `python -m app.modules.cloud restore-missing`   | download files missing locally                  |
| `python -m app.modules.cloud decrypt FILE.enc`  | decrypt a copy downloaded from Drive by hand    |

An upload interrupted by a restart goes back to the queue on the next `cloud.sync` run.
A file that fails for an unexpected reason is marked with an error and can be retried
from the cloud tab; it does not stop the other files or the other clubs.

## Privacy notes

- Only areas an admin enabled are uploaded.
- Sensitive areas are encrypted by default.
- With encryption switched off, or for photos, Google can read the files. Consider this
  for photos of minors.
- The cloud account should belong to the club, not to a private person.
