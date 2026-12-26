# Cloud copies (Google Drive) and storage space

Two modules work together:

- **`storage_monitor`**: free disk space of `data/`, what uses it, warnings. It works
  without any cloud.
- **`cloud`**: extra copies of stored files (scans, photos) and backups in Google Drive.

The **local copy always stays the source of truth.** The cloud keeps an additional copy.
SCM never deletes or replaces a local file because it is in the cloud.

## Storage space

*Settings → Резервні копії та дані → Місце на диску* (`/admin/storage`, the super-administrator only: the disk and the
backups are the whole installation's) shows:

- the disk that holds `data/`: total, used, free and the free percentage;
- what uses the space: the database (with `-wal`/`-shm`), uploaded files, backups and
  everything else under `data/`;
- the club's files by area (athlete photos, consents, medical, insurance, user photos,
  receipts of expenses),
  largest first;
- the connected cloud's quota.

API: `GET /api/v1/storage` (the super-administrator).

### Thresholds

| Setting                    | Default | Effect                                                     |
|----------------------------|---------|------------------------------------------------------------|
| `SCM_STORAGE_WARN_PERCENT` | `15`    | Below this share of free disk space the admins get warned.  |
| `SCM_STORAGE_MIN_FREE_MB`  | `1024`  | Below this, **new uploads are refused** (0 turns it off).   |

When free space is low:

- **Banner.** Admins see a warning banner on every page. It is cached for about
  5 minutes, so there is no disk scan per request.
- **Dashboard widget.** The "Місце на диску" widget turns amber or red.
- **Notification.** The super-administrator is told once when space becomes low, once more
  if it becomes critical, and once when it is well again: in the application, and by
  Telegram or e-mail if he chose those (the job `attention.tell`, see "Notices about the
  program's own failures" in [architecture.md](architecture.md)). It needs the
  notifications module.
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
   - **First use of the console:** a welcome dialog asks for the country and to accept
     "Google Cloud Platform Terms of Service" ("Agree and continue"). A banner offers a
     free trial ("Start free", $300 credit): **ignore it**. Nothing here needs billing.
2. **Create a project.** Use the project picker at the top → "New project" → name it, for
   example, `Sport Club Manager` → "Create". (The page also says how many projects the
   account may still create.)
3. **Enable the Drive API.** Go to "APIs & Services" → "Library", search "Google Drive
   API", open it (the page is titled "Product details") and click "Enable".
4. **Set up the consent screen.** "APIs & Services" → "OAuth consent screen" opens
   **"Google Auth Platform"** → "Overview": "Google Auth Platform not configured yet" →
   "Get started". A four-step wizard follows:
   1. *App Information:* app name `Sport Club Manager`, user support e-mail.
   2. *Audience:* **External**.
   3. *Contact Information:* the developer contact e-mail.
   4. *Finish:* tick "I agree to the Google API Services: User Data Policy" → "Continue"
      → "Create".

   Scopes: none are needed; the app requests `drive.file` itself.
5. **Publishing status.** Under "Audience", "Publishing status", click "Publish app" and
   confirm, if Google lets you.
   - **Important:** while the status is **"Testing"**, Google issues refresh tokens that
     **expire after 7 days**. The cloud tab would then ask to reconnect every week.
   - `drive.file` is not a sensitive or restricted scope, so publishing does not require
     Google's app verification.
   - **Seen on 2026-12-13:** "Publish app" stayed disabled with "To publish your app, you
     must complete your configuration on the Branding page", although the required
     Branding fields were filled. Google probably expects the optional app home page and
     privacy policy links as well; this was not confirmed. If you cannot publish, leave
     the status "Testing" and add the Google account that will connect SCM under
     "Audience" → "Test users" → "Add users" → "Save" (up to 100 users). It works, but
     you will have to reconnect every 7 days until the app is published.
   - An unverified app may show "Google hasn't verified this app" on the consent page.
     Click "Advanced" → "Go to … (unsafe)". This is your own app. (In the test of
     2026-12-13 the owner allowed access; the exact wording of this page was not
     recorded.)
6. **Create the OAuth client.** "Google Auth Platform" → "Clients" → "Create OAuth client ID"
   (or "APIs & Services" → "Credentials" → "Create credentials" → "OAuth client ID").
   Choose application type **"TVs and Limited Input devices"**, change the default name
   ("TV client 1") to e.g. `SCM device` and click "Create". Leave "Use this client for an
   AI-powered agent" unticked. Google notes that new settings can take from 5 minutes to
   a few hours; in practice the client worked at once.
7. **Copy the client ID and the client secret** into the server environment (`.env` or
   the container environment), then restart. The "Download JSON" file holds both values:
   delete it from the Downloads folder once they are copied.

   ```env
   SCM_CLOUD_GOOGLE_CLIENT_ID=1234567890-abc.apps.googleusercontent.com
   SCM_CLOUD_GOOGLE_CLIENT_SECRET=GOCSPX-...
   ```

   Both values are server configuration, never stored in the database or shown in the UI.

Even in production, Google can still invalidate a refresh token. This happens when:

- it is unused for six months;
- the user removes the app in the Google account: <https://myaccount.google.com/connections>
  (Ukrainian UI: "Зв'язані додатки"; the old address `/permissions` redirects there) →
  the app → remove all its connections. Google
  then refuses the current access token at once (HTTP 401) and the refresh token with
  `invalid_grant`;
- the user changes the password (for some account types).

The cloud tab then shows "Потрібно підключити знову" and keeps the queue. Press
"Підключити знову": a new code appears, and after the approval the queued files upload
into the same Drive folders.

## Connecting (club admin)

1. *Settings → Резервні копії та дані → Копії в хмарі → Підключити Google Диск.*
2. The page shows a link (`https://www.google.com/device`) and a code like `ABC-DEF-GHIJ`.
   Open the link on any device (a phone is fine), enter the code, sign in with the club's
   Google account and allow access. Google ends with "Пристрій під'єднано" ("Device
   connected").
3. The page refreshes by itself when Google confirms (within a few seconds). The tab then
   shows the account e-mail, the Drive quota and the per-area table. While a code waits,
   a second "Підключити" is refused ("Підключення вже триває…").

While the user has not approved yet, Google answers the polling with HTTP **428**
`{"error": "authorization_pending"}`; this is expected.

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
| `expenses`  | receipts of the club's expenses                   | **yes** (sensitive)  |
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

The Google Drive dashboard widget is available to administrators with the `admin.options`
right when their club has a cloud account. A successful file sync means a run that
uploaded, restored or remotely deleted at least one file without any failed file
operations. Idle ticks, checking quota and retryable failures do not advance the time.
On upgrade, `cloud_0002` clears the old scheduler timestamp, which did not prove a
transfer. The widget shows no sync time until the first successful file operation.
The widget flags outstanding errors without exposing account identifiers or error codes.

- **Badges.** Next to each stored file (medical certificates, insurance scans, receipts,
  athlete consent documents) a small badge shows "У черзі", "Надсилається", "У хмарі" (with a
  lock when encrypted) or "Помилка хмари". Users who may upload also get a cloud button.
- **The `cloud.sync` job (every 3 minutes).** It uploads queued files, 50 per run. A
  temporary failure (no Internet, Google 5xx, 429 rate limit) is retried after 1, 5, 30,
  120 and 720 minutes, respecting `Retry-After`. After `SCM_CLOUD_MAX_ATTEMPTS` (default
  8) attempts the file is marked "error". "Повторити" in the tab repeats what failed: an
  upload is uploaded again, a deletion of a copy is deleted again. A file that is no longer
  on the disk is never uploaded, and a copy is deleted only when the file was deleted on
  purpose, is not on the disk and mirrored deletions are still on; otherwise the copy stays.
  An error of a file deleted on purpose, or of a backup, that is neither on the disk nor in
  Drive is closed by the button. A file nobody deleted that is lost in both places stays.
  The table of all the states is at the top of `app/modules/cloud/service.py`.
- **Drive is full.** The file gets the error "На Google Диску закінчилося місце", and the
  storage warnings appear.
- **Revoked access.** The account switches to "Потрібно підключити знову"; the queue is
  kept.
- **The `cloud.verify` job (daily at 04:31).** It checks that every uploaded copy still
  exists in Drive. A copy removed from Drive is uploaded again. It also queues files of
  "automatic" areas that have no copy yet, for example files stored while the cloud was
  disconnected.
- **Without a cloud or Internet.** The app works exactly the same; the queue simply waits.

### Deletions

When a file is removed in the app for good (purge, or a replaced scan), the cloud copy is
**kept** by default. With "Видаляти копію в хмарі…" switched on, the copy is moved to the
Drive trash, where Google keeps it for 30 days. If the file is on the disk again by then,
the copy stays; it also stays when mirrored deletions are switched off meanwhile. Soft-deleted records keep their files and
their copies.

## Who can do what

| Action                                               | Who                                       |
|------------------------------------------------------|-------------------------------------------|
| Connect / disconnect, area settings, bulk upload, retry, restore | club admins                   |
| Backup upload settings                               | the super-admin only (a backup holds every club's data) |
| See, save and confirm the key of the encrypted copies | the super-admin only                    |
| See cloud badges                                     | admins; coaches with `cloud` = read or write |
| Press "upload to cloud" for one file                 | admins; coaches with `cloud` = write, only for files they may read |

- **Coaches start at `none`.** Granting `write` in the permission matrix is how an admin
  "enables manual uploads for coaches".
- **Access is checked through the owning record.** A coach's request for a key of an
  athlete they cannot see returns 404, exactly like the file itself.
- **Audit.** These actions are audited by area and count only, never with file names,
  tokens or personal data:
  - connecting and disconnecting;
  - showing the key and confirming that it was saved;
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
- **Save the key once** after connecting. The super-administrator opens *Копії в хмарі →
  Ключ хмарних копій* (`/admin/cloud/key`), presses "Показати ключ" (the password or a code
  is asked again), saves the 14 groups in a password manager or on paper, away from the
  server and from the same Drive, and types the last group back. API:
  `GET /api/v1/cloud/key`, `POST /api/v1/cloud/key/show`, `POST /api/v1/cloud/key/confirm`.
  The key is only in the answer to that POST; the change log says that it was shown or
  confirmed, not what it is.
- **What is remembered** is the id of the confirmed key (the beginning of its SHA-256), in
  the settings of the installation's first club. Another key (a new `.secret_key` or
  `SCM_CLOUD_ENCRYPTION_KEY`) asks again.
- **"Потребує уваги"** has a row for the super-administrator until the key is confirmed,
  while plain backups go to a connected cloud, or encrypted copies made with this key are in
  it. There is no row while backups go to the cloud sealed with the owner's
  [recovery key](backup-restore.md#encrypted-backups): each holds the database and all
  uploaded files, so a new computer needs only that recovery key. Files of the sections and older
  backups in the cloud still open with the cloud key alone, so do not throw a saved one away;
  the page shows how many such copies there are.
- **The same key on the command line**, as one line of 43 characters:

  ```powershell
  uv run --frozen python -m app.modules.cloud key-export
  ```

  (Docker: `docker compose exec app python -m app.modules.cloud key-export`.)
- **On a new installation** set the saved key as `SCM_CLOUD_ENCRYPTION_KEY` in `.env` (either
  form; case, spaces and dashes of the groups do not matter) and restart. It
  takes precedence over the derived key, also for new copies: leave it there. The key protects only the cloud copies:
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
     `.secret_key`), or set `SCM_CLOUD_ENCRYPTION_KEY` to the saved key, and set the
     same `SCM_CLOUD_GOOGLE_CLIENT_*`. With only `SCM_CLOUD_ENCRYPTION_KEY` (a new app
     secret), the encrypted copies are readable, but the Google tokens inside the restored
     database are not: you connect the cloud once more in step 3.
  2. Restore the latest backup:
     - **Local copy (preferred).** If you still have the zip, run `python -m app.cli
       backup restore <zip> --yes`.
     - **Only in the cloud.** If the backup exists only in Drive, start the app, go
       through the [first-run wizard](deployment.md#first-run-the-setup-wizard)
       (`/setup`; the club and manager it creates are replaced by the restore below),
       connect Google Drive (same Google account, same
       OAuth client) and run:

       ```powershell
       uv run --frozen python -m app.modules.cloud fetch-backup
       uv run --frozen python -m app.cli backup restore scm-backup-YYYYMMDD-HHMMSS.zip --yes
       ```

       A fresh installation has no list of uploaded copies, so `fetch-backup` looks in
       the Drive folder `Sport Club Manager/backups` and takes the newest
       `scm-backup-*.zip.enc` (or the one named with `--name`). Tested on a real Drive
       on 2026-12-13: a new installation connected with the same OAuth client **can**
       list and download the files the earlier installation created (`drive.file` covers
       files created by the same OAuth client).
     - **Downloaded by hand.** You can also download the `.zip.enc` file from the Drive
       web site and decrypt it:

       ```powershell
       uv run --frozen python -m app.modules.cloud decrypt scm-backup-YYYYMMDD-HHMMSS.zip.enc
       ```

       It needs the same key (step 1) and refuses to overwrite an existing file. The
       same command decrypts any other `.enc` copy.
     The restored database brings back the cloud account and the list of copies.
  3. Start the server and open *Settings → Резервні копії та дані → Копії в хмарі*. If it shows "Потрібно підключити
     знову" (always the case with a new app secret: "Збережений дозвіл Google не вдається
     прочитати…"), press "Підключити знову" and approve the code with the same Google
     account. Then stop the server and download every uploaded file that is missing
     locally:

     ```powershell
     uv run --frozen python -m app.modules.cloud restore-missing
     ```

     If it says that a cloud account must be connected again, do step 3 first.
  4. Start the server and check *Settings → Резервні копії та дані → Копії в хмарі* for errors.

## Backups in the cloud

The super-admin chooses on the cloud tab:

| Option         | Effect                                                      |
|----------------|-------------------------------------------------------------|
| Не надсилати   | backups stay local only (default)                           |
| Лише останню   | only the newest backup is kept in Drive                      |
| Усі            | the newest *N* backups are kept in Drive                     |

With [encryption of the local backups](backup-restore.md#encrypted-backups) turned on, the
encrypted file (`….scmenc`) goes to Drive as it is, without a second layer: the recovery key
of the backups opens it, not `SCM_CLOUD_ENCRYPTION_KEY`. `fetch-backup` brings back both
kinds. On a new installation, which has no checksum on record, it compares the size of a
`….scmenc` with the one in Drive and checks the file when the server has its key; otherwise
it asks to run `python -m app.cli backup check`. `decrypt` of this module is for `….enc` only.

After each backup (scheduled, "Create backup now" or `backup create`), the zip is queued.
The next `cloud.sync` run encrypts it and uploads it in 8 MiB chunks (resumable upload).
Older copies beyond the retention are moved to the Drive trash by the **next**
`cloud.sync` run (retention runs before the uploads of a run). Before that the job looks in
Drive for the copies it keeps (the ten newest every time, older ones when the daily check has
not seen them for 36 hours, at most 50 questions per run). If one is missing or Drive does
not answer, no backup is deleted in that run. When Drive refuses to answer about a copy, or
has not answered for a day, the cloud tab and "Потребує уваги" say so until it does.

A backup whose name has a later date than its upload was made while the clock of the server
was wrong. It counts as made when it was uploaded, or when the wrong date was noticed. It
takes no place among the copies to keep, and is deleted once enough newer backups are there.

Backups made with `python -m app.cli backup create` are queued too; the running server
uploads them at its next `cloud.sync` run.

## Jobs and commands

| Job / command                                   | What it does                                    |
|-------------------------------------------------|-------------------------------------------------|
| `cloud.sync` (every 3 min)                      | upload, retry, restore, mirror deletions, quota |
| `cloud.verify` (daily 04:31)                    | re-upload copies missing in Drive               |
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

## Tested against a real Google Drive (2026-12-13)

A throwaway installation with demo data was tested against a free Google test account
(OAuth consent screen in "Testing", one test user). What was seen:

- **Device flow:** codes look like `ABC-DEF-GHIJ`; polling before the approval gets HTTP
  428 `authorization_pending`; after the approval the tab showed the e-mail and the quota
  by itself.
- **Uploads:** a 62 KB encrypted scan (multipart) arrived as
  `Sport Club Manager/<club>/medical/<id>.jpg.enc`, starts with `SCMC1`, and the CLI
  `decrypt` gives back the same SHA-256. Plain photos arrived as viewable `<id>.jpg`
  files, with no names of people.
- **Resumable upload:** 25.6 MB backups went up in 8 MiB chunks. Each chunk got
  `308 Resume Incomplete` with `Range: bytes=0-<last byte>`, the last one `200`, about
  5 s per chunk. Retention moved the oldest copy to the Drive trash on the next sync.
- **Verify and restore:** a copy moved to the Drive trash was uploaded again after
  `cloud.verify` + `cloud.sync`; a scan deleted from the disk came back with the same
  SHA-256.
- **Offline:** with Google unreachable, new scans stayed "У черзі" (first "Очікує
  надсилання" until the next sync picked them up) and uploaded after the network was back.
- **Revoked access, reconnect, disaster recovery, disconnect:** as described above; the
  existing Drive folders were reused (no second `Sport Club Manager` folder).
- **Quota:** the cloud tab showed "106 МБ з 15,0 ГБ"; Google One showed "0,1 ГБ із
  15 ГБ" for the same account.
- **Secrets:** the client ID and secret, the tokens, the encryption key and the app secret
  key appeared neither in the server log (DEBUG level) nor in the database nor in the
  audit log; stored tokens start with `c1:`.
