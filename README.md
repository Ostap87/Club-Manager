# Sport Club Manager (SCM)

Self-hosted athlete database for combat sports clubs (MMA, grappling, BJJ Gi / No-Gi,
pankration). FastAPI + SQLAlchemy + SQLite, server-rendered Jinja2 + HTMX + Alpine.js +
Tailwind. Runs fully offline on a PC, a Synology NAS (Docker) or a VPS; all state lives
in one `data/` directory. UI in Ukrainian (all strings go through i18n catalogs).

> The repository contains no real personal data; the demo generator creates fake
> athletes only.

Documentation: [architecture](docs/architecture.md) (modules, events, tenancy, RBAC) ·
[how to add a module](docs/adding-a-module.md) · [deployment](docs/deployment.md)
(PC, Synology, VPS + Caddy) · [Synology step by step](docs/synology.md) ·
[backup and restore](docs/backup-restore.md) · [cloud copies](docs/cloud.md) ·
[data exchange](docs/exchange.md) · [competition teams](docs/teams.md) ·
[notifications](docs/notifications.md) · [Telegram](docs/telegram.md) ·
[mail](docs/mail.md) · [contacts](docs/helpers.md) ·
[phone numbers, messengers, vCard](docs/contact-links.md) ·
[interface settings](docs/interface.md) · [writing the user manual](docs/manual.md) ·
[release checklist](docs/release-checklist.md) · [changelog](CHANGELOG.md).

**Where the project is going.** This file describes what the application does today. What
the club's owner asked for next is in
[docs/development/REQUIREMENTS.md](docs/development/REQUIREMENTS.md) (in Ukrainian);
[docs/development/STATE.md](docs/development/STATE.md) says, requirement by requirement,
what of it exists already, what is missing and in which order it is being built.

## Features

- **Core:** modular monolith with pluggable modules and per-club / per-role module
  toggles, multi-club tenancy, session auth (Argon2, CSRF, login rate limiting),
  admin CLI (no default credentials), append-only audit log, domain event bus,
  versioned JSON API (`/api/v1`) with OpenAPI docs, light and dark themes.
- **Permissions:** admin-controlled matrix per coach and resource with four levels:
  none / read / propose / write. "Propose" creates a change request with a before/after
  diff for admin approval. Only admins can delete (soft delete, restore, purge).
  Ready-made sets ("Помічник тренера", "Адміністратор залу", "Тренер", "Старший тренер"...) fill the matrix for
  a coach in one step.
- **Trash:** every delete is a soft delete, and the administrator finds the deleted
  records of all sections in one list ("Налаштування → Система → Кошик") with a
  "Відновити" button. A record of a deleted athlete or team waits for its owner to be
  restored first. API: `/api/v1/admin/trash`.
  - *Retention.* Deleted records are removed for good after 90 days: the club options
    `core.trash_purge` (on) and `core.trash_days` (30-365), changed by administrators
    only and audited. Every row shows the days left (`days_left`, `purge_on`), and
    only when the record really goes by itself (`retention.automatic`: the option is
    on, the kind has a `purge`, the scheduler has the job and the administrators can
    be told). Until the modules give their kinds a `purge` and the scheduler takes
    `app.core.trash.JOBS`, nothing is removed automatically and the page says so.
  - *Removal for good.* "Видалити назавжди" (`DELETE /api/v1/admin/trash/{kind}/{id}`)
    and "Очистити все" (`POST /api/v1/admin/trash/purge-all`), administrators only,
    each behind a confirm dialog that names what goes. "Очистити все" takes only what
    its dialog counted: the records deleted up to `purge_until` of the list (sent back
    as `until`). A kind is purgeable only when its
    module gave it a `purge` (`TrashKind.purge`, with files through
    `delete_after_commit`); the other kinds are restored only and never removed
    automatically.
  - *The daily job* `core.trash_retention` (`app.core.trash.run_retention`) purges, per
    club and by the club's clock, what was deleted N days ago or earlier; one failing
    record is logged and audited and the rest go on. Seven days before, the
    administrators are told once a day at most (the event `TrashPurgeSoon` when a
    module receives it, and a letter through `core.mailer` when the club has mail; a
    missed day or a letter that could not be sent is made up for by the next notice).
    Nothing goes unannounced: a record goes only when a notice that reached somebody
    told about it at least 7 days before; with nobody to tell, nothing goes. On its
    first run for a club, and after the club switches the option on again or changes
    the days, the job removes nothing for 7 days and announces the backlog first. The
    audit log names the program ("Програма (автоматичне видалення)") instead of a
    person.
  - *Backups* are not touched: a purged record still exists in older backups until
    they rotate out.
- **Club options:** the settings of the whole club in one place ("Налаштування → Система
  → Загальні налаштування"), each with a line that says whom it affects, every change in the
  audit log. The first one is the club's time zone: the club's clock, not the server's,
  decides which day it is in every section (attendance, the schedule, the terms of
  memberships, certificates and policies, ages and birthdays, competitions, the
  cabinets), when reminders go out and when the quiet hours are; times on pages are
  shown in it. `SCM_TIMEZONE` is the zone of a club that did not choose one, and of the
  schedule of background jobs. API: `/api/v1/admin/options`.
- **Sessions:** every user sees the devices they are signed in on and can sign out
  everywhere else; an administrator can sign another user out on every device.
- **Password reset by e-mail:** "Забули пароль?" on the sign-in page sends a one-time
  link (30 minutes) to the account's address; the club's outgoing mail is entered once
  in Settings -> Зв'язок -> "Автоматичні листи".
- **Athletes:** profile with tabs and a large photo (drag-and-drop upload, square
  crop, EXIF stripped, thumbnails), disciplines including BJJ Gi / No-Gi, member clubs,
  identity documents, weight history with a chart, emergency contact required for
  minors, consent with a printable form, card and table views, fast search, filters,
  sorting, pagination, copy buttons next to values, CSV of hand-picked athletes with a
  choice of fields, and a progress history (weight, belts and ranks, achievements,
  timeline).
- **Sport:** BJJ belts and stripes with dates, sport ranks for grappling, pankration and
  MMA, federation memberships and annual fees, weight classes per discipline.
  "Атестація" (`/grading`) lists who is due for the next stripe or belt by the coach's
  own thresholds: months and attended trainings since the last promotion.
- **Competitions:** tournaments, registrations (with an insurance warning), results with
  place, fights and wins by method; medals and weight charts on the profile. Before a
  tournament, "Контроль ваги" compares each entered athlete's latest weigh-in with the
  limit of their weight class (from the class itself, such as "-77", or from the weight
  category table) and takes today's weight on the spot; a dashboard widget lists who is
  above the limit in the next 30 days.
- **Competition teams:** who goes to a tournament (roster and reserves), coaches and
  escorts, the travel plan, CSV export and a printable A4 list
  ([docs/teams.md](docs/teams.md)).
- **Attendance, memberships and payments, medical certificates, insurance** with expiry
  badges and dashboard widgets (details below).
- **Report builder:** filter athletes by any field, choose the columns, preview the
  table, save templates and download CSV (Excel-friendly, formula-injection safe).
- **Sharing between clubs:** a coach shares chosen athletes and chosen fields with other
  member clubs (read-only); CSV export and import move data between installations.
- **Data exchange between installations:** encrypted `.gce` packages with chosen
  athletes, fields and scans; preview with duplicates and diffs before import (below).
- **Two-factor authentication** (TOTP app codes + recovery codes) for every user,
  optionally required for admins (below).
- **Printable A4 athlete sheet** and **CSV import** (below), **backups**, Docker images
  for amd64 / arm64.
- **Contacts:** each coach or admin keeps a private list of useful people (helpers of
  the club and outside contacts such as a venue's IT administrator or security) and
  shares it with chosen colleagues (view or edit); see [Contacts](#contacts).
- **Notifications, Telegram and mail:** reminder rules with delivery to Telegram, e-mail
  and the in-app inbox; a Telegram section for conversations, channels, groups, posts
  and broadcasts; a mail client for work mailboxes (below).
- **Storage and cloud copies:** disk space monitor and an additional encrypted copy of
  files and backups in Google Drive (below).
- **Groups and schedule:** training groups ("Діти 7–10") with their athletes, coach and
  weekly hours; the week view opens the attendance sheet with the list of that group.
  A plan of the week says what each group works on.
- **Shop:** a catalogue of gear and club merchandise with photos, sizes and prices, and
  requests to order an item for an athlete; no stock counting and no payments. Athletes
  and parents see the catalogue in their cabinet and leave requests themselves. The
  whole catalogue can be imported from a CSV and a zip of photos, again when prices
  change.
- **Personal cabinet:** an athlete from 15, or a parent of a minor, gets an account by
  an invitation and sees their own data only: trainings and the plan of the week,
  attendance, membership, belts, tournaments, medical certificate, insurance. They can
  ask to change their name and contacts; a coach or an administrator confirms. The
  club's reminders reach the cabinet, and Telegram or e-mail when the person switches
  them on there.
- **Messages:** a thread between the club and each personal cabinet (a parent writes,
  the coaches of that athlete answer) and announcements for a training group, a member
  club or everybody.
- **Video lessons:** links to videos on YouTube or Google Drive, put into sections and
  addressed to all cabinets, a member club or a training group; a cabinet marks a lesson
  as watched, the staff sees how many did.
- **Injuries and restrictions:** a dated flag on the athlete ("не тренується до 20.12")
  shown on the profile, the attendance sheet and when a team is picked.
- **Club page:** "Про клуб" with a short description, history, address, phones, e-mail,
  site, Telegram, Viber, Instagram and the people to contact; every user reads it, an
  administrator edits it (and renames the club there).
- **Writing to the administrator:** a coach sends a message to the administrator of the
  installation from the program; the address is never shown, every message is kept.
- **Interface settings:** the administrator hides menu sections, widgets, filters and
  tabs for all coaches or for one coach (below).
- **Hints:** short guided tours of the main pages for a new user (skippable, per role)
  and a "?" button that shows them again; empty lists say what to do next.
- **User manual:** "Довідка" inside the application, in Ukrainian: what the program is,
  every section with steps, examples and pictures, a search, and the whole of it on one
  page for printing or saving as PDF. Each reader gets the chapters of their role and of
  the sections they can use. See [User manual](#user-manual).
- **Phones:** installs on the home screen of an Android phone or an iPhone (PWA) and has
  a layout for a narrow screen: a bar at the bottom, finger-sized controls, folded
  filters. See [On a phone](#on-a-phone).

Not built yet: see [Phase 2](#phase-2-extension-points) and the
[state of the requirements](docs/development/STATE.md).

## Quick start (no Docker)

Requires Python 3.12 (built with SQLite 3.35 or newer, as the ones from python.org and
uv are) and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                                   # install dependencies
python scripts/tailwind.py build          # build CSS (downloads the standalone Tailwind CLI)
uv run python -m app.cli db upgrade       # create / migrate data/scm.db
uv run python -m app.cli seed-demo        # optional, after setup: fake demo athletes
SCM_ENV=dev uv run uvicorn app.main:create_app --factory --reload
```

Open http://127.0.0.1:8000. API docs: `/api/docs` (after login; in production
off unless `SCM_API_DOCS_ENABLED=true`). JSON API: `/api/v1`.

### First run: register the club and its manager

On a fresh installation (no users yet) every page redirects to `/setup`. Enter the
one-time setup code, printed in the server log and stored in `data/setup-code`, then
the club name and the club manager (head coach / administrator). The manager becomes
the installation's super-admin, the only one (the database refuses a second; later
admins, also from `create-admin`, are ordinary ones); afterwards `/setup` is gone and the code file is
deleted. After the first sign-in the wizard asks where a second copy of the backups
should go (`/setup/storage`; "Пропустити" leaves it for later). The code is printed
only when it is created: if it is lost, read `data/setup-code`, or delete that file and
open `/setup` again for a new one. A "Перші кроки" checklist on the dashboard then
leads to adding coaches, disciplines and athletes. The CLI path still works for
scripted installs: `python -m app.cli create-admin` (asks for the club name on first
run; `--email` is required with `--password-stdin`, `--no-email` only for tests and demos). The wizard never appears on an installation whose data already has users (a
moved `data/` folder, a restored backup). Docker, NAS and VPS specifics:
[docs/deployment.md](docs/deployment.md#first-run-the-setup-wizard).

Administration lives in the **user menu in the top right corner** (the avatar and name):
"Налаштування клубу", shown to administrators only; this guide calls it *Settings*. The
same menu has everyone's own "Мої налаштування" (theme, hints, tours) with the tab
"Пароль і безпека" for the password and two-factor sign-in.

### Giving access to a coach

Settings → Користувачі й права → Користувачі → **"Запросити"**: choose the role (coach or administrator), a ready set
of permissions for a coach and the member clubs they work with, and the application
shows a link. Send it by messenger or e-mail. The person opens it, picks their own
username and password and is signed in at once; no temporary password changes hands. The
link works once and for 72 hours (`SCM_INVITE_HOURS`). It is shown right after it is
made and for ten minutes on that page (only a hash is stored): "Нове посилання" in the
list of waiting invitations issues another one and cancels the previous, "Скасувати"
withdraws the invitation. Invitations of an administrator who is removed, switched off
or made a coach stop working.

The link starts with the address in the administrator's browser. Opened as `localhost`
it works on that computer only (the page says so); open the application by its network
address, or set `SCM_PUBLIC_URL` to the address other people use. "Новий користувач"
(a username with a temporary password) is still there for accounts created by hand.

The sidebar is grouped ("Спортсмени", "Змагання", "Зв'язок", "Звіти й обмін", "Клуб"); a
group opens on click and the order of groups and entries depends on the role. The star
next to an entry pins it to the top of the menu.

"Пошук спортсмена" in the top bar (or Ctrl+K) finds an athlete from any page.

The home page ("Сьогодні") opens with shortcuts for what the user may do (mark attendance,
add an athlete, a new
membership) and what matters today: the trainings on the schedule, trainings recorded,
injuries and restrictions, birthdays, tournaments within a week, athletes above their weight class. Everything
follows the user's permissions and member clubs. Below are a handful of blocks;
"Налаштувати головну" lets each user choose their own set.

The first time a user opens the home page, the athletes, the tournaments, attendance,
the schedule or (an administrator) the users page, a short tour points at what is where:
a ring around the element and a card with a few sentences, "Далі" / "Назад", and
"Пропустити" or Esc at any step. Each role gets the steps for what it has on the page. A
tour starts by itself once; the "?" button in the top bar ("Допомога на цій сторінці")
starts the tours of the current page again and leads to the welcome tour and to the
page's chapter of the manual. "Мої налаштування" switch the automatic start off for the
user ("Запускати огляд сторінки під час першого відвідування") or show every tour again.
`SCM_TOURS_AUTO=false` switches the automatic start off for the installation.

## Deployment

Runs on a PC (with or without Docker), a Synology NAS (Container Manager) or a cloud VPS
behind Caddy with HTTPS. Multi-arch images (amd64, arm64) are published to
`ghcr.io/ostap87/club-manager`. See [docs/deployment.md](docs/deployment.md).

```bash
cp .env.example .env && mkdir data
docker compose up -d
docker compose logs app | grep "setup code"   # then open /setup in the browser
```

## Configuration

Everything is set by environment variables with the `SCM_` prefix: in a `.env` file next
to `docker-compose.yml` (or in the directory the application is started from), or in the
environment itself. [.env.example](.env.example) lists the variables an installation
normally sets, each with a comment; a commented line there shows an example value, not
always the default. Nothing has to be changed for a first start. The ones most often
touched:

| Variable | Default | What it is for |
| --- | --- | --- |
| `SCM_ENV` | `prod` | `dev`, `test` or `prod`; `prod` marks the session cookies `Secure` |
| `SCM_DATA_DIR` | `data` | the one directory with the database, uploads, backups and the generated secret key (`/data` inside the Docker image) |
| `SCM_COOKIE_SECURE` | follows `SCM_ENV` | `false` only for plain HTTP on a trusted local network, otherwise nobody can sign in there |
| `SCM_PUBLIC_URL` | unset | the address other people open the application at: used in invitation links, required for the password reset by e-mail |
| `SCM_TIMEZONE` | `Europe/Kyiv` | the zone of the schedule of the background jobs (backups, daily checks) and of a club that did not choose its own in "Загальні налаштування" |
| `SCM_BACKUP_ENABLED`, `SCM_BACKUP_CRON_HOUR`, `SCM_BACKUP_RETENTION_COUNT` | `true`, `3`, `14` | the nightly backup and how many of them are kept |
| `SCM_REQUIRE_2FA_FOR_ADMINS` | `false` | two-factor authentication is always obligatory for administrators, 14 days after the upgrade; `true`: at once, without these days |
| `SCM_MODULES` | every shipped module | the installed modules; one left out has no routes, menu or API at all |
| `SCM_NOTIFY_TELEGRAM_BOT_TOKEN`, `SCM_NOTIFY_TELEGRAM_BOT_USERNAME` | unset | the Telegram bot of the reminders and of the "Telegram" section |
| `SCM_NOTIFY_SMTP_*` | unset | the club's outgoing mail; usually entered on Settings -> Зв'язок -> "Автоматичні листи" instead |
| `SCM_CLOUD_GOOGLE_CLIENT_ID`, `SCM_CLOUD_GOOGLE_CLIENT_SECRET` | unset | the OAuth client for the copies in Google Drive |

What a club changes in everyday work (modules per club and role, permissions, the
interface, reminder rules, the club's mail, the second copy of the data) is set in the
application, in "Налаштування клубу" of the user menu, not in the environment.

## Backups

Daily automatic backup of `data/` (SQLite snapshot + uploads) into `data/backups/`,
manual backups from Settings → Резервні копії та дані → "Резервні копії" or `python -m app.cli backup create`,
and restore with `python -m app.cli backup restore <zip> --yes`. See
[docs/backup-restore.md](docs/backup-restore.md).

**Where the data is stored** (`/setup/storage`; the last step of the first-run wizard,
later Settings → Резервні копії та дані → "Місце на диску" → "Де зберігаються дані"; the installation's owner only). The
page shows the data folder and its free space and takes a place for a **second copy**:
another disk, a USB drive, a network share or a folder a desktop cloud client keeps in
sync. The application makes its own folder there, `<club> — Sport Club Manager`, copies
the existing backups into `backups/` and then every new one, keeping as many as it keeps
locally, in the background. A place on the same disk gets a warning; a place that went
away is reported on the page and never fails the backup itself. The copies are plain zips like the local
ones. The same page leads to the Google Drive copy. In Docker the place must be a
mounted volume. API: `GET` / `PUT /api/v1/admin/storage-location`, `POST .../copy`.

## Change log: medical details and notes

The audit log ("Налаштування → Система → Журнал змін", `GET /api/v1/admin/audit`, the home
block "Останні зміни", "Історія" of the athlete profile) records that a medical detail
or a note about a person changed, never its value: the issuer, note and scan of a
medical certificate, the title and note of a restriction, the notes of an athlete, of a
weight entry and of an insurance policy (`__audit_private__`). A scan shows as "файл
додано / замінено / видалено", never its storage key. Old entries that still hold such
values are masked when read.
The head administrator's button "Експортувати список (CSV)" (`GET /admin/audit/export`,
the page's filters) downloads the filtered log as CSV for Excel (UTF-8 with BOM, `;`):
time, who, action, section, record and the labels of the changed fields, never values or
device addresses. More than 10 000 rows: nothing is downloaded and the page says so.

* Upgrade (migration `core_0011`): the values already stored in the log are removed
  once, and one "redact" entry in each club's own log says how many of its entries
  held such a value and which fields. They cannot be restored, and earlier backups still
  hold them. **Take a backup before you upgrade** (`python -m app.cli backup create`;
  `deploy/windows/update.cmd` does it as its first step). `deploy/windows/run.cmd` (the
  autostart task), the Docker entrypoint and `db upgrade` itself apply migrations on
  start without a backup: after a `git pull`, run `update.cmd` or take the backup by hand
  before you restart.

## Attendance

`/attendance` marks a training session in a few clicks: pick the club, date and
discipline, tick athletes (large checkboxes, "all present" / "clear", keyboard: arrows,
Space, E for excused) and save; opening the same club / date / discipline re-opens the
session. History with filters is at `/attendance/sessions`. The athlete profile shows the
last three months (count, %, per-month bars); reports get "visits in 30 days", "last
visit" and a "no visits for N days" filter. Coaches with *propose* mark today directly,
while edits of past sessions go to the admin as change requests. API:
`/api/v1/attendance`.

**QR attendance.** Every athlete has a personal QR code: staff who may read attendance and
contacts print it as a card from the profile (`/attendance/codes/<athlete>`; "Створити
новий код" replaces a lost one at once), and the athlete or a parent sees it in the
personal cabinet. An administrator creates an entrance device for a member club at
`/admin/attendance-devices`: a long random link, shown once, that opens the scan page on a
tablet or a computer without signing in, and that can be switched off, replaced or deleted.
A USB or Bluetooth scanner (it types the code and Enter) always works; the camera is
offered where the browser has `BarcodeDetector`; nothing is loaded from the internet. A
scan marks the athlete present at the training of their group that is on now (from 30
minutes before the start to the end) on the same sheet the coach opens, where the mark
carries a small "QR". The device shows only a first name with the first letter of the
surname, the training and the result; an unknown or replaced code, an athlete who is
paused, left or deleted, another club's code and a second scan write nothing. The first
scan records the training, so the coach's sheet of it then shows the rest of the group as
absent (a sheet nobody recorded shows everybody present). Once the coach has changed or
removed a scan's mark, the same card no longer changes it. Every scan is in the audit log,
except scans over the rate limit. API: `/api/v1/attendance/codes/<athlete>` (+ `/renew`),
`/api/v1/attendance/devices`. Details: [docs/architecture.md](docs/architecture.md).

## Today: the coach's page on a phone

`/today` ("Сьогодні") is where a coach starts (`/` leads there): the trainings of the day by
the schedule, the coach's own first. A tap opens a training, a tap on an athlete marks
"present", the next one "absent"; the button at the right is «Поважна причина». Every tap is
saved at once. «Решта присутні» / «Решта відсутні» mark those who have no mark yet.

- **Badges** next to an athlete come through `athlete.flags`, each with its own right: no
  valid certificate (`medical`), a debt (`membership.payment`, and the tab «Боржники» not
  hidden), a used-up membership (`membership`), a restriction (`athlete.restriction`), a
  newcomer (`trial`), a birthday. A badge the user may not see is neither in the page nor in
  the API.
- **Quick actions:** «Сканувати QR» (the coach's phone reads the athletes' QR cards for this
  training; it needs HTTPS and a browser with `BarcodeDetector`), and the actions other
  modules offer through `training.action`: «Додати пробного».
- **Rights:** the levels of `attendance` and the coach's member clubs, as on `/attendance`.
  Hiding "Відвідуваність" from a coach does not switch off "Сьогодні"; its own switch does.
- **Start page:** Settings → Система → Що бачать тренери, «"Сьогодні" відкривається
  першою», for all the coaches or for one. The home page stays at `/?home=1`.
- **API:** `GET /api/v1/today`, `GET /api/v1/today/training?source=&time=`,
  `POST /api/v1/today/marks`, `/rest`, `/scan`. Module `today`; it has no tables.

## User manual

"Довідка" (`/help`, at the bottom of the menu for every role) is the manual for the people
who use the application: administrators, coaches, athletes and parents.

- **Contents and search.** Chapters are grouped the way the menu is; the search box finds
  a chapter by any word of its text.
- **The right chapters for the reader.** A coach does not get the chapters about access
  rights and backups; a parent gets only what concerns the personal cabinet. A chapter
  about a module disappears when the module is switched off for the club or the role,
  hidden from the person, or when the person has no access to its section.
- **From the page to its chapter.** The "?" button of a page has "Довідка про цю
  сторінку", which opens the chapter that explains that page.
- **On paper.** "Друк або PDF" (`/help/print`) shows everything the reader may see on one
  page; the browser's print dialog prints it or saves a PDF.
- API: `GET /api/v1/help`, `GET /api/v1/help/{slug}` (Markdown and HTML of a chapter).

The chapters are Markdown files next to the code they describe
(`app/core/help/content/uk/`, `app/modules/<module>/help/uk/`), the pictures are made by
`scripts/manual_shots.py` from demo data. How to write and check a chapter:
[docs/manual.md](docs/manual.md).

## On a phone

The application is a web site that also works as an icon on the home screen (a PWA):
no app store, the same address, the same sign-in.

- **The screen.** On a narrow screen the first entries of the menu sit in a bar at the
  bottom (the order follows the role; an entry pinned with the star comes first), the
  rest is behind "Меню". Buttons and fields are finger-sized, filters of the athlete list
  fold into one line, the athlete profile starts with a compact header, wide tables scroll
  sideways, and messages come down from the top so they never cover the save button.
  Export, import and printing stay on the desktop.
- **The icon.** *Android (Chrome, Edge):* the application offers "Встановити" by itself;
  later it is in the menu as "Встановити на пристрій". *iPhone, iPad (Safari):* Share →
  "На початковий екран"; the offer explains it. The icon opens the club full screen. It
  is the program's icon, not the club's logo (the manifest is public and read before
  sign-in); its name is the club's name (one club in the installation), or
  `SCM_APP_NAME`.
- **HTTPS.** The full thing needs an `https://` address (or `localhost`): Android
  installs a web application only from one, and no browser keeps the interface on the
  device or shows the "no connection" page without it. On plain `http://192.168...`
  inside the gym's Wi-Fi the site works the same in the browser; an iPhone can still add
  the icon and open it full screen, Android adds a shortcut that opens in the browser.
  Use the [Caddy](docs/deployment.md#cloud-vps-with-caddy-https) or
  [Tailscale](docs/deployment.md#windows-pc-with-tailscale-funnel) setup.
- **Without a connection.** The device keeps the files of the interface only (styles,
  scripts, fonts, icons), so pages open fast on a weak connection. Data is never stored
  on the phone: when the server cannot be reached, a page says so and offers to try
  again. Nothing can be entered offline.

## Memberships

Plans (price, months or number of sessions) are managed in Settings -> Довідники -> "Тарифи абонементів".
`/membership` lists current memberships by tab (active, expiring, expired, used up,
debtors) with club and plan filters, a payment dialog and "renew", which pre-fills the
next period. Debt = price − sum of payments (cash, card, transfer, other; no payment
gateway). "Оплати за місяць" (`/membership/summary`) adds up one month: what came in by
method, member club and plan, the change against the month before, today's debt and who
has not paid, with a CSV of the payments for administrators. Payments have their own permission (`membership.payment`). Reports get status,
valid-until and debt columns and a debtors / expired filter. API: `/api/v1/membership`.

**Trainings counted against a membership.** A plan may have a number of trainings; a
membership issued from it gets its own number (a snapshot, like the price: changing the
plan later does not change memberships that exist) which can be corrected on the
membership, together with "Використано раніше" (trainings used before the club started
to count them here). What is used is never stored: it is counted every time from the
attendance marks, so a corrected mark, a deleted or restored training and a changed term
show up at once and nothing can be charged twice.

* One training is used by every "Присутній" mark of the athlete on a training (not
  deleted) whose date is inside the membership's term, both days included. "Відсутній"
  and "Поважна причина" use nothing.
* Two memberships of one athlete with numbers of trainings and overlapping terms: a
  training is taken from the one that ends earlier (then starts earlier, then was issued
  earlier) while it has trainings left, then from the next one valid that day. A training
  nobody can take is "понад абонемент" (over the limit) of the latest-ending one valid
  that day, so after a renewal the excess shows on the current membership. A present
  mark is never refused because of a membership.
* A membership by time only takes no part in the count and looks as before; it stays by
  time until a number is entered on it, also when its plan gets a number later. A club
  with no plan and no membership with a number of trainings sees no new tab, column or
  widget row.
* States, first match wins: expired (by the end date with the freeze periods, below),
  used up ("Вичерпаний": nothing left), frozen (a freeze period covers today), expiring
  (7 days or fewer, or 1-2 trainings left of a membership somebody has trained on: a
  fresh pass for one or two trainings is not "expiring"), active.
* The numbers are on the list (column "Залишилось тренувань", tab "Вичерпані"), the
  membership page (with the list of the trainings used, for those who may also read
  attendance), the athlete profile, the cabinet card, the dashboard widget and, as chips,
  on the attendance sheet (one or two left; used up; this day's mark is over the limit).
  Reports get total / used / left columns and a "used up" filter value. The reminder
  "membership expiring" also tells, once each, that a membership is running low and that
  it is used up: once per membership, kind and number of trainings (raising the number
  lets it run low again; a sheet filled in late does not repeat the notice), whichever
  rule finds it, and only while it is news (within three days of the training that did
  it), so a recipient added later is not told about last month.
* "Продовжити" starts the next membership the day after the old one ends. For one used
  up before its last day it starts on the day of the first training over the limit (the
  new membership is then charged with the excess), or today when there was none. While
  the old one has a freeze nobody has ended, its last day (and the proposed start) moves
  every day: the form warns about it and links back to the membership; nothing is
  blocked.
* A count reads the attendance of the days covered by the memberships asked about and
  by those overlapping them, not the athlete's whole history; the reminder rules of one
  scan share one count.
* Reading the numbers needs `membership.read`; changing the number or "used before"
  needs `membership.update` (a coach with *propose* sends a change request). The number
  cannot be lowered below what is used.
* With the attendance module switched off for the club nothing is counted: a membership
  shows its number and a note.
* API: a membership has `sessions_total`, `sessions_before`, `sessions_used`,
  `sessions_left`, `sessions_over` (all null for a membership by time only; the last
  three null while attendance is off) and the state `used_up`; `POST` / `PATCH` accept
  `sessions_total` and `sessions_before`.
* Upgrade: memberships that exist get the number of their plan with nothing used before;
  the count for them starts from the attendance marks already recorded inside their term.

**Freezing a membership.** A freeze is a period with a first and a last day, entered on
the membership's page (block "Заморожування"): "Заморозити" adds the first one ("Додати
період", a quiet button, once the membership has periods), a period is corrected in
place, and the history of all periods stays on the page.

* The frozen days are not days of the term: a membership is valid through its entered
  end date plus the frozen days. The entered end date, the price and the payments never
  change; the longer term is computed every time, so a corrected or removed period shows
  at once and no period is counted twice. Every screen, the state, the lists and their
  order, the reports, the reminders and the daily `MembershipExpiring` event go by the
  computed end date.
* A period with a last day counts whole (a planned one too). A period without one is
  open: it counts from its first day through yesterday, so the end date moves one day
  every day, and the membership is "frozen", never "expired", while it runs.
  "Завершити заморожування" makes yesterday the last frozen day (today is a day of the
  membership again; the end date stays where it was). Ending a freeze that started today
  (it has frozen no day yet) takes the period away instead: it goes to the trash. A
  period that has not started is not running and is not ended (no button; the API
  answers 422): it is corrected, or removed by an administrator.
* The periods of one membership do not overlap, and an open one is the last. Only the
  first day of a period must lie inside the term (as the earlier periods have made it);
  its last day may pass the entered end date. Changing the dates of a membership so that
  a period would start outside them is refused.
* A later period may fit the term only because of an earlier one (it starts in the days
  the earlier one added). The earlier one then cannot be made shorter, ended or removed
  until the later one is corrected or removed. The refusal names the period in the way,
  where the user acted: in the form of the period being saved or removed, under the
  button "Завершити заморожування"; an overlap names the period it runs into. The API
  answers 422 with `errors` and `period` (`start_date`, `end_date` of that period).
* Which membership of an athlete is the current one (the list, the profile, the cabinet,
  the widget, the reports, the reminders, the daily event) goes by the last day that
  does not depend on today: the entered end date plus the periods that have a last day,
  as in the trainings count. A freeze nobody has ended on an old membership therefore
  never overtakes the membership issued after it.
* A training on a frozen day is not charged to the frozen membership, not even as one
  over its limit: another membership with trainings valid that day takes it, or nobody
  does. The attendance sheet of a frozen day shows the chip "Абонемент заморожено",
  unless another membership of the athlete (with trainings or by time) is valid that
  day; a present mark is never refused.
* The reminder "membership expiring", for the staff and for the cabinets, and the daily
  `MembershipExpiring` event around a freeze: when every period has a last day the end
  is certain, so the reminder goes out on its day by the computed end date also when
  that day is frozen, and says until when the membership is frozen. A period without a
  last day, running or planned, makes it silent (nobody knows the end; the date the
  arithmetic gives is known to be wrong and would repeat every day). Once the latest
  freeze is over and fewer days are left than the rule asks for, the reminder is sent
  then, however long ago the freeze ended (a return may be recorded late); a term that
  is over is never told. It is told once per membership, rule and last day; the event
  once per membership and last day.
* "Used up" is told also while a freeze runs (the state says "used up", which comes
  before "frozen"); "running low" is not (the state says "frozen"). Trainings given back
  by a freeze entered later can be used up again, and that is told again.
* Who: adding, correcting and ending need `membership.update` (a coach with *propose*
  sends a change request of the kind "Заморожування абонемента", checked again when it
  is approved). Removing a period is for administrators; it is restored from the trash
  if it still fits between the other periods. Every change is in the audit log.
* The club option `membership.freeze` ("Заморожування абонементів" on "Загальні налаштування",
  on by default): when off nobody adds, corrects, removes or restores a period, on the
  page and in the API (422, `errors._`). The periods that exist stay in force and stay
  visible, and a running one can still be ended. One that a later period depends on
  cannot: the later one is out of reach while the switch is off, so the refusal (still
  422 with `period`) says that freezing is switched off and that an administrator can
  switch it on in "Загальні налаштування" to correct the later period. The switch itself is
  not loosened.
* The cabinet shows that the membership is frozen, since when and until when, and the
  end date with the frozen days. Nothing can be frozen from there.
* API: a membership has `effective_end_date`, `frozen_days`, `frozen` (a period covers
  today; computed, it cannot be set), `frozen_until` and, when one membership is asked
  for, `freezes` (`id`, `start_date`, `end_date`, `reason`, `days`, `state`: `current` /
  `planned` / `past`). `GET` / `POST /api/v1/membership/{id}/freezes`, `PATCH` and
  `DELETE /api/v1/membership/freezes/{freeze_id}`, `POST .../freezes/{freeze_id}/end`.
  `end_date` stays the entered date. `POST` / `PATCH` of a membership no longer accept
  `frozen`.
* Upgrade (migration `membership_0003`): the "Заморожений" flag had no dates, so nothing
  is extended for the past. A flagged membership gets an open period that starts on the
  day of the upgrade (the club's day), or on its own first day when that is still to
  come; a flagged membership whose term is already over gets none and is expired.
  Change requests that were pending at the upgrade still carry the flag. A proposed new
  membership is approved as before: not frozen (nearly all of them) it is simply
  issued; asked for frozen, it is issued with an open period from the day of the
  approval (refused while freezing is switched off). A request to unfreeze ends the
  period that runs. A request to freeze an existing membership cannot be approved any
  more: reject it and freeze the membership on its page.

## Monthly summary

`/summary` ("Підсумок місяця", menu "Звіти й обмін", and a tile on the home page) shows
one month of the club on one page, each figure with its change against the month
before: **athletes** active at the end of the month, new (added in the month) and left
(their status became "Вибув" in the month, read from the change log); **attendance**
(trainings held, "Присутній" marks, the average per training, the five who came most;
while the attendance module is on); **money** ("Отримано за місяць" and "Борг на
сьогодні", the figures of "Оплати за місяць"; while memberships are on and the viewer
may read memberships and payments). Default: the previous full month in the club's time
zone; the picker offers the current month and the 24 before it. Other modules add cards
through the extension point `summary.section`. Module `summary` (switchable per club);
permission resource `summary` (read: coaches start at `none`); a coach sees only the
figures of his member clubs and only the sections his rights open; the personal
cabinet never sees it.

The club options "Надсилати підсумок місяця" (off by default) and "Хто отримує підсумок
місяця" (administrators, or also the coaches with the right) send the previous month on
the 1st at 08:00 of the club's time (job `summary.monthly`, every 15 minutes; a
machine that was off on the 1st catches up until the end of the 7th): by
e-mail through the club's mail (`app.core.mailer`; nothing without it) to recipients
with an address, and to Telegram through the delivery queue of the notifications module
for those who chose Telegram. Each recipient gets the figures he may see himself;
totals and a link only, never names, contacts or money of one athlete. A month is sent
at most once per club (recorded in the audit log as `summary_auto` before it goes).
"Надіслати зараз" (administrators) sends the shown month again and is audited
(`summary_send`). API: `GET /api/v1/summary?month=YYYY-MM`,
`POST /api/v1/summary/send?month=YYYY-MM` (administrators).

## Club expenses

`/expenses` ("Витрати клубу", menu "Клуб"; module `expenses`, switchable) records
what the club paid: the day (not in the future), a category, the amount in the
installation's currency (`SCM_CURRENCY`), a note and a scan of the receipt (JPEG, PNG,
WebP or PDF within the upload limit, stored under `uploads/<club>/expenses/`, so it is in
every backup). The
standard categories (оренда, обладнання, турніри, зарплати, інше) are created the first
time somebody who may record expenses opens the section; the club renames them, orders
them, switches them off and adds its own. The page shows one month: the total (the exact
decimal sum of the records), the month before, the sums by category, the records and the
CSV. Records in another currency (the setting was changed) are listed and not added up.

Permission resource `expense`: administrators only by default, for every role and every
ready-made set of rights; "read" shows, "write" records, changes and exports; deleting is
an administrator's and soft. The module adds the card "Доходи й витрати" to the monthly
summary and its letter (extension point `summary.section`) for viewers who may read
expenses; the income (the payments received) and the difference are shown to
administrators only, because a coach sees the payments of the coach's own member clubs
while expenses belong to the whole club.

API: `GET/POST /api/v1/expenses` (`?month=YYYY-MM&category_id=`),
`GET/PATCH/DELETE /api/v1/expenses/{id}`, `GET/POST/DELETE /api/v1/expenses/{id}/receipt`,
`GET/POST /api/v1/expenses/categories`, `PATCH /api/v1/expenses/categories/{id}`,
`GET /api/v1/expenses/export.csv`.

## Medical certificates

`/medical` shows certificates by tab (expiring within 30 days, expired, missing, all)
with a club filter. Scans are uploaded by drag and drop: images are re-encoded without
metadata, PDFs are kept, and files are served only to users who may read the athlete.
Coaches with *propose* send new certificates for approval; a rejected proposal's scan is
deleted. Reports get status and valid-until columns and a status filter. API:
`/api/v1/medical`.

The membership and medical modules provide `jobs.daily_check(session)`, which publishes
`MembershipExpiring` / `MedicalCertExpiring` once per item. Both run as scheduled jobs
every day in `SCM_TIMEZONE` (the installation's time zone; which day "today" is inside
the check is each club's own, by the zone it chose in "Загальні налаштування"):
`membership.daily_check` at 06:10 and
`medical.daily_check` at 06:15. To run one by hand: `python -m app.cli jobs run
membership.daily_check` (see `jobs list` for all jobs).

## Printable athlete sheet

The profile's "Print" button opens `/athletes/{id}/sheet`: an A4 page with the photo,
personal data, contacts, belts and ranks, federation memberships, medical certificate,
insurance and recent results, ready for tournament registration. A tournament page
prints the sheets of all registered athletes at once (`/athletes/sheets?ids=...&tournament=<id>`,
one per page), including the insurance for that event. Blocks follow the reader's permissions; modules add blocks through the
`athlete.sheet_section` extension point.

## Competition teams

"Команди на змагання" (`/teams`) plans a trip to a tournament. Pick a tournament and the
team gets its name, dates and place; add athletes with a search and filters (member
club, discipline, weight, age group) and multi-select, and edit status, weight class and
age category right in the table (entries from the tournament's registrations are
prefilled). Add head coach, seconds, medic, driver (users or just a name and a phone) and
an ordered travel plan: departure, transfers, accommodation, weigh-in, competition and
return, each with time, place, transport, a map link and optionally only some people.
The "Документи" block downloads one CSV (roster, staff, logistics; UTF-8 with BOM, `;`)
and opens a printable A4 list with a signature line; "copy roster as text" is for
messengers. Coaches work only with teams of their member clubs and see only athletes they
may see: others are counted ("1 athlete hidden") in the page, the CSV and the print.
Only admins delete (soft delete, restore). Next trips appear on the dashboard and on the
athlete profile. Details: [docs/teams.md](docs/teams.md).

## CSV import

`/athletes/import` (button "Імпорт" on the athletes list) loads athletes from a CSV
(UTF-8 or Windows-1251, `;` `,` or tab). Columns are matched by the Ukrainian labels used
by the export, by field keys or by common aliases; a template is available at
`/athletes/import/template.csv`. The preview shows for every row whether it will be
created, sent for approval (coach with *propose*), left out as a possible duplicate
(see below; a tick in the row imports it anyway) or rejected with the reason (for example a minor without an emergency
contact). Nothing is written until "Import" is confirmed; the import is audited. API:
`POST /api/v1/athletes/import?dry_run=true` (multipart `file`; `confirm_line` or
`confirm_duplicate=true` for the rows that are other people).

## Possible duplicates

Creating, editing, importing or proposing an athlete looks for others in the club with
the same phone (normalised), e-mail, or last name + first name + birth date (case,
apostrophes, spaces and hyphens ignored); an edit checks only what it changed. The person
opens the existing athlete or confirms "це інша людина". The API answers 409 with
`duplicates` and saves with `confirm_duplicate=true`. Deleted athletes are matched too;
only an administrator sees them, with a button to restore. A match the viewer may not see
is only `hidden_match: true`, without any data. A confirmation is in the change log
(`duplicate_confirmed`, ids and reasons only).

## Profiles and coaches

Every user edits their own profile at `/me`: a square-cropped photo, bio, hobbies and
contacts (phone, e-mail, Telegram, preferred channel, date of birth); the password is
changed at `/account/password`. `/coaches` shows coach cards (toggle "show former
coaches"); a card lists current and past assignments and athlete counts per club, only
for clubs the viewer may see. Assignments (member club, disciplines, free-text groups,
since / until) are kept as history and managed by an admin in Settings ->
Coaches; a coach edits only their own profile. Athlete profiles get a "Coaches"
section. Permissions: `coach` (cards), `profile` (other users' contacts). API:
`/api/v1/profiles/me`, `/api/v1/coaches`, `/api/v1/coach-assignments`.

## Interface settings

The administrator decides what coaches see in **Settings → Система → Що бачать тренери**:

- any menu section and dashboard widget;
- the athletes filter panel or single filters, and the member-club tabs;
- the membership list tabs and filters.

There is a club default for all coaches, and an exception per coach. A hidden part is
unavailable, not only invisible:

- its pages and API answer 404;
- hidden filters and tabs are ignored when passed by hand.

Administrators always see everything.

Two more admin tabs:

- **Вікові групи:** edit the age groups used by filters, badges, reports and team
  pickers.
- **Дисципліни:** a discipline switched off there disappears for coaches everywhere.

Details: [docs/interface.md](docs/interface.md).

## Two-factor authentication

Any user turns on 2FA at `/account/2fa` (linked from the password page): scan the QR
code (generated locally, no internet needed) with an authenticator app, confirm with a
6-digit code and save the 10 one-time recovery codes (shown once, "download as .txt").
After the password the login asks for the app code (one time step of tolerance, a code
works once) or a recovery code; failed codes count towards the normal login lockout and
a half-finished login expires after 5 minutes (30 minutes when the user is setting 2FA
up for the first time during sign-in). Disabling needs the password and a code, and so
does moving to another phone; new recovery codes need a current app code. Administrators
must use it: they have 14 days after the upgrade, with a reminder on every page, then the
setup comes right after the password. `SCM_REQUIRE_2FA_FOR_ADMINS=true` skips these days.
The club option «Обов'язковий другий крок для працівників» asks the same of the coaches.
Resets: the super-admin for anyone, a club
admin for users of the club without administrator rights (`/admin/2fa`; who may change
an account's sign-in data is decided in `app/core/rbac/account_scope.py`), and
`python -m app.cli reset-2fa --username NAME` on the server itself (on Windows
`deploy/windows/reset-2fa.cmd NAME`, with Docker
`docker compose exec app python -m app.cli reset-2fa --username NAME`) for a locked-out super-admin (and
`reset-password --username NAME` for a lost password, see [Password reset](#password-reset)). Secrets are
stored encrypted with a key derived from the app secret key: keep `data/.secret_key`
when moving (see [backup-restore.md](docs/backup-restore.md#what-is-in-a-backup)). API:
`/api/v1/auth/2fa` (status, setup, confirm, verify, recovery-codes, replace, disable, users).

A sign-in from a new device is told to the person in the program, by mail and in
Telegram, with the button «Це не я» (`app/core/auth/devices.py`). «Це не я» about any new
device puts back the address and the Telegram chat set from every new device nobody
vouched for, and the link for a new password never goes to such an address or chat; the
other new devices keep their notices and are named on the page and in the message. One
account without two-step sign-in takes `SCM_NEW_DEVICES_PER_DAY` (10) new browsers a day; a
browser it knows always works and is never pushed out of the list, a sign-in that passes
the second step is neither refused nor counted, and «Це не я» from a known device frees the
day. The refusal (after the right password only) offers a letter to the account's address
with a link that lets that one browser in: once, within 30 minutes, at most three letters a
day (`app/core/auth/device_pass.py`). A temporary password, `reset-password` and a reset of
two-step sign-in first put back an address or a Telegram chat that a new device nobody
vouched for had set, and say which address the account has. An administrator who changes
somebody's address ends that person's sessions and earlier links. Wrong sign-in tries lock the login name for
`SCM_LOGIN_LOCKOUT_MINUTES`; a browser the account knows is judged by its own tries, so
guessing elsewhere does not keep its owner out, and the message says how long to wait.
Switching two-step sign-in on and changing the account's address end its other sessions.
Changes of rights and
accounts, bulk downloads of personal data and backups ask for the password or a code once
more when the session has not confirmed it for 10 minutes; an API client gets 403
`{"detail": "confirmation_required"}`, sends `{"secret": "..."}` to
`POST /api/v1/auth/confirm` and repeats the request (`app/core/auth/confirm.py`).

## Password reset

Every account may have its own e-mail address: the person sets it on "Пароль і безпека"
(`/account/password`, confirmed with the current password; the old and the new address are told of
the change), an administrator on the user's page, an invited person when creating the
account. The address is lower-cased and may belong to several accounts (a coach who is
also a parent).

"Забули пароль?" on `/login` asks for the login name or the address and always answers
the same way, whether an account matched or not. Each matching active account gets a
link to `/password/reset/<token>`: random, stored as a hash, valid for 30 minutes
(`SCM_PASSWORD_RESET_MINUTES`), usable once; a newer request cancels the older link. One
letter per address lists every account with its own link. At most 3 requests per
account and 10 per network address in an hour (`SCM_PASSWORD_RESET_PER_ACCOUNT`,
`SCM_PASSWORD_RESET_PER_IP`); beyond that nothing is sent. Anybody who knows a login can
ask for links to it: each request replaces the open link and three use up the hour, so
an owner who gets several letters uses the newest one, or waits an hour. The only
administrator who cannot wait uses `python -m app.cli reset-password` (below). A link
stops working as soon as the password, the address or the account changes (also a
temporary password set by an administrator, deactivation or deletion). A person in
several clubs gets the letter from the oldest club whose mail is set up; an administrator
only from a club they administer. A reset sets the new password
(the usual rules), signs the account out on every device, clears the lockout after
wrong passwords, is audited (`password_reset_by_link`; older entries say
`password_reset_by_email`) and is confirmed by a letter and in Telegram.
Two-step sign-in stays on. The token is kept out of the access log and the `Referer`.

**Telegram as a second channel.** When the notifications module is on for the club and
the person linked a private Telegram chat in "Мої сповіщення", the same single-use link
(one token, the same expiry and limits) is also sent to that chat, through the core's
`core.reset_channel` extension point; the answer on the page is the same whether the
account exists or not. A link code is given only for the account's current password
(`POST /api/v1/notifications/telegram/link` and `/api/v1/my/notifications/telegram/link`
take `current_password`; a wrong one gets the same 400 as `PUT /api/v1/auth/email`), so
a borrowed session cannot add a recovery channel. Only a private chat can be linked (a
code sent in a group stops working), and linking a chat is reported by a letter to the
account's address. Unlinking the chat, linking another one or `/stop` cancels the links
already sent. E-mail is the minimum: an administrator's address can
be replaced but not removed (`create-admin` needs `--email`), and the password page
tells a person without an address that the password cannot be recovered.

The feature is on only while both are true: `SCM_PUBLIC_URL` is set (links are never
built from the request's `Host` header) and the club's mail is set up. The mail is
entered once by the super-administrator in Settings -> "Зв'язок" -> "Автоматичні листи"
(`/admin/club-mail`): a provider preset (Gmail fills `smtp.gmail.com:587`, STARTTLS),
the club's address, the app password and a sender name, plus "Надіслати пробний лист"
to the administrator's own address. The password is write-only and stored encrypted
with a key derived from the application secret; a change of server, port, encryption or
login needs it typed again, so it is never sent anywhere else. An administrator with the
`admin.options` right sees these settings and sends the test letter, but does not change
them. "Без шифрування (лише локальний сервер)" may be saved without a password: then the
server is used without a login. `SCM_NOTIFY_SMTP_*` on the server, when set, wins and the page is read-only. Reminders by e-mail use the same settings
([docs/notifications.md](docs/notifications.md#e-mail-smtp)).

**A link sent by an administrator.** On the user's page an administrator with
`admin.users` "write" sends the owner of the account the same link ("Посилання для
скидання пароля"; `POST /api/v1/admin/users/{id}/reset-link`): to the account's address and
the linked Telegram chat, never to the administrator, who only sees where it went. The
rules above apply (one use, 30 minutes, a newer link cancels the older one, two-step sign-in
stays). The link is sent at once, so a refusal of the mail server is shown. The person's
limit per hour is shared with their own requests; the administrator's 10 per hour are
counted per administrator, not per network address. An account of an administrator (or of a
coach with the administrator's powers) is the super-administrator's to reset, one's own
excepted. The change log gets `password_reset_link` without the link and the address, and
`password_reset_link_failed` when no channel took it: such a link is dropped and does not
count for the person.

**A person who becomes an administrator** (the role, or the administrator's powers of a
coach) starts with a new password: the super-administrator confirms that the account's
address is the person's own, the old password, sessions, waiting links and the linked
Telegram chat stop working, and the page sends the link for a new password at once. When it
cannot be sent, the page asks for a temporary password. In the API `confirmed_email` carries
the confirmation, and the caller sends the link. Audited as `sign_in_renewed`. Accounts that
are administrators already are not touched.

Without mail, an administrator still sets a temporary password on the user's page, and
`python -m app.cli reset-password --username NAME` gives a locked-out super-admin a
temporary password (printed once, to be changed at the next sign-in; audited) and ends
the lockout after wrong passwords.
API: `POST /api/v1/auth/password/forgot`, `POST /api/v1/auth/password/reset`,
`PUT /api/v1/auth/email`, `POST /api/v1/admin/users/{id}/reset-link`,
`GET|PUT /api/v1/notifications/club-mail`.

## Data exchange

"Обмін даними" (`/exchange`) sends athletes to another installation as one file:
choose athletes, fields (the sharing vocabulary, only what you can read) and scans,
optionally save the choice as a preset, set a passphrase (mandatory for documents,
medical and insurance data and scans) and download a `.gce` package. The receiving side
uploads it, sees new athletes, possible duplicates (earlier import of the same athlete,
or name + birth date) with a field-by-field diff, picks create / update / skip per row
and the member club for new athletes, and imports through the normal permissions
(`write` applies, `propose` creates change requests). The import is stored row by row:
a row that fails is counted as an error and does not undo or stop the others, and an
import that the database interrupts keeps what it stored, remembers which rows those
were and goes on with the rest when it is started again with the same package.
Permission `exchange`: read = see
the page, write = export and import. Package format, checks and the
`exchange.field_handler` extension point: [docs/exchange.md](docs/exchange.md). API:
`/api/v1/exchange`.

## Notifications

Reminder rules (`/notifications/rules`) send, at a chosen time, reminders about
tournaments, birthdays, expiring medical certificates, insurance and memberships,
membership debts and custom dates, N days ahead, filtered by member club and discipline,
plus congratulations on medals. Recipients: club Telegram groups / channels and e-mail
addresses (set up in Settings -> Notifications, with a "send test message"
button and the delivery log), chosen users and extra e-mail addresses. Admins manage
all rules; a coach with `notification: write` manages rules of their own clubs and gets
data only about athletes they may see. Each user chooses kinds and channels and links
Telegram at `/me/notifications`; in-app notifications are at `/notifications`, and the
bell in the top bar shows the unread count. A rule may also remind the personal cabinets
of the athletes it is about (see [Reminders in the cabinet](#reminders-in-the-cabinet));
the module therefore needs the `portal` module to be installed.

A member club (branch) that is deleted or switched off produces no reminders: a rule
limited to it and a group or address that belongs to it are silent, a rule for all clubs
skips the athletes of a switched-off club and never reminds the personal cabinets of
the athletes of a deleted one, and what is already queued is cancelled right before
sending, with the reason in the delivery log. Restoring the club or
switching it on brings the reminders back from the next scan; the rules page and
Settings -> Notifications say which rules and destinations are silent
([docs/notifications.md](docs/notifications.md#how-sending-works)).

Deliveries are queued and sent by background jobs (`notifications.daily_scan`,
`notifications.dispatch`, `notifications.telegram_poll`) with de-duplication and retries.
The bot token is an environment variable (`SCM_NOTIFY_*`, see `.env.example`); the
club's mail is entered on Settings -> Зв'язок -> "Автоматичні листи" or given as `SCM_NOTIFY_SMTP_*`
(the environment wins); in dev/test the module runs in dry run and writes to the log instead of
sending. Setup guide: [docs/notifications.md](docs/notifications.md). Jobs can be listed
and run by hand: `python -m app.cli jobs list`, `python -m app.cli jobs run
notifications.dispatch`. API: `/api/v1/notifications`.

## Telegram

The "Telegram" section (module `telegram_hub`) uses the notifications bot. It has four
parts:

- **Розмови:** the inbox of private chats with the bot. Reply as the bot, and link a chat
  to an athlete, guardian, helper or user automatically, by a `/start` code or by a
  shared phone.
- **Канали та групи:** chats the bot was added to; an admin confirms them and chooses who
  may post.
- **Публікації:** HTML posts with templates, a photo or document, silent, pinned or
  scheduled, with editing and deleting.
- **Розсилки:** personal messages to a member club, discipline, team, helper list or
  users, with a recipient preview and per-recipient status.

The team page can send the roster to the team's group and create an invite link.
Athletes appear in public posts only with consent. In a group, when an administrator
switches it on, members ask the bot for the coming competitions (`/events`) and send a
request to the club (`/ask`). The athlete profile shows whether the athlete or the
guardian is linked to the bot, with "Написати" or a link code.

Permission resource: `telegram` (none / read / write). API: `/api/v1/telegram`. Details:
[docs/telegram.md](docs/telegram.md).

## Contacts

`/helpers` ("Контакти") is a private list of useful people: those who help the club and
outside contacts (a venue's IT administrator, security, a medic). An entry has contacts
(phone, Telegram, e-mail), organization, position, place, areas, notes and an optional
link to an athlete of the club; the list is grouped by organization. Every
list is visible only to its owner — not to other coaches, admins or the super-admin —
until the owner shares it at `/helpers/access` with chosen users (view, or view and
edit); access can be revoked at any time. Permission resource: `helper` (coaches start
at `none`; an admin grants `read`/`write` in the matrix). CSV export of your own list;
API: `/api/v1/helpers`, `/api/v1/helpers/shares`. Details:
[docs/helpers.md](docs/helpers.md).

## Groups and schedule

"Розклад" (`/schedule`) shows the week: every day with its trainings in time order, the
group, the place, the coach and how many athletes train in it. Today's and past
trainings have "Відмітити": it opens the attendance sheet with the athletes of that
group only (whatever disciplines they are tagged with) and records the session with the
group's discipline and start time, so two groups at the same hour keep separate sheets.
A marked training shows the number of those present. A user with own groups (those he
coaches and those he is the responsible person of) can limit the week and the training
plans to "Лише мої групи" (`mine=1`, also in the API); the home page lists today's
trainings, only of those groups when the user has any.

**Marking from a phone.** "Відвідуваність" (`/attendance`) starts with "Сьогодні за
розкладом": the trainings of the chosen day of every group the user may see (the user's
own first), each opening its sheet, with the number of those present once it is marked.
After a club is picked by hand the list folds to its heading on a phone. On a narrow screen the choice of the club,
date and discipline folds into one line ("Змінити" opens it), a row is a large target
with the full name (a tap on the name or the box marks, "Поважна" excuses), lists
longer than ten people get a search box, and the bar with the count and "Зберегти"
stays at the bottom of the screen. "Не збережено" appears after a change and stays
until the server confirms the save (also when the connection drops); browsers that
support it ask before the page is left with unsaved marks (iOS Safari often does not). The same sheet works on a
wide screen, with the keyboard as before.

"Групи" (`/schedule/groups`) is where a group is made: a name, the member club, an optional
discipline, the coach who leads it and a colour. A group always has a coach (a coach who
creates a group leads it) or, when it trains on its own (it rents the hall), a
responsible person ("Відповідальна особа"): an account registered in the club (staff or
an athlete's or a parent's personal cabinet) with contact details, an e-mail on the
account, a phone in "Мій профіль" or, for an athlete's own cabinet, the athlete's phone.
Accounts without them are listed disabled with the reason and refused by the server; the
super-administrator is offered to nobody else, as for the coach. Where a group has no
coach, the list, the schedule and the training plans name its responsible person instead.
The group's page also shows the responsible person's e-mail and phone (`mailto:`/`tel:`)
to the club's staff (administrators and coaches) only, nowhere else: not in the lists,
the schedule, the plans or the API, which gives `responsible_user_id` only. A responsible
person the viewer may not see (the super-administrator) is named nowhere to that viewer.
Groups made before this rule got their creator as the coach when
the creator is still the club's coach or administrator (migration `groups_0004`); the
rest are marked "Немає тренера і відповідальної особи" and cannot be saved until one is
set. On the group's page athletes of that
club are added (with a search over the list) or taken out, and weekly hours are added
(day, start, end, place, and "Діє з": the first day on the schedule, today unless an
earlier date is given to mark trainings that already took place). Nothing is deleted:
an athlete leaves the group and stays on the sheets of the trainings before that day, a
training is taken off the schedule from today on (past weeks keep it), a group that no
longer meets is switched off and its attendance records stay. An athlete who moves to
another member club is no longer counted in the group. The athlete profile lists the groups
the athlete trains in.

**Places and the waiting list.** A group may have a limit, "Кількість місць" (empty: no
limit, the default, and nothing changes for a club that does not use it). The group's
page and the list show the places as "12 / 15", a full group says "Немає місць". A place
is held by every current member who has not left the club (a pause keeps the place).
Adding to a full group is refused with the offer "Додати в чергу"; a coach has no
override, an administrator may tick "Понад ліміт" (written to the audit log as
`group_over_limit`). The queue ("Черга") of a full group lists who waits, with the
position, the date and a note; staff with the write level add, move up or down and
take out entries. An athlete waits at most once per group and never for a group the
athlete is in. When a place frees up (a member is taken out, leaves the club or is
deleted, the limit is raised, the group trains again) the first of the queue becomes a
member the same day, as many athletes as there are free places, in the transaction of
the change that freed the place (when an athlete leaves the club or is deleted: right
after it, by the athletes' event; a place freed without that reaction goes to the queue at the next
adding to the group or to its queue, never past the queue, and stays even when that
adding is refused); the audit log has it as
`waitlist_promoted`. The limit is not taken off while somebody waits (the order of the
queue would be lost); a group that does not train ("Група тренується" off) takes nobody
into its queue and moves nobody in until it trains again. An athlete who left
the club ("Вибув"), is in "Видалені" or moved to another member club drops out of
every queue and gives up the place in every group with a limit: the membership ends
that day, so coming back never takes a group over its limit (the athlete is added
again or waits). Queue entries are never deleted: they end with an outcome. The cabinet
shows the athlete (or the parent) the queues the athlete waits in and the own position,
never who else waits. Events for other modules: `GroupPlaceFreed` (group, free places)
and `WaitlistPromoted` (group, athlete), in `app/modules/groups/waitlist.py`. API: the
group schemas carry `capacity`, `places_taken`, `places_free`, `is_full` and `waiting`;
`POST /api/v1/groups/{id}/members` takes `over_limit`; `GET` and `POST
/api/v1/groups/{id}/waitlist`, `DELETE /api/v1/groups/{id}/waitlist/{entry_id}`,
`POST /api/v1/groups/{id}/waitlist/{entry_id}/move` (`position` or `direction`).

"План тижня" (`/schedule/plans`) says what each group works on in a week: a theme in a
few words and the details (techniques, drills, tasks for sparring). The theme shows in
every cell of the schedule and the plan of the current week on the group's page. "Продовжити план"
starts an empty week from the group's latest earlier plan; emptying both fields clears
the week. Permission resource `training.plan` (none / read / write), on top of access
to groups; coaches start at *none*, so the tab and the themes appear after an
administrator grants the level. API: `GET /api/v1/plans`, `GET` and `PUT /api/v1/groups/{id}/plan`.

Permission resource `training.group` (none / read / write; nothing to propose): a coach
sees the groups of the member clubs they are assigned to. Marking still needs the
attendance level. Module `groups`; API: `/api/v1/groups`, `/api/v1/groups/{id}`,
`/api/v1/groups/{id}/members`, `/api/v1/groups/{id}/slots`, `/api/v1/schedule`;
attendance takes `source=group:<id>` in `POST /api/v1/attendance/sessions` and
`GET /api/v1/attendance/roster` (the group then decides the member club and the
discipline). A recorded group session opened by somebody who cannot read the group
(the module is switched off or hidden, no access to groups) lists only the people
already marked.

## Shop

"Магазин" (`/shop`, in the "Клуб" menu group) is a catalogue of what the club offers:
kimonos, belts, rashguards, shorts, gloves, protection, club merchandise. An item has a
name, a category, an optional price ("Ціну уточнюйте" without one), the sizes that can
be chosen, a state ("Є в наявності", "Під замовлення", "Немає"), a description and a
photo (cut to a square and re-encoded). An item that is no longer sold is taken off the
catalogue, not deleted; its orders stay.

On the item's page a request to order is left for an athlete or for a named person (a
parent, a guest): the size, the quantity, a note. The request keeps the item's name and
price as they were. "Замовлення" (`/shop/orders`) lists the requests by status: new,
ordered, ready to hand over, handed over, cancelled, with a "paid" mark. It is not a
till: there are no payments and no stock counting. The home page shows the number of new
requests.

Permission resources: `shop.item` (read: see the catalogue; write: manage it) and
`shop.order` (read: see the orders; write: record and update them); orders are a part
of the catalogue, so they also need its read level. A coach sees the orders of the
athletes of their member clubs and those they recorded. The page shows the latest 300
orders of a status; the API pages with `limit` and `offset`. Module `shop`;
API: `/api/v1/shop/items`, `/api/v1/shop/items/{id}`, `/api/v1/shop/items/{id}/photo`,
`/api/v1/shop/orders`, `/api/v1/shop/orders/{id}`.

### Catalogue import

"Магазин" → "Імпорт" (`/shop/import`, for `shop.item` write) loads the whole catalogue
from a CSV file and, optionally, a zip of photos, and can be repeated when prices change.
"Завантажити зразок CSV" gives the header and two example rows:

```
code;name;category;price;currency;sizes;availability;description;photo;active
KIM-A-WHITE;Кімоно BJJ, біле;kimono;2400;UAH;A1, A2, A3;to_order;Щільна тканина, підходить для змагань.;KIM-A-WHITE.jpg;yes
MERCH-TEE;Клубна футболка;merch;;UAH;S, M, L, XL;in_stock;;;yes
```

* The file is UTF-8 (Excel's "CSV UTF-8" with its BOM is fine), separated by `;` or
  `,`, with a header row. A Windows-1251 file of an older Excel is read too, but only
  when it is clearly such a file: UTF-8 with a few damaged bytes, or a file where no
  known column is found, is refused ("збережіть його як CSV UTF-8") instead of being
  imported with garbled names. Columns are matched by their key or by the label on the
  item form ("Код", "Назва", "Категорія"...); unknown columns are listed and skipped.
  `code`, `name` and `category` are required. Up to 512 KB and 1000 rows.
* `code` is the club's own short code of an item (`KIM-A-WHITE`: Latin letters, digits,
  `.`, `_`, `-`, kept in upper case, unique in the club). It is what makes a second
  import update the same item instead of creating a twin; it is also on the item form.
* `category` and `availability` take the key (`kimono`, `in_stock`) or the label
  ("Кімоно", "Є в наявності"); `price` takes `1200` or `1200,50`; `sizes` is a
  comma-separated list; `active` is yes / no (так / ні). An unknown value refuses the
  row; nothing is guessed.
* Empty cells: an empty `currency`, `availability` or `active` leaves an existing item
  as it is (a new item gets UAH, "Під замовлення" and "shown"), so a file with new
  prices only does not put a hidden item back on sale. An empty `price`, `sizes` or
  `description` means "none" and clears the value (no price is "Ціну уточнюйте").
* `photo` is the file name of the item's photo in the zip (JPEG, PNG or WebP), compared
  without case and after Unicode normalisation (a zip made on macOS stores names
  decomposed; Cyrillic names written in cp866 by an older Windows are found too). The
  photo goes through the same check as the form (type, size, the pixel limit, cut to a
  square, re-encoded); a bad, damaged or missing photo refuses its row only. The same
  photo imported again is no change (its SHA-256 is kept). Without a zip the item keeps
  the photo it has. A photo file is read and decoded once per request, however many
  rows name it.
* The zip is at most 20 MB (so the request passes the 25 MB limit of the shipped
  reverse proxy), 500 photos and 100 MB unpacked. It is refused as a whole if a name
  climbs out of it (`..`, an absolute path, a drive), if it holds anything but images, a
  link, an encrypted entry or two files of the same name. What Finder and Explorer add
  by themselves (`__MACOSX/`, `._*`, `.DS_Store`, `Thumbs.db`, `desktop.ini`) is
  skipped. The number of entries is read from the end of the archive before its table
  of contents is parsed.
* Between the preview and "Застосувати" the zip waits in `<data>/.shop-import/` (not in
  backups, not copied to the cloud; the free-space guard of uploads applies). There is
  one such archive per user and club: a new upload replaces it; "Скасувати", an applied
  import and a refused file remove it. An archive left behind stops working two hours
  after its upload and is removed by the job `shop.import_cleanup` (every 30 minutes)
  or when anybody opens the import page.
* Preview first: per row of the file (with its line number) "Новий", "Зміниться" with
  the old and new value of every field, "Без змін" or "Відхилено" with the reason.
  Nothing is written before "Застосувати"; refused rows are skipped.
* An import deletes nothing: an item missing from the file stays as it is, `active` =
  no takes it off the catalogue. Past orders keep the name and price they were made at.
  When an apply fails half-way (a full disk, for example) nothing of it stays: the rows
  are rolled back and the photo files written for them are removed.
* Every created or changed item is in the audit log, plus one "import" entry with the
  counts.
* The import does its work in the thread pool, not on the event loop: the application
  keeps answering while a catalogue is checked.

The same from a terminal, for an operator, with the same code and the same report
(photos from a folder instead of a zip; the report is printed as UTF-8, also into a
file or a pipe):

```
python -m app.modules.shop import catalogue.csv --photos C:\SCM-content\photos --club my-club --dry-run
python -m app.modules.shop import catalogue.csv --photos C:\SCM-content\photos --club my-club
```

API: `POST /api/v1/shop/import` (multipart `file` and optional `photos`; `dry_run=true`
by default).

### The shop in the personal cabinet

The cabinet has its own entry "Магазин" (`/my/shop`, for the role "Спортсмен або
батьки"): the active catalogue by category with the photo, the price, the sizes and the
state, and an item page. "Залишити запит" files a request to order for one of the
account's own athletes (a parent with several children chooses the child): the size, a
quantity of 1 to 5 and a note. It becomes an ordinary order with the status "new" and
the item's name and price copied, recorded as made by that account (`created_by`); the
staff sees it in "Замовлення" and in the home page fact as any other, and the event
`OrderRequested` is published. In the staff's list such a request says "З кабінету:" and
the name of the account that asked (`from_cabinet` in the API), so two parents asking
for the same thing are told apart. "Ваші замовлення" (`/my/shop/orders`) lists the
account's requests for the athletes it owns today with their status; a request that is
still new can be cancelled there. The cancel is one conditional update: when the staff
takes the request up at the same moment, it is refused and nothing of the staff's change
is overwritten. Nothing else can be changed from the cabinet: no prices, no statuses, no
payments, no stock. The note of a request made from a cabinet is that account's own
text and is shown to it, so the staff cannot change it (`PATCH` with another `note` is
refused); notes of orders the staff recorded stay editable.

Limits: at most 10 open requests (new, ordered, ready) per account, counted among the
requests the account can see (those it filed for the athletes it owns today); at most
20 requests in 24 hours, cancelled ones included; the same item, size and athlete while
such a request is still new is refused ("Такий запит уже є"). A request can be made
only for an athlete who trains now (status "active"), the same rule as on the staff's
pages. Items taken off the catalogue are not shown and cannot be asked for. Another
family's athlete, an athlete whose link ended or who grew out of a parent's access
cannot be chosen, and their requests leave the list (they stay with the staff and no
longer count against the account). The pages are gone when the shop is switched
off for the role or the cabinets are off; the staff's shop pages stay closed to the
cabinet. A notice to the staff about a new request is not built yet: the event
`OrderRequested` is published, and nothing sends a notification on it. API: `/api/v1/my/shop/items`,
`/api/v1/my/shop/items/{id}`, `/api/v1/my/shop/orders` (GET, POST),
`/api/v1/my/shop/orders/{id}/cancel` (POST).

## Personal cabinet

An athlete or a parent gets an account of their own and sees the athlete's data, nothing
else of the club. The account has the role "Спортсмен або батьки": it has no permissions
at all and can open only the cabinet (`/my` and the pages under it), the club page, the
manual, its own password and two-step sign-in. Every other page and API route answers
403 for this role, whatever the route itself checks.

Who can have the cabinet of an athlete:

| Athlete's age | Account |
| --- | --- |
| under 15 | a parent or guardian only |
| 15 to 17 | the athlete, a parent, or both |
| 18 and older | the athlete only; a parent's access ends by itself on the 18th birthday |

Access is given on the athlete's profile, tab "Зв'язок", block "Особистий кабінет" →
"Доступ до кабінету" (`/athletes/{id}/account`): choose who is invited, create the
one-time link and pass it to the person; they choose a login and a password themselves
(the same invitation page as for coaches). The page lists who has access and the
invitations still waiting; a link can be renewed or revoked, and access can be closed
at any time (the account stays, the athlete's data disappears from it). A link stops
working by itself, and creates no account, when the athlete is removed or grows out of
this kind of access, when the cabinet module is switched off, and when the person who
created it is removed or may no longer give this access. A parent with
several children needs one account: the first child's invitation creates it, and for
the next child the same page offers "Уже є обліковий запис?" with the list of existing
accounts instead of a new link. Administrators always can give access;
a coach needs the permission "Спортсмени: доступ до особистого кабінету"
(`athlete.account`: read shows who has access, write lets the coach invite and close
access for athletes of their member clubs; among existing accounts a coach is offered
only those that already see one of their athletes).

The cabinet shows a large photo and the personal data, then cards of the modules that
are switched on: injuries and restrictions in force (without the coach's notes), the
athlete's groups with the hours and the plan of this week, attendance of the last three
months, the current membership and what is left to pay, belts, ranks and titles, coming
tournaments and results, the medical certificate, the insurance. The menu also has the
club's shop ("Магазин", `/my/shop`: the catalogue and requests to order, see "Shop"). A
parent with several children switches between them at the top. Switching a
module off for the role "Спортсмен або батьки" ("Налаштування" → "Система" → "Модулі")
takes its card away; switching the module "Особистий кабінет" off closes the cabinets.

"Змінити дані" in the cabinet opens a form with the name, the phone, the e-mail, the
address and the emergency contact. Nothing changes in the club's records when the form
is sent: the edit becomes a request (one for the name, one for the contacts) that waits
in "Запити на зміни". An administrator decides every request. A coach decides those he
or she could have made directly: the athlete is in the coach's member clubs and the
coach's level for those fields is "Редагування" ("Спортсмени: основні дані" for the
name, "Спортсмени: контакти" for the rest); such a coach gets the "Запити на зміни"
entry in the menu with a counter. Everybody who may decide a request is told about it
on the channels they chose in "Сповіщення" (in the application, Telegram, e-mail). The
cabinet lists the requests that wait and the latest decisions with the comment; a
waiting request can be taken back. Sending the form again with the same values changes
nothing and tells nobody twice; other values replace the request; an account files at
most 20 requests a day. Requests that still wait are closed when the account loses the
access to the cabinet. A coach for whom the athletes module is switched off, or from
whom the section is hidden, decides nothing. The photo,
the date of birth and everything else is changed by the staff. API:
`/api/v1/my/athletes/{id}/changes` (GET, POST), `/api/v1/my/changes/{id}` (DELETE).

Accounts of athletes are listed with the other users in "Налаштування" → "Користувачі"
(deactivate, reset the password, delete); their role cannot be changed. Module
`portal`; API: `/api/v1/my/athletes`, `/api/v1/athletes/{id}/account`,
`/api/v1/athletes/{id}/account/invitations`, `/api/v1/athletes/{id}/account/links`.

### Reminders in the cabinet

The page **Сповіщення** (`/my/notifications`) shows the account's own reminders and lets
the person choose what and where: always in the application, Telegram (linked on the
page) and e-mail to the account's address, if they switch it on. Exactly the ticked
kinds arrive (all at first; none when every box is unticked). A reminder rule
(memberships, medical certificates, insurance, tournaments, custom) with **Також
нагадувати спортсменові та батькам** reaches the cabinets of the athletes it is about;
the club's answers in the messages, new announcements and decisions on change requests
reach them too. `/stop` to the bot switches the Telegram channel off. Quiet hours
(21:00-08:00 by default) and a daily cap apply to Telegram and e-mail; the page shows
the configured values. Details: [docs/notifications.md](docs/notifications.md#personal-cabinets).

## Messages

"Повідомлення" is the club's own channel to the personal cabinets; nothing leaves the
application, and there are no attachments.

**Threads.** Every athlete has one thread with the club. From the cabinet
("Повідомлення", `/my/messages`) the athlete or a parent writes; in the staff's
"Зв'язок" → "Чати зі спортсменами й батьками" (`/messages`) the administrators and the coaches who work with that
athlete (member clubs) read it and answer. The thread is shared by the staff: whoever is
there answers, and everybody sees what was said. A thread is started from either side:
the staff finds the athlete on the page or presses "Написати в кабінет" on the profile
(tab "Зв'язок"). The page says who will read the message (the accounts that have the
cabinet), or that nobody has access yet. Unread messages are counted in the menu, for
each person separately; opening a thread reads it. A parent of several children
switches between their threads; everybody who has the athlete's cabinet sees the same
thread. Only an administrator removes a message (it is kept in the database and shown
to nobody); the audit trail keeps who wrote and when, not the text. One cabinet
account sends at most 30 messages an hour.

**Announcements** (`/messages/announcements`) are one text for many cabinets: all of
them (administrators only), a member club, or a training group (while the groups module
is on for the club; the athletes of the group get it even when the cabinets do not show
the groups card). A coach addresses the member clubs and groups the coach works with. The
cabinets show the latest ones as a card and all of them on the messages page; nobody
answers an announcement. It can be taken down at any time ("Зняти"); an administrator
can delete it.

**Notifications.** When somebody writes from a cabinet, the staff who may read that
thread get a notice "Повідомлення з кабінету" on the channels they chose (in the
application, Telegram, e-mail), one for several messages in a row, without the text.
The cabinets are told about the club's answer and about a new announcement the same
way (see [Reminders in the cabinet](#reminders-in-the-cabinet)); an announcement taken
down before the notice went out is not announced.

Permission resource `message`: read shows the threads of the coach's athletes and the
announcements, write lets the coach answer and announce. Switching the module off for
the role "Спортсмен або батьки" hides it from the cabinets, and so does switching the
personal cabinets off. Hiding "Чати зі спортсменами й батьками" from a coach in "Що бачать тренери" closes the messages to
that coach: the pages, the block on the athlete's profile and the notices. The
"Що бачать тренери" settings arrange the staff's menu only; they do not change the cabinets. Module `messages` (needs
`portal`); API: `/api/v1/messages/threads`, `/api/v1/messages/threads/{athlete_id}`,
`/api/v1/messages/announcements`, `/api/v1/messages/audiences`,
`/api/v1/my/athletes/{id}/messages`, `/api/v1/my/athletes/{id}/announcements`.

**Broadcasts** ("Зв'язок" → "Розсилки", `/broadcasts`, module `broadcast`) are one window to
write to groups, chosen athletes, the entrants of a tournament, debtors, those whose
certificate expires, or everybody: the text with placeholders, the people, the channels in
the order of preference (Telegram, e-mail, the cabinet), now or on a schedule by the club's
clock, then a check (how many people, who has no channel, an example) and the confirmation.
The history shows the state of each recipient and repeats what was not delivered. The right
`broadcast` is separate from the messages; debtors and certificates also need the rights to
payments and to certificates. API: `/api/v1/broadcasts`. How the sending works:
[docs/notifications.md](docs/notifications.md#broadcasts).

**Polls** (module `polls`) are a kind of broadcast: a question with 2-10 options, or a ready
confirmation of participation in a training, a tournament or a gathering. People answer in
Telegram or in the cabinet ("Опитування", `/my/polls`), one answer per athlete, until the
deadline. The results (`/polls/{id}`: by option and channel, who has not answered, CSV)
have the rights of the broadcast. An anonymous poll never shows who chose what, to anybody.
API: `/api/v1/polls`, `/api/v1/my/athletes/{id}/polls`. How it works in Telegram:
[docs/telegram.md](docs/telegram.md#polls).

## Video lessons

"Відеоуроки" is a library of links to training videos, so an athlete can open what the
group works on now. A lesson is a **link**, nothing is uploaded to the club's disk.

**Links.** Only `https` links to YouTube (`youtube.com`, `www.youtube.com`,
`m.youtube.com`, `youtu.be`) and Google Drive (`drive.google.com`, `docs.google.com`) are
accepted; the host is compared exactly, a link with a user name, a password or another
port is refused. The link is kept in one form (the video, playlist, file or folder id,
plus a YouTube start time and Google's `resourcekey`, without which an older shared
file answers "request access"); tracking parameters and the account number (`/u/1/`) are
dropped. A video copied while a playlist was playing (`watch?v=…&list=…`) is the lesson
of that one video; a whole playlist is added by its own address (`playlist?list=…`, or
its embed form `embed/videoseries?list=…`). A link opens in a new tab
(`rel="noopener noreferrer"`); the pages embed no player and load no thumbnails, so the
Content Security Policy is unchanged and nothing is loaded from Google until the person
clicks. Upload a video to YouTube as "Не для всіх" (unlisted) or share a Drive file with
"Усі, хто має посилання", otherwise athletes see "no access".

**The library** (`/lessons`, group "Спортсмени"): lessons by section with a search,
level, duration and "Переглянули: N". Sections ("Розминка", "Захисти", "Проходи в ноги")
are created, renamed, ordered and taken off on the same page. A section is shared, so a
coach renames, reorders or takes off a section only while every lesson in it is one the
coach may change (an empty section too); otherwise it is the administrator's. "Додати
кілька" takes one lesson per line, `Назва | посилання | розділ` (up to 200 lines and
100 000 characters), shows what will be created and what is refused and why, and creates
only after "Створити"; a new section is created on the way. A lesson or a section is
taken off ("Зняти") instead of deleted; an administrator can delete, and finds both in
the trash ("Налаштування → Система → Кошик"). A restored lesson has its "watched" marks;
a deleted section leaves its lessons in the library without a section, comes back empty,
and is not restored while a live section has its name.

**Who sees a lesson.** Each lesson is for all cabinets (administrators only), a member
club, or a training group (while the groups module is on). A coach adds and changes
lessons for the member clubs and groups the coach works with, and sees the names of
those only: for the rest the library says just "Клуб" or "Група". As with the
announcements, a deleted member club counts as none, so its lessons leave the cabinets
until it is restored from the trash; a club or a group that is only switched off is not
offered for a new lesson but keeps the lessons it has, and its coach can still change
them or take them off. The cabinet page
"Відеоуроки" (`/my/lessons`) lists the lessons for the chosen athlete by section, with a
search; the cabinet's home shows a card with the three newest.

**"Переглянуто".** A person marks a lesson as watched for one of their athletes; the mark
is kept per account and athlete (table `lesson_view`) and can be taken back. The staff
sees only the number of athletes who watched a lesson, not who.

Permission resource `lesson`: read shows the library, write manages it. Switching the
module off for the role "Спортсмен або батьки" hides it from the cabinets, and so does
switching the personal cabinets off. Module `lessons` (needs `athletes`, `portal`); API:
`/api/v1/lessons` (with `?inactive=true`), `/api/v1/lessons/{id}`,
`/api/v1/lessons/bulk?dry_run=true`, `/api/v1/lessons/audiences`,
`/api/v1/lesson-sections`, `/api/v1/my/athletes/{id}/lessons`,
`/api/v1/my/athletes/{id}/lessons/{lesson_id}/watched` (PUT / DELETE).

## Injuries and restrictions

The "Травми та обмеження" block on the profile tab "Здоров'я й документи" records what
happened, whether the athlete trains with limits or not at all, from when and until
when, and what is limited. It is a flag for the coach, not a medical record. While a
record is active the athlete has a warning in the profile header, next to the name on the
attendance sheet and in the team picker and roster, and the home page lists everyone
restricted now. "Повернувся до тренувань" ends a record early; a record with an end date
ends by itself. Permission resource `athlete.restriction`; a coach with *propose* sends
changes for approval. Module `restrictions`; API:
`/api/v1/athletes/{id}/restrictions`, `/api/v1/restrictions/active`.

## Equipment

Module `equipment` ("Спорядження", `/equipment`): the club's own things (name, kind, size,
inventory number, condition) and who has them. An issue names the athlete, the day, the
day of return, the deposit and a note for the staff; the return records the day and the
condition, which becomes the condition of the thing. One thing is with one athlete at a
time: the service checks it, and a unique index holds it in the database. The profile
shows what the athlete has, the personal cabinet what to return and until when, and the
reminder rule "Повернення спорядження" tells about it before the day and once when it is
missed. Rights: `equipment.item` (the things) and `equipment.issue` (issues and returns,
for the athletes of the coach's clubs; off for a coach until an administrator grants it);
deleting is for administrators. A thing that is lost or written off is returned with that
condition and cannot be given out. While an athlete has a thing, they cannot be deleted
for good: the page and the trash name the thing, and the daily clean-up leaves the athlete
and looks again the next day. API:
`/api/v1/equipment/items`, `/api/v1/equipment/issues`,
`/api/v1/equipment/issues/{id}/return`.

## Private trainings

"Приватні тренування" (`/private-trainings`, in the menu under the schedule) records the
trainings of a coach with one or several athletes outside the groups: coach, athletes,
discipline, date, start, length, place, note and a status («Заплановано», «Проведено»,
«Скасовано»). There is no price of its own.

- **Write-off:** a held training takes one training from the membership of each athlete
  whose plan has «Рахується для приватних» (`membership_plan.counts_private`, off by
  default) and a number of trainings. Nothing is stored: the membership module counts held
  trainings every time, so marking twice takes one, and another status, a deletion or taking
  an athlete off gives it back. The same coach, moment and athlete is refused
  a second time. An athlete with nothing to charge is shown with the reason.
  A training of a day ahead cannot be marked held.
- **Rights:** resource `private_training` (none / read / write; no propose). Everybody but
  an administrator sees and changes only the trainings they coach. The plan and the number
  left are shown to those who read memberships. Deleting is for administrators.
- **Where else:** the athlete profile (tab «Історія»), the personal cabinet (without the
  note and the other athletes), the coach's home page. For a page of the day:
  `app.modules.private_training.service.coach_trainings`.
- **API:** `/api/v1/private-trainings` (`GET`, `POST`), `/api/v1/private-trainings/{id}`
  (`GET`, `PATCH`, `DELETE`). Module `private_training`.

## Trial sessions

> **Not active yet.** The module is not in `DEFAULT_MODULES`, and core does not mount the
> routers of the extension point `core.public_router` (`docs/architecture.md`, "Pages
> without signing in"). Until both changes land, the program does not load the module
> and `/trial/<token>` does not exist; only the module's own tests mount it.

"Пробні заняття" (`/trials`, in the menu under the schedule) lists the trials of a period
with filters by period, member club and status, a quick change of the status and a link
to the athlete. Statuses: «Заявка», «Призначено», «Прийшов», «Не прийшов», «Відмовився»
and «Купив абонемент»; the last one is never set by hand: whenever trials are read (and
by the hourly job `trials.conversions`) a trial whose athlete has a membership that
starts on the day of the athlete's first contact or later gets it. Staff with
`trial.create` add a trial for an athlete of the club or for a new person (the athlete
is created by the athletes module with the user's own rights there).

- **Newcomers:** an athlete whose first trial is within the last N days (club option
  "Скільки днів спортсмен — «Новачок»", default 30) and who has no membership gets the
  «Новачок» badge in the profile header and next to the name in lists.
- **Statistics of the period:** requests (first contact in the period), newcomers
  (first contact ever in the period, without a membership that started before it),
  trials held, no-shows, and "Купили абонемент: N з M
  (x %)" with the median number of days from the first contact to the purchase. It is
  counted from the data every time, never stored. Memberships are read through the
  registry only: with the membership module off the page says so and counts no
  conversion.
- **Price:** the club option "Вартість пробного заняття" (default 0, free) is copied
  onto every new trial and shown there. There is no payment flow.
- **Public form "Записатися на пробне":** an administrator switches on a link per member
  club on `/trials/links` (a whole-club link when the club has no member clubs). The
  address is `/trial/<43 random characters>`; "Замінити посилання" makes a new one and
  the old one answers 404 at once, so does a switched-off link and every link while the
  module is off for the club. A whole-club link stops (404) once the club has a member
  club, and the list marks it «Не діє» so the administrator can switch it off. The page opens without signing in and has no navigation.
  It asks for the names, the birth date, the phone, the e-mail, the group (active
  groups of that member club with their times), a preferred day, a comment and a
  required consent (with a link to the club option "Посилання на текст про обробку
  персональних даних" when it is set); a minor needs a parent's name and phone. A
  request creates an active athlete and a trial «Заявка» with the first contact today.
  A request whose phone or e-mail and birth date are those of an athlete of the club
  becomes a new trial of that athlete with «Можливий дублікат» (what was typed is kept on
  the trial for those who read contacts; the athlete's record is not changed). The same
  contact with another birth date (a parent's phone for a second child), only the same
  name and birth date, or a deleted athlete creates its own athlete, also marked
  «Можливий дублікат» with a link to the similar athlete for those who may open them.
  The answer is always
  "Дякуємо, тренер зв'яжеться з вами".
- **Abuse protection of the form:** CSRF (the pre-session cookie of core), a hidden
  field (`website`), 5 requests an hour per network address and 30 per link (429), a
  16 KB limit on the request (413; a request without `Content-Length` is refused, 411)
  and a limit on every field, phone and e-mail validation, no files (415).
- **Coaches** see the trials of the athletes they see and the requests sent through the
  form of their member clubs. Permission resource `trial` (none / read / write; no
  propose); deleting is for administrators (the trash has the kind `trial`). The
  cabinet does not see the module.
- **API:** `/api/v1/trials` (`GET`, `POST`), `/api/v1/trials/{id}` (`GET`, `PATCH`,
  `DELETE`), `/api/v1/trials/stats`, `/api/v1/trials/links` (administrators); the
  anonymous `GET` / `POST /api/v1/trials/public/{token}` (the `GET` returns the CSRF
  token to send back as `X-CSRF-Token`; the `POST` answers `202 {"status": "accepted"}`
  for a new and an existing person alike). Events `TrialRequested`, `TrialStatusChanged`.
  Module `trials`.

## Club page

`/club` ("Про клуб") tells every signed-in user what the club is and how to reach it: a
short description, the history, address, phones, e-mail, site, Telegram, Viber,
Instagram, Facebook, YouTube and a list of people to contact ("З ким зв'язатися").
Phones, e-mail and links are clickable and have copy buttons; empty fields are not
shown. An administrator edits the page with "Редагувати сторінку" and can rename the
club there. Links are stored as `https://` addresses (a bare `@name` becomes a Telegram
or Instagram profile); other schemes and addresses with a user name are refused. Module
`clubinfo`; API: `GET` / `PUT /api/v1/club`.

**Club logo.** An administrator uploads the club's logo on *Налаштування → Параметри
клубу* (the first card; `/club/edit` links to it). JPEG, PNG or WebP by content (SVG is
refused), up to `SCM_MAX_UPLOAD_MB`, at least 128 px on the longer side. The picture is
never cropped: it is scaled down to at most 512 px, centred on a transparent square and
re-encoded as PNG without metadata, kept under `data/uploads/<club>/branding/` (not in
the database). It stands on a white or a dark plate the administrator chooses, the same
in both themes, at the top left of every page, in the personal cabinet and, when the
installation has one club, on the sign-in page. Without a logo the club gets a
**standard mark**: the first letters of its name on one of ten colours chosen by the
name. Replacing and removing are recorded in the audit log. `GET /branding/logo` serves
the picture of the session's club only (with nobody signed in: of the only club of the
installation, otherwise 404). The program keeps its own icon for the browser tab and the
home screen (an octagon with a check on the brand gradient, `scripts/make_icons.py`).

## Writing to the administrator

"Написати адміністратору" (`/contact-admin`, menu "Зв'язок") lets a coach write to the
administrator of the installation without knowing the address: an optional subject (up
to 150 characters) and a required text (up to 4000). Only coach-tier people of the club
write (head coach, coach, assistant, also one with the administrator's powers); an
administrator, an athlete's or a parent's account and the super-administrator get 403.
Nothing is mailed: the club's mail account would keep a copy (and the super-administrator's
address) in its "Sent" folder, which the club's administrators read. The message is kept in
`admin_contact_message` (status `sent`; rows from before may still say `failed`) and the
module publishes `AdminContactReceived`; the notifications module writes an in-app notice
("Нове повідомлення від тренера", link to the message in the inbox) to every active
super-administrator who receives notifications in the application, in the coach's club
and in the clubs he is a member of, once per message however often the event is handled.
Like the other "you need to act" notices it ignores the notice types a person chose; only
the in-app on/off switch counts. The notice never goes through the delivery queue, whose log the club's
administrators read; nobody else is told. With notifications switched off the message is
still kept. The page never shows the super-administrator's address, his name or his role,
only "the administrator". Five messages an hour per person (429 above that). The messages
are not in the club's change log (a coach may write about the club's administrators). The
super-administrator reads every club's messages (author, club, time, subject, text) at
`/contact-admin/inbox`, menu "Зв'язок → Повідомлення від тренерів" shown to nobody else (404 for
anybody else). The module is always on and its menu entries cannot be hidden. Module
`admin_contact`; API: `POST /api/v1/contact-admin` (`{"subject", "text"}` →
`{"status": "sent"}`).

## Mail

`/mail` ("Електронна пошта") connects a work mailbox (Gmail with an app password, Outlook /
Microsoft 365 where password login is allowed, ukr.net, i.ua or any IMAP/SMTP server).
Messages are synced in the background and read in a three-pane page; HTML is sanitized
and shown in a sandboxed frame with remote images blocked until asked. Reply, forward
and write with attachments (uploads or the athlete's documents); messages are linked to
athletes and helpers by address ("Листування" on the athlete profile). A mailbox is
private to the user who connected it — also from admins and the super-admin — until the
owner shares it (read, or read and send). Passwords are stored encrypted with a key
derived from the secret key. Permission resource: `mail` (coaches start at `none`).
API: `/api/v1/mail/...`. Details, including the Gmail app password steps:
[docs/mail.md](docs/mail.md).

**Mail retention.** The program keeps its copies of the letters (received and sent,
bodies and downloaded attachments) for 90 days: the club options `mail.retention` (on)
and `mail.retention_days` (30-365), for administrators. The daily job `mail.retention`
(`app/modules/mail/retention.py`) removes older letters from the database and the
attachment files from the disk after the commit. Nothing is ever deleted on the mail
server. A removed letter is not downloaded again: the folder's high-water mark
(`mail_folder.last_uid`) stays, and every sync asks the server only for letters since
the oldest day that is kept (IMAP `SINCE`), also when a folder is read from its start
again; so the first sync never reaches further back than the retention, whatever
`SCM_MAIL_INITIAL_DAYS` says. A letter still waiting to be sent, or with a change not
yet written to the server, stays. The age of a letter is its `Date`: a letter dated
before the retention is never taken, even if it has just arrived (the sync logs how
many it left on the server).

## Storage and cloud copies

*Settings → Резервні копії та дані → Місце на диску* shows the free space of the disk with `data/`, what uses it
(database, files by area, backups) and the cloud quota.

- **Warnings.** Below `SCM_STORAGE_WARN_PERCENT` (15%) admins see a banner, a dashboard
  widget and a daily "Мало місця" notification.
- **Upload guard.** Below `SCM_STORAGE_MIN_FREE_MB` (1024) new uploads are refused.

*Settings → Резервні копії та дані → Копії в хмарі* connects **Google Drive** (OAuth device flow, `drive.file` scope
only) to keep an **additional** copy of files and backups. The local copy stays the
source of truth.

- **Areas.** Per area: off / manual (a cloud button next to the file) / automatic.
  Medical, insurance and consent scans are encrypted before upload (AES-256-GCM); backups
  always are.
- **Background work.** Uploads, retries, verification and restores run in background
  jobs; the app works fully without a cloud or Internet.
- **Recovery.** Restore one file from the tab, or everything after a disk loss with
  `python -m app.modules.cloud restore-missing`.
- **API.** `/api/v1/storage`, `/api/v1/cloud/*`.

Setup, encryption key and recovery: [docs/cloud.md](docs/cloud.md).

## Development

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest                              # unit + API tests
SCM_TEST_NOW=2026-12-16T23:58:00 uv run pytest   # the same at a chosen moment (UTC): the club's clock of the tests is held at it
uv run playwright install chromium         # once
uv run pytest -m e2e tests/e2e             # browser tests (sign-in, 2FA, password reset, athletes, attendance, a phone, mail, Telegram, the manual)
python scripts/tailwind.py watch
```

CI runs the whole suite only when the application changed: a pull request with documents or
deployment files alone runs the checks that read them, and `main` does not repeat a tree
that has just passed as a pull request (`scripts/ci_plan.py`). Known weaknesses of the
packages and of the image are looked for once a week, apart from CI
(`.github/workflows/security.yml`). To report one: [SECURITY.md](SECURITY.md). What to do
when something fell into the wrong hands: [docs/security/incident.md](docs/security/incident.md)
(Ukrainian).

## Phase 2 extension points

Designed for, not built yet (details in [architecture.md](docs/architecture.md#phase-2-extension-points)):

- **Telegram surveys:** reminders, conversations, posts and group commands already work
  (see [Telegram](#telegram)); a bot that collects answers (surveys, attendance
  confirmations) can use `/api/v1` and send edits through the change-request flow.
- **More clubs:** every table has `club_id` and module toggles are per club, so a new
  club is data. Today it is added from a terminal (`python -m app.cli create-club --name
  NAME`, then `create-admin --club SLUG`); there is no page for it, and an onboarding UI
  only has to create the club and its first admin.
- **PostgreSQL:** the models and migrations are written to be portable and
  `SCM_DATABASE_URL` chooses the database, and the tests also run on PostgreSQL 17 (see
  [Tests on PostgreSQL](docs/architecture.md#tests-on-postgresql)). Only SQLite is shipped:
  the PostgreSQL driver is not in the image, nothing moves the data of an installation
  over, and the built-in backups work for SQLite only (with PostgreSQL use `pg_dump`).
- **S3-compatible storage:** files go through the `Storage` interface
  (`app/core/storage`); only the local disk implements it.

Two items of the earlier list are built: the [personal cabinet](#personal-cabinet) (own
data, edits through change requests, [messages](#messages),
[reminders](#reminders-in-the-cabinet), [video lessons](#video-lessons), the
[shop](#the-shop-in-the-personal-cabinet)) and the [phone layout](#on-a-phone) with the
icon on the home screen. What the owner asked for and is still missing is tracked in
[docs/development/STATE.md](docs/development/STATE.md).

## Layout

```
app/core/        framework: config, db, auth, rbac, audit, events, i18n, module registry, admin,
                 first-run setup, backups, the user manual
app/modules/     pluggable feature modules (each: models, service, router, templates, locale,
                 migrations, manual chapters in help/)
locale/          core UI strings (Ukrainian); modules ship their own locale/ folders
migrations/      Alembic (core branch; modules add their own version dirs)
static/          CSS source/build, JS, vendored htmx/Alpine/Swagger, fonts, pictures of the manual
scripts/         Tailwind build, pictures of the manual, application icons
deploy/          Caddyfile, container entrypoint, Windows scripts
docs/            documentation for those who install, run and develop the application
tests/           unit, API and browser (e2e) tests
data/            ALL runtime state (DB, uploads, backups) — the only thing to back up / move
```

## License

Copyright (c) 2026 Oleksandr Ostapchuk. All rights reserved. The source is published
for viewing only; see [LICENSE](LICENSE). Bundled third-party components keep their
own licenses.
