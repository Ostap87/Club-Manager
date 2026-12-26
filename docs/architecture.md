# Architecture

Sport Club Manager is a **modular monolith**: one FastAPI process, one database, and a
small core that knows nothing about features. Every feature is a module under
`app/modules/<name>/` that registers itself with the core. Modules talk to each other
through **named extension points** and **domain events**, not through direct calls into
each other's internals.

```mermaid
flowchart LR
    subgraph Clients
        B[Browser<br/>Jinja2 + HTMX + Alpine]
        X[API clients<br/>mobile - Phase 2]
    end
    subgraph App[FastAPI process]
        direction TB
        W[Web routes<br/>HTML]
        A[JSON API<br/>/api/v1 + OpenAPI]
        subgraph Core[app/core]
            REG[Module registry<br/>+ module toggles]
            AUTH[Auth: sessions,<br/>Argon2, CSRF, rate limit]
            RBAC[RBAC: permission<br/>matrix + decide]
            TEN[TenantRepository<br/>club_id scoping]
            CR[Change requests<br/>propose / approve]
            AUD[Audit log<br/>append-only]
            BUS[Event bus<br/>after-commit]
            STO[Storage interface<br/>local disk / S3 later]
            BK[Backups + scheduler]
            JOB[Scheduled jobs<br/>scheduler.job]
        end
        subgraph Modules[app/modules]
            ATH[athletes]
            REP[reports]
            SP[sport]
            RG[regalia]
            CO[competitions]
            INS[insurance]
            ATT[attendance]
            MEM[membership]
            MED[medical]
            DASH[dashboard]
            PRO[profiles]
            NOT[notifications]
        end
    end
    DB[(SQLite WAL<br/>PostgreSQL later)]
    FS[(data/uploads)]
    EXT[Telegram Bot API<br/>SMTP]
    B --> W
    X --> A
    W --> Modules
    A --> Modules
    Modules --> Core
    REG -. discovers .-> Modules
    TEN --> DB
    STO --> FS
    JOB -. runs .-> Modules
    NOT --> EXT
```

## Request flow

1. **Auth** resolves the session cookie into an `Actor` (user, club, role, super-admin flag)
   and stores it in a context variable, so the audit hook knows who acts.
2. The route builds a `ClubContext(club_id, actor)` and a `PermissionService`.
3. **Module toggles**: routes, navigation and widgets of a module that is disabled for the
   club (or for the actor's role) are hidden and return 404.
4. The service checks a permission string such as `athlete.core.update`. The result is
   *allow*, *propose* (create a change request instead of writing) or *deny*.
5. Data access goes through a `TenantRepository`, which always adds `club_id = :club`
   and hides soft-deleted rows.
6. On commit, the SQLAlchemy audit hook writes field-level before/after rows to
   `audit_log`, and queued domain events are dispatched.

Web routes and the JSON API call the same services, so everything the UI does is also
available through `/api/v1` (OpenAPI at `/api/docs`, off in production unless `SCM_API_DOCS_ENABLED=true`).

### The protection of the sign-in

All in `app/core/auth/`; the tables come with `core_0023`.

- `second_step.py`: who must use two-step sign-in (administrators always, the staff when
  the club option `core.staff_second_step` is on) and from when: 14 days after the row
  `second_step` of `installation_mark`, or after the option was switched on. `get_actor`
  raises `SecondStepRequired` when the days are over: the pages lead to `/account/2fa`,
  the API answers 403 `two_factor_setup_required`. Without the row the days begin anew.
- `confirm.py`: `Confirmed` as the last parameter of a route asks for the password or a
  code once more unless the session confirmed it in the last 10 minutes
  (`user_session.confirmed_at`). Put it on whatever changes rights or sign-in data of
  others, downloads personal data of many people or touches backups and payment details.
  Mark the form or the link with `data-confirm-again`, and the dialog asks before
  anything is sent (`static/js/confirm-again.js`); HTMX requests need no mark. Without
  scripts the refused form comes back inside a page that asks and sends it again, so a
  form that carries files needs the mark (its page asks to choose the file again); fields
  with passwords or keys are asked again, never written into the page (by the field's name:
  `passw`, `secret`, `api_key`). Setting two-step sign-in up
  in an open session is confirmed too. Wrong answers are limited per
  session; `AuthService.prove` (`ask_password` for the password alone) is the check with that
  limit for any other route: it counts the try while the account is held, compares the hashes with
  nothing held, and takes the try back once the answer is right, whatever is refused afterwards, so requests at the same moment get no
  more tries than the limit and nobody waits for the hashing. In a test sign in first, or set `confirmed_at`.
- `devices.py`: `signed_in(...)` after every `set_session_cookie` of a complete session
  remembers the browser by a hash of a random cookie and tells the person about a new
  one. A new route that takes a password calls `admit(...)` before it makes the session
  (the day's limit of new browsers) and passes the cookie's device to
  `AuthService.authenticate` / `create_session`: a browser the account knows
  (`KnownDevice.trusted`) is judged by its own wrong tries. A change of the account's own
  sign-in data calls `AuthService.end_other_sessions`; a reset by somebody else calls
  `AuthService.forget_answers`, which first puts back the address and the channels a new
  device set and returns what went back, for whoever resets to be told.
- `device_pass.py`: the link that lets one new browser in over the day's limit of new
  devices. Its token is in `/login/new-device/<token>`, kept as a hash and masked in the
  access log by the module's own filter; `AuthService.cancel_resets` ends it. The link «Це не я» acts by POST only, once, and never shows the link for the new
  password. In the program it takes the new password in the same step.
- `sign_in_changes.py`: whatever changes a way into the account (address, two-step
  sign-in, recovery codes, a linked chat) calls `note(...)`, which keeps the value before
  and after with the device of the session. «Це не я» puts back the address and the linked
  chat changed from any new device nobody vouched for, whichever device the answer is about,
  and two-step sign-in changed from the device itself; a later change from a known device
  stays. A new way into the account needs a kind
  of its own there. A reset channel does it with `LinkedChannel` (`reset_channels.py`): the
  earlier chat is linked again unless the bot is known to be blocked there, and then the page
  says so. The link of a letter never touches the second step or the recovery codes: only an
  answer in the program from a session on a known device puts them back. A change put back is
  forgotten and the others of a refused device are marked (`REFUSED`), so what stands after
  several answers does not depend on their order. The link stops the old password in the same
  commit that ends the sessions (`shut_after_alarm`); it works again only when no channel took
  the letter. The job
  `core.sign_in_changes` drops notes older than 30 days.
- `twofactor.py`: a new phone has its key in `user.totp_next_secret` until its first right
  code. A code refused at the setup because of a wrong clock says by how much it is wrong.
- `weak_passwords.py` with `common_passwords.txt`: passwords made of common words and of
  the names of the club and the person are refused; nothing leaves the computer.

### The user manual

`app/core/help/`: `chapters.py` finds the chapters (Markdown files of core in
`content/<lang>/`, of every registered module in `<module>/help/<lang>/`), reads their
headers and decides who may read what; `markdown.py` renders the small subset of
Markdown the manual is written in (everything is escaped, raw HTML is not supported, so
the result is put into the page as it is). `app/core/web/help.py` has the pages (`/help`,
`/help/{slug}`, `/help/print`) and the API (`/api/v1/help`).

- **Visibility** (`visible_chapters`): the chapter's `audience` against the role (`all`;
  `staff`; `admin`; `cabinet`, which the staff read too), and for a module's chapter the
  module itself: on for the club and the role, not hidden from the person, and, when the
  module has menu entries for the role, at least one of them in the person's menu.
  An entry that names no role is the staff's, not a cabinet's.
- **The help button** (`page_help`): a chapter names the pages it explains (`paths`); the
  layout links the chapter with the longest matching prefix that the person may read, else
  the contents. `*` in a path is one part of an address (`/athletes/*/family`). A cabinet
  has no "?" button: its pages show the link itself (`cabinet_help`), when there is a
  chapter.
- The athlete role may open `/help` and `/api/v1/help` (`ATHLETE_PATHS`).
- Writing rules, pictures and checks: [manual.md](manual.md).

### Installed on a phone (PWA)

`app/core/web/pwa.py` serves three public routes: `/manifest.webmanifest` (name, icons,
`display: standalone`), `/sw.js` and `/offline`. They are outside the first-run setup
redirect and say nothing about the club's data.

- The service worker (`static/js/sw.js`, served from the root so that its scope is the
  whole application) handles two kinds of `GET` only. Files under `/static/` are kept in
  the cache `scm-static-v1`: a URL with `?v=` (see `static_url`) is taken from the device
  and replaces its older versions; one without is asked from the server first.
  Only whole answers (200) are kept, and a failed write never costs the answer.
  Navigations go to the server, and the cached `/offline` page answers (with 503) when
  the server cannot be reached. Pages, API answers and uploads are **never** cached:
  they are private and already `Cache-Control: no-store`.
- The route puts a `VERSION` line, a hash of the script and of the offline page, in
  front of the script, so browsers install the worker again when either changes.
- `static/js/pwa.js` registers the worker (secure contexts only: HTTPS or localhost) and
  drives the install card of the layout: the browser's own prompt where there is one,
  instructions for Safari on iOS, and for Android without HTTPS.
- The bar at the bottom of a narrow screen is `bottom_nav()` in
  `app/core/web/templating.py`: the first four entries of the sidebar in its own order,
  so modules get into it through `NavItem.order` / `role_order`, and users through pins.
  `--bottom-bar` (CSS) is the height everything else at the bottom stands on.

## Module registry

`SCM_MODULES` (comma-separated dotted paths, default: all bundled modules) decides
which modules are installed. Each package exposes `module: ModuleSpec`:

| `ModuleSpec` field | Used for |
| --- | --- |
| `resources` | rows of the permission matrix (`Resource`) |
| `nav`, `widgets`, `admin_tabs` | sidebar entries, dashboard widgets, admin tabs |
| `api_router`, `web_router` | mounted under `/api/v1` and `/` |
| `models` | imported for metadata and Alembic autogenerate |
| `migrations/` | an independent Alembic branch labelled with the module name |
| `templates/`, `locale/` | Jinja2 search path and i18n catalog |
| `depends_on` | load-time check that required modules are installed |
| `on_startup` | subscribe to domain events, start background work |
| `seed` | demo data generator used by `seed-demo` |
| `extensions` | contributions to named extension points (below) |

The core never imports a module. An uninstalled module contributes nothing: no tables,
routes, menu items, permissions or widgets. Installed modules can still be switched off
per club, and per role, in *Settings → Система → Розділи програми* (`module_setting` table).
A menu entry (`NavItem`) is limited by the tier (`roles`) or, when the tier says too
little, by the role in the club (`club_roles`): the entry of `admin_contact` is for
coach-tier roles only, also for a coach with the administrator's powers, whose tier is
"admin". `superadmin_only` keeps an entry for the super-administrator alone (the inbox
of `admin_contact`); its label names the page, never that role.
Parts of the interface (menu entries, widgets, filters, list tabs) can be hidden from
non-admin users in *Settings → Система → Що бачать тренери* (`ui_setting` table, `app/core/ui.py`,
`ModuleSpec.ui_elements`); see [interface.md](interface.md). Settings of the whole club
(its time zone, switches of single functions) are club options, below.

### Extension points

| Point | Owner | Contribution | Example |
| --- | --- | --- | --- |
| `athlete.profile_section` | athletes | `ProfileSection` (template + context; `tab`, `order`, `collapsible`, `default_open`, `summary`) | a block on one tab of the profile: «Пояси та розряди» on «Спорт», «Страхування» on «Здоров'я й документи». A collapsible block is a `<details>` whose open state each browser remembers per block key; `summary(context, t)` returns a `BlockSummary` (one line, a `BlockStatus` badge, the number of pending changes) shown while it is folded; `context` may set `block_open` to open it for this athlete (an active restriction) |
| `athlete.timeline` | athletes | `TimelineProvider` (`resource`, `entries(session, ctx, athlete, t)`, `kind`, `money`, `progress`) | the lines of the athlete's history (`athletes/history.py`): a payment, a membership, an entry for a tournament, a belt, a group, a document, a thing lent, an order of the shop, a private training. In the profile, on `/my/history` and in the API. Built from the module's own records, never from the change log, so a deleted record has no line. `money=True` keeps the lines from a minor whose parents pay; `progress=True` puts them on the development timeline too. An `href` the viewer cannot open is left out: the line is plain text |
| `athlete.header_badges` | athletes | `HeaderBadgeProvider` | belt with stripes, sport rank under the name |
| `athlete.progress` | athletes | `ProgressBlock` (template + context, `empty_key`) | rank ladder, achievements in the progress history |
| `athlete.sheet_section` | athletes | `SheetSection` | rows on the printable A4 sheet |
| `athlete.flags` | athletes | `FlagProvider` (bulk, per day; `training_only`: on the sheet of a training only; `today_only`: on the coach's page «Сьогодні» only; `holds`: who may not train at all, «Решта присутні» leaves them alone, see `athletes/flags.py: held`) | "не тренується до 20.12" next to a name on the attendance sheet and in the team picker; "Залишилось 2 тренування" and "Абонемент заморожено" from memberships on the attendance sheet only; "Немає дійсної довідки", "Борг" and "День народження" on «Сьогодні» only |
| `training.day` | athletes | `DayTrainings` (`allowed(session, ctx)`, `find(session, ctx, day) -> list[DayTraining]`) | the viewer's own trainings outside the groups on «Сьогодні» (the private ones) |
| `training.action` | athletes | `TrainingAction` (icon, label, permission, `href(TrainingRef) -> str \| None`) | a quick action on a training of the page «Сьогодні»: trials offer «Додати пробного» with the group, day and hour filled in. The page shows it while the module is on for the viewer, not hidden from them, and the permission is given |
| `athlete.training_count` | athletes | `TrainingCounter` (bulk, a date per athlete) | attendance tells grading readiness how many trainings an athlete attended since the last promotion |
| `athlete.training_visits` | athletes | `VisitSource` (bulk, by club and a range of days; no viewer) | attendance and the private trainings give memberships the single trainings athletes attended, to count them against a number of trainings (a private one, `TrainingVisit.private`, only against a plan with `counts_private`). The numbers derived are shown to whoever may read the asking module's data; the single visits only when `athletes.training.may_read_visits` is true for the viewer |
| `athlete.pauses` | athletes | `PauseSource` (by club, athlete and a range of days; no viewer) | the memberships name the days an athlete did not have to come (frozen, and no other membership valid); the attendance picture (`attendance/picture.py`) does not count an absence of such a day. The figures are the same for everybody; that it was a pause is told only to those who may read `resource` |
| `athlete.expected` | athletes | `ExpectedSource` (many athletes at once, by club; no viewer; `since`, `required`, `away`) | since which day an absence says something: the memberships (valid today; the beginning of those that follow each other, or the end of the last freeze) and the restrictions that forbid training. `away`: the days and trainings of the notices «Не прийду», which are no misses. Read with `athletes.training.expected_from` and `told_away`; what comes of it never names the reason |
| `athlete.family_links` | athletes | `FamilyLinkSource` (by club; no viewer) | the portal tells which athletes one cabinet account is linked to; with the parents' contacts it makes the families that membership discounts count (`athletes/family.py`). Names go only to those who may see the athletes and their contacts |
| `athlete.portal_card` | athletes | `PortalCard` (template + context by club and athlete; `section`: the page it is on; `brief`: lines for the first page; `training`: a button beside the next training there; `out`: the same data for the API) | the membership and the payment details on «Оплата», the groups with the plan of the week on «Тренування». Messages, polls and lessons, which have pages of their own, give only `brief` |
| `portal.link` | portal | a function `(session, ctx, link)`, called before the commit when an account got an athlete's cabinet or lost it, whether the module is on or not | family: the cabinets of the children go with the parent's own account |
| `athlete.portal_training` | athletes | a function `(session, club id, athlete, now, t)` returning `PortalTraining`s that are not over yet, the cancelled ones too; no viewer | groups and private trainings tell the first page of the cabinet the next training |
| `athlete.coach_contacts` | athletes | a function `(session, club id, user ids)` returning `CoachContact` by user id, only of those who agreed to be shown to families | the profiles; the cabinet asks through `family_contacts` ([contact-links.md](contact-links.md)) |
| `athlete.family_coaches` | athletes | a function `(session, club id, today)` returning the ids of the coaches families would see | groups and private trainings: whom to remind |
| `athlete.program_chat` | athletes | `ProgramChat` (`cabinet`, `staff`: the address of the thread of an athlete for each side; `threads`: `staff` for many athletes at once, with who reads there) | the messages, for the way «Повідомлення в програмі» |
| `athlete.files` | athletes | `AthleteFiles` (by club, for many athletes at once, deleted records too) | medical and insurance name their certificates and policies in the warning of a deletion for good; the rows go with the athlete and their scans are removed once it is committed. The trash keeps them. Equipment also sets `refusal_key` while a thing of the club is with the athlete: the deletion for good is refused (`PurgeKept`), and the daily job keeps the athlete without an error |
| `athlete.bulk_action` | athletes | `BulkAction` (key, permission, form template, `clean`, `plan`, `apply`, `show`; `app/modules/athletes/extensions.py`) | «Змінити групу» (groups), «Змінити статус» (athletes), «Додати мітку» (tags) over the athletes chosen in the list. The module says what changes for whom; `athletes/bulk.py` does the confirmation, the rights, all or nothing, the journal and the single request of a coach (see below) |
| `athlete.selection_link` | athletes | `SelectionLink` (key, label, the address of a POST route, permission) | «Написати» (broadcast): a new broadcast to the athletes chosen in the list. The route reads the choice itself (`basket.chosen_ids`), so no id is in an address. `one`: a POST route for a single athlete, offered in the window with the phones (`athletes/quick_routes.py`). `proposes=True`: also for those at the level "propose" («Продовжити абонементи», membership) |
| `attendance.roster_source` | attendance | `RosterSource` (key + resolve, optional `trainings`, `closed`, `leader`, `names`: the filter of the journal, and `spells`: when athletes were on its lists) | groups give the marking sheet the athletes of one training group (`?source=group:<id>`) and the trainings of a day as shortcuts on the marking page; `closed` says why a training cannot be marked (cancelled, moved); `leader` says who leads it (the substitute, else the coach): a sheet a scan has started gets its coach when that person marks it |
| `groups.session_notice` | groups | a function `(session, club id, athlete ids, today)` returning the fields of `NoticeReach`, or `None` (`app/modules/groups/extensions.py`) | notifications tells how many cabinets a notice about a changed training would reach; it does not depend on groups, hence the text key |
| `attendance.absence_notice` | attendance | `AbsenceNotice` (`reasons(session, club id, source, day, time, athlete ids)`) | who said beforehand that they will not come to this training: «Повідомив(ла): хвороба» by the name on the marking sheet, and «Решта присутні» leaves them alone. Nobody is marked by it |
| `attendance.tab` | attendance | `AttendanceTab` (key, label, href, order, `when`, `sheet`) | «Сьогодні» of the module today is the first tab of «Відвідуваність». `sheet(session, ctx, source, day, time)` names the tab's own address of a training, so one training has one marking page. Its menu entry says `NavItem(tab_of="/attendance")` and is shown only to whoever has «Відвідуваність» hidden |
| `attendance.scan_notice` | attendance | `ScanNotice` (`check(session, club id, athlete id, day) -> bool`; no viewer), or that function alone from a module that does not import attendance | declared, not filled yet: a module says that an athlete who scans a QR code at the entrance should see the coach (the device then adds the neutral "Зверніться до тренера"; the mark is written all the same) |
| `report.dataset` | core reports | `Dataset` | a new table in the report builder |
| `report.kind` | core reports | `ReportKind` | a ready report on the start page of the reports: a question, its columns and filters; offered to who may read what it `needs` |
| `report.extension` | core reports | `DatasetExtension` | extra columns and filters on an existing dataset (also shareable fields); a `ReportFilter(..., list_filter=True)` of the `athletes` dataset (kind `choice`, `multi`, `bool`, `range` or `dates`) is also offered in the filters of every list of people (`app/modules/athletes/filters.py`: the athletes, the memberships), with a chip and the CSV export, to those who may read its resource: the membership state, the group, the certificate |
| `summary.section` | summary | `SummarySection` (title key, template, `build(session, ctx, month)` returning the data or `None`, optional `lines(data, t)` for the monthly letter, `requires`; `app/modules/summary/extensions.py`) | a card on «Підсумок місяця»: the summary module itself gives athletes, attendance and money; `expenses` adds «Доходи й витрати»; trials will give the conversion of trial sessions. `build` scopes by `ctx` and checks the viewer's rights; a section of a module switched off for the club or the role is skipped. A queued Telegram letter is checked again right before it goes: it is cancelled when the recipient may no longer see one of its figures (`summary.delivery.still_allowed`) |
| `change.handler` | core changes | a change-request handler | apply an approved proposal for a module's records; `titles` and `currents` answer for a whole page of requests |
| `tournament.registration_check` | competitions | `RegistrationCheck` | "no valid insurance" warning |
| `invitation.option` | core invitations | `InviteOption` (form partial, clean, apply, describe) | the member clubs of an invited coach, applied when the account is created |
| `invitation.first_step` | core invitations | a function `(session, club id, user)` returning the page somebody who has just joined begins with, or `""` | the own profile (staff) and «Змінити дані» (cabinets), to fill in the contacts; the page offers «Пізніше» |
| `home.page` | core registry | `HomePage` (roles, href, optional `when(session, ctx)`) | the personal cabinet is the home page of an athlete's account; «Сьогодні» is the start page of a coach while the setting says so. The dashboard stays at `/?home=1` for the staff (`app/core/start_page.py`) |
| `topbar.panel` | core web | `TopbarPanel` (template + `context(session, ctx)`, which only reads) | the portal's button with the QR code for the entrance, beside the club's mark on every page of the cabinet; attendance: the button of the scanner, for whoever may scan |
| `athlete.entry_code` | athletes | `EntryCode` (`code` by club and athlete, `scans` by club and athletes; no viewer) | attendance gives the portal the codes and what their last scan came to; the portal says whose cabinet it is |
| `topbar.item` | core web | `TopbarItem` (icon, link, optional counter) | the notifications bell with the unread count |
| `search.entity` | core search | `SearchEntity` (key, label, `search(db, ctx, perms, query, limit)`, permission, section; `app/core/search.py`) | athletes, clubs, groups, coaches and tournaments in the search of the top bar (core adds users and the manual) |
| `user.avatar` | core user menu | `UserAvatar` (`url(db, ctx)`; `app/core/usermenu.py`) | the profiles module gives the photo for the avatar of the user menu |
| `scheduler.job` | core jobs | `ScheduledJob` | `membership.daily_check`, `notifications.dispatch` |
| `profile.tab` | profiles | `ProfileTab` | "Сповіщення" tab in the user's own area |
| `core.mailer` | core | `Mailer` (`configured`, `send`; `app/core/mailer.py`) | notifications sends the core's password reset letters through the club's mail |
| `core.reset_channel` | core | `ResetChannel` (`key`, `label_key`, `configured`, `reaches`, `send`; `app/core/auth/reset_channels.py`) | notifications sends the same single-use password reset link to the user's linked Telegram chat, next to the letter |
| `notifications.delivery_guard` | notifications | `DeliveryGuard` (kinds, `check(session, delivery)` -> reason or `None`; `app/modules/notifications/guard.py`) | the broadcasts put their messages into the one delivery queue and say right before sending whether each may still go; a guarded delivery that was cut off on its way out is not sent again by itself |
| `broadcast.message_type` | broadcast | `MessageType` (key, label, form partial, `clean`, `body`, `link`; `app/modules/broadcast/message_types.py`) | a poll sent through the broadcasts' window: its own fields in the first step, its text and its link per person |
| `telegram.update_handler` | notifications | `UpdateHandler` (handle, extra update types, order; `app/modules/notifications/telegram.py`) | the Telegram module gets every update of the bot's single `getUpdates` loop: chats, conversations, group commands |
| `tournament.section` | competitions | `TournamentSection` | "Команди на цей турнір" card on the tournament page |
| `trash.kind` | core trash | `TrashKind` (model, label, `title`, optional `parents` and `restore`, a `purge` for every kind (`app/core/purge.py`); `app/core/trash.py`) | deleted tournaments, results, policies in the administrator's trash, with a restore |
| `attention.source` | core attention | `AttentionSource` (key, label, `items(query)` returning `AttentionItem`s, `permissions`, `actions`, `or_proposals`, `admin_right`, `superadmin_only`; `app/core/attention.py`) | debts and memberships that run out, athletes who stopped coming, medical certificates, insurance policies, equipment not returned in time, letters, notices, Telegram, cabinet messages and trial requests without an answer, the cloud, disk space on «Потребує уваги»; the attention module brings the core's backups (see "What needs attention") |
| `retention.kind` | core retention | `RetentionKind` (key, label, months until the club chooses, `rows(session, ctx, before)`, `remove(session, ctx, id)` = the module's own deletion into the trash; `app/core/retention.py`) | athletes who left, expired certificates and policies, old trials on «Особисті дані» |
| `retention.keep` | core retention | `RetentionKeep` (reason, `athletes(session, club_id, ids)`): whose card must stay | memberships and payments, federation fees, equipment, shop orders (open or unpaid), trials (open or newer than their period) |
| `club.option` | core options | `ClubOption` (key, kind, default, label and hint keys, choices or limits; `app/core/options.py`) | a setting of the whole club on *Settings → Система → Загальні налаштування*, such as a switch of a module's function |

Consumers call `registry.extensions(point)` and filter the result by module toggle and
the contribution's `resource` read permission.

The shell of stage 2 is built (design: `docs/development/design/shell-and-home.md`):

- **Top bar and user menu** (`app/core/usermenu.py`, `core/partials/_user_menu.html`): the
  avatar (a photo through `user.avatar`, else initials) opens the user's own entries
  (`NavItem.place == "user"`), «Мої налаштування», «Налаштування клубу» (administrators),
  the theme, the manual, installing the program and signing out. `topbar.item`
  contributions (the notifications bell) sit next to it.
- **Search** (`app/core/search.py`, `GET /search`, Ctrl+K): one entity at a time; core
  adds users and the manual, the modules athletes, competitions, groups and profiles add
  theirs through `search.entity`. Every request re-checks role, module, section and
  permission and answers 403 for a scope the user is not offered.
- **Personal settings** (`app/core/web/account.py`, `/account/settings`): the theme
  (`app/core/personal.py`, kept with the account and read before the first paint by
  `static/js/theme-init.js`), the hints switch (`app/core/hints.py`, macro `hint()`), the
  guided tours (`app/core/web/tours.py`) and, for the staff, the interface style.
- **Interface styles** (`app/core/styles.py`): four styles, the club's default is the
  club option `core.ui_style`, a staff member may choose his own; `theme_colors` gives the
  colours of each.
- **Menu pins** (`app/core/web/prefs.py`): up to `MAX_NAV_PINS` (6) entries a user pinned
  to the top of the menu, kept in a cookie, no account data.
- **Home page**: tiles from `HomeAction` (`caption_key`, `count`) and the dashboard's
  blocks.

The club's mark is built (task C): `app/core/branding.py` answers `brand` (an uploaded
logo in `Club.settings["logo"]`, kept through `app.core.storage` under
`<club_id>/branding/`, or the standard mark of letters and a colour), the macros
`club_mark` and `app_mark` of `core/partials/_brand.html` draw it and the program's own
mark, and `app/core/web/branding.py` serves and changes the logo. One rule goes with it:
a page or a file reached without a session shows a club only when the installation has
exactly one (`branding.only_club`); `GET /branding/logo` never takes a club from the
address, so one club's logo is never served for another.

### Actions over many athletes

The list keeps a personal selection (`athletes/basket.py`); what can be done with it are
the `athlete.bulk_action` contributions plus the CSV file. `athletes/bulk.py` runs them:

- **Confirmation.** `BulkService.preview` answers who changes how, who is left out and
  why, and how many chosen athletes are out of the person's reach (a number, never a
  name). Its `fingerprint` stands for all of it.
- **Execution.** `execute` takes the write lock, makes the plan again and compares the
  fingerprint: a difference changes nothing (`BulkStale`, 409) and shows the new plan. An
  error in the middle rolls the savepoint back.
- **Journal.** One `bulk_update` entry of `athlete_batch` and one entry per athlete with
  the values before and after. Inside `audit_batch` (`app/core/audit/service.py`) every
  entry is marked with the package and leads to it; `described_by_hand` replaces the
  automatic entries of link tables (the membership of a group) of the chosen athletes
  with that one; a row of anybody else keeps its own entry.
- **Level "propose".** One change request about all the athletes (`BulkChangeHandler`,
  a row per athlete through `ChangeHandler.rows`). The approval plans again with the state
  of that moment: a deleted athlete, a full group or any other obstacle refuses the whole
  request, which goes on waiting.

### What needs attention

`app/core/attention.py` is the contract, `app/modules/attention` the page `/attention`, the
block of the home page and `/api/v1/attention`. A module contributes `AttentionSource`
objects under `attention.source`; neither core nor the attention module knows who does,
and a contributor does not depend on the attention module.

- **Items are computed, never stored.** `items(query)` reads the module's records as they
  are; when the cause is gone, so is the item. The block of the home page runs every
  source, so a source makes no query per item, and the sources of one module share a
  computation through `query.once(key, make)`.
- **Visibility.** Before `items` runs, the module must be on for the viewer's role and not
  hidden from them, and the viewer must be able to read every resource in `permissions`
  (a debt needs `membership` and `membership.payment`), hold `admin_right`, or be the
  super-administrator (`superadmin_only`). `items` itself scopes the records by
  `query.ctx`. The page has no right of its own.
- **«Відкласти» and «Вирішено»** are one person's decisions (`attention_mark`, one row per
  person and item, audited, never deleted): they hide the item from nobody else and do not
  touch the record. A decision is about one `occurrence`, the item's own description of
  its cause. The item is shown again when the occurrence changes (a certificate that was
  running out has run out, a debt has another amount), when something newer than the
  decision happened (`moment`: one more failed notice, one more message), when the day of
  a postponed item comes, when the person returns it, and when the cause went away and
  came back, even exactly the same. While the cause persists unchanged, a solved item stays on the tab
  «Вирішені».
- **The job `attention.sweep`** (every 15 minutes) clears the decisions whose cause is gone
  or changed, as each person's own rights show it; that is how a cause that returns
  unchanged is known to be new. One that goes away and returns between two runs is still
  taken for the old one. A decision whose source cannot be asked (the module is off, the
  right was taken, the source failed) is left alone. A tab hidden from a coach
  (`ui:membership.tab.*`) counts as "no such items": the decision is cleared, and the item
  is shown again when the tab is.
- **Failures.** A source that raises is logged (the type of the error only) and named on
  the page as not checked; the others are shown. Nothing of the error reaches the page.
- **Athletes who stopped coming** (`attendance/absent.py`): a valid membership and the
  club's number of trainings missed in a row (`attendance.missed_in_a_row`, 3 at first,
  "0" is off). An absent mark is a miss; no mark is one only on a sheet that looks finished
  (nobody absent, two or more present and a third of the list), and the row then says so.
  Excused trainings and those the family told of are passed over; a visit, a freeze and a
  restriction that forbids training end the row of misses, a renewal does not. The
  database leaves out whoever came too lately for it; 45 days of sheets are read (a group
  without any, as in the holidays, is not shown), and up to 120 only for those absent
  longer. While the family has said the athlete is not coming today, the row is `quiet`:
  not shown, but the decisions about it hold. It adds from about fifteen to thirty small
  queries to the overview, by what is found and not by the size of the club. The occurrence is
  the last day before the row of misses, so a longer row is not news and a new one is; it
  is signed with the server's key, because its fingerprint goes to every
  reader and the day may be that of a freeze or of somebody else's private training.
- **Requests without an answer** (cabinet messages, Telegram, trial requests) wait for the
  hours of the club option `attention.request_hours` (72 unless the club says otherwise),
  counted from the first message after the last answer: `query.unanswered_before`.
- **Notices about the program's own failures** (`app/modules/attention/troubles.py`, the
  job `attention.tell`, every 15 minutes). A source whose cause is the program itself also
  names it in `AttentionSource.troubles`: backups and their second copy, the regular jobs,
  a channel of notices by which nothing arrives, the Telegram bot, receiving mail, the cloud,
  the disk space. The super-administrator gets one notice when a problem begins and lasts ten
  minutes (one more if it becomes urgent) and one an hour after it is gone, in the application and by his own
  channels; the same problem begins at most once in 12 hours. `attention_trouble` keeps
  what was told. Words that leave the program carry no names, addresses, paths or answers
  of a server.
- **What failed for good** (a letter, a notice, a post) is an item for
  `FAILURES_SHOWN` = 30 days. Trouble of the club's settings (cloud, bot, delivery log) is
  for holders of `admin.options`; backups and disk space are the super-administrator's; a
  mailbox is its owner's and of those who may write from it.

### Club options

A setting of the whole club is a declared **option** (`app/core/options.py`): a
`ClubOption` with a key (`core.timezone`, `membership.freeze`), a kind (`bool`, `int`,
`choice`, `text`), a default, a label and a one-sentence hint that says whom the option
affects. Core lists its own in `CORE_OPTIONS`; a module contributes through the extension
point `club.option`. A key starts with `core.` or with the name of the module that
declares it and is unique: `declared()` raises on a duplicate, on a key outside its
owner's namespace and on a contribution of another type, and `create_app` calls it, so
such an application does not start. Options are settings, never secrets: values are
written to the audit log and, when invalid, to the server log.

- **Values.** Table `club_option`: one row per club and key with the typed JSON value;
  no row means the default. `ClubOptions(session, club_id).get(key)` returns the club's
  value or the default, and raises `KeyError` for a key nobody declared (a mistake in
  the code). `set(key, raw, actor)` and `reset(key, actor)` are for administrators of
  that club (`PermissionDenied` otherwise), check the value by its kind
  (`OptionInvalid`; no value at all is refused), write through the ORM, so the audit log
  has the value before and after, and leave the commit to the caller. A stored value the
  option does not accept (a row edited by hand, a choice that was removed) reads as the
  default and is reported once in the log.
- **The default and a pin.** A club without a row follows the default. For a fixed
  default, choosing the default's own value removes the row. A default that is computed
  when asked (the time zone: the installation's `SCM_TIMEZONE`) may change later, so
  choosing its value of today is kept as a row: the club pinned the value and no longer
  follows the installation. `reset` removes the row in both cases.
- **Two first saves at once.** Both find no row; the unique index refuses the second
  insert (inside a savepoint), and that request changes the row of the first instead.
  `app.core.db.savepoint(session)` is the only way a savepoint is opened in the
  application (the trash, the rows of an import, plans, "watched" marks, the
  notification queue and cabinet links use it too, and `tests/unit/test_architecture.py`
  refuses a `begin_nested()` anywhere else): on SQLite a plain `begin_nested()` that is
  the first write of its transaction is committed for good when it is released, so the
  caller's rollback no longer undoes it. The helper begins the transaction itself, with
  the write lock (`BEGIN IMMEDIATE`; on PostgreSQL an advisory lock): a block that read and then wrote would fail at
  once with "database is locked" if somebody else committed in between, so it waits
  its turn at its start instead (for `busy_timeout` at most). The same test refuses the
  other spellings (`begin(nested=True)`, `begin(True)`, a `SAVEPOINT` statement written
  out) and a listener of the session's own `after_commit` / `after_rollback` events:
  see "After the commit" below.
- **Cache.** The values of a club are kept in the process for 30 seconds
  (`CACHE_SECONDS`), read with one query per club, so an option costs no query on most
  requests. A change drops the club's entry when its transaction ends; until then the
  session that made it reads its own values from the database and nobody else sees
  them, and afterwards that session uses the cache again. A change made by another
  process (a second worker, the command line) is seen after 30 seconds at the latest.
  `options.reset_cache()` forgets everything (tests, and `create_app` for a new
  application).
- **A module that is off for the club.** Its options are not listed and cannot be set
  (the API answers 404); what was stored stays and counts again when the module is back.
- **Page and API.** *Settings → Система → Загальні налаштування* (`/admin/options`): options
  under the headings of their `group`, with a mark of the default ("типово") or a
  reset. A switch is saved when it is flipped; a list, a number and a text have a save
  button, so that nothing is stored, audited and applied to the club while the
  administrator is still going through the list. After a save or a reset the option's
  control has the focus. `GET` and `PUT /api/v1/admin/options` (`value` is required),
  `DELETE /api/v1/admin/options/{key}`. Administrators of the club only.
- **Reading.** In a template `option("membership.freeze")`, in a route
  `page.option(key)`, in a service `ClubOptions(session, ctx.club_id).get(key)`.

### The settings map (`app/core/settings_nav.py`)

The settings («Налаштування», `/admin`, «Налаштування клубу» in the user menu) are a map
of pages in five sections. The specification is
`docs/development/design/settings.md`; this is what the code does.

- **Sections** (`ADMIN_GROUPS`, in display order): `people` «Користувачі й права»,
  `reference` «Довідники», `comms` «Зв'язок», `system` «Система», `data` «Резервні
  копії та дані». `/admin` is a home page with one card per section.
- **Pages.** Every page is an `AdminTab` (`app/core/modules/registry.py`): core lists its
  own in `CORE_ADMIN_TABS` (users, 2FA, coaches' rights, administrators' rights, club
  options, functions, what coaches see, change log, backups, deleted records); a module
  adds pages through `ModuleSpec.admin_tabs`. Fields:

  | `AdminTab` field | Meaning |
  | --- | --- |
  | `key` | unique name of the page; also the value of `/admin/go?to=<key>` |
  | `label_key`, `title_key` | the page's name; when `title_key` is set it wins everywhere in the settings (heading, navigation, home card, browser title: `title_key or label_key`) |
  | `href`, `icon` | the address and the icon of the navigation |
  | `order` | the place in its section; two pages of one section may not share it |
  | `group` | the section: one of the five keys above (default `reference`) |
  | `lead_key` | required: one or two sentences under the heading |
  | `affects` | required: whom the page touches, keys of `AUDIENCES` (`all`, `admins`, `coaches`, `cabinet`); shown as «Діє на: …» |
  | `affects_note_key` | an optional sentence after the audience |
  | `head_affects_note_key` | the sentence the super-administrator reads instead (it may speak about the super-administrator, whom nobody else is shown) |
  | `head_only` | listed for the super-administrator only; the route keeps its own check |
  | `rare` | opened seldom: under «Додатково» of its section |
  | `waiting` | asked for a `rare` page: True while something on it is broken or waits, and the page is then among the everyday ones |

- **«Додатково».** `group(tabs, waiting(db, actor, tabs))` gives every section its pages,
  the everyday ones first (`main`), then the folded ones (`more`). Nothing is folded in a
  section with fewer than `MIN_FOLDED` such pages or with no other page.

- **Audiences.** `affects_key(audiences)` gives the locale key of the phrase
  (`admin.affects.*`). Only the combinations in `AFFECTS_KEYS` exist: one audience, or
  `admins`+`coaches`, `coaches`+`cabinet`, `admins`+`cabinet`. `self` («Діє на: лише
  вас.») is for «Мої налаштування» and is refused on a settings page and on a club
  option.
- **Start-up check.** `settings_nav.check()` (called by `create_app`) refuses an unknown
  section, a page without `lead_key` or `affects`, an audience combination without a
  phrase or with `self`, a duplicate key, two pages at one `(group, order)`, and
  `ModuleSpec.audiences` outside `MODULE_AUDIENCES`. Such an application does not start.
- **Who sees which page.** `build(db, actor)` lists the pages one administrator may open,
  by `order`: a `head_only` page for the super-administrator only, the others by the
  administrator's rights (`app/core/rbac/admin_rights.py`: `admin_levels`, `may_open`),
  and a module's pages only while the module is on for the club. `group()` arranges them
  by section and leaves empty sections out; a section links to its first page.
  `current()` finds the section and page being shown. `head_only_path(path)` tells the
  403 page that an address is the super-administrator's alone (a `head_only` page, a
  module page about the whole installation, `/setup/storage`).
- **Templates.** Every settings page extends `core/admin/layout.html`; the parts are in
  [interface.md](interface.md), "Settings pages".

#### Functions of the program (`ModuleSpec`, «Розділи програми»)

An installed module is a function the club can switch off on «Розділи програми»
(`/admin/modules`, `module_setting` table: one row per club, module and role; `"*"` is
the club switch; no row means on). Fields of `ModuleSpec` for that page:

- `audiences`: which audience switches the function has, a subset of
  `MODULE_AUDIENCES` = `("coach", "athlete")`. The page shows the columns «Клуб»,
  «Тренери», «Спортсмени й батьки»; a function without an audience shows «Не стосується»
  there.
- `requires`: other functions that must be on for this one to work. It is not
  `depends_on` (an installation dependency): a need that is not installed is ignored
  (telegram_hub runs without notifications). `check_requires` refuses a cycle when the
  registry loads.
- `area`: the group of the function on the page (`athletes`, `competitions`, `comms`,
  `data`, `club`, `service`); empty means the group of its first menu entry, else
  `service` (`function_area`).
- `about_key`: one sentence about what the function is for; default
  `module.<name>.about` in the module's locale.
- `toggleable=False`: a base function, always on.

`ModuleAccess(session, club_id).is_enabled(module, role)` is the one place that combines
the switches: the club switch is on and every function in `requires` works for the club
(`missing()` lists those that do not); for a role among `audiences`, that role's switch
is on as well; an athlete's (cabinet) switch also needs the personal cabinet (`portal`)
on for cabinets. Administrators, and roles the function has no switch for, follow the
club switch.

#### Club options and the change log

- A `ClubOption` (above) also has `affects` (required; `declared()` refuses a missing
  value or `self`), shown as the option's own «Діє на» line on «Загальні налаштування»,
  and `more_choices`: the long list behind «Інший…» (the time zone).
- **`audit.entity`** (`app/core/audit/labels.py`): a module describes each of its
  audited tables for the change log («Журнал змін») with an `AuditEntity` (`table`,
  `label_key`, `fields`, `values`, `title`, `url`, `module`), contributed under
  `AUDIT_ENTITY_EXTENSION_POINT` from its `audit.py`. Declared, not filled yet: the
  modules' `ENTITIES` lists are empty and `describe()` still returns the raw entry.
- A model's `__audit_private__` fields are logged as changed without their values, and
  `__audit_exclude__` fields not at all; see "Audit log" below.

### Pages without signing in (`core.public_router`, trials)

The `web_router` and `api_router` of a module get the module guard, which needs a
signed-in user, so a module cannot serve a page to somebody who is not signed in through
them. The trials module needs one (the public form «Записатися на пробне») and contributes
it to the extension point `core.public_router`: a list of `APIRouter`s with full paths
(`/trial/{token}`, `/api/v1/trials/public/{token}`). `create_app` includes the routers
of every installed module as they are, without the module guard and without a prefix
(`app/core/web/public.py`, `mount_public_routers`). Such a router is responsible for
itself:

- it decides whether its module is on for the club the page belongs to (the trials
  link names the club; switched off: 404) and never shows anything of another club;
- the global CSRF check of core still applies: before signing in the token is bound to
  the pre-session cookie (`csrf_token_for`), so a form page sets it and an API client
  reads the token from a `GET` first;
- it protects itself from abuse (a hidden field, a rate limit, size limits, no files)
  and never tells whether a person is in the database;
- the paths are public: `tests/api/test_portal.py` lists them in `PUBLIC` once they are
  mounted.

The trials module reads memberships without depending on the membership module
(`app/modules/trials/memberships.py`): only while the module is installed and on for
the club, from its table as the loaded metadata describes it. It publishes
`TrialRequested` and `TrialStatusChanged`.

### Personal data: periods and unusual access

`/admin/personal-data` (the super-administrator's alone; API `/api/v1/admin/personal-data`)
has two halves. Their numbers are in `Club.settings["personal_data"]`.

- **Periods** (`app/core/retention.py`). A module names what grows old (`retention.kind`)
  and what must outlive a card (`retention.keep`). The page counts and lists; nothing goes
  by itself. A removal names its records, needs the tick "I have looked at the list", is
  checked against a fresh list, all or none, and is the module's ordinary deletion: into
  the trash, where the trash's own days, notice and hold apply. A kind can keep a record
  itself (`RetentionRow.kept_key`): the certificate and the policy that count for an
  athlete who has not left, because the reminder rests on them.
- **Unusual access** (`app/core/watch.py`). `count_card` (a card opened),
  `count_cards` (an answer of the API with the contacts of many; the web list does not count) and
  `count_export(session, people)` (next to every `record(session, "export", ...)` that
  lets people's data out; `tests/unit/test_watch.py`) add to `access_tally`: numbers per
  account and hour, never whose cards, for 14 days. Cards are compared with
  the limit over the hour and the one before it, so a burst over the turn of an hour adds
  up. Over the club's limit: an item of "Needs attention" and one letter a day
  (`core.watch`); another on the same day only when the number grew `GROWTH` = 3 times,
  and a letter that did not go is tried again for `RETRY` = 3 days. It warns and never blocks, and a
  number that cannot be written never breaks the page or the export. Which cards were opened
  within these two hours is known to the memory of one process only: after a restart, or with
  several workers, a card opened again may count once more. The numbers are common.

### Deleted records: retention and removal for good

`app/core/trash.py` lists and restores what the modules name through `trash.kind`; it
also removes for good, but never by a path of its own.

- **A kind is purgeable only when its module says how.** `TrashKind.purge(session, ctx,
  row)` is the module's own removal (rows that belong to the record, files through
  `delete_after_commit`, events); `purge_row` is the plain one for a record nothing
  hangs on; `purge_note(session, ctx, row, t)` is one sentence for the confirm dialog
  about what goes along; `purge_words(session, ctx, rows, t)` says the notes and refusals
  of a whole page, for a kind whose words take queries. A kind without `purge` is listed and restored only: not by
  hand, not by "Очистити все", not by the job. Core calls a purge inside a savepoint,
  so one that fails leaves the record and its files whole.
- **Three ways, one path:** `TrashService.purge` (one record), `purge_all`
  (everything purgeable, one audit entry with the counts) and `purge_expired` (the
  daily job). All three are for administrators only: the service refuses anybody else
  when it is built.
- **The job** `core.trash_retention` (`run_retention`, declared in
  `app.core.trash.JOBS`; core is not a module, so `collect_jobs` takes it next to the
  `scheduler.job` contributions) works club by club, each in its own transaction, by
  the club's clock and the club options `core.trash_purge` / `core.trash_days`. It acts
  as an administrator without a user; the audit log names the program.
- **Nothing goes unannounced.** `TrashPurgeSoon(count, days, purge_on)` is published
  once a day at most for the records that go within 7 days and were not announced yet
  (a module that tells people subscribes; core also writes to the administrators
  through `core.mailer`). A notice counts only when it reached somebody: the event is
  marked only when the modules of `trash.notice` (a `callable(session, club_id) -> int`;
  notifications) say it reaches at least one administrator now, the letter only when
  it went out. A
  record goes only when such a notice of at least 7 days ago covered it; otherwise
  the job waits. On its first run for a club, and whenever it finds the club's choice
  changed, the job holds its hand for 7 days (`TrashService.hold_until`) and
  announces the backlog first; so it does when it finds records nobody was told about
  in time and a notice can go out. A hold and its notices count anew after a gap of more
  than 3 days in the job's runs (`trash_retention_run`), a restore of the database or a run
  dated in the future: the rule is the one of the audit log (`trusted`, see "Audit log").
  The marks are audit entries of the entity `trash`:
  `retention` (a hold began) and `notice` (said that day, by event or by mail).
- **What became removable is announced first.** The hold mark remembers the kinds the
  job could purge for the club (`_kinds`) and the records it kept on purpose (`_kept`).
  A kind that was not there (its module was switched off for the club, or it had no
  purge) and a kept record that is kept no longer begin a new hold, with a notice about
  the whole backlog.
- **A record that must stay.** `TrashKind.purge_kept(session, ctx, ids)` gives the
  records that are not removed for good and the reason (a locale key). The athlete's
  answers with the `retention.keep` providers that also hold «Особисті дані» (those with
  `RetentionKeep.for_good`: money and things of the club; not the trials), and
  `AthleteService.purge` refuses the same way (`PurgeKept`), so the job, «Видалити
  назавжди», «Очистити все» and the profile have one rule. The page shows the reason
  in place of the day, the notice and the dialog of «Очистити все» do not count the
  record, the job reports it as kept.
- **The page promises only what happens:** `TrashService.automatic` is true when the
  option is on, some kind has a purge, the scheduler has the job and the
  administrators can be told (`can_notify`); otherwise no row shows a day of removal.
- **"Очистити все" takes what its dialog counted:** the page and the API
  (`purge_until`) give the moment of the latest purgeable deletion; `purge_all(until)`
  removes nothing deleted after it.

## Domain events

```mermaid
sequenceDiagram
    participant S as Service
    participant DB as Session
    participant BUS as Event bus
    participant H as Subscribers
    S->>DB: write rows
    S->>BUS: publish(session, AthleteCreated)
    Note over BUS: queued (app.core.db.after_commit)
    S->>DB: commit
    DB-->>BUS: the outermost transaction is committed
    BUS->>H: dispatch (errors logged, isolated)
```

Events are dispatched only after a successful commit of the whole transaction (dropped
on rollback), so a subscriber, which reads with a session of its own, finds the rows.
The release of a savepoint dispatches nothing; a savepoint that is rolled back takes
the events published inside it along and leaves the earlier ones of the transaction
queued. A failing subscriber never breaks the request. The bus interface is small so it
can later be backed by an outbox table or a broker.

**After the commit, after the rollback.** Anything that must wait until the data is
really stored (tell somebody, remove a file that a change replaced) is registered with
`app.core.db.after_commit(session, fn)`; anything that undoes what a rollback does not
undo by itself (a file written for a row that is given up) with
`after_rollback(session, fn)`. Both know about savepoints: `after_commit` runs once the
outermost transaction is committed and never if the transaction, or the savepoint the
function was registered in, is rolled back; `after_rollback` runs when that savepoint or
the transaction is rolled back, and never after the commit. Nothing listens to
SQLAlchemy's own session events `after_commit` and `after_rollback`: the first also
fires when a savepoint is released, while nothing is committed yet, and the second for
the rollback of any savepoint (`tests/unit/test_architecture.py` refuses such a
listener outside `app/core/db.py`).

Published today:

`AthleteCreated`, `AthleteUpdated`, `AthleteDeleted`, `AthleteRestored`,
`WeightRecorded`, `RankAwarded`, `AthleteRegistered`, `ResultAdded`,
`AttendanceRecorded`, `AttendanceScanned`, `PaymentRecorded`, `MembershipExpiring`, `MedicalCertExpiring`,
`ChangeProposed`, `ChangeDecided`, `MessageSent`, `AnnouncementPublished`,
`NotificationSent`.

Other modules subscribe to these in `on_startup` without changing the publishing modules;
for example, notifications subscribes to `ResultAdded` to send medal congratulations, and
to `MessageSent`, `AnnouncementPublished` and `ChangeDecided` to tell the personal
cabinets (below). Events carry ids only; a subscriber reads the rows itself, with its own
access rules.

### Marks of a training

`app/modules/attendance/marking.py` is the one place that draws and writes a marking sheet;
«Сьогодні» (`app/modules/today`) and any other day use the same service, template
(`attendance/sheet.html`) and script (`static/js/attendance-marks.js`).

* A tap writes one mark at once; the first one creates the record of the training. The same
  button again removes the mark (`AttendanceService.unmark`).
* An athlete nobody has marked has **no** row in `attendance_mark`. Statistics, memberships
  and reports count rows only, so "not marked" is neither present nor absent.
* «Решта присутні» skips whoever may not train at all or gave a notice of absence and says
  who; a partial restriction is marked like the others. «Решта відсутні» gives "excused" to
  those who may not train and skips those with a notice. The reason is shown only with the
  right to it; the name is listed anyway.
* A tap tells the mark it was made on (`was`): when somebody has changed it since, nothing
  is written and the fresh row comes back.
* A record whose marks were all taken back stays (a scan of the entrance is remembered by
  its id) but counts nowhere: every count of trainings asks `took_place()`.
* A past day of a person with the level "propose" is sent as one change request: the page
  collects the marks and sends them together, a single mark is refused (422).
* Tabs: `marking.tabs`. `/attendance` alone leads to the first of them; with `source`,
  `club` or `session` it is the sheet. A list that belongs to no group is named by `club`.

### QR attendance and the entrance device

`app/modules/attendance/qr.py` (the rules) and `qr_routes.py` (the pages and the API).

* **The code** of an athlete is 40 random decimal digits (about 133 bits) in
  `attendance_code`, one row per athlete, shown as a QR code on the printable card
  (`/attendance/codes/<athlete>`: the right to read attendance and contacts) and in the
  personal cabinet (the dialog of the top bar, `topbar.panel`, opened from every page and
  from a card). Digits,
  because a scanner types what it reads and digits survive any keyboard layout. A new code
  (the write right on attendance) replaces the old one in place.
* **The phone hears of the scan.** Every decided scan (the device's, and a "present" by the
  coach's camera on «Сьогодні») leaves its result by the code (`attendance_code.last_scan`,
  `last_scan_at`, not audited). While the code is open the cabinet asks
  `GET /my/entry-code/scans` every 1.5 seconds, for five minutes at most; the answer has
  the age of the scan in seconds, not its time, since a phone's clock may be wrong. A
  mark folds the code; a refusal or "see the coach" stays until closed.
* **The device** (`attendance_device`, administrators only, `/admin/attendance-devices`) is
  a link with a 256-bit token for one member club; only the SHA-256 of the token is stored,
  and the link is shown once. Switched off, deleted or given a new link, the old address
  answers 404 at once.
* **The device's page is the one page of a module that opens without an account**:
  `GET /attendance/device/<token>` and `POST /attendance/device/<token>/scan`. The core
  mounts module routers behind `module_guard`, which needs a signed-in person, so these two
  are plain Starlette routes appended to the module's web router: FastAPI gives router-level
  and application-level dependencies to its own path operations only. They do the checks
  themselves: the token, the module switch of the device's club (404 while attendance is
  off), JSON-only scans (no CSRF token: there is no session to ride on, and another site
  cannot send JSON without a preflight), a limit of 120 scans a minute per device (per
  process), their own `Permissions-Policy` (the camera for the page itself) and a filter
  that masks the token in the access log. The page shows no person until a scan, and after
  it only a first name with the first letter of the surname, the training and the result.
  The club it shows is the device's own (the token names it), as the standard mark of
  letters: an uploaded logo is served to signed-in people only.
* **Which training.** Attendance does not import groups. A scan reads the roster sources
  (`attendance.roster_source`): `trainings(day)` names the sheets of the day (the roster
  and the start are in `Training.href`, the end in the optional `Training.end`; without it
  a training is taken as 90 minutes long), `resolve` says who is in a roster. A scan counts
  from 30 minutes before the start to the end, on the club's clock; of several trainings
  the nearest start wins. The mark goes through `AttendanceService.apply` into the session
  the coach's sheet uses, with `AttendanceMark.source = "qr"` (empty for a mark set by a
  person; a person changing the mark clears it).
* **Who writes.** A scan has no user: it reads and writes as an actor without a user id,
  named after the device, with the reach of an administrator's query inside the device's
  club (`qr._device_actor`). Every decision about a code, a refusal too, is an audit row
  (`scan` on `attendance_device`, with the athlete and the session) and an
  `AttendanceScanned` event; nothing subscribes to it yet. A scan that meets a coach's
  save of the same mark at the same moment is rolled back and leaves an audit row
  `conflict` without an event. A scan over the rate limit is answered before anything is
  looked up and leaves nothing, so a flood cannot fill the audit log.
* **The scanner of a signed-in person** (`scan_routes.py`: the page `/attendance/scan`,
  `GET /api/v1/attendance/scan/clubs`, `POST /api/v1/attendance/scan`) makes the same
  decision (`qr._decide`) for the person at the reception, a coach or an administrator.
  It needs the right `attendance.scan` and nothing else, and works at the member clubs
  the person is assigned to (an administrator: at all). The person need not be able to
  read athletes, groups or attendance, so the decision reads as an administrator would,
  inside `qr.scan_by_person` only; what comes out is `ScanOutcome`. The mark, the audit
  row (`scan` on `attendance_code`) and the event (`actor_id`, no `device_id`) name the
  person, who is not taken for the coach of the session. The rate limit is per person.
  Hiding "Attendance" (`nav:/attendance`) leaves the scanner in place (`NavItem.allow`).
* **Reading the code** is one script for the three pages (the device, «Сьогодні», the
  scanner), `static/js/attendance-scan.js`, with the shared blocks in
  `attendance/_scanner.html`. The camera picture is read by the browser's
  `BarcodeDetector` where it knows QR codes, else by our own `static/js/qr-read.js`
  (Safari, Firefox, Chrome on Windows). The picture never leaves the phone.
* **The coach's word wins.** When a scan has counted the athlete for a training and a
  person has changed or removed that mark since, a new scan writes nothing and answers
  `by_coach`: a card at the door does not undo a coach's correction, nor use up a training
  of the membership again. The mark does not remember that it was a scan's (a person's
  change clears `source`), so `qr._overruled` reads the `marked` scan rows of the audit
  log of the last day. An "absent" the coach's save gave a latecomer who has not scanned
  yet still becomes "present".
* **Public routes.** The two device routes are plain Starlette routes in the module's web
  router, outside the core's module guard and the cabinet wall test, which looks at
  `APIRoute`s only. `tests/api/test_attendance_qr.py` checks that they are the only plain
  routes of the application besides the core's own; a module that needs another public
  page must be added there on purpose.
* **Two writers at once** must not each start a session of the same training. Whatever
  writes a sheet (a scan, a coach's tap, a sheet sent as a whole, an approved proposal)
  and whatever cancels or moves a training takes one lock before it reads
  (`attendance.service.lock_marks` inside `savepoint`: `BEGIN IMMEDIATE` on SQLite; the
  write lock of `begin_write` and the member club's row on PostgreSQL), so several server processes queue up. Behind the lock a
  partial unique index allows one live sheet per training of a group (member club,
  group, day, hour); sheets doubled before the index came keep `twin` and stay outside
  it until an administrator has left one (`attendance_0005`). The rate limit of the
  scans is counted in each process.

## Many requests at once

* **Connections.** A request keeps its database connection from the first query to the end
  of the answer, but goes back for a thread at every step (each dependency, the page).
  With fewer connections than requests all the threads can wait for a connection while
  those who have one wait for a thread. So on SQLite a connection is never waited for
  (`app.core.db._pool`); writers queue for the lock of the database, five seconds at most.
* **Threads.** `SCM_REQUEST_THREADS` (16) requests are worked on at the same moment. The
  work is Python's, one thread at a time, so more threads make everybody slower; fewer
  leave no reserve when some of them wait for a mail server.
* **Pages in turn.** Of the pages a module names in `ModuleSpec.in_turn` (the cabinet) three
  are worked on at once; the others wait in `app.core.web.in_turn` without a thread and
  without a connection. A hundred families then get their pages in half the time, and the
  door does not wait among them. Nothing is kept between two requests.
* **Read once a request.** `app.core.db.read_once(session, key, read)` keeps what a page,
  its menu and its cards all ask for (the switches of the functions, the athletes of the
  account, a preference) until the session writes, commits or rolls back. It works only in
  the session of a request (`get_session`, `one_request`). A decision that must see what
  another request has just written reads under its lock instead.
* `tests/api/test_at_once.py` asks a real server side by side; `scripts/load_test.py`
  measures it on a full club (`docs/release-checklist.md`).

## Scheduled jobs

`app/core/jobs.py` runs core's own jobs (`core_jobs()`: `core.trash_retention`, the
removal for good of old deleted records, `core.held_uploads`, hourly, the removal of
files a form kept while it was shown again with errors, see "Files" below, and
`core.sign_in_changes`, daily, the notes of old changes of the sign-in data) and the `ScheduledJob` contributions of all
installed modules (extension point `scheduler.job`) in one APScheduler background scheduler, using cron
fields in `SCM_TIMEZONE` (the installation's zone; what "today" is inside a job is each
club's own, see "Time: the club's today"). A job does not run twice at once:
`max_instances=1` inside a
process and a file lock in `data/jobs/` across workers. A lock or a start marker dated
ahead of the clock (the clock was wrong when it was written) counts as absent, with one
warning in the log. Errors are logged and do not stop
the scheduler. The scheduler is not started when `SCM_ENV=test`. Jobs can also be run
by hand: `python -m app.cli jobs list` and `python -m app.cli jobs run <id>`.

A nightly job (a fixed hour and minute) whose hour passed while the computer was off or
asleep is **made up**: `jobs.catch_up` looks every 10 minutes, first two minutes after
the start. One run however many nights were missed, the backup before the others, not
later than `ScheduledJob.catch_up` (20 hours) after the hour. A job about "today"
(`same_day`: the membership and medical checks) is made up on the same day only. The start
marker and the lock keep it single across restarts and processes; a run that was cut off
is repeated once its lock is half an hour old (a running job freshens its own), one that failed waits for its next hour. A job
that cannot begin because something it needs is held raises `jobs.JobPostponed`: that counts
neither as a run nor as a failure, and it is tried again. A
job that ends with an error, or catches the error of one club and calls
`jobs.partly_failed(error)`, leaves `data/jobs/<id>.failed` (the type of the error only)
until it works; `jobs.failing` reads it. Every job has a name for people: the locale key
`job.<id>`.

Registered today: `membership.daily_check` (06:10), `medical.daily_check` (06:15),
`notifications.daily_scan` (every 15 min), `notifications.dispatch` (every 2 min),
`notifications.telegram_poll` (every minute), `polls.tick` (every minute) and `shop.import_cleanup` (every 30 min: photo
archives of an import nobody applied). Backups keep their own scheduler but are made up with the other jobs (see
[backup-restore.md](backup-restore.md)).

## Time: the club's today

Every club has a time zone: the club option `core.timezone`, chosen on *Settings →
Загальні налаштування*. A club that did not choose has the installation's zone,
`SCM_TIMEZONE`. Which day it is, and what time, is the club's and never the server's
(`app/core/clock.py`), so code does not call `date.today()` or `datetime.now()`:

| Where the code runs | What it asks |
| --- | --- |
| a route, a service, a widget, a counter: anything that has a `ClubContext` | `ctx.today()`, `ctx.local_now()` |
| a background job or an event subscriber: a session and a club id, no request | `club_today(session, club_id)`, `club_local_now(session, club_id)`, `club_timezone(session, club_id)` |
| a route that hands "today" to its template, or the template itself | `page.today()`, `page.local_now()` |

`today` is the club's date. `local_now` is the club's wall clock: an aware `datetime`
in the club's zone, **for display and for taking the date or the time of day only**.
It is never stored, bound into a query or compared with a column. SQLite's `DateTime`
drops the offset without converting, so `row.sent_at = ctx.local_now()` or
`Model.sent_at <= ctx.local_now()` would be wrong by two or three hours, silently, and a
comparison in Python with a loaded (naive) value raises. A moment that is stored or
compared is `app.core.db.utcnow()`.
`tests/unit/test_club_options.py::test_local_now_is_never_stored_or_compared_with_a_column`
shows the trap. The zone comes from the options cache, so asking costs no query on most
calls.

- The `ClubCtx` dependency finds the zone once per request and keeps it on the context
  (`ctx.zone`). The clock itself is read at each call: a request that runs over
  midnight sees the new day. Whoever has a session builds a context with
  `app.core.clock.club_context(session, club_id, actor)`, which does the same. A
  context built without the zone (`ClubContext(club_id, actor)`) looks it up when it is
  asked: in the options cache, else through a short database session of its own.
- A job that goes over the clubs asks per club: the reminder scan and the quiet hours
  of the notifications (`app/modules/notifications/delivery.py`), the daily medical
  check (`app/modules/medical/jobs.py`), the "storage is low" notice.
- A stored zone that is not a zone falls back to the installation's, with a warning in
  the log; an `SCM_TIMEZONE` that is not a zone is read as UTC by the clock.
- The server's clock may be ahead for a while and then put right. A stored mark ("done on
  that day", "checked at", "seen at") or a counted row dated later than now must not stand
  for now: bound it from above too. For "not more than N in an hour" there is
  `app.core.db.lately(column, window, now)`.
- `clock._utcnow` is the only reader of the system clock for all of this. The tests hold
  it at the moment the run began (so a run over midnight keeps one "today"), and a test
  replaces it to stand just before or after midnight.
- A pure function (a status rule, a validator of a form, what the API answers for a
  record) does not read a clock at all: it takes `today` from its caller.
  `mount_record_routes` hands the club's day to `out(record, today)`; a list of 500
  rows finds the zone once.
- Places without a club (the sign-in page, the setup wizard) use the installation's
  zone: `Page.today()`, `Page.zone()`.

**Moments shown to people** are stored in UTC and printed in the club's zone:
`fmt_dt(value)` (date and time) and `fmt_date(value)` (the day; of a `datetime`, the day
it was in the club) in templates, `page.fmt_iso(text)` for a moment kept as ISO text,
`club_timezone(session, club_id)` in code that writes a letter. A template never calls
`value.strftime(...)` on a stored moment. Dates a person types to pick stored moments
(the "from" and "to" of the audit log) are the club's days as well: the bounds are the
club's midnights, converted to UTC before they are compared with the column
(`AuditQueryService._day_start`). One kind of value is the club's wall clock
already and is printed as it is: the time of a leg of a trip (`TeamLeg.starts_at`, "the
bus leaves on the 5th at 07:30") is kept without a zone, the way it was typed, and is
compared with `app.modules.teams.service.wall_clock(ctx)`.

**The clocks change twice a year.** "Today" follows the club's zone through the change:
no day is skipped or comes twice, although the day of the change is 23 or 25 hours long.
A time of day that a person sets (the send time of a reminder, the bounds of the quiet
hours) is compared with the club's wall clock, so an hour the clocks skip in spring is
over as soon as the clock shows a later one, and an hour they repeat in autumn has come
when it first comes: a reminder set for 03:30 goes out at 04:00 on the spring night and
once, at the first 03:30, on the autumn night (it is sent once a day). A moment worked
out from a local time and kept in UTC (a post scheduled in Telegram, the end of the
quiet hours a notice waits for) takes an hour that does not exist as the same time an
hour later, and of a repeated hour the first one; a post scheduled inside the repeated
hour after its first occurrence has passed means the second, the one still ahead.

**The zone itself can be changed.** Nothing is sent twice (the key of a reminder is its
occasion, not the day it was sent on). Moved east across midnight while a rule's send
time of the old day had not come, the club's calendar jumps over that day: the scan
keeps the latest day it did for each rule (`ReminderRule.scanned_on`), sees that the day
before today is missing and does it at once (`delivery._days_to_scan`). Only that one
day: a rule nobody looked at for longer brings no old news.

`SCM_TIMEZONE` stays the zone of what belongs to the installation rather than to a club:
the cron schedule of the jobs and the hour of the daily backup. Only
`app/core/timezones.py`, `app/core/jobs.py` and `app/core/backup/scheduler.py` read it.

**The rule is held by a test.** `tests/unit/test_clock_rule.py` reads every file under
`app/` and fails when one reads a clock that is not the club's, in Python or in a
template: `date.today`, `datetime.now`, `datetime.today`, `datetime.utcnow` (called or
passed on), `fromtimestamp` without a zone, `time.localtime` / `gmtime` / `strftime`
(also imported by name), the day or the time of day of a UTC reading
(`utcnow().date()`, also through a name it was assigned to), the clock of the database
(`func.current_date()`, `func.now()`, `CURRENT_DATE` or `date('now')` in SQL text); and
when `settings.timezone` is read outside the three files above. It reads the syntax of
one file at a time, so it catches the usual ways, not every way. `app.core.db.utcnow`
and `clock._utcnow` are the readers of the system clock. A place that really has to
read it itself goes on the `ALLOWED` list of that test: the file, the function and the
reason why neither the club's clock nor `utcnow()` serves there; an entry that no
longer matches a call fails as well, so the list shrinks when the code does. No module
is on it: besides the readers of UTC there is one migration, which works out each
club's day itself. The full inventory of what was moved, what stays in UTC and why is
`docs/development/design/club-today-inventory.md`.

The tests live by the same rule, held by the same file (`TESTS_ALLOWED`): no test reads
the machine's clock for a date. `tests/conftest.py` holds the club's clock at the moment
the run began, `club_day()` is "today" of every test, and `SCM_TEST_NOW` sets that moment
on purpose, so the suite does not depend on the time of day it runs at, on the zone of
the machine, or on midnight passing while it runs
([adding-a-module.md](adding-a-module.md), "Time in tests").

## Tenancy

```mermaid
erDiagram
    CLUB ||--o{ USER : "has"
    CLUB ||--o{ MEMBER_CLUB : "has"
    CLUB ||--o{ ATHLETE : "owns"
    MEMBER_CLUB ||--o{ ATHLETE : "trains"
    MEMBER_CLUB }o--o{ USER : "coaches"
    MEMBER_CLUB ||--o{ ATHLETE_SHARE : "shares"
    ATHLETE_SHARE }o--o{ MEMBER_CLUB : "with"
    ATHLETE_SHARE }o--o{ ATHLETE : "includes"
```

* **Club (tenant).** Every business table has `club_id`. `TenantRepository` adds the
  filter to every query and sets it on insert, so a module cannot forget it. The first
  club is created by `create-admin`; another tenant is just another `club` row.
* **Member clubs** are the sports clubs (gyms, teams) inside one installation. An athlete
  belongs to one member club. A coach sees only athletes of the member clubs they are
  assigned to; a coach with no assignment sees no athletes.
* **Sharing.** A coach (or admin) can share selected athletes of their member club with
  other member clubs, choosing exactly which fields are visible. Recipients get a
  read-only view of those fields only. Deleted athletes, athletes who left the club and
  expired or paused shares drop out automatically.
* **Exchange between installations** is done with CSV: report builder export (the coach
  picks the columns) and the athlete CSV import with a preview step.

## RBAC

```mermaid
flowchart TD
    P[permission string<br/>athlete.weight.update] --> R{role}
    R -- admin --> ALLOW[allow]
    R -- athlete --> DENY[deny<br/>the cabinet reads by ownership]
    R -- coach --> A{action}
    A -- delete / restore / purge / approve --> DENY
    A -- export --> E{resource exportable<br/>and level = write?}
    E -- yes --> ALLOW
    E -- no --> DENY
    A -- read --> L1{level >= read?}
    L1 -- yes --> ALLOW
    L1 -- no --> DENY
    A -- create / update --> L2{level}
    L2 -- write --> ALLOW
    L2 -- propose --> PROP[propose<br/>change request]
    L2 -- read / none --> DENY
```

* Permissions are explicit strings `<resource>.<action>`. The only place that interprets
  roles is `app/core/rbac/permissions.py::decide`; there are no `if role == ...` checks in
  modules.
* **Roles** (owner's decision Q2, design in `docs/development/design/roles.md`):
  `user_club.club_role` is the role people see — `admin`, `head_coach`, `coach`,
  `assistant`, `reception`, `parent`, `athlete` — and `user_club.role` stays its access tier
  (`admin`; `coach` for head coach, coach, assistant and reception; `athlete` for parent and
  athlete). `decide` and every existing check work on the tier; a check constraint keeps
  the two consistent. The super-administrator is a hidden flag on the user, never a role
  and never shown; there is exactly one, the owner (partial unique index
  `uq_user_single_superadmin`, core_0015), and a coach gets only an ordinary
  administrator's powers (`user_club.admin_rights`), given and taken back by the owner.
* **Reception** (`reception`, core_0016) scans the visitors and sees the schedule. It is
  no coach: pickers and counts of coaches take `LEADING_CLUB_ROLES`, not
  `STAFF_CLUB_ROLES`. Only an administrator appoints it. Reading the schedule does not
  show who is in a group or waits for a place (`GroupService.sees_people`): that needs the
  athletes, the attendance or the right to change groups.
* **Levels** (none / read / propose / write) per resource; `Resource.on_off` leaves only
  none and write, for a right that is a yes or a no. A coach-tier person's level is
  their own level (`permission_grant`), else the club's level for their role
  (`role_grant`), else the role's built-in default (`app/core/rbac/defaults.py`, taken
  from the former presets head / coach / assistant). People from before the roles whose
  preset is not known have `inherit_defaults` off: only their own levels count. The admin
  edits the roles' defaults and people's own levels in the permission matrix
  (`/admin/permissions`, API `/api/v1/admin/roles` and `/api/v1/admin/permissions`).
  Changing a person's staff role drops their own levels. Every change is audited
  (`role_grant`, `permission_grant`, `permission_reset`). The presets API is deprecated.
* The cabinet role follows the account's live `portal_link` rows: only children linked
  as a parent — `parent`, otherwise `athlete` (`PortalService` keeps it in step).
* **Administrators** (owner's decision Q8, `roles.md` §10): an administrator acts only in
  the clubs of his `user_club` rows. The admin area opens by rights
  (`app/core/rbac/admin_rights.py`): the router dependency `require_admin_area` maps the
  path to an `admin.*` right; the level is the person's own `permission_grant` row, else a
  narrow built-in default; the super-administrator has every right, and unmapped admin
  paths, backups, the administrators' rights and making administrators are his alone.
  Module routers are mounted with `require_module_area` too: a module's settings page
  that reaches outside the club (cloud, Telegram bot, club mail, notification
  destinations, attendance scanners) needs `admin.options`, the payment details
  `admin.payment_details`.
  `user_club.admin_rights` gives a coach-tier person the `admin` tier in that club only
  (`UserClub.tier`).
* **Propose** stores a change request with a before/after diff. An admin approves or
  rejects it in *Change requests* (a coach may decide the edits athletes send from the
  cabinet, see below); approval is applied through the module's `change.handler` and
  audited.
* **Possible duplicates** of an athlete (same phone, e-mail, or name + birth date in the
  club) have one rule, `app/modules/athletes/duplicates.py`: form, API, CSV import,
  exchange, trials and approvals all use it. `AthleteService.save` raises
  `PossibleDuplicates` (a core `NeedsConfirmation`, 409 in the API) until the caller
  confirms. What the viewer may not see is only counted as a hidden match. The page
  confirms with a token of the values it showed, so other values are asked about again.
* Deletes are soft (`deleted_at`) and admin-only; restore and purge (hard delete, with
  confirmation) too. `TenantRepository` enforces this a second time.
* Backups and backup downloads are super-admin only, because a backup holds every club.

### Accounts of athletes and parents

The role `athlete` has no permissions: `decide` denies every permission string, so no
matrix row can open anything to it. Two more rules make the role safe by construction
rather than route by route:

* `get_actor` (the dependency every signed-in route goes through) refuses the role with
  403 unless the path is one a module named in `ModuleSpec.athlete_paths` (`/my`,
  `/club`) or one of the core's own (`/`, `/account`, `/logout`, `/api/v1/auth`). A
  route that forgot a permission check is closed to athletes all the same.
* The cabinet reads by **ownership**, not by permission: `portal_link` says which user
  account may see which athlete (`relation` self or parent, `ended_at`). A parent's link
  stops counting on the athlete's 18th birthday (computed, nothing is rewritten). Cards
  of other modules (`athlete.portal_card`) get the club and the athlete, never the
  viewer, and query their own tables by those two ids.

**The pages** (`app/modules/portal/pages.py`). `/my` is short on purpose: the next training,
the lines of `PortalCard.brief` (`danger`, `warning`, `accent`, `muted`, in this order) and
the links to the other pages. The cards are on `/my/training`, `/my/payment`,
`/my/documents` and `/my/results` by `PortalCard.section`; `/my/profile` has the personal
data and the requests to change them. A page without a card for any athlete of the account
is not in the menu (`NavItem.shown`); it still answers, with a sentence and the way back.
Whose cabinet is shown: `?a=<athlete id>`, else the cookie `scm_child` with the last choice,
else the first (`pages.choose`, also used by messages, polls, lessons and the shop; the
dialog with the entry code reads the cookie). An id that is not the account's own is
ignored. Notices sent before the pages existed lead to `/my?a=…#change-…`;
`static/js/cabinet.js` forwards them. The API: `GET /api/v1/my/athletes/{id}/summary` and
`GET /api/v1/my/athletes/{id}/cards/{section}`.

### Payment details

`membership_payment_details` keeps where people pay the club: a set for the club and, where
needed, a set for a member club, which replaces the club's as a whole
(`membership/payment_details.py`; two partial unique indexes allow one live row each). An
IBAN is checked by its form and mod 97, a card number by Luhn, a payment link must be
`https` without a user name, each part of its host in one alphabet. The purpose is a
template with `{name}` and `{month}`, typed in the words of the locale. The settings are open by a right nobody but the
super-administrator has until it is given: `admin.payment_details` for an administrator, the
resource `membership.details` (on or off) for the others. `Resource.admin_right` ties the two:
an administrator without the first neither opens the pages nor gives the second.
`/admin/payment-details` is among the settings,
`/membership/payment-details` for the others, `GET`/`PUT /api/v1/membership/payment-details`.
Who is not an administrator changes only the sets of the member clubs they work in, and the
common one only while there are no member clubs. The change log has the values before and
after; `PaymentDetailsChanged` tells every administrator but the author in the application
(`notifications/payment_details_notice.py`) who changed them and for which club, without the
values. The set of a deleted member club stays while the club is in the trash and goes with it
for good (`athletes.member_club`); deleting or restoring such a club is told as well. The
cabinet shows the set through a card, so only an account linked to an athlete sees it. The
application takes no payments.

Invitations to the cabinet reuse the core invitation service. A module vouches for the
caller with `authorized=True` after its own check (`athlete.account` and the coach's
member clubs); such a caller can invite to the athlete role only. The link between the
new account and the athlete is an `invitation.option` applied when the account is
created. The option also answers `usable(session, invitation)`: while the athlete is
gone or too old for the relation, the module is off, or the issuer could not issue the
invitation today, the link counts as cancelled and no account is created.

### Messages with the cabinets

`cabinet_message` rows belong to an athlete: the thread is what the staff of that
athlete and the accounts holding the athlete's cabinet share. The staff's access is a
permission (`message`) plus the coach's member clubs; the cabinet's access is ownership
(`PortalService.my_athlete`), checked by the route before the service is called.
"Unread" is per account: a user preference keeps when each thread (and the athlete's
announcements) was last opened. An announcement stores its audience (`all`, `club`,
`group`); the group audience is used only while the groups module is on, through a
guarded import, so messages does not depend on groups. `MessageSent` (ids only) lets the
notifications module tell the staff who may read the thread, or, for the club's answer,
the accounts that own the athlete; `AnnouncementPublished` (ids only) lets it tell the
cabinets the announcement is addressed to. The text never leaves the application, and
the audit trail excludes the body.

Video lessons (`lessons`) keep a link, never a file: `app/modules/lessons/links.py`
accepts https links to an exact list of YouTube and Google hosts and stores a canonical
form built from a constant and the checked ids. The audience (`all`, `club`, `group`)
repeats the approach of the announcements (the group audience through a guarded import
while groups are on) without importing messages, including `Athlete.live_club`: a
deleted member club counts as none. A coach manages the lessons of the member clubs and
groups the coach works with, switched off or not; a section is shared, so a coach
changes it only while every lesson in it is the coach's. "Watched" is a row per account,
athlete and lesson (`lesson_view`), so the staff's count is one query; the staff never
gets the names. The trash kinds `lesson` and `lesson_section` have a `restore` of their
own: a section is refused while a live one has its name (no unique index), a lesson
comes back without a section that is deleted.

### Edits from the cabinet

An athlete's account writes nothing. `athletes.selfedit` cleans the submitted fields and
files change requests for the existing `athlete` handler, one per permission group, each
naming `<group>.update` as its `decide_permission`. A request is decided by an
administrator, or by a coach for whom both hold: the coach has that permission (so could
have made the edit directly), and the handler's `decidable(session, ctx)` condition
selects the request (for athletes: the record is in the coach's member clubs), and the
handler's module is on for the coach and its `section` is not hidden from them. Nobody
decides their own request. `ChangeProposed` makes the notifications module tell everybody
who may decide (`app.core.changes.service.deciders`); `ChangeDecided` makes it tell the
author of a request filed from a cabinet, with the decision note. The author may withdraw
a pending request; a new edit from the cabinet withdraws the earlier ones first.

### Absence notices, photos of documents and tournaments in the cabinets

Four things a cabinet may do besides asking for a change; each belongs to its module and
goes through `PortalService.my_athlete` (404 for anybody else's athlete).

- **Absence notices** (module `absence`, table `absence_notice`): "will not come", for one
  training (slot and planned day) or for a span of days, with a reason and an optional own
  text. A notice about one training keeps the slot and the day by the schedule, so it
  follows the training when that is moved, and is not listed while it is cancelled; it
  may be withdrawn until the training starts. It marks nobody. The marking sheet reads it
  through
  `ABSENCE_NOTICE` (`app/modules/attendance/extensions.py`), the staff's list is
  `/absences`. Only whoever may open the sheet of the athlete's group reads it; the reason
  and the text are private data and stay out of the change log. `AbsenceReported` makes
  the notifications module tell one person per training (the substitute, the group's
  coach or the responsible person) once; `AbsenceWithdrawn` tells those the first notice
  has reached that the athlete comes after all.
- **Photos of documents.** What is the same for every document lives once in
  `app/modules/portal/uploads.py` (send, replace, take back, find, decline, keep the file)
  with the abstract model `DocumentUpload` and the macros of `portal/_upload.html`; a
  module adds its table, its `UploadKind` and what confirming means.
- **Certificate photos** (module `medical`, table `medical_certificate_upload`): one waiting
  photo or PDF per athlete, stored as the scans are (type checked by content, metadata of
  pictures removed). Whoever holds `medical.create` confirms it with the dates, which
  creates the certificate with that file, or declines it with a note;
  `CertificateUploadDecided` tells the sender. Until then the certificate's state does not
  change. A photo waits in an upload area of its own (`medical_uploads`), which the cloud
  copies leave alone, and moves to `medical` when it is confirmed. The waiting ones
  are an `attention.source`.
- **Policy photos** (module `insurance`, table `insurance_policy_upload`): the same, with
  `athlete.insurance.create` and an end date the family may add as a hint. The staff enters
  the policy; `PolicyUploadDecided` tells the sender.
- **Coming tournaments** (module `competitions`, `cabinet.py`): those the athlete is entered
  for, those of the own member club and for everybody (`tournament.member_club_id` empty),
  and those of the clubs the account follows (preference `competitions.followed_clubs`).
  `tournament.hidden` keeps a tournament out of the cabinets except for the entered.
  Never the participants. When a member club is removed for good, its tournaments are
  hidden first: without a club they would be for everybody.
- **Requests to take part** (`requests.py`, table `tournament_request`): one waiting request
  per athlete and tournament, kept by a partial unique index. It enters nobody. Whoever
  holds `tournament.update` and sees the athlete declines it with a note, or, with the
  right to enter athletes, approves it: the entry goes through `RegistrationService`, whose
  `answer_request` closes the waiting request however the athlete was entered. Visibility
  and the start day are checked when it is sent and again at the approval.
  `TournamentRequested` tells the staff who may answer, `TournamentRequestDecided` the
  family. Both notes are private data and stay out of the change log.

### Relationships between athletes

Module `family` (tables `family_invite`, `family_relation`): athletes of the club who are
parent and child, brother and sister, relatives.

- **The way of a relation.** One side says in the cabinet who the other is and shows a QR
  code (`/my/family/join/<token>`; ten minutes, one use, stored as a hash, masked in the
  access log by `MaskFamilyToken`). The other side reads it signed in, sees who asks and as
  whom, and agrees or refuses. Then whoever holds `athlete.core.update` outright (a coach who may
  only propose does not) and sees one of the two confirms or declines. Until then nobody
  else is shown anything and no access is given. The staff may also write a relation down
  (`StaffFamily.create`), which needs both cards.
- **The rules by the cards** are pure (`rules.py`): a parent is an adult and at least 16
  years older; a guardian is an adult, and a smaller difference needs the staff's tick
  (`age_checked`); under 18 there are only brothers, sisters and relatives. They are asked
  when the other side agrees and again at the confirmation.
- **One relation per pair**: a partial unique index over the sorted ids. Of a parent's
  relation `athlete_id` is always the child, whoever asked.
- **The access.** A confirmed parent gets the cabinet of a child under 18 for the *own* account:
  an ordinary `portal_link` of a parent, so the age rule and everything else about parents
  work as they are. `sync_access` is the one place that gives and takes; the relation
  remembers the link it made and never closes one the staff gave by hand. It also runs from
  the portal's extension point `portal.link`, when an account gets a cabinet or loses it,
  and when a card goes to the trash, comes back or gets another birth date. The staff's
  word is `access_allowed`: only somebody with the right to cabinets gives it, and closing
  the cabinet by hand takes it back.
- **Ending.** The parent, a child of age, or the staff; a child under 18 and another
  parent may not, for it would take the access away. A brother or a relative: either side.
- **Events**: `FamilyInvited` and `FamilyAsked` (the parents hear what a minor does; those
  who may confirm hear the second), `FamilyDecided` (both sides). The waiting ones are an
  `attention.source`.

### Reminders for the cabinets

The notifications module depends on `portal` (`depends_on`: it does not load without
it): an account of the role `athlete` is told only about the athletes it owns, and
ownership is the portal's (`portal_link`, `app.modules.portal.service.link_valid`). The
rule is applied twice: when a notice is queued and again right before it is sent
(`app/modules/notifications/cabinet.py::still_allowed`), together with the person's own
choice of kinds and channels. Three sources feed it:

| Source | What the cabinets are told |
| --- | --- |
| a reminder rule with `to_cabinets` (the daily scan) | memberships, medical certificates, insurance, equipment to return, tournaments the athlete is entered for, custom dates |
| `MessageSent` with `from_staff`, `AnnouncementPublished` (module `messages`) | the club answered in the thread; a new announcement, for the audience the cabinet itself would show it to |
| `SessionNoticeSent` (module `groups`) | a cancelled or moved training or a substitute, in the words the sender confirmed; never without that confirmation |
| `CertificateUploadDecided` (module `medical`) | the photo of a certificate the account sent was confirmed or declined |
| `PolicyUploadDecided` (module `insurance`), `TournamentRequestDecided` (module `competitions`) | the photo of a policy was confirmed or declined; the athlete was put on the club's list or the request declined |
| `ChangeDecided` (core) | the decision on a request the account filed from the cabinet |

Notifications does not depend on `messages`: it subscribes to its events only when the
module is installed, and reads its tables through guarded imports. Neither `messages`
nor the core knows about notifications. Details: [notifications.md](notifications.md#personal-cabinets).

## Changes of one training

`training_session_change` (module `groups`) holds one change in force per slot and planned
day: cancelled, moved or a substitute. The weekly slots stay as they are. Everything that
shows or checks a training of a date reads `app/modules/groups/sessions.py`: `expand` lays
the changes over the slots and gives `Occurrence`s, where a cancelled training and the
planned day of a moved one are `struck`.

* **Whose training.** `app.modules.groups.service.coach_trainings(session, ctx, day,
  user_id=None)` returns the trainings a coach has on a day: with a substitute, theirs and
  not the coach's. Use it wherever trainings are counted or listed per coach. It also
  returns the struck ones, to be shown crossed out: skip `Cell.struck` when counting.
* **Marks.** Attendance asks `RosterSource.closed` before it writes, approves or restores a
  sheet, and a scan leaves closed trainings out. Memberships count marks by the day of the
  sheet, so a cancelled training uses up nothing and a moved one counts on its new date. A
  training that is marked already cannot be cancelled or moved.
* **Events.** `SessionChanged` after a change is made, edited or withdrawn (ids and dates
  only). `SessionNoticeSent` when somebody confirmed the notice: once per `version` of the
  change, which `notified_version` remembers.

## Audit log

An SQLAlchemy `before_flush` hook records create / update / delete with field-level
before/after values, plus explicit entries for login, approvals, permission changes,
exports, imports and backups. The table is append-only and has no edit UI. The athlete
profile's *History* tab shows the entries for one athlete.

**Coverage.** Every change of data, rights, settings and access is recorded (owner's
decision of 23.12.2026), in the transaction of the change: the entry is there exactly when
the change is. A many-to-many list (`secondary=`) is part of its record's entry, as the
sorted ids before and after. A person's own settings (`user_pref`: theme, hints, home
blocks) are recorded too; a mark the program keeps by itself is stored with
`set_pref(..., mark=True)` and is not. A stored document that somebody opens is a
`download` entry (`record_download`), served with `Cache-Control: no-store`. The routes whose
own page shows the whole picture (medical scans, policies under review) pass `drawn=True`:
drawn there it is a `view` entry, one a day for a person and a document. This entry is the
one exception to "exactly when": it is written in a savepoint, and when that fails the
document is served all the same and the server log says so. The one list of what stays out, with the reasons, is `tests/unit/test_audit_coverage.py`:
`UNAUDITED` (tables and associations), `EXCLUDED` (columns) and `DIRECT_WRITES` (Core
statements, which the hook does not see: they call `record` themselves). The test fails for
a new table, association or statement that is neither recorded nor listed.

**Retention** (`app/core/audit/retention.py`). Two terms, club options only the
super-administrator sees and sets (`ClubOption.head_only`): `core.audit_days` for ordinary
entries (90 days; 90 to 730) and `core.audit_important_days` for important ones (365; 365
to 1825, never shorter than the ordinary term). The class of an entry is decided in one
place, `kinds.is_important(entity_type, action, changes)`, from the action and from
`AuditEntity.important` / `important_fields`, and stored in `audit_log.important` when the
entry is written, so a later change of the rule does not touch old entries.

- *The job* `core.audit_retention` (daily, 04:40) goes club by club, by the club's clock:
  an entry of the day D goes on the day D + term, in chunks of `CHUNK` rows, each with one
  `purge` entry on `audit_log` (how many, up to which day) in the same transaction.
  Entries of no club go by the longest terms of all clubs.
- *The hold.* The first run for a club, and every run that finds other terms than before,
  writes a mark (`retention` on `audit_log`) and removes nothing for `HOLD_DAYS` = 7 days.
  Meanwhile `pending_text` tells the count and the day on «Журнал змін», in the row of the
  option (`ClubOption.note`, also in the API) and in «Потребує уваги».
- *When a hold counts anew.* `audit_retention_run` keeps the day of the job's last run for
  each club. No run yet, a run more than `MAX_GAP_DAYS` = 3 days ago or in the future, or a
  restore of the database newer than the mark: nobody could read the notice, so a new hold
  begins (three days and not seven: a server that was off for the whole week of the notice
  must not remove on its first morning). Marks dated after today are not looked at. The terms and the hold are read again
  under the write lock before each chunk.
- *One way out.* The delete guard of the table lets an entry go only while its id is in
  `audit_removal` and the entry is older than 88 days (`core_0018`). Only the retention
  module writes that table (guard test); no page and no API runs the removal. A migration
  that has to drop the guards must put back those of `core_0018`, not of `core_0001`.
- *What the program reads from the log* stays while it is needed, whatever the terms:
  `AuditKeep(key, rows)`. Core keeps the latest marks of the trash and of this job; a
  module contributes its own under the extension point `audit.keep` (the summary keeps the
  changes of status its 24 months are counted from). A reader that looks back less than 90
  days (`qr._overruled`: one day; the claim of the summary's letter: a week) needs none.

Two class attributes of a model narrow what is recorded. `__audit_exclude__` fields
(password hashes, tokens) do not exist for the log. `__audit_private__` fields (medical
details, free text about a person) are recorded as changed without any value:
`changes["_private"] = ["note", "title"]`, and for a file field (`*_key`)
`changes["_files"] = {"file_key": "added" | "replaced" | "removed"}`, never the storage
key. `record()` applies the same set to an explicit entry by its `entity_type` (the
table name, looked up in the mapper registry), so proposals, approvals and rejections of
change requests carry no private value either. Every reader (the audit page and API, the
home block, the profile history) builds its entries with
`app/core/audit/privacy.py::visible_entry`, which also masks the values an old row may
still hold; never assign to an `AuditLog` row (a flush would try an UPDATE on the
append-only table).

The entry of a removal for good (`purge`) is no copy of the record, whatever the model:
`_title` (what the record was called, since nothing is left to read it from),
`_private` (the names of the fields that were filled) and `_files`; no value. The readers
show the title and mask the values of the entries written before this rule the same way.

The super-administrator's role is never shown to anyone else (owner's decision Q8-9):
every query of the change log adds `app/core/audit/visibility.py::visible_to`, which,
for any viewer who is not the super-administrator, leaves out in SQL the entries about a
super-administrator's account (`user`) and club membership (`user_club`), and a `user`
entry whose only change is `is_superadmin` (so the count and paging stay right);
`visible_entry(..., superadmin=...)` takes the field out of the other `user` entries.
The flag is still recorded: its change is a security event the super-administrator sees.
The "only the flag changed" test is `only_key_changed`, compiled per dialect (SQLite's
`json_type`/`json_remove`, PostgreSQL's `jsonb` `?` and `-`). A new reader of `AuditLog`
outside `app/core/audit/` must call `visible_to` in the same function, or be listed with
its reason in `ALLOWED` of `tests/unit/test_audit_superadmin_guard.py`, which fails
otherwise.

The CSV export (`GET /admin/audit/export`, `app/core/audit/export.py`) reads the page's
own query (`AuditQueryService.statement` in `app/core/admin/audit.py`) and
`visible_entry`, so it holds exactly the rows the page shows, with the same filters
(`action=g:<group>`, `section`, `actor=system|cabinet`). Six columns of labels only (time,
who, action, section, record, changed fields): no values, no device addresses. UTF-8
with BOM, `;`, cells guarded by `csv_safe`; more than 10 000 rows redirect back to the
page with a message; the export itself is an `export` entry on `audit_log` («Рядків:
{n}» and the filters used).

**Access.** The page «Журнал змін» (`/admin/audit`, settings group «Система», a
`head_only` tab), its export and `GET /api/v1/admin/audit` are the super-administrator's
alone (`require_audit_reader`): anybody else, a club administrator too, gets the neutral
403 of a head-only page («Ця сторінка вам недоступна.»), which names nobody; the API
answers `{"detail": "forbidden", "message": "admin.head_only.denied"}`. The home block
«Останні зміни» and the profile's *History* stay for every administrator; their link to
the full log is rendered only when `page.can_open_audit()`.

**Words, not identifiers.** What a row shows comes from `AuditEntity` objects
(`app/core/audit/labels.py`) that core (`core_entities.py`) and every module (its
`audit.py`, extension point `audit.entity`) contribute per audited table or `record()`
type: the label key, field labels (else `<module>.field.<col>`, else
`field.common.<col>`), value formatters (`choice`, `money`, `number`, `joined`),
`title(session, id)`, which still names a removed record from its last entries
(`named`, `owned`), `url(id)`, `keyed` (an entry with one change per record, `marks.<id>`:
labelled with that record's title) and `medical`. `app/core/audit/describe.py` turns an entry
into the row (badges, summary line, Було/Стало, the private-fields line) by W-21 of the
settings specification: dates and times in the club's format, decimal commas, enums as
words, linked records by their names, `*_key` files as a status, never a raw id.
`app/core/audit/kinds.py` groups the actions for the «Вид дії» filter.
`tests/unit/test_audit_labels.py` walks every audited model and every `record()` call:
each recorded column needs a label, each action `audit.action.<action>` and a group,
each table and entry type its entity label.

The application log is not a second copy of the data: the engine is created with
`hide_parameters=True` (`app/core/db.py`), so the text of an SQL error, in a log line or
in the traceback of an unhandled failure, names the statement and never the values bound
into it.

## Storage and files

Uploads are stored under `data/uploads/` behind the `Storage` interface; business code
only sees opaque server-generated keys. Images are re-encoded (EXIF stripped) with
thumbnails; PDFs are kept. Files are never served statically: each module's endpoint
checks read permission and then streams the file.

A stored file follows the transaction of the row that names it, so a failure leaves
neither a file without a row nor a row without its file. `app.core.storage` has two
helpers for that, built on `after_rollback` / `after_commit` (see "After the commit,
after the rollback"):

* `put_for_row(session, storage, key, data)` stores a new file for a row about to be
  saved (or a proposal that names it). When the save is given up (its savepoint or its
  transaction rolled back, or the request's session closed without a commit) the file
  is removed again.
* `delete_after_commit(session, storage, keys)` removes files a row no longer names (a
  replaced photo or scan, a purged athlete, a rejected or withdrawn proposal's upload)
  only once that change is committed. Rolled back, the row still names them, and they
  stay.

A replace uses both: the new file with `put_for_row`, the old one with
`delete_after_commit`. When the commit fails, the old file is still there and the new
one is gone. Code that writes files for something other than a row of the request
(backups, the cloud copy, the shop's staged ZIP) does not use them.

**Files kept while a form is shown again with errors** (`app.core.storage.held`). A
browser never fills a file input in again, so a refused form would lose the photo or
scan just chosen. The router validates and re-encodes such an upload exactly as a save
would and `hold()`s the result in `data/.held-uploads/` (outside `uploads/`: not in
backups, not copied to the cloud, never served; a preview is an inline `data:` picture
of the page). The page sends back only a random token in a hidden field (e.g.
`photo_held`); `held()` gives the bytes back only to the same user in the same club (the
file name carries a hash of both), and the save then runs them through the usual path
(`put_for_row`). The file goes on `release()` after the commit, or two hours after it was
held (on every hold and by the hourly job `core.held_uploads`); an unknown, foreign or
expired token is simply ignored. The athlete form uses it for the photo and the consent
scan.

## Data directory

Everything that must survive an upgrade or a move lives in `SCM_DATA_DIR` (`data/`):
`scm.db` (+ WAL files), `uploads/`, `backups/`. Moving to a NAS or a VPS means copying
this directory. See [deployment.md](deployment.md) and
[backup-restore.md](backup-restore.md).

## Phase 2 extension points

Designed for, not built yet:

| Feature | What already exists |
| --- | --- |
| Telegram surveys | reminders, conversations with the bot, posts, broadcasts the group commands `/events` and `/ask` and polls (the module `polls`: a kind of broadcast answered in Telegram or in the cabinet) already work (see [notifications.md](notifications.md) and [telegram.md](telegram.md)). A survey that fills in the card of an athlete can use the JSON API under `/api/v1`; answers become change requests or direct updates through the same services. |
| More clubs | every table has `club_id`; module toggles, club options and the time zone are per club; a new club is data, not code: `python -m app.cli create-club`, then `create-admin --club`. An onboarding UI only needs to create the `club` row and its first admin. |
| PostgreSQL | portable SQLAlchemy types, Alembic batch mode; `SCM_DATABASE_URL` chooses the database. The tests run on it too ([below](#tests-on-postgresql)), but only SQLite is shipped: the driver is not in the image, nothing copies the data of an installation, and the built-in backups refuse another database (use `pg_dump`). |
| S3-compatible storage | implement the `Storage` interface (`app/core/storage`) and select it in `configure_storage`. |

Built since this list was first written: athlete self-service is the personal cabinet
(module `portal`, "Accounts of athletes and parents" above, with the messages, the edits
through change requests and the reminders), and the phone UI is the same templates made
responsive plus the PWA ("Installed on a phone" above), not a second set of templates.

## Tests on PostgreSQL

The suite uses SQLite, as an installation does. The same tests run on a PostgreSQL server
when its address is given:

```
uv sync --group postgres
url=$(bash scripts/postgres_for_tests.sh start) && SCM_TEST_DATABASE=$url uv run --group postgres pytest --ignore=tests/e2e
bash scripts/postgres_for_tests.sh stop
```

Each process migrates one database from nothing and every test gets a copy of it
(`tests/support/postgres.py`). The workflow `postgres.yml` does this at night when `main`
has changed since the last run that passed, by hand for any branch, and, for a pull request that touches migrations or
the handling of the database, as one short job. It is not a required check.

What to keep in mind when writing code for both:

- **The write lock.** Those who call `begin_write()` or `savepoint()` wait for one another
  on both databases: SQLite by its own lock, PostgreSQL by an advisory lock that goes with
  the transaction. "Read, decide, write" is safe only after one of them. A plain write
  without them waits on SQLite only. Take this lock before any lock of a row
  (`with_for_update`): in the other order two requests can stop each other, and PostgreSQL
  ends one of them. After five seconds of waiting the statement fails on both.
- **Empty values in an order.** SQLite puts them first, PostgreSQL last: say
  `.nulls_first()` or `.nulls_last()` (`tests/unit/test_order_of_empty.py`).
- **Lengths.** PostgreSQL refuses a text longer than its column; SQLite stores it.
- **Plain SQL.** `true` and `false`, not `1` and `0`; a JSON column has no order.

A test about SQLite alone is marked `@pytest.mark.sqlite_only("why")`.
