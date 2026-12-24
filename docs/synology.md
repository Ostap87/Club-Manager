# Synology DS925+ step by step

> **Status: not yet verified on the real NAS.** This guide was written from the
> repository files (`docker-compose.yml`, `Dockerfile`, `.env.example`) and the general
> description in [deployment.md](deployment.md#synology-ds925-container-manager). It has to
> be followed once on the owner's DS925+ and corrected where DSM shows something
> different. Results go into [release-checklist.md](release-checklist.md), check 3.

The DS925+ has an AMD Ryzen CPU (x86-64): Container Manager pulls the `linux/amd64`
image. Steps are for DSM 7.2 with **Container Manager** from the Package Center.

## 0. Before you start

- DSM admin account, Container Manager installed.
- Decide the image tag. The compose file defaults to
  `ghcr.io/ostap87/club-manager:latest`, the newest release. To stay on one version,
  pin it in `.env`: `SCM_IMAGE=ghcr.io/ostap87/club-manager:1.1.0`. The `edge` tag is the
  image built from `main` (not a release).
- Decide how users reach the app: plain HTTP inside the LAN (`http://<nas-ip>:8000`) or
  HTTPS through the DSM reverse proxy (step 7).

## 1. Shared folder and folder layout

1. **Control Panel -> Shared Folder**: the `docker` shared folder usually exists after
   installing Container Manager; otherwise create it. For encryption at rest create a
   separate encrypted shared folder instead and adjust the paths below.
2. In **File Station** create:

   ```
   /volume1/docker/scm/
     docker-compose.yml     (from the repository)
     .env                   (from .env.example, edited in step 3)
     data/                  (empty; all app state ends up here)
   ```

   File Station hides names that start with a dot. Upload `.env.example` and rename it
   to `.env` afterwards, or let the Container Manager wizard create the compose file and
   upload only `.env`.

## 2. A NAS user for the container (PUID / PGID)

The container runs as a normal DSM user, not as root, and must be able to write
`scm/data`.

1. **Control Panel -> User & Group -> Create**: user `scm`, no admin rights, read/write
   permission on the `docker` shared folder (or at least on `docker/scm`).
2. Find its numeric ids: **Control Panel -> Terminal & SNMP -> Enable SSH**, connect
   (`ssh <your-admin>@<nas-ip>`) and run `id scm`. Example output:
   `uid=1027(scm) gid=100(users) groups=100(users)`. Turn SSH off again if you do not
   need it.
3. Give the folder to that user (over the same SSH session):

   ```
   sudo chown -R 1027:100 /volume1/docker/scm/data
   ```

## 3. `.env`

Edit `/volume1/docker/scm/.env` (Text Editor package, or over SSH):

```
SCM_ENV=prod
SCM_TIMEZONE=Europe/Kyiv
PUID=1027
PGID=100
# Port on the NAS, open to the local network. 8000 must be free; any free port works.
# Without this line only the NAS itself reaches the app (that is what step 7 wants).
APP_PORT=0.0.0.0:8000
# There is no proxy in front of that port; remove this line too in step 7.
FORWARDED_ALLOW_IPS=127.0.0.1
# Only for plain HTTP inside the LAN; remove when using HTTPS (step 7).
SCM_COOKIE_SECURE=false
# Optional: stay on one version (see step 0):
# SCM_IMAGE=ghcr.io/ostap87/club-manager:1.1.0
```

Leave `SCM_SECRET_KEY` unset: the app generates `data/.secret_key` on first start.
Back that file up separately (step 6): two-factor authentication depends on it.

## 4. Create the project

1. **Container Manager -> Project -> Create**.
2. Name `scm`, path `/volume1/docker/scm`, source **Use existing docker-compose.yml**.
3. Do not enable the web portal option of the wizard (the app has its own port).
4. **Next -> Done**. Container Manager pulls the image and starts `app`. The optional
   `caddy` service belongs to the `https` profile and stays stopped.
5. **Container -> scm-app-1** must reach the state **healthy** within about a minute
   (the image has a health check on `/healthz`). If it restarts in a loop, open
   **Log**: a "Permission denied" on `/data` means PUID/PGID or the folder owner is wrong
   (step 2).

## 5. First run: the setup wizard

There are no default credentials. The club and its manager (the first administrator)
are registered in the browser; the screens and fields are described in
[deployment.md](deployment.md#first-run-the-setup-wizard).

1. Find the one-time setup code. Either:
   - **Container Manager -> Container -> scm-app-1 -> Log**: the line
     `First run: open /setup in the browser and enter the setup code XXXX-XXXX-XXXX`
     among the start-up lines; or
   - **File Station -> docker -> scm -> data -> `setup-code`**: download the file (or
     open it with the Text Editor package) and read the code.

   The log line is printed only when the code is created, not on every restart. If the
   code is lost, read `setup-code`; for a new one delete that file in File Station and
   open the page again.
2. Open `http://<nas-ip>:8000` (or the HTTPS address of step 7). Every page leads to the
   wizard «Перше налаштування»: enter the code, «Назва клубу» and the manager
   («Ім'я та прізвище», «Логін», «Пароль», «Повторіть пароль»), then
   «Зареєструвати клуб». Do it right after the first start: until then anybody who
   reaches the port sees the wizard (registering still needs the code).
3. Sign in as the manager. The next screen is «Де зберігаються дані»: see
   [5a](#5a-the-storage-step-a-second-copy-on-another-folder). «Пропустити» leaves it for
   later (*Settings → Резервні копії та дані → Місце на диску*).
4. Turn on two-factor authentication for the manager at `/account/2fa`. Store the
   recovery codes outside the NAS.
5. Optional demo data on a test installation only: in **Container -> scm-app-1 ->
   Action -> Open terminal -> Create -> bash** run
   `python -m app.cli seed-demo --count 40`.

Command-line alternative: in that terminal (or over SSH
`sudo docker exec -it scm-app-1 python -m app.cli create-admin`) run
`python -m app.cli create-admin` and answer the questions. Afterwards the wizard is gone;
delete `data/setup-code` in File Station.

### 5a. The storage step: a second copy on another folder

The container sees only its own file system: `/data` is `docker/scm/data` on the NAS.
A path such as `/volume1/...` typed into «Де створити папку з копіями» does not exist
inside the container, and a folder inside `/data` is refused. To keep the second copy
of backups in another shared folder (ideally on another volume or a USB disk):

1. Create the folder in File Station, e.g. `/volume2/backup/scm-copy`, and give the
   `scm` user read/write permission on it (or `sudo chown -R 1027:100` it over SSH).
2. Add it to the project: **Container Manager -> Project -> scm -> Action -> Stop**,
   then edit `docker/scm/docker-compose.yml` (Text Editor package, over SSH, or the
   project's YAML editor in Container Manager) and add one line under
   `services: app: volumes:`:

   ```yaml
       volumes:
         - ./data:/data
         - /volume2/backup/scm-copy:/backup
   ```

   Start the project again.
3. On the storage page enter `/backup` and press «Зберегти». The application creates
   the folder «`<club name>` — Sport Club Manager» there and puts a copy of each new
   backup into it.

Hyper Backup (step 6) remains the copy that leaves the NAS.

### 5b. Moving an existing installation from a PC

To move from a PC (with or without Docker): stop the app on the PC and copy its whole
`data/` folder into `docker/scm/data` (over SSH with `scp`/`rsync`, or a USB disk).
The hidden file `.secret_key` must come along: File Station does not show names that
start with a dot, so check it over SSH (`ls -a /volume1/docker/scm/data`). Give the
folder to the container user
(`sudo chown -R 1027:100 /volume1/docker/scm/data`) and start the project. The
database already has users, so the setup wizard does **not** appear: sign in with the
existing accounts. Details: [deployment.md](deployment.md#moving-to-another-host).

## 6. Backups: built-in + Hyper Backup

- The app writes a consistent zip every day into `data/backups/` (hour:
  `SCM_BACKUP_CRON_HOUR`, default 3). Check Settings → Система → "Резервні копії" the next day.
- **Hyper Backup -> + -> Data backup task**: destination USB disk, another Synology or
  a cloud target; source folder `docker/scm/data`; enable client-side encryption and
  keep the password outside the NAS; schedule it after the app's backup hour (e.g.
  04:00); set rotation.
- `data/.secret_key` is inside `data/`, so Hyper Backup copies it. The app's own zips do
  not contain it on purpose (see [backup-restore.md](backup-restore.md#what-is-in-a-backup)).
- Restore-test once on a PC: [backup-restore.md](backup-restore.md#verifying-a-backup).

## 7. HTTPS

Choose one.

**DSM reverse proxy (recommended on a NAS).**

1. **Control Panel -> Security -> Certificate**: a Let's Encrypt certificate for your DNS
   name (needs ports 80/443 forwarded from the router) or an internal certificate.
2. **Control Panel -> Login Portal -> Advanced -> Reverse Proxy -> Create**: source
   protocol `HTTPS`, hostname `scm.<your-domain>`, port `443`; destination protocol
   `HTTP`, hostname `localhost`, port `8000`.
3. In `.env` remove `SCM_COOKIE_SECURE=false`, `APP_PORT` and `FORWARDED_ALLOW_IPS`, so
   the app is reachable only through the proxy. Restart the project.

**Caddy profile** (only if ports 80/443 of the NAS are free, which they usually are not
because DSM uses them): set `SCM_DOMAIN` in `.env`, then over SSH
`cd /volume1/docker/scm && sudo docker compose --profile https up -d`. See
[deployment.md](deployment.md#cloud-vps-with-caddy-https).

## 8. Updating to a new image

1. Settings → Система → "Резервні копії" → **"Створити копію зараз"**.
2. **Project -> scm -> Action -> Stop**.
3. Over SSH: `cd /volume1/docker/scm && sudo docker compose pull` (or change
   `SCM_IMAGE` to the new version tag first).
4. **Project -> scm -> Action -> Start** (or `sudo docker compose up -d`). Database
   migrations run automatically on start; check the container log for
   `Running upgrade ...` lines and then sign in.
5. If something is wrong: stop the project, set `SCM_IMAGE` back to the previous tag,
   restore the backup from step 1 with a one-off container **before** starting (the old
   image cannot start on an already upgraded database):
   `sudo docker compose run --rm app python -m app.cli backup restore <zip> --yes`,
   then start the project again.

## 9. Things to write down for support

DSM version, Container Manager version, image tag (`SCM_IMAGE`), PUID/PGID, port,
HTTP or HTTPS, and the last lines of the container log when something fails (remove
names and phone numbers before sending a log to anyone).
