# Deployment

SCM is one Python web process plus one data directory. Everything it stores (SQLite
database, uploaded photos and documents, backups, the generated secret key) lives in
`SCM_DATA_DIR`: `data/` next to the code, or `/data` inside the Docker image. To move
or back up an installation you only ever deal with that directory.

| Option                                                        | Good for                                  |
|---------------------------------------------------------------|-------------------------------------------|
| [PC without Docker](#pc-without-docker-uv)                    | trying it out, a single office PC         |
| [PC with Docker](#pc-with-docker)                             | a PC or home server that runs Docker      |
| [Synology DS925+](#synology-ds925-container-manager)          | the club NAS on the local network         |
| [Cloud VPS with Caddy](#cloud-vps-with-caddy-https)           | access from anywhere over HTTPS           |
| [Windows PC with Tailscale Funnel](#windows-pc-with-tailscale-funnel) | public HTTPS from a home PC, no VPS or domain |

All settings are environment variables with the `SCM_` prefix; `.env.example` lists
and explains every one of them. Copy it to `.env` and edit it.

Before upgrading, stop the old process and keep a separate copy of the entire data
directory, including the secret key. Keep externally configured keys separately.
Never run two versions against the same database. After startup, check `/healthz`
and the version at the bottom of the signed-in sidebar. Reload open tabs: CSS and
JavaScript URLs include the release number, so clearing browser storage is unnecessary.
The API metadata and new backup and export manifests use the same release number.
To roll back, stop the new process and restore the untouched directory and old image.

The program checks once, when it starts, that the database has every migration of the
installed code (the core's and each installed module's). If it has not (the migrations
did not run or stopped half way, or the database comes from a newer version), `/healthz`
answers `503` with `{"status": "error", "reason": "database_version"}`, every page says
«Програма оновлюється» and the API answers `503` `{"detail": "updating"}`; nothing runs in
the background. Run `python -m app.cli db upgrade` and start the program again. The Docker
image and the Windows scripts run the migrations first and do not start the server when
they fail, so this page is what you see only when the server was started some other way.

> **HTTPS and cookies.** With `SCM_ENV=prod` session cookies are marked `Secure`, so
> browsers only send them over HTTPS. If you serve plain HTTP on a trusted local network
> without a reverse proxy, set `SCM_COOKIE_SECURE=false`, otherwise sign-in will not
> work. Anything reachable from the internet must use HTTPS.

> **Phones.** The application can be put on a phone's home screen and opened full
> screen (README, "On a phone"). Android allows that only over HTTPS, and the "no
> connection" page and the interface kept on the device need HTTPS everywhere: use the
> [Caddy](#cloud-vps-with-caddy-https) or [Tailscale Funnel](#windows-pc-with-tailscale-funnel)
> setup. Over plain HTTP on the local network the site works in the phone's browser; an
> iPhone can add the icon, Android only a shortcut. `SCM_APP_NAME` sets the name under
> the icon; without it the icon carries the club's name, which `/manifest.webmanifest`
> therefore tells anybody who can open the sign-in page.

There are no default accounts. The club and its first administrator are created in the
browser by the [first-run wizard](#first-run-the-setup-wizard) (`/setup`), protected by
a one-time setup code; `create-admin` on the command line remains the scripted
alternative.

---

## First run: the setup wizard

While the installation has no users, the server prepares a one-time **setup code** and
every page opened in the browser redirects to `/setup`. The code stops a stranger who
merely reaches the port from claiming the installation.

**Where the code is.** When the server starts on an installation without users it
creates the code (three groups of four characters, `0-9` and `A-F`, e.g.
`7F3A-09C2-B1E4`) and:

- writes it to the file `setup-code` in the data directory (`data/setup-code`;
  `/data/setup-code` inside the container, i.e. `./data/setup-code` on the host);
- prints it once in the server log, in a line like
  `First run: open /setup in the browser and enter the setup code 7F3A-09C2-B1E4 (also in /data/setup-code)`.
  With Docker: `docker compose logs app | grep "setup code"`.

**If the code is lost.** Read the file `setup-code`: as long as it exists, the code stays
the same. A restart does *not* print it again: the log line appears only when a code is
created. For a new code delete the file, then open `/setup` again (or restart the
server): a new code is created, written to the file and printed in the log.

**The wizard, screen 1: «Перше налаштування»** (`/setup`). One form in three parts:

1. «Код налаштування»: the setup code. Upper or lower case does not matter.
2. «Клуб»: «Назва клубу», up to 200 characters; it can be changed later.
3. «Менеджер клубу»: «Ім'я та прізвище», «Логін» (Latin letters, digits, dot, hyphen or
   underscore, 3 to 64 characters), «Пароль» and «Повторіть пароль». The password must
   meet the password rules, shown as a checklist under the field: at least
   `SCM_PASSWORD_MIN_LENGTH` characters (default 12), an upper-case letter, a
   lower-case letter and a digit, at least five different characters, no spaces at
   the start or end, and not containing the login.

The button «Зареєструвати клуб» creates the club and the manager. The manager is an
administrator of the club and the installation's super-admin (only the super-admin
sees backups and the storage settings). The audit log records the setup. If something
is wrong, the page says «Перевірте позначені поля.», marks the fields and empties both
password fields; a wrong code is «Невірний код налаштування.». If a club already exists
(created with `python -m app.cli create-club`), the wizard renames it and adds the
manager to it instead of creating a second club.

After the registration the code file is deleted and `/setup` answers "page not found"
for good. The browser goes to the sign-in page with «Клуб зареєстровано. Увійдіть як
менеджер.». Sign in as the manager. The
two-step sign-in has to be set up within 14 days (at once with
`SCM_REQUIRE_2FA_FOR_ADMINS=true`).

**The wizard, screen 2: «Де зберігаються дані»** (`/setup/storage`, opened right after the
first sign-in). It shows the main storage (the data directory and its free space) and
offers a second copy of the backups on another disk:

- «Де створити папку з копіями»: the full path of an existing folder *as the server
  sees it* (`D:\Backup` on Windows, `/mnt/backup` on Linux). The application creates
  the folder «`<club name>` — Sport Club Manager» in it and puts a fresh copy there after
  every backup. A folder inside the data directory or inside the application is
  refused. In Docker the server sees only the container: mount the target folder into
  it first (see [PC with Docker](#pc-with-docker)).
- «Зберегти» saves the place and starts copying the existing backups; «Пропустити»
  leaves it for later. The page stays available to the super-admin: *Settings →
  Сховище* → «Де зберігаються дані», the link «Де зберігаються дані та друга копія» on
  the backups page, or the "Перші кроки" checklist on the home page.
- If the cloud module is on, a third card offers Google Drive ([cloud.md](cloud.md)).

**Command line instead of the wizard.** `python -m app.cli create-admin` asks for the
username, display name, e-mail and password (and, when there is no club yet, its name); the
first account it creates is the super-admin. With `--username`, `--display-name`,
`--club-name`, `--email` and `--password-stdin` it runs without questions. The e-mail is
where password reset links go, so it is required; `--no-email` skips it (tests and demos
only: such an account cannot recover its password). Once that account
exists the wizard is gone. The command does not delete `data/setup-code`: delete the
file yourself. It does not ask about the second copy either: open `/setup/storage`
after signing in.

**Existing data.** The wizard appears only while the database has no users. When you
move an installation (copy `data/` and start the server, see
[Moving to another host](#moving-to-another-host)) or restore a backup, there is no
wizard: sign in with the accounts you already have.

---

## PC without Docker (uv)

Requirements: Python 3.12 and [uv](https://docs.astral.sh/uv/). Works on Windows,
Linux and macOS. The SQLite that Python is built with must be 3.35 or newer (the
application says so and does not start otherwise); a Python 3.12 from python.org or
installed by uv brings a newer one, `python -c "import sqlite3;
print(sqlite3.sqlite_version)"` shows it.

```bash
git clone https://github.com/Ostap87/Club-Manager.git scm
cd scm
uv sync                                   # install dependencies
cp .env.example .env                      # Windows: copy .env.example .env
python scripts/tailwind.py build          # builds static/css/app.css (downloads the Tailwind CLI)
uv run python -m app.cli db upgrade       # creates data/scm.db
uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000 and go through the
[first-run wizard](#first-run-the-setup-wizard): the setup code is in the console where
uvicorn runs and in `data/setup-code`. For access from other computers in the LAN use
`--host 0.0.0.0` and `SCM_COOKIE_SECURE=false` (plain HTTP), or put a reverse proxy
with HTTPS in front.

Keep it running after logout with your platform's service manager (systemd unit,
Windows Task Scheduler "at startup", NSSM, launchd). The daily backup only runs while
the process is running.

**Updating:** stop the server, `git pull`, `uv sync`,
`python scripts/tailwind.py build`, `uv run python -m app.cli db upgrade`, start it again.
Make a backup first (`uv run python -m app.cli backup create`).

---

## PC with Docker

Requirements: Docker Engine or Docker Desktop with Compose v2. Images are published for
`linux/amd64` and `linux/arm64` (Intel/AMD PCs, Apple Silicon, Raspberry Pi 4/5 with a
64-bit OS).

```bash
mkdir scm && cd scm
# get docker-compose.yml and .env.example from the repository (or clone it)
cp .env.example .env
mkdir data
docker compose pull
docker compose up -d
docker compose logs app | grep "setup code"    # the one-time setup code
```

Then open http://localhost:8000 and go through the
[first-run wizard](#first-run-the-setup-wizard). The code is also in
`data/setup-code` on the host.

To build the image from a source checkout instead of pulling it (e.g. before the first
release is published), run in the clone:

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

If the GHCR package is private, sign in first with a GitHub token that has the
`read:packages` scope: `docker login ghcr.io`.

Open http://localhost:8000. What happens on start:

- the container runs `python -m app.cli db upgrade`, then uvicorn on port 8000;
- `./data` on the host is mounted at `/data`; `SCM_DATA_DIR` is always `/data` inside
  the container, whatever `.env` says;
- the process runs as UID/GID `PUID`/`PGID` (default 1000:1000). `./data` must be
  writable by that user: on Linux `sudo chown -R 1000:1000 data`, or set `PUID`/`PGID`
  in `.env` to your own IDs (`id -u`, `id -g`);
- `docker compose ps` shows `healthy` once `GET /healthz` answers;
- the port answers only on this computer. To open the app to the local network over plain
  HTTP, on purpose and without a proxy, put these lines into `.env` and run
  `docker compose up -d`:

  ```
  APP_PORT=0.0.0.0:8000
  FORWARDED_ALLOW_IPS=127.0.0.1
  SCM_COOKIE_SECURE=false
  ```

  The second line tells the app that there is no proxy to take the visitor's address from.
  Docker may then show several visitors under one address, its own gateway: the limits of
  sign-in are shared by them and the change log shows that address;
- the container is locked down: read-only except `/data` and `/tmp` (in memory, 512 MB,
  `TMP_SIZE` changes it), no privileges of the system, none to be gained.

Useful commands:

```bash
docker compose logs -f app
docker compose exec app python -m app.cli backup create
docker compose exec app python -m app.cli backup list
docker compose exec app python -m app.cli seed-demo --count 40   # fake demo data only
```

**A second copy on another disk.** The application inside the container sees only
`/data`. To use another disk for the second copy of backups (the wizard's storage
step), mount that folder into the container in `docker-compose.yml`, under
`services: app: volumes:`, for example `- /mnt/backup:/backup` (Docker Desktop on
Windows: `- D:/Backup:/backup`), run `docker compose up -d` and enter `/backup` in
«Де створити папку з копіями». The folder must be writable by `PUID`/`PGID`.

Instead of the wizard, `create-admin` can create the first account, also
non-interactively (for scripts), reading the password from stdin:

```bash
docker compose exec -T app python -m app.cli create-admin \
  --username admin --display-name "Admin" --club-name "My Club" \
  --email admin@example.com --password-stdin < password.txt
```

**Updating:**

```bash
docker compose exec app python -m app.cli backup create
docker compose pull          # from a clone: git pull, then the build command above
docker compose up -d         # migrations run automatically
docker image prune -f
```

**Before you update from 1.3.0 or older.** The image and the files next to it are updated
separately: `docker compose pull` brings a new image and leaves `docker-compose.yml` and
`deploy/Caddyfile` as they are. The second column says which of them makes the row matter:
"image" already with `pull` alone, "compose" when you take the new `docker-compose.yml`.

| Your installation | Concerns | What to do |
|-------------------|----------|------------|
| other devices open `http://<address>:8000` and `.env` has no `APP_PORT` | compose | add `APP_PORT=0.0.0.0:8000`, otherwise only this computer reaches the app |
| other devices open the port directly, without a proxy | image | add `FORWARDED_ALLOW_IPS=127.0.0.1` |
| the proxy runs on another computer | both | image: `FORWARDED_ALLOW_IPS=<its address>`, otherwise the app sees the proxy instead of the visitor, and HTTP instead of HTTPS; compose: also `APP_PORT=0.0.0.0:8000` if it is not set, with a firewall that lets only the proxy in |
| `FORWARDED_ALLOW_IPS=*` in `.env` | both | remove the line, or use one of the values above |
| you use `/api/docs` or `/api/v1/openapi.json` | image | they are off in production now; to keep them, `SCM_API_DOCS_ENABLED=true` |
| `SCM_API_DOCS_ENABLED=true` in `.env` (it came from the old example) | image | remove the line if you do not use them |
| `PUID=0` | compose | root in the container may no longer write files of others: set `PUID`/`PGID` to an ordinary user and give that user `./data` (`sudo chown -R 1000:1000 data`) |
| Caddy of the `https` profile | neither: `deploy/Caddyfile` | the port needs nothing (`APP_PORT=127.0.0.1:8000` may stay or go), but with the old file the camera of the scanners stays off: take the new `deploy/Caddyfile`, then `docker compose --profile https up -d --force-recreate caddy` |
| a proxy on this computer, or Tailscale | none | nothing, unless the proxy sets a `Permissions-Policy` of its own (see [the Caddy file](#cloud-vps-with-caddy-https)) |

Pin a version in production with `SCM_IMAGE=ghcr.io/ostap87/club-manager:1.2.3`
instead of `latest`. `latest` is the release with the highest number (published together
with its version tag, `v*`; a later fix of an older line, `1.3.1` after `1.4.0`, gets its
own tags `1.3.1` and `1.3` and leaves `latest` alone); `edge` follows the `main` branch.

**Rolling back to the previous image.** An older image cannot start on a database that a
newer image has already migrated (its start-up `db upgrade` fails). Restore the backup
made before the update first, with a one-off container, then start:

```bash
docker compose stop
# set SCM_IMAGE in .env back to the previous tag
docker compose run --rm app python -m app.cli backup restore <backup>.zip --yes
docker compose up -d
```

---

## Synology DS925+ (Container Manager)

A more detailed checklist-style guide (NAS user, folder layout under `/volume1/docker`,
HTTPS, updates) is in [synology.md](synology.md).

The DS925+ has an AMD Ryzen CPU, so it uses the `linux/amd64` image. The steps are for
DSM 7.2 with **Container Manager** installed from the Package Center; labels can differ
slightly between DSM versions.

### 1. Shared folder for the data

1. **Control Panel -> Shared Folder -> Create**, e.g. `scm`. Tick **Encrypt this
   shared folder** if you want encryption at rest (see
   [below](#encrypting-data-at-rest)); keep the key somewhere safe.
2. In File Station create this structure:

   ```
   /volume1/scm/
     docker-compose.yml
     .env
     data/
   ```

   Upload `docker-compose.yml` and `.env.example` (renamed to `.env`) from the
   repository. File Station hides files starting with a dot; the Container Manager
   wizard (step 3) can also create `docker-compose.yml` for you.

### 2. Find PUID and PGID

The container must run as a DSM user that can write to `scm/data`.

1. Create a dedicated DSM user (e.g. `scm`) with read/write permission on the
   `scm` shared folder, or use your own account.
2. Enable SSH temporarily (**Control Panel -> Terminal & SNMP**), connect and run
   `id scm`. Typical output: `uid=1026(scm) gid=100(users) ...`. Disable SSH again
   if you do not need it.
3. Put the numbers into `.env`:

   ```
   PUID=1026
   PGID=100
   ```

   No rebuild is needed: `docker-compose.yml` runs the published image with
   `user: "${PUID}:${PGID}"`.

Also set in `.env`:

```
SCM_ENV=prod
SCM_TIMEZONE=Europe/Kyiv
# Open the port to the local network; leave both unset when using the DSM reverse proxy:
APP_PORT=0.0.0.0:8000
FORWARDED_ALLOW_IPS=127.0.0.1
# Plain HTTP inside the LAN only; leave unset when using the DSM reverse proxy with HTTPS:
SCM_COOKIE_SECURE=false
```

### 3. Create the project

1. **Container Manager -> Project -> Create**.
2. Project name `scm`, path `/volume1/scm`, source **Use existing
   docker-compose.yml** (or **Create docker-compose.yml** and paste the file content).
3. Finish the wizard; Container Manager pulls `ghcr.io/ostap87/club-manager` and starts
   the `app` service. Leave the optional `caddy` service alone: it only starts with the
   `https` profile, which a NAS does not need.
4. Find the setup code: **Container -> scm-app-1 -> Log** (the line with
   `setup code`), or open `scm/data/setup-code` in File Station (see
   [synology.md](synology.md#5-first-run-the-setup-wizard)).
5. Open `http://<nas-ip>:8000` and go through the
   [first-run wizard](#first-run-the-setup-wizard). The command-line alternative is
   `python -m app.cli create-admin` in **Container -> scm-app-1 -> Action -> Open
   terminal**.

**HTTPS on the LAN (optional):** **Control Panel -> Login Portal -> Advanced -> Reverse
Proxy -> Create**: source `HTTPS`, host `scm.<your-domain>`, port 443; destination
`HTTP`, `localhost`, port 8000. Add a certificate under **Control Panel -> Security ->
Certificate**. Then remove `SCM_COOKIE_SECURE=false`, `APP_PORT` and
`FORWARDED_ALLOW_IPS`, so the app is only reachable through the proxy.

### 4. Updating the image

1. Settings → Система → "Резервні копії" → "Створити копію зараз" (as the super-admin).
2. **Container Manager -> Project -> scm -> Action -> Stop**.
3. Pull the newer image. The most reliable way is over SSH:
   `cd /volume1/scm && sudo docker compose pull`. In the UI you can instead add
   `https://ghcr.io` under **Registry -> Settings -> Add** and download the tag you use
   from there (menu names may differ between Container Manager versions).
4. **Project -> scm -> Action -> Start**. Migrations run on start.

### 5. Hyper Backup of `data/`

The built-in daily backup lands in `scm/data/backups` on the same NAS. Copy it off the
NAS with **Hyper Backup**:

1. **Hyper Backup -> + -> Data backup task**, destination: a USB disk, another
   Synology, or a cloud target (Synology C2, S3-compatible, ...).
2. Select the folder `scm/data` (it already contains `backups/`). Backing up the
   whole `data/` folder gives you both the live files and the daily zips.
3. Enable **client-side encryption** for the task and store the password/key outside the
   NAS.
4. Schedule it after the app's backup hour (e.g. 04:00 when `SCM_BACKUP_CRON_HOUR=3`)
   and set a rotation policy.
5. Restore-test it once (see [backup-restore.md](backup-restore.md#verifying-a-backup)).

The SQLite files in `data/` can be caught mid-write by a file-level backup; the zips in
`data/backups/` are always consistent, so restore from those.

---

## Cloud VPS with Caddy (HTTPS)

Any small Linux VPS (1 vCPU, 1 GB RAM is plenty) with Docker. You need a DNS name
(`A`/`AAAA` record) pointing at the server and ports 80 and 443 open.

```bash
git clone https://github.com/Ostap87/Club-Manager.git scm && cd scm
cp .env.example .env
mkdir data && sudo chown 1000:1000 data
```

Edit `.env`:

```
SCM_ENV=prod
SCM_DOMAIN=club.example.org
# SCM_COOKIE_SECURE stays unset (secure cookies)
```

**Finish the first-run wizard before the site is public.** Until the first account
exists, anybody who reaches the site is redirected to `/setup` and sees the wizard. The
page shows no data, and nobody can register without the setup code, which is only in
the server log and in `data/setup-code` on the server. Still, the form has no limit
of attempts (the sign-in has one), so keep that window closed. Start the app alone
first (leave `APP_PORT` unset: then it is reachable only from the server itself) and
go through the wizard over an SSH tunnel:

```bash
docker compose up -d app                       # without Caddy: nothing public yet
docker compose logs app | grep "setup code"    # the one-time setup code
```

On your own computer:

```bash
ssh -L 8000:127.0.0.1:8000 <user>@<server>
```

Open http://localhost:8000 there and go through the
[wizard](#first-run-the-setup-wizard). Secure cookies (`SCM_ENV=prod`) work over the
tunnel because browsers treat `http://localhost` as a secure origin (checked with
Chromium; with another browser, if the sign-in fails, use a Chromium-based one). Then
start Caddy as well (from the clone you may also add
`-f docker-compose.yml -f docker-compose.build.yml` and `--build` to build locally):

```bash
docker compose --profile https up -d
```

If a tunnel is not an option, start with the `https` profile and go through the wizard
right away. The command-line alternative is
`docker compose exec app python -m app.cli create-admin`.

Caddy obtains and renews a Let's Encrypt certificate automatically and proxies to the
app. The configuration is in [`deploy/Caddyfile`](../deploy/Caddyfile):

```caddyfile
{$SCM_DOMAIN} {
	encode zstd gzip

	# The app limits what it reads (SCM_MAX_UPLOAD_MB and the larger limits of a few
	# routes); this is the cap in front of it. An exchange package is the one large
	# upload: its two routes take SCM_EXCHANGE_MAX_PACKAGE_MB, the very variable the app
	# reads (compose passes it on), everything else 25 MB. The proxy counts the whole
	# request, so a package within a few kilobytes of its limit is refused here.
	@package path /exchange/import /api/v1/exchange/import/preview
	request_body @package {
		max_size {$SCM_EXCHANGE_MAX_PACKAGE_MB:200}MiB
	}
	@other not path /exchange/import /api/v1/exchange/import/preview
	request_body @other {
		max_size 25MB
	}

	# "?": only when the app did not answer with the header itself. A few of its pages
	# need another value (the scanners use the camera, a letter is shown in a frame).
	header {
		Strict-Transport-Security "max-age=31536000; includeSubDomains"
		X-Content-Type-Options "nosniff"
		?X-Frame-Options "DENY"
		?Referrer-Policy "same-origin"
		?Permissions-Policy "camera=(), microphone=(), geolocation=()"
		-Server
	}

	reverse_proxy app:8000 {
		health_uri /healthz
	}
}
```

The app adds its own Content-Security-Policy and the same headers; Caddy adds HSTS,
removes the `Server` header and leaves the values the app has set (`?`): the scanner pages
allow the camera, which a fixed `Permissions-Policy` of the proxy would forbid. With your
own proxy do the same: do not overwrite these headers.

**How large a request may be.** The app refuses a request above its limit before reading
it (413), signed in or not: `SCM_MAX_UPLOAD_MB` (15) and 5 MB for the other fields of the
form, 20 MB by default. A few routes take more and say so themselves: an exchange package
(`SCM_EXCHANGE_MAX_PACKAGE_MB`, 200), a letter with attachments (`SCM_MAIL_MAX_SEND_MB`),
a Telegram post with a file (`SCM_TELEGRAM_MAX_UPLOAD_MB`), the photo archive of the shop
import, and the form of an athlete with its two files; each has the same 5 MB added, and
each is for somebody who signed in: a stranger gets the 20 MB on those routes too. Caddy
stands in front with one cap of its own: 25 MB everywhere, and on the two routes that
import an exchange package (`/exchange/import`, `/api/v1/exchange/import/preview`) the
number of `SCM_EXCHANGE_MAX_PACKAGE_MB`, which compose hands to it from `.env`. So the
size of a package is one number: change it in `.env`, raise `TMP_SIZE` with it (uploads
wait in memory on their way in) and recreate both containers. Behind Caddy the 25 MB are
the smaller limit wherever the app would take more (the two files of an athlete together).
With your own proxy set its cap the same way. An older `deploy/Caddyfile` has 25 MB on the
import routes too, so a larger package never reaches the app: take the new file and the
new `docker-compose.yml`, then `docker compose --profile https up -d --force-recreate caddy`.

Hardening checklist:

- Firewall: allow only 22, 80, 443 (`ufw allow OpenSSH 80/tcp 443/tcp`); port 8000 is
  bound to `127.0.0.1` unless `APP_PORT` says otherwise.
- SSH with keys only; automatic security updates for the OS.
- The visitor's address (limits of sign-in and of password reset requests, the change log)
  comes from `X-Forwarded-For`. By default the app believes it from the container's own
  Docker network, which is right for Caddy or a proxy on the same computer, with the port
  bound to `127.0.0.1`. For a proxy on another computer set `FORWARDED_ALLOW_IPS` to its
  address; for a port open to the network without a proxy, to `127.0.0.1`: Docker may pass
  visitors on under the address of its gateway, which belongs to that network. Never set
  `*`.
- Copy backups off the VPS (e.g. a nightly `rsync`/`restic` of `data/backups/` to
  another location).

---

## Windows PC with Tailscale Funnel

An always-on Windows PC (a mini PC, for example) can serve the app on the internet
without a VPS, an open router port or a domain of your own.
[Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel) publishes it at
`https://<machine>.<tailnet>.ts.net` with a certificate managed by Tailscale. Check
Tailscale's current plan terms for your use. The app runs natively (uv), not in Docker,
because Docker Desktop on Windows starts only after a user signs in, while a scheduled
task can start the app at boot.

Requirements: Windows 10/11, [Git](https://git-scm.com/), Tailscale signed in to your
tailnet with Funnel allowed, and the PC set never to sleep. Run the steps in PowerShell
as the Windows user that will own the data (an administrator, for the task and Tailscale
settings).

1. Install [uv](https://docs.astral.sh/uv/) (the installer from the uv docs, `winget
   install astral-sh.uv`, or the release zip from GitHub unpacked into
   `%USERPROFILE%\.local\bin`), then get the code and build it:

   ```powershell
   git clone https://github.com/Ostap87/Club-Manager.git $env:USERPROFILE\club-manager
   cd $env:USERPROFILE\club-manager
   uv sync --frozen --no-dev
   Copy-Item .env.example .env       # then edit it, see below
   uv run --frozen --no-dev python scripts/tailwind.py build
   uv run --frozen --no-dev python -m app.cli db upgrade
   ```

   In `.env` keep `SCM_ENV=prod` (secure cookies: Funnel serves HTTPS) and set
   `SCM_NOTIFY_PUBLIC_URL=https://<machine>.<tailnet>.ts.net` and
   `SCM_PUBLIC_URL=https://<machine>.<tailnet>.ts.net` (invitation links; password reset
   by e-mail stays off without it). On a public address
   consider `SCM_REQUIRE_2FA_FOR_ADMINS=true`.

2. Copy the scripts from [`deploy/windows/`](../deploy/windows/) to
   `%USERPROFILE%\club-manager-ops` (outside the checkout, so `git pull` never replaces
   a script while it runs). `run.cmd` applies migrations and serves on
   `127.0.0.1:8100`; `stop.cmd` stops it (exit code 0 only when the process is gone and
   the port is free); `update.cmd` updates; `server.ps1` does the work of the two;
   `reset-2fa.cmd LOGIN` switches two-step sign-in off for an account whose phone and
   recovery codes are lost. The paths and the port
   can be changed with the `SCM_APP`, `SCM_OPS` and `SCM_PORT` variables in the scripts,
   the name of the task with `SCM_TASK`.

   ```powershell
   New-Item -ItemType Directory -Force $env:USERPROFILE\club-manager-ops | Out-Null
   Copy-Item $env:USERPROFILE\club-manager\deploy\windows\* $env:USERPROFILE\club-manager-ops
   ```

3. Register a scheduled task that starts the app at boot. The `S4U` logon type runs it
   without a signed-in user and without storing a password:

   ```powershell
   $ops = "$env:USERPROFILE\club-manager-ops"
   $action    = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\cmd.exe" -Argument "/d /s /c `"`"$ops\run.cmd`"`""
   $trigger   = New-ScheduledTaskTrigger -AtStartup
   $principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$env:USERNAME" -LogonType S4U -RunLevel Limited
   $settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
   Register-ScheduledTask -TaskName ClubManager -Action $action -Trigger $trigger -Principal $principal -Settings $settings
   Start-ScheduledTask ClubManager
   ```

   The log is `%USERPROFILE%\club-manager-ops\logs\server.log` (one previous file is
   kept once it passes 20 MB). Every line of the program and of uvicorn begins with the
   date, the time and the offset from UTC.

4. Publish it and keep Tailscale running when nobody is signed in:

   ```powershell
   tailscale set --unattended
   tailscale funnel --bg 8100
   tailscale funnel status
   ```

5. Open the `ts.net` address and finish the
   [first-run wizard](#first-run-the-setup-wizard) with the code from
   `%USERPROFILE%\club-manager\data\setup-code` (also in
   `%USERPROFILE%\club-manager-ops\logs\server.log`). Until then the wizard is public:
   go through it right after `tailscale funnel`, or open `http://127.0.0.1:8100` on the
   PC itself first and start the funnel afterwards.

**Updating:** run `%USERPROFILE%\club-manager-ops\update.cmd` on the PC, or over SSH
(`ssh <pc> club-manager-ops\update.cmd`). **Run it as administrator** (right click,
"Run as administrator"): without that Windows may refuse to end the server that the task
started, and the update stops before it changes anything. It makes a backup, stops the app, runs
`git pull --ff-only`, `uv sync`, the CSS build and migrations, starts the task again and
waits for `/healthz`. It ends with `Server is up` and exit code 0 only when the version it
meant to install answers from a process that was started by this update; every failure ends
with exit code 1 and says what happened.

`update.cmd v1.5.1 <commit>` installs that release instead of the newest `main`; the commit
(all 40 digits, from the release page) is optional and must be the one the tag points to.
Both are checked before anything is touched, and a release older than the installed version
is refused.

| What failed | What the script does | State afterwards |
|-------------|----------------------|------------------|
| the tag or its commit is not right | stops at once | nothing changed, the server was never stopped |
| the server does not stop: no rights, it does not end in 30 s, another program is on the port | stops there: no `git pull`, no migration; a program that is not Club-Manager is never ended | nothing changed; the script says whether the old server still answers, and starts it again if it did stop |
| the backup | stops at once | nothing changed, the server was never stopped |
| `git pull` | starts the version that was running | nothing changed |
| `uv sync` or the CSS build | returns the code to the commit that was running (`git reset --keep`), installs its dependencies, builds its CSS, starts it | the old version runs, no migration was applied; if the way back fails too, the server stays stopped and the commands are printed |
| the migrations | does **not** start the server | the database may be changed in part: the task is switched off, also after a restart of the PC; the script names the backup it made in step 1 and prints the commands that put the old code and that backup back |
| the new version does not answer in 2 minutes | prints the commands that go back to the old version and the backup; what was entered after the backup is then no longer in the program | the new code and its migrations are in place; see `logs\server.log` |

After failed migrations either remove the cause and run `update.cmd` again, or follow the
printed commands (`git reset --keep <old commit>`, `uv sync --frozen --no-dev`, the CSS build,
`backup restore "<the backup>" --yes`, `db upgrade`,
`schtasks /Change /TN ClubManager /ENABLE`, `schtasks /Run /TN ClubManager`; the
restore keeps the present data in `data\restore-previous-<time>`).

From the stop until the start the task is switched off, so that its "restart every minute"
cannot bring the server back in the middle. If the window of the update was closed half way,
run `update.cmd` again as administrator: it switches the task on at the end. While the
code and the database may be of two versions, `update-pending.txt` in `club-manager-ops` keeps
the commit and the backup from before the first try, so a second failed try still prints the
right way back. As soon as `run.cmd` has applied the migrations and starts the server, that
update is over: the file is deleted, and what it said is added to `update-last.txt`. Two updates
cannot run at once: the second one ends with a message.

**Going back to an earlier version.** `update-last.txt` lists the updates, the newest last:
`SCMUP_OLD` is the version before that update, `SCMUP_BACKUP` the backup made then,
`SCMUP_WHEN` its date. **What was entered after that date is no longer in the program
afterwards.** As administrator, in `club-manager`: `stop.cmd`, `git reset --keep <SCMUP_OLD>`,
`uv sync --frozen --no-dev`, `uv run --frozen --no-dev python scripts\tailwind.py build`,
`uv run --frozen --no-dev python -m app.cli backup restore "<SCMUP_BACKUP>" --yes`,
`uv run --frozen --no-dev python -m app.cli db upgrade`, `schtasks /Run /TN ClubManager`.

`run.cmd` does not start the server either when the migrations fail (an older version always
fails on the database of a newer one), when the port is taken, or when `update-pending.txt`
cannot be written or deleted (`cannot write or delete` in the logs: another program holds the
file, or the user of the task has no rights to it). The task tries again
every minute, so each try adds one line to `logs\server.log`
(`NOT STARTED: the migrations failed`); what the migrations said, or that the port is taken,
is in `logs\upgrade.log`, written anew by each try.

When `deploy/windows/` changes, copy the scripts again (all files, `server.ps1` too) while
the app is stopped: `cmd.exe` reads a running batch file as it goes. **The scripts changed
after 1.5.0** (`stop.cmd`, `update.cmd`, `run.cmd`, and `server.ps1` is new). The old
`update.cmd` does not check that the server stopped, so take the new scripts from the release
**before** the update, in PowerShell as administrator:

```powershell
& {
    $ErrorActionPreference = "Stop"      # one piece: nothing goes on after a failure
    $tag = "v1.5.1"                      # the release you install
    $app = "$env:USERPROFILE\club-manager"
    $ops = "$env:USERPROFILE\club-manager-ops"
    $new = "$env:TEMP\scm-scripts-$tag"
    Set-Location $app
    git fetch origin "refs/tags/${tag}:refs/tags/${tag}"
    if ($LASTEXITCODE -ne 0) { throw "The tag $tag was not fetched. Nothing changed." }
    git archive --format=zip -o "$new.zip" $tag deploy/windows
    if ($LASTEXITCODE -ne 0) { throw "The scripts of $tag were not taken out. Nothing changed." }
    Expand-Archive -Force "$new.zip" $new
    powershell -NoProfile -ExecutionPolicy Bypass -File "$new\deploy\windows\server.ps1" stop
    if ($LASTEXITCODE -ne 0) { throw "The server was not stopped. Nothing was installed." }
    try { Copy-Item "$new\deploy\windows\*" $ops -ErrorAction Stop }
    catch {
        Start-ScheduledTask ClubManager  # the version that was running
        throw "The scripts were not copied, the update was not started: $_"
    }
    & "$ops\update.cmd" $tag
    if ($LASTEXITCODE -ne 0 -and -not (Test-Path "$ops\update-pending.txt")) {
        Start-ScheduledTask ClubManager  # refused early, nothing changed: the server goes on
    }
}
```

The server is stopped before the scripts are copied. If `update.cmd` then refuses at once (a
wrong tag, no backup), the last lines start the version that was running again. They do not
when `update-pending.txt` is there: the update stopped half way, follow what it printed.

Notes:

- The app listens on `127.0.0.1` only; Funnel is the only way in from outside.
  `--forwarded-allow-ips=127.0.0.1` trusts `X-Forwarded-For` from the local Tailscale
  proxy only.
- For remote administration enable the Windows OpenSSH Server and allow port 22 only
  from the tailnet (`New-NetFirewallRule ... -LocalPort 22 -RemoteAddress 100.64.0.0/10`).
- Turn on BitLocker for the drive that holds `data\` (see
  [Encrypting data at rest](#encrypting-data-at-rest)) and copy backups off the PC.

---

## Moving to another host

Because all state is in `data/`, moving is "copy the folder, start the app":

1. On the old host make a final backup and stop the app
   (`docker compose stop app`, or stop uvicorn).
2. Copy the whole `data/` directory to the new host (`rsync -a`, a USB disk, Hyper
   Backup restore...). Include the hidden `.secret_key` file (or keep the same
   `SCM_SECRET_KEY`): without it users sign in again and two-factor authentication
   stops accepting app codes until each user signs in with a recovery code or an admin
   resets 2FA (see [backup-restore.md](backup-restore.md#what-is-in-a-backup)).
3. On the new host fix ownership for Docker (`chown -R <PUID>:<PGID> data`).
4. Start the app there. Migrations run on start (Docker) or with
   `python -m app.cli db upgrade` (no Docker). The first-run wizard does not appear:
   the copied database already has users, so sign in with the existing accounts. If
   `/setup` does appear, the database the app reads has no users: most likely the app
   does not use the copied folder (check
   `SCM_DATA_DIR`, or the `./data` mount next to `docker-compose.yml`).

Docker and non-Docker installs use the same layout, so you can move in either
direction. Instead of copying the live files you can also restore a backup zip on the
new host; see [backup-restore.md](backup-restore.md#moving-between-docker-and-non-docker-installs).

---

## Storage and cloud copies

- **Watch the disk.** *Settings → Резервні копії та дані → Місце на диску* shows the free space of the disk that
  holds `data/` and what uses it.
- **Warnings.** Admins are warned below `SCM_STORAGE_WARN_PERCENT` (default 15%) of free
  space. New uploads are refused below `SCM_STORAGE_MIN_FREE_MB` (default 1024 MB), so a
  full disk cannot corrupt the database.
  - **Synology.** The numbers are those of the volume with the shared folder.
  - **Docker.** The numbers are those of the host disk mounted as `/data`.
- **Google Drive copies (optional).** You can keep an additional, encrypted copy of
  scans, photos and backups in Google Drive. The connection works on a PC, a NAS and a
  VPS alike, because it needs no public URL.
  - **Setup.** Create your own OAuth client of type "TVs and Limited Input devices" with
    the publishing status "In production", and set `SCM_CLOUD_GOOGLE_CLIENT_ID` /
    `SCM_CLOUD_GOOGLE_CLIENT_SECRET`.
  - **Save the encryption key.** *Копії в хмарі → Ключ хмарних копій* shows it to the
    super-admin (or run `python -m app.modules.cloud key-export`). Keep
    the key away from the server. Without it, encrypted copies cannot be read after a
    disk loss.
  - Step by step, including disaster recovery: [cloud.md](cloud.md).

---

## Encrypting data at rest

`data/` contains personal data of athletes and minors, including scans of identity
documents. Store it on encrypted storage:

- **Synology:** create the shared folder as an **encrypted shared folder** (AES-256).
  Mount it after each reboot (or use the DSM key manager to auto-mount, which is weaker
  because the key then sits on the NAS). Keep the exported key file off the NAS.
  Enable client-side encryption in Hyper Backup tasks as well.
- **Linux:** put `data/` on a LUKS volume (`cryptsetup luksFormat`, then mount it at
  the data path), or use an encrypted VPS disk if your provider offers one.
- **Windows:** enable **BitLocker** on the drive that holds `data/` (Windows Pro or
  higher). Store the recovery key outside the PC.
- **Backups:** since 1.4.0 the program can encrypt the backups it makes with a recovery
  key (off until you turn it on; see
  [backup-restore.md](backup-restore.md#encrypted-backups)). Such a file (`.scmenc`)
  stays encrypted wherever it is copied. Backups made without it are plain zips: keep
  those on encrypted media or use an encrypting backup tool (Hyper Backup client-side
  encryption, `restic`, `age`/`gpg`). A copy of the whole `data/` folder holds the key
  next to the backups, so it needs encryption of its own in either case.
