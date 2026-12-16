# The club's today: inventory of every clock use (T2.4b)

Requirement 2.4, second part: every section takes "today" from the club's clock
(`app/core/clock.py`), not from the server's. This file lists **every** place under
`app/` that read a clock when the work began (commit `d429869`, the tree with T2.4a
merged), what kind of use it was and what was done with it. It is the record of the
sweep; the rule itself is in `docs/architecture.md` ("Time: the club's today") and is
held by `tests/unit/test_clock_rule.py`.

## How the list was made

From the sources at `d429869`, by their syntax tree (so a mention in a comment or a
docstring is not a row):

- every reference to `date.today`, `datetime.now`, `datetime.today`, `datetime.utcnow`
  (called or passed on, as in `today: Callable[[], date] = date.today`);
- every use of the wrappers `utcnow` (`app.core.db`, and the copies `mail.sync.utcnow`,
  `cloud.service.utcnow`), `_utcnow` (`core.backup.service`, `core.clock`),
  `teams.service.local_now`, `telegram_hub.schedule.local_today`, including
  `default=utcnow` of a column and `default_factory=utcnow` of an event;
- every `time.time()`;
- every read of `settings.timezone` (`SCM_TIMEZONE`);
- in templates (`*.html`, `*.txt`): a stored moment printed without `fmt_dt`, a stored
  moment printed as a day, and every use of a `today` value.

Searched for and **not found** anywhere under `app/` or in the migrations:
`func.current_date()`, `func.now()`, `CURRENT_DATE`, `CURRENT_TIMESTAMP`, SQLite's
`date('now')`; `default_factory=date.today` or another "today" default in a Pydantic
schema; a Pydantic validator that compares with today; a model property that reads a
clock (`Athlete` has no `age` property: `age_on(birth, today)`, `is_minor(birth, today)`,
`AthleteShare.is_live(today)`, `CoachAssignment.is_current(today)`,
`Restriction.active_on(day)`, `medical.domain.status(cert, today)` all take the day);
a Jinja global or filter that computes an age or "days left" (the templates subtract a
`today` the route hands them); `new Date()` in the scripts under `static/js`.

Not rows of the table, because they *are* the club's clock (T2.4a): the body of
`app/core/clock.py`, `ClubContext.today()` / `.local_now()`, `Page.today()` /
`.local_now()`, the home page date, and in the notifications the reminder scan
(`delivery.daily_scan`: send time and "today" per club), the quiet hours and the daily
cap of the cabinets (`cabinet.quiet_until`, `cabinet.over_cap`).

## Classes

- **(a)** "which day is it in the club" (or what time of day): must come from the club's
  clock. In the order of preference: `ctx.today()` / `ctx.local_now()` where there is a
  `ClubContext`; `page.today()` in a route without one; `club_today(session, club_id)`
  in jobs, subscribers and module-level helpers; a `today` parameter for pure
  functions.
- **(b)** a moment that is stored or compared (timestamps, expiry of tokens, rate
  windows, retry backoff): stays UTC, `app.core.db.utcnow()`. Not changed in meaning.
- **(c)** a stored UTC moment shown to a person: shown in the club's zone.
- **(d)** technical: the schedule of the installation's jobs, names of server-side
  files, log lines. Not changed.

## Counts

| Class | Rows | Of them |
| --- | --- | --- |
| (a) which day or what time it is in the club | 240 | 191 call sites in Python moved to the club's clock; 33 lines of templates that use a `today` their route hands them (the route was moved, the template is the same); 16 call sites in `app/modules/membership/`, moved with the freeze periods (T2.2) and by the follow-up after it |
| (b) a stored or compared moment (UTC) | 141 | not changed in meaning; 7 changed in form: five bare `datetime.now(UTC)` calls and two modules' own copies of `utcnow()` are `app.core.db.utcnow()` now |
| (c) a stored moment shown to a person | 14 | 6 now printed in the club's zone where they are printed (`fmt_dt`, `page.fmt_iso`, the letters); 4 through the `fmt_date` filter, which now prints the club's day of a moment; 4 times of a leg of a trip, which are the club's wall clock already and are printed as they are |
| (d) technical: schedules of the installation, file names, log lines | 8 | not changed |
| Total | 403 | |

## Decisions

1. **`zone_of(club_id)` is not called by any module.** No model property and no schema
   reads a clock (see above), so nothing had to find the zone from an object's own
   `club_id`. Every class (a) place had a context, a page, or a session with a club id.
   `zone_of` keeps its one caller from T2.4a, `ClubContext.local_now()`, for a context
   that was built without a zone. Such contexts are still built by hand in
   `attendance/portal.py::card`, `cloud/router.py::file_badge`,
   `notifications/delivery.py` (the name of a record for a notice),
   `portal/service.py::_usable` and `shop/__main__.py`; none of the code they are handed
   to asks for the day (where a day is needed it is passed in), so no lookup happens
   there. `python -m app.cli seed-demo` did ask (the demo data is dated from "today"),
   so it now builds its context with `clock.club_context(session, club_id, actor)`.
2. **"Not in the future" is checked in the services, with the club's day.** There is no
   schema-level check to keep or to loosen. The checks are: an athlete's date of birth
   and the day of a weighing (`AthleteService`, `self.today()` which is now
   `ctx.today`), the day of a training (`AttendanceService.clean(..., today)`, the
   routes pass `ctx.today()`), the issue date of a medical certificate
   (`MedicalService.clean`), the date of a result, of a rank or a title, of a federation
   fee (`Cleaner.day(..., not_future=self.ctx.today())`). A date that is tomorrow on a
   server in UTC and today in the club is accepted; one that is tomorrow in the club is
   refused although the server already has that day. `max="…"` of the date inputs in
   the forms is the same day.
3. **Defaults "today"** are also in the services and routes, never in a schema: the
   joining date of a new athlete, the day of a weighing, the start of a restriction and
   the day it is closed, the default day of the attendance sheet and of the roster API,
   the week of the schedule and of the training plans. All are the club's day now.
4. **Shown moments (c).** `fmt_dt` printed in `SCM_TIMEZONE`: right for a club that did
   not choose a zone, wrong for one that did. It now prints in the club's zone
   (`Page.zone()`; the installation's when nobody is signed in), and so do the times in
   the password reset letters and in the quoted header of a letter in the mail module.
   `fmt_date` given a stored moment printed the UTC day; it now prints the day it was in
   the club (given a plain date it prints it, as before). Three templates printed UTC
   digits as if they were local time (the import history and the package preview of the
   exchange, the "last check" of the Telegram bot); they use `fmt_dt` /
   `page.fmt_iso` now. The dates of the filter of the audit log ("from", "to") were
   compared with the stored moments as if they were UTC days; they are the club's days
   now, like the times printed next to them (`AuditQueryService._day_start`: the club's
   midnight, converted to UTC before it is bound). This is not a clock read, so it is
   not a row of the table; it is the only place where a date typed by a person picks
   stored moments. Left as it is: the JSON API answers moments in UTC with the
   offset (a client converts); `python -m app.cli backup list` prints "UTC" next to the
   time; `app.core.reports.format_value` would print a `datetime` cell as UTC digits,
   but no dataset has a `datetime` column (dates only).
5. **The time of a leg of a trip is the club's wall clock.** `TeamLeg.starts_at` /
   `ends_at` are typed as local time ("the bus leaves on the 5th at 07:30") and kept
   without a zone. They are printed as they are and compared with
   `teams.service.wall_clock(ctx)`: the club's `local_now()` without its zone. This is
   the one place where a local time is compared with a column, and it is right because
   the column holds local time, not a moment in UTC.
6. **The date in the name of a downloaded file** (`athletes-20250701.csv`) is the day in
   the club: the person who downloads it reads it as "today". Names of server-side
   files (backups, the folder kept before a restore) keep their UTC stamps.
7. **Jobs that go over the clubs ask each club.** `medical.jobs.daily_check` counts
   "thirty days before the end" from each club's own day (a `today` handed in, as tests
   do, applies to all); the "storage is low" notice is de-duplicated by the club's day.
   Known limit, the same as before for the installation: the check runs once a day at
   06:15 of the installation, and a certificate "fires" on one exact day; a club whose
   midnight falls within an hour of that moment can have a day missed when the two
   zones change their clocks on different dates.
8. **`mount_record_routes(out=...)`** now calls `out(record, today)` with the club's
   day, found once per request: three of the seven record APIs answer something that
   depends on the day (a restriction is active, an insurance policy is valid, a
   federation fee is due).
9. **The nights when the clocks change** are described in `docs/architecture.md`; the
   tests are in `tests/api/test_club_today.py`.
10. **`app/modules/membership/` came last.** It was being rewritten for the freeze
    periods (T2.2, #86) while the sweep ran, so the sweep left it alone and the guard
    allowed the whole directory. T2.2 moved the code it rewrote (the pages, the widgets,
    the daily check, the cabinet card, the freeze periods); the follow-up moved the rest:
    the latest date of a payment, the default start of a new membership on the form and
    in the service, the demo data. The reports take `rc.today`, the one day of the run,
    and the cabinet card the day the cabinet hands it, like the other modules. The
    directory is off the allow-list. Two entries name the migration
    `membership_0003_freeze.py`: a migration is a script of its own, it stamps the rows
    it writes and turns the moment of the upgrade into each club's own day itself
    (`club_days`), without the application's clock.
11. **One clock for "today".** The Telegram bot answered `/events` from the day of the
    moment the update was handled (`upd.now`, a reading of `utcnow()` that is also
    stored on the message). The day now comes from the club's clock like everywhere
    else; `upd.now` stays what it is for, the stamps of the rows. What is left that works
    out the club's day or time of day from `utcnow()` are the places that compare stored
    moments with it and so must: the daily cap and the quiet hours of the cabinets'
    notices (T2.4a: rows are counted by `created_at` since the club's midnight, a notice
    waits until a moment), and the bounds of the audit filter. The tests hold the club's
    clock still and let stored moments run (`docs/adding-a-module.md`, "Time in
    tests"), so a test of those places hands in its own `now` or sets the stored moment.
12. **A day the club's calendar jumps over.** When the zone is moved east across
    midnight before a rule's send time, the old day is over in the new zone without its
    reminders. The scan keeps the latest day it did for each rule
    (`reminder_rule.scanned_on`, migration `notifications_0004`, not audited) and does
    the day before today at once when exactly that day is missing
    (`delivery._days_to_scan`). The dedup key of a reminder is its occasion, so nothing
    is sent twice; a longer gap (the module, the rule or the server was off) is not
    caught up, so nobody gets old news.
13. **A post scheduled inside the repeated hour** of the autumn night is the first
    occurrence, unless that one has passed and the second is still ahead: then the
    second (`HubService._schedule`, `fold=1`).
14. **What the guard looks for** grew after the review: besides `date.today()` and its
    kin, `fromtimestamp` without a zone, `time.localtime` / `gmtime` / `strftime` (also
    imported by name), the day or the time of day of a UTC reading (`utcnow().date()`,
    also through a name it was assigned to) and the clock of the database
    (`func.current_date()`, `CURRENT_DATE` or `date('now')` in SQL text). None of these
    is under `app/`; the only allow-list entries are the three readers of UTC and the
    freeze migration.

## The table

`now …` quotes the line that replaced the old one. "unchanged" means the line is the
same at the end of the work.

| File:line (at `d429869`) | Code | Class | What was done |
| --- | --- | --- | --- |
| `app/core/admin/service.py:164` | `inv.revoked_at = utcnow()` | b | unchanged: `revoked_at` / `deleted_at` |
| `app/core/admin/service.py:227` | `row.user.deleted_at = utcnow()` | b | unchanged: `revoked_at` / `deleted_at` |
| `app/core/audit/service.py:95` | `created_at=utcnow(),` | b | unchanged: `created_at` of the audit log |
| `app/core/audit/service.py:170` | `created_at=utcnow(),` | b | unchanged: `created_at` of the audit log |
| `app/core/auth/reset.py:108` | `since = utcnow() - timedelta(hours=1)` | b | unchanged: expiry of sessions, reset tokens and codes, lockout window |
| `app/core/auth/reset.py:140` | `now = utcnow()` | b | unchanged: expiry of sessions, reset tokens and codes, lockout window |
| `app/core/auth/reset.py:186` | `return _aware(when).astimezone(ZoneInfo(self.settings.timezone)).strftime("%d.%m.%Y %H:%M")` | c | the time written into the reset letters ("asked at", "changed at") was in `SCM_TIMEZONE`; now in the zone of the club the letter is sent for (`clock.club_timezone(self.db, club_id)`) |
| `app/core/auth/reset.py:234` | `or _aware(row.expires_at) <= utcnow()` | b | unchanged: expiry of sessions, reset tokens and codes, lockout window |
| `app/core/auth/reset.py:261` | `now = utcnow()` | b | unchanged: expiry of sessions, reset tokens and codes, lockout window |
| `app/core/auth/service.py:90` | `since = utcnow() - timedelta(minutes=self.settings.login_lockout_minutes)` | b | unchanged: expiry of sessions, reset tokens and codes, lockout window |
| `app/core/auth/service.py:160` | `now = utcnow()` | b | unchanged: expiry of sessions, reset tokens and codes, lockout window |
| `app/core/auth/service.py:202` | `now = utcnow()` | b | unchanged: expiry of sessions, reset tokens and codes, lockout window |
| `app/core/auth/service.py:257` | `.values(cancelled_at=utcnow())` | b | unchanged: expiry of sessions, reset tokens and codes, lockout window |
| `app/core/auth/service.py:278` | `UserSession.expires_at > utcnow(),` | b | unchanged: expiry of sessions, reset tokens and codes, lockout window |
| `app/core/auth/totp.py:65` | `return int((time.time() if now is None else now) // PERIOD)` | b | unchanged: the 30-second window of a one-time code (Unix time) |
| `app/core/auth/twofactor.py:92` | `row.used_at = utcnow()` | b | unchanged: expiry of sessions, reset tokens and codes, lockout window |
| `app/core/backup/mirror.py:281` | `_store(club, mirror_last_ok=utcnow().isoformat(), mirror_last_error=None)` | b | unchanged: stamp of the last mirrored backup |
| `app/core/backup/scheduler.py:31` | `if latest is not None and datetime.now(UTC) - latest.created_at < MIN_INTERVAL:` | b | age of the latest backup; now `app.core.db.utcnow()` (same value, one reader less) |
| `app/core/backup/scheduler.py:51` | `tz = ZoneInfo(settings.timezone)` | d | unchanged: the hour of the daily backup is the installation's (`SCM_TIMEZONE`) |
| `app/core/backup/scheduler.py:63` | `log.info("Daily backup scheduled at %02d:00 %s", settings.backup_cron_hour, settings.timezone)` | d | unchanged: log line of the schedule |
| `app/core/backup/service.py:103` | `return datetime.now(UTC)` | b | unchanged, on the allow-list of the guard: the backup code keeps its own reader (it does not import the database layer) |
| `app/core/backup/service.py:154` | `age = time.time() - path.stat().st_mtime` | d | unchanged: age of a stale lock file |
| `app/core/backup/service.py:240` | `if (now or _utcnow()) - last_success > STALE_AFTER:` | b | unchanged: stamps of backup files and of their status record |
| `app/core/backup/service.py:339` | `"created_at": _utcnow().isoformat(),` | b | unchanged: stamps of backup files and of their status record |
| `app/core/backup/service.py:353` | `attempt = _utcnow()` | b | unchanged: stamps of backup files and of their status record |
| `app/core/backup/service.py:482` | `previous = settings.data_dir / f"restore-previous-{_utcnow():%Y%m%d-%H%M%S}"` | d | unchanged: name of the folder kept before a restore (UTC stamp) |
| `app/core/backup/service.py:486` | `previous = settings.data_dir / f"restore-previous-{_utcnow():%Y%m%d-%H%M%S}-{n}"` | d | unchanged: name of the folder kept before a restore (UTC stamp) |
| `app/core/changes/service.py:95` | `requested_at=utcnow(),` | b | unchanged: `requested_at` / `decided_at` of change requests |
| `app/core/changes/service.py:267` | `cr.decided_at = utcnow()` | b | unchanged: `requested_at` / `decided_at` of change requests |
| `app/core/changes/service.py:328` | `cr.decided_at = utcnow()` | b | unchanged: `requested_at` / `decided_at` of change requests |
| `app/core/clock.py:44` | `return datetime.now(UTC)` | b | the reader of the system clock for the club's time; unchanged |
| `app/core/clock.py:50` | `return _utcnow().astimezone(zone)` | b | unchanged: the club's clock itself (`local_now_in`, T2.4a) |
| `app/core/db.py:25` | `return datetime.now(UTC)` | b | the reader of the system clock for stored moments; unchanged |
| `app/core/db.py:37` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: the reader of the system clock for stored moments |
| `app/core/db.py:39` | `DateTime(timezone=True), default=utcnow, onupdate=utcnow` | b | unchanged: the reader of the system clock for stored moments |
| `app/core/events/bus.py:30` | `occurred_at: datetime = field(default_factory=utcnow)` | b | unchanged: `occurred_at` of an event |
| `app/core/invitations/service.py:92` | `return "expired" if aware(inv.expires_at) <= (now or utcnow()) else "pending"` | b | unchanged: expiry and revocation of invitations |
| `app/core/invitations/service.py:155` | `inv.expires_at = utcnow() + timedelta(hours=self.settings.invite_hours)` | b | unchanged: expiry and revocation of invitations |
| `app/core/invitations/service.py:203` | `expires_at=utcnow(),` | b | unchanged: expiry and revocation of invitations |
| `app/core/invitations/service.py:234` | `inv.revoked_at = utcnow()` | b | unchanged: expiry and revocation of invitations |
| `app/core/invitations/service.py:353` | `now = utcnow()` | b | unchanged: expiry and revocation of invitations |
| `app/core/jobs.py:122` | `age = time.time() - lock.stat().st_mtime` | b | unchanged: age of a job lock and the minimal interval between runs (Unix time, never a date) |
| `app/core/jobs.py:143` | `if time.time() - last < job.min_interval_seconds:` | b | unchanged: age of a job lock and the minimal interval between runs (Unix time, never a date) |
| `app/core/jobs.py:145` | `marker.write_text(str(time.time()), encoding="utf-8")` | b | unchanged: age of a job lock and the minimal interval between runs (Unix time, never a date) |
| `app/core/jobs.py:179` | `tz = ZoneInfo(settings.timezone)` | d | unchanged: the cron schedule of the jobs is the installation's (`SCM_TIMEZONE`); "today" inside a job is each club's |
| `app/core/models.py:97` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/models.py:131` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/models.py:133` | `last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/models.py:156` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/models.py:177` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/models.py:195` | `DateTime(timezone=True), default=utcnow, onupdate=utcnow` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/models.py:246` | `DateTime(timezone=True), default=utcnow, onupdate=utcnow` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/models.py:264` | `DateTime(timezone=True), default=utcnow, onupdate=utcnow` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/models.py:286` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/models.py:330` | `requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/models.py:355` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: column default of `created_at` / `updated_at` / `last_seen_at` / `requested_at` |
| `app/core/reports.py:281` | `self.today = today or date.today()` | a | now `self.today = today or ctx.today()` |
| `app/core/storage/space.py:91` | `return SpaceStatus("unknown", checked_at=time.time())` | b | unchanged: age of the cached disk status (Unix time, never a date) |
| `app/core/storage/space.py:99` | `return SpaceStatus(level, usage.total, usage.used, usage.free, time.time())` | b | unchanged: age of the cached disk status (Unix time, never a date) |
| `app/core/storage/space.py:111` | `if not fresh and cached and time.time() - cached.checked_at < STATUS_TTL_SECONDS:` | b | unchanged: age of the cached disk status (Unix time, never a date) |
| `app/core/tenancy.py:66` | `obj.deleted_at = utcnow()` | b | unchanged: `deleted_at` of a soft delete |
| `app/core/timezones.py:72` | `name = get_settings().timezone` | d | unchanged: the one reader of `SCM_TIMEZONE` for the installation's zone |
| `app/core/web/templating.py:440` | `return value.astimezone(ZoneInfo(self.settings.timezone)).strftime("%d.%m.%Y %H:%M")` | c | `fmt_dt` printed in `SCM_TIMEZONE`; now in the zone of the signed-in user's club (`Page.zone()`), the installation's when nobody is signed in |
| `app/modules/athletes/basket.py:168` | `stamp = date.today().strftime("%Y%m%d")` | a | now `stamp = today.strftime("%Y%m%d")` (the date in the name of a downloaded file: the day in the club, see decision 6) |
| `app/modules/athletes/flags.py:56` | `session, ctx, visible, t, day or date.today()` | a | now `session, ctx, visible, t, day or ctx.today()` |
| `app/modules/athletes/models.py:325` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: `created_at` default; rate window of self-edit requests |
| `app/modules/athletes/quick.py:50` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/athletes/router.py:168` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/athletes/router.py:250` | `stamp = date.today().strftime("%Y%m%d")` | a | now `stamp = ctx.today().strftime("%Y%m%d")` (the date in the name of a downloaded file: the day in the club, see decision 6) |
| `app/modules/athletes/router.py:284` | `"today": date.today().isoformat(),` | a | now `"today": today.isoformat(),` |
| `app/modules/athletes/router.py:305` | `return years_ago(date.today(), ADULT_AGE)` | a | now `return years_ago(today, ADULT_AGE)` |
| `app/modules/athletes/router.py:360` | `values = {**snapshot(None), "joined_date": date.today().isoformat()}` | a | now `values = {**snapshot(None), "joined_date": ctx.today().isoformat()}` |
| `app/modules/athletes/router.py:630` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/athletes/router.py:1059` | `out = _out(result.athlete, perms, date.today())` | a | now `out = _out(result.athlete, perms, today)` |
| `app/modules/athletes/router.py:1080` | `stmt = queries.apply_filter(repo.query(), f, date.today(), AgeGroupService(db, ctx).groups())` | a | now `today = ctx.today() stmt = queries.apply_filter(repo.query(), f, today, AgeGroupService(db, ctx).groups())` |
| `app/modules/athletes/router.py:1083` | `today = date.today()` | a | removed: one `today = ctx.today()` above the query serves the filter and the rows |
| `app/modules/athletes/router.py:1093` | `return _out(repo.get(athlete_id), perms, date.today())` | a | now `return _out(repo.get(athlete_id), perms, ctx.today())` |
| `app/modules/athletes/router.py:1145` | `return _out(a, perms, date.today())` | a | now `return _out(a, perms, ctx.today())` |
| `app/modules/athletes/seed.py:100` | `today = date.today()` | a | now `today = ctx.today()` (demo data is dated from the club's day) |
| `app/modules/athletes/selfedit.py:131` | `since = utcnow() - timedelta(days=1)` | b | unchanged: `created_at` default; rate window of self-edit requests |
| `app/modules/athletes/service.py:690` | `today: Callable[[], date] = date.today,` | a | now `today: Callable[[], date] | None = None`, and `self.today = today or ctx.today`: the service asks the club; tests still hand in their own |
| `app/modules/athletes/sharing.py:86` | `self.today = today or date.today()` | a | now `self.today = today or ctx.today()` |
| `app/modules/athletes/sharing_router.py:233` | `stamp = date.today().strftime("%Y%m%d")` | a | now `stamp = svc.today.strftime("%Y%m%d")` (the date in the name of a downloaded file: the day in the club, see decision 6) |
| `app/modules/athletes/sheet.py:54` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/athletes/sheet.py:101` | `"athletes/sheet.html", sheets=[], printed_on=date.today(), back="/athletes"` | a | now `"athletes/sheet.html", sheets=[], printed_on=ctx.today(), back="/athletes"` |
| `app/modules/athletes/sheet.py:121` | `view = AthleteView(a, date.today(), perms, AgeGroupService(db, ctx).groups())` | a | now `view = AthleteView(a, ctx.today(), perms, AgeGroupService(db, ctx).groups())` |
| `app/modules/athletes/templates/athletes/form.html:115` | `max="{{ today }}" x-model="birth" value="{{ v.get('birth_date') or '' }}"{% if errors.get('birt…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/athletes/templates/athletes/form.html:134` | `{{ field("joined_date", _("athletes.field.joined_date"), type="date", attrs='max="' ~ today ~ '…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/athletes/templates/athletes/form.html:212` | `{{ field("consent_date", _("athletes.field.consent_date"), type="date", attrs='max="' ~ today ~…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/athletes/templates/athletes/form.html:242` | `{{ field("id_doc_issued_on", _("athletes.field.id_doc_issued_on"), type="date", attrs='max="' ~…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/athletes/templates/athletes/form.html:251` | `{{ field("birth_cert_issued_on", _("athletes.field.birth_cert_issued_on"), type="date", attrs='…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/athletes/templates/athletes/form.html:258` | `{{ field("sport_passport_issued_on", _("athletes.field.sport_passport_issued_on"), type="date",…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/athletes/templates/athletes/profile.html:246` | `<input class="input" id="w-date" type="date" name="measured_on" value="{{ today }}" max="{{ tod…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/athletes/templates/athletes/sharing.html:6` | `{% set live = s.is_live(today) %}` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/athletes/widgets.py:26` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/athletes/widgets.py:40` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/athletes/widgets.py:63` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/attendance/handlers.py:88` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/attendance/reports.py:38` | `since = date.today() - timedelta(days=30)` | a | now `since = ctx.today() - timedelta(days=30)` |
| `app/modules/attendance/router.py:80` | `today = date.today()` | a | now `today = svc.ctx.today()` |
| `app/modules/attendance/router.py:183` | `result = svc.save(_form_payload(form), existing, today=date.today())` | a | now `result = svc.save(_form_payload(form), existing, today=ctx.today())` |
| `app/modules/attendance/router.py:359` | `result = _svc(db, ctx, perms).save(raw, None, today=date.today())` | a | now `result = _svc(db, ctx, perms).save(raw, None, today=ctx.today())` |
| `app/modules/attendance/router.py:376` | `result = svc.save(raw, s, today=date.today())` | a | now `result = svc.save(raw, s, today=ctx.today())` |
| `app/modules/attendance/router.py:416` | `day = held_on or date.today()` | a | now `day = held_on or ctx.today()` |
| `app/modules/attendance/router.py:459` | `st = _svc(db, ctx, perms).athlete_stats(athlete_id, date.today())` | a | now `st = _svc(db, ctx, perms).athlete_stats(athlete_id, ctx.today())` |
| `app/modules/attendance/seed.py:21` | `today = date.today()` | a | now `today = ctx.today()` (demo data is dated from the club's day) |
| `app/modules/attendance/service.py:367` | `roster = item.resolve(self.session, self.ctx, value, day or date.today())` | a | now `roster = item.resolve(self.session, self.ctx, value, day or self.ctx.today())` |
| `app/modules/attendance/templates/attendance/mark.html:15` | `<summary class="fold-summary">{{ icon("clock", "size-5") }}<span class="min-w-0 flex-1">{{ _("a…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/attendance/templates/attendance/mark.html:54` | `<input class="input tabular-nums" id="sel-date" type="date" name="date" value="{{ day.isoformat…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/attendance/widgets.py:54` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/attendance/widgets.py:70` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/attendance/widgets.py:81` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/cloud/google.py:153` | `if self._tokens.expires_at - 60 < time.time():` | b | unchanged: token expiry, sync stamps, retry backoff (Unix time, never a date) |
| `app/modules/cloud/google.py:173` | `expires_at=time.time() + float(body.get("expires_in", 3600)),` | b | unchanged: token expiry, sync stamps, retry backoff (Unix time, never a date) |
| `app/modules/cloud/google.py:228` | `expires_at=time.time() + float(body.get("expires_in", 3600)),` | b | unchanged: token expiry, sync stamps, retry backoff (Unix time, never a date) |
| `app/modules/cloud/service.py:55` | `return datetime.now(UTC)` | b | the module's own `utcnow()` wrapper is gone: `app.core.db.utcnow` is imported under the same name (same value) |
| `app/modules/cloud/service.py:351` | `if expires is not None and utcnow() < expires:` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:296` | `now = utcnow()` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:343` | `obj.uploaded_at = utcnow()` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:400` | `now = utcnow()` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:446` | `_fail(obj, e, env, utcnow())` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:456` | `_fail(obj, e, env, utcnow())` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:465` | `_fail(obj, e, env, utcnow())` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:468` | `_fail(obj, "encryption_key", env, utcnow())` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:473` | `_fail(obj, "internal", env, utcnow())` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:479` | `if checked is None or utcnow() - checked > QUOTA_REFRESH:` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:483` | `account.quota_checked_at = utcnow()` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:484` | `account.last_sync_at = utcnow()` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:590` | `obj.verified_at = utcnow()` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:665` | `account.device_expires_at = utcnow() + timedelta(seconds=code.expires_in)` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:670` | `if expires is not None and utcnow() > expires:` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:687` | `account.connected_at = utcnow()` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/cloud/sync.py:698` | `account.quota_checked_at = utcnow()` | b | unchanged: token expiry, sync stamps, retry backoff |
| `app/modules/competitions/router.py:98` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/competitions/router.py:170` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/competitions/router.py:266` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/competitions/router.py:501` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/competitions/router.py:521` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/competitions/router.py:555` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/competitions/router.py:682` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/competitions/seed.py:46` | `today = date.today()` | a | now `today = ctx.today()` (demo data is dated from the club's day) |
| `app/modules/competitions/service.py:125` | `today = today or date.today()` | a | now `today = today or self.ctx.today()` |
| `app/modules/competitions/service.py:341` | `today = date.today()` | a | now `today = self.ctx.today()` |
| `app/modules/competitions/templates/competitions/_section.html:128` | `{{ result_fields(ctx, r, "rs-" ~ r.id, true, today) }}` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/competitions/templates/competitions/_section.html:152` | `{{ result_fields(ctx, none, "rs-new", true, today) }}` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/competitions/templates/competitions/tournament.html:193` | `{% set left = (t.registration_deadline - today).days %}` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/competitions/templates/competitions/tournaments.html:21` | `{% set days = (t.starts_on - today).days %}` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/dashboard/templates/dashboard/index.html:6` | `{% block subheading %}<p class="mt-1 text-sm text-ink-500 dark:text-ink-400"><time datetime="{{…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/exchange/models.py:20` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: stamps of packages and imports, expiry of an upload |
| `app/modules/exchange/models.py:43` | `imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: stamps of packages and imports, expiry of an upload |
| `app/modules/exchange/models.py:72` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: stamps of packages and imports, expiry of an upload |
| `app/modules/exchange/service.py:147` | `self.today = today or date.today()` | a | now `self.today = today or ctx.today()` |
| `app/modules/exchange/service.py:292` | `preset.deleted_at = utcnow()` | b | unchanged: stamps of packages and imports, expiry of an upload |
| `app/modules/exchange/service.py:365` | `now = datetime.now(UTC)` | b | `created_at` of a package manifest; now `app.core.db.utcnow()` |
| `app/modules/exchange/service.py:408` | `now = utcnow()` | b | unchanged: stamps of packages and imports, expiry of an upload |
| `app/modules/exchange/service.py:444` | `expires_at=utcnow() + timedelta(minutes=PENDING_MINUTES),` | b | unchanged: stamps of packages and imports, expiry of an upload |
| `app/modules/exchange/service.py:456` | `or _aware(row.expires_at) < utcnow()` | b | unchanged: stamps of packages and imports, expiry of an upload |
| `app/modules/exchange/service.py:711` | `link.imported_at = utcnow()` | b | unchanged: stamps of packages and imports, expiry of an upload |
| `app/modules/exchange/templates/exchange/admin.html:23` | `<td class="tabular-nums">{{ r.created_at.strftime("%d.%m.%Y %H:%M") }}</td>` | c | the time of an import was printed raw (UTC digits shown as if local); now `fmt_dt(r.created_at)`: the club's zone |
| `app/modules/exchange/templates/exchange/import.html:37` | `<div><dt class="text-ink-500 dark:text-ink-400">{{ _("exchange.import.created") }}</dt><dd clas…` | c | the creation time of a package (ISO text in UTC) was cut to 16 characters and shown as if local; now `page.fmt_iso(m.created_at)`: the club's zone |
| `app/modules/groups/plan_routes.py:41` | `return monday_of(week or date.today())` | a | now `return monday_of(week or today)` |
| `app/modules/groups/plan_routes.py:59` | `today = date.today()` | a | now `today = svc.ctx.today()` |
| `app/modules/groups/plan_routes.py:106` | `return _page(page, svc, week_or_today(_day(week), date.today()), club, mine)` | a | now `return _page(page, svc, week_or_today(_day(week), ctx.today()), club, mine)` |
| `app/modules/groups/plan_routes.py:123` | `monday = week_or_today(_day(str(form.get("week") or "")), date.today())` | a | now `monday = week_or_today(_day(str(form.get("week") or "")), ctx.today())` |
| `app/modules/groups/plan_routes.py:143` | `monday = week_or_today(_day(str(form.get("week") or "")), date.today())` | a | now `monday = week_or_today(_day(str(form.get("week") or "")), ctx.today())` |
| `app/modules/groups/router.py:73` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/groups/router.py:118` | `slots = svc.slots(groups, date.today())` | a | now `slots = svc.slots(groups, ctx.today())` |
| `app/modules/groups/router.py:197` | `plan=plans.get(group, date.today()) if plans.can_read() else None,` | a | now `plan=plans.get(group, today) if plans.can_read() else None,` |
| `app/modules/groups/router.py:198` | `monday=monday_of(date.today()),` | a | now `monday=monday_of(today),` |
| `app/modules/groups/router.py:206` | `today=date.today(),` | a | now `today=today,` |
| `app/modules/groups/router.py:209` | `slots=svc.slots([group], date.today()),` | a | now `slots=svc.slots([group], today),` |
| `app/modules/groups/router.py:244` | `svc.update(group, raw, date.today())` | a | now `svc.update(group, raw, ctx.today())` |
| `app/modules/groups/router.py:262` | `svc.add_members(group, [str(v) for v in form.getlist("athlete_id")], date.today())` | a | now `svc.add_members(group, [str(v) for v in form.getlist("athlete_id")], ctx.today())` |
| `app/modules/groups/router.py:277` | `svc.remove_member(group, athlete_id, date.today())` | a | now `svc.remove_member(group, athlete_id, ctx.today())` |
| `app/modules/groups/router.py:295` | `svc.add_slot(group, raw, date.today())` | a | now `svc.add_slot(group, raw, ctx.today())` |
| `app/modules/groups/router.py:310` | `svc.end_slot(group, slot_id, date.today())` | a | now `svc.end_slot(group, slot_id, ctx.today())` |
| `app/modules/groups/router.py:321` | `return {"groups": group_service(session, ctx).of_athlete(athlete, date.today())}` | a | now `return {"groups": group_service(session, ctx).of_athlete(athlete, ctx.today())}` |
| `app/modules/groups/router.py:328` | `cells = svc.today(date.today())` | a | now `cells = svc.today(ctx.today())` |
| `app/modules/groups/router.py:359` | `slots = svc.slots(groups, date.today())` | a | now `slots = svc.slots(groups, svc.ctx.today())` |
| `app/modules/groups/router.py:419` | `group = svc.update(svc.get(group_id), body.model_dump(exclude_unset=True), date.today())` | a | now `group = svc.update(svc.get(group_id), body.model_dump(exclude_unset=True), ctx.today())` |
| `app/modules/groups/router.py:440` | `svc.add_members(group, body.athlete_ids, date.today())` | a | now `svc.add_members(group, body.athlete_ids, ctx.today())` |
| `app/modules/groups/router.py:452` | `svc.remove_member(svc.get(group_id), athlete_id, date.today())` | a | now `svc.remove_member(svc.get(group_id), athlete_id, ctx.today())` |
| `app/modules/groups/router.py:461` | `slot = svc.add_slot(svc.get(group_id), body.model_dump(mode="json"), date.today())` | a | now `slot = svc.add_slot(svc.get(group_id), body.model_dump(mode="json"), ctx.today())` |
| `app/modules/groups/router.py:474` | `svc.end_slot(svc.get(group_id), slot_id, date.today())` | a | now `svc.end_slot(svc.get(group_id), slot_id, ctx.today())` |
| `app/modules/groups/router.py:492` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/groups/seed.py:77` | `today = date.today()` | a | now `today = ctx.today()` (demo data is dated from the club's day) |
| `app/modules/groups/service.py:556` | `week = svc.week(monday_of(day), today=date.today())` | a | now `week = svc.week(monday_of(day), today=ctx.today())` |
| `app/modules/groups/templates/groups/group.html:93` | `<span class="min-w-0 flex-1 text-sm"><span class="tabular-nums">{{ s.starts_at }}–{{ s.ends_at …` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/groups/templates/groups/group.html:136` | `<input class="input tabular-nums{% if errors.started_on %} input-invalid{% endif %}" id="s-from…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/groups/templates/groups/schedule.html:25` | `<li class="card p-3{% if d.day == today %} ring-2 ring-accent-500/60{% endif %}" data-day="{{ d…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/groups/templates/groups/schedule.html:28` | `<span class="text-xs tabular-nums text-ink-500 dark:text-ink-400">{{ d.day.strftime("%d.%m") }}…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/helpers/router.py:107` | `stamp = date.today().strftime("%Y%m%d")` | a | now `stamp = ctx.today().strftime("%Y%m%d")` (the date in the name of a downloaded file: the day in the club, see decision 6) |
| `app/modules/helpers/service.py:360` | `h.deleted_at = utcnow()` | b | unchanged: `deleted_at` |
| `app/modules/helpers/service.py:448` | `share.deleted_at = utcnow()` | b | unchanged: `deleted_at` |
| `app/modules/insurance/reports.py:38` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/insurance/reports.py:69` | `today = date.today()` | a | now `today = rc.today` |
| `app/modules/insurance/router.py:53` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/insurance/router.py:101` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/insurance/router.py:131` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/insurance/seed.py:23` | `today = date.today()` | a | now `today = ctx.today()` (demo data is dated from the club's day) |
| `app/modules/insurance/service.py:47` | `today = today or date.today()` | a | removed: `policy_status(p, today)` is a pure rule, `today` is required and the callers pass the club's day |
| `app/modules/insurance/service.py:65` | `today = today or date.today()` | a | removed: `athlete_status(policies, today)` is a pure rule, `today` is required and the callers pass the club's day |
| `app/modules/insurance/templates/insurance/list.html:42` | `{% set d = (r.policy.valid_until - today).days %}` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/lessons/models.py:80` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: `created_at` default |
| `app/modules/lessons/router.py:326` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/lessons/router.py:354` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/lessons/router.py:558` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/lessons/router.py:567` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/mail/fake.py:275` | `msg["Date"] = format_datetime(when or datetime.now(UTC))` | b | `Date` header of a demo letter; now `app.core.db.utcnow()` |
| `app/modules/mail/fake.py:292` | `now = datetime.now(UTC)` | b | stamps of the demo mailbox; now `app.core.db.utcnow()` |
| `app/modules/mail/seed.py:151` | `now = datetime.now(UTC)` | b | stamps of the demo mailbox; now `app.core.db.utcnow()` |
| `app/modules/mail/service.py:285` | `mb.test_requested_at = utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/service.py:312` | `mb.test_requested_at = utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/service.py:331` | `s.deleted_at = s.deleted_at or utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/service.py:333` | `mb.deleted_at = utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/service.py:367` | `mb.test_requested_at = utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/service.py:565` | `when = sent_at.astimezone(ZoneInfo(self.settings.timezone)).strftime("%d.%m.%Y %H:%M")` | c | the "Date:" of a quoted or forwarded letter was in `SCM_TIMEZONE`; now in the club's zone (`club_timezone(self.session, self.ctx.club_id)`) |
| `app/modules/mail/service.py:820` | `row.deleted_at = utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/sync.py:89` | `return datetime.now(UTC)` | b | the module's own `utcnow()` wrapper is gone: `app.core.db.utcnow` is imported under the same name (same value) |
| `app/modules/mail/sync.py:181` | `now = now or utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/sync.py:249` | `now = now or utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/sync.py:757` | `msg["Date"] = format_datetime(utcnow())` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/sync.py:787` | `now = now or utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/sync.py:983` | `now = now or utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/sync.py:1016` | `now = now or utcnow()` | b | unchanged: sync stamps, retry backoff, `Date` header of a letter |
| `app/modules/mail/transport.py:333` | `stamp = imaplib.Time2Internaldate(time.time())` | d | unchanged: IMAP internal date of an appended message |
| `app/modules/medical/handlers.py:79` | `data = svc.clean(payload, existing, date.today())` | a | now `data = svc.clean(payload, existing, ctx.today())` |
| `app/modules/medical/jobs.py:25` | `today = today or date.today()` | a | now `days = {club_id: today or club_today(session, club_id) ...}`: each club's certificates are counted from its own day (decision 7) |
| `app/modules/medical/router.py:79` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/medical/router.py:119` | `today=date.today(),` | a | now `today=svc.ctx.today(),` |
| `app/modules/medical/router.py:169` | `today = date.today()` | a | now `today = svc.ctx.today()` |
| `app/modules/medical/router.py:295` | `body = _out(svc, result.cert, date.today()).model_dump(mode="json")` | a | now `body = _out(svc, result.cert, svc.ctx.today()).model_dump(mode="json")` |
| `app/modules/medical/router.py:316` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/medical/router.py:336` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/medical/router.py:346` | `return _out(svc, svc.get(cert_id, include_deleted=ctx.actor.is_admin), date.today())` | a | now `return _out(svc, svc.get(cert_id, include_deleted=ctx.actor.is_admin), ctx.today())` |
| `app/modules/medical/router.py:428` | `return _out(svc, c, date.today())` | a | now `return _out(svc, c, ctx.today())` |
| `app/modules/medical/seed.py:25` | `today = date.today()` | a | now `today = ctx.today()` (demo data is dated from the club's day) |
| `app/modules/medical/service.py:238` | `today = today or date.today()` | a | now `today = today or self.ctx.today()` |
| `app/modules/medical/sheet.py:43` | `status = domain.status(cert, date.today())` | a | now `status = domain.status(cert, ctx.today())` |
| `app/modules/medical/templates/medical/_fields.html:7` | `<input class="input tabular-nums" id="md-issued" type="date" name="issued_on" max="{{ today.iso…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/medical/widgets.py:20` | `rows = MedicalService(db, ctx, PermissionService(db, ctx.actor)).rows(date.today())` | a | now `rows = MedicalService(db, ctx, PermissionService(db, ctx.actor)).rows(ctx.today())` |
| `app/modules/medical/widgets.py:32` | `st = domain.status(current, date.today())` | a | now `st = domain.status(current, ctx.today())` |
| `app/modules/membership/jobs.py:27` | `today = today or date.today()` | a | now `day = today or club_today(session, club_id)`, for each club in turn: "today" of the daily check is the club's own (done with the freeze periods, T2.2) |
| `app/modules/membership/router.py:111` | `today = date.today()` | a | now `today = page.today()` (done with the freeze periods, T2.2) |
| `app/modules/membership/router.py:177` | `values = svc.renew_defaults(svc.get(q["renew"]), date.today())` | a | now `values = svc.renew_defaults(svc.get(q["renew"]), page.today())` (done with the freeze periods, T2.2) |
| `app/modules/membership/router.py:179` | `values["start_date"] = date.today().isoformat()` | a | now `values["start_date"] = page.today().isoformat()` (the membership follow-up) |
| `app/modules/membership/router.py:246` | `today = date.today()` | a | now `today = page.today()` (done with the freeze periods, T2.2) |
| `app/modules/membership/router.py:280` | `today = date.today()` | a | now `today = page.today()` (done with the freeze periods, T2.2) |
| `app/modules/membership/router.py:300` | `today = date.today()` | a | now `today = page.today()` (done with the freeze periods, T2.2) |
| `app/modules/membership/router.py:389` | `svc.record_payment(m, form, date.today())` | a | now `svc.record_payment(m, form, ctx.today())`: a payment is dated the club's today at the latest (the membership follow-up) |
| `app/modules/membership/router.py:576` | `status=trainings.state(m, date.today(), usage),` | a | now `today = today or svc.ctx.today()` in `_out`, which takes the day from its caller (done with the freeze periods, T2.2) |
| `app/modules/membership/router.py:694` | `rows = svc.rows(date.today(), tab=tab, member_club_id=club, plan_id=plan)` | a | now `today = ctx.today()`, handed to the rows and to `_out` (done with the freeze periods, T2.2) |
| `app/modules/membership/router.py:795` | `p = svc.record_payment(m, body.model_dump(mode="json"), date.today())` | a | now `p = svc.record_payment(m, body.model_dump(mode="json"), ctx.today())` (the membership follow-up) |
| `app/modules/membership/seed.py:34` | `today = date.today()` | a | now `today = ctx.today()` (demo data is dated from the club's day) (the membership follow-up) |
| `app/modules/membership/service.py:294` | `today = today or date.today()` | a | now `today = today or self.ctx.today()` (done with the freeze periods, T2.2) |
| `app/modules/membership/service.py:325` | `start = date.today()` | a | now `start = self.ctx.today()`: a membership issued without a date begins on the club's day (the membership follow-up) |
| `app/modules/membership/templates/membership/_macros.html:18` | `{% macro pay_dialog(m, methods, today, back, label) -%}` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/membership/templates/membership/_macros.html:34` | `<input class="input tabular-nums" id="pay-date-{{ m.id }}" type="date" name="paid_on" value="{{…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/membership/templates/membership/detail.html:60` | `{% if can_pay and not m.deleted_at %}{{ pay_dialog(m, methods, today, "/membership/" ~ m.id, _(…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/membership/templates/membership/list.html:77` | `{% if can_pay and r.debt > 0 %}{{ pay_dialog(r.membership, methods, today, request.url.path ~ "…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/membership/widgets.py:22` | `rows = svc.rows(date.today())` | a | now `rows = svc.rows(ctx.today())` (done with the freeze periods, T2.2) |
| `app/modules/membership/widgets.py:40` | `today = date.today()` | a | now `today = ctx.today()` (done with the freeze periods, T2.2) |
| `app/modules/messages/router.py:66` | `today = date.today()` | a | now `today = svc.ctx.today()` |
| `app/modules/messages/router.py:229` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/messages/router.py:268` | `athlete = PortalService(db, ctx).my_athlete(a, date.today()).athlete` | a | now `athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete` |
| `app/modules/messages/router.py:283` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/messages/router.py:420` | `athlete = PortalService(db, ctx).my_athlete(athlete_id, date.today()).athlete` | a | now `athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete` |
| `app/modules/messages/router.py:435` | `athlete = PortalService(db, ctx).my_athlete(athlete_id, date.today()).athlete` | a | now `athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete` |
| `app/modules/messages/router.py:448` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/messages/service.py:139` | `now = utcnow().isoformat()` | b | unchanged: stamps and the rate / unread windows over stored moments |
| `app/modules/messages/service.py:157` | `since = utcnow() - timedelta(hours=1)` | b | unchanged: stamps and the rate / unread windows over stored moments |
| `app/modules/messages/service.py:231` | `since = utcnow() - timedelta(days=UNREAD_DAYS)` | b | unchanged: stamps and the rate / unread windows over stored moments |
| `app/modules/messages/service.py:572` | `since = utcnow() - timedelta(days=UNREAD_DAYS)` | b | unchanged: stamps and the rate / unread windows over stored moments |
| `app/modules/messages/templates/messages/_portal.html:6` | `<p class="text-xs text-ink-500 dark:text-ink-400"><span class="tabular-nums">{{ fmt_date(n.crea…` | c | unchanged in the template: `fmt_date` of a stored moment printed the UTC day; the filter now prints the day it was in the club |
| `app/modules/notifications/cabinet.py:302` | `self.now = utcnow()` | b | unchanged: delivery stamps, link code expiry, retry backoff, dedup |
| `app/modules/notifications/cabinet.py:528` | `today = date.today()` | a | now `today = club_today(session, club_id)` |
| `app/modules/notifications/cabinet.py:623` | `today = date.today()` | a | now `today = club_today(session, club_id)` |
| `app/modules/notifications/cabinet.py:659` | `today = date.today()` | a | now `today = club_today(session, club_id)` |
| `app/modules/notifications/cabinet.py:733` | `today = today or date.today()` | a | now `today = today or club_today(session, d.club_id)` |
| `app/modules/notifications/delivery.py:508` | `now = now or utcnow()` | b | unchanged: delivery stamps, link code expiry, retry backoff, dedup |
| `app/modules/notifications/delivery.py:634` | `d.next_attempt_at = now or utcnow()` | b | unchanged: delivery stamps, link code expiry, retry backoff, dedup |
| `app/modules/notifications/delivery.py:666` | `now = now or utcnow()` | b | unchanged: delivery stamps, link code expiry, retry backoff, dedup |
| `app/modules/notifications/delivery.py:931` | `when = _aware(message.created_at) or utcnow()` | b | unchanged: delivery stamps, link code expiry, retry backoff, dedup |
| `app/modules/notifications/jobs.py:87` | `event_date=result.event_date or date.today(),` | a | now `event_date=result.event_date or club_today(session, result.club_id),` |
| `app/modules/notifications/models.py:140` | `created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)` | b | unchanged: delivery stamps, link code expiry, retry backoff, dedup |
| `app/modules/notifications/router.py:235` | `reach=cabinet_reach(svc.session, rule, date.today()) if rule is not None else None,` | a | now `reach=cabinet_reach(svc.session, rule, svc.ctx.today()) if rule is not None else None,` |
| `app/modules/notifications/service.py:369` | `key=dedup_key("test", d.id, utcnow().isoformat()),` | b | unchanged: delivery stamps, link code expiry, retry backoff, dedup |
| `app/modules/notifications/service.py:436` | `pref.link_code_expires_at = (now or utcnow()) + LINK_CODE_TTL` | b | unchanged: delivery stamps, link code expiry, retry backoff, dedup |
| `app/modules/notifications/service.py:496` | `n.read_at = utcnow()` | b | unchanged: delivery stamps, link code expiry, retry backoff, dedup |
| `app/modules/notifications/service.py:507` | `.values(read_at=utcnow())` | b | unchanged: delivery stamps, link code expiry, retry backoff, dedup |
| `app/modules/notifications/templates/notifications/my.html:66` | `<p class="flex items-center gap-2 text-sm"><span class="badge badge-success">{{ icon("check", "…` | c | unchanged in the template: `fmt_date` of a stored moment printed the UTC day; the filter now prints the day it was in the club |
| `app/modules/notifications/templates/notifications/prefs.html:53` | `<p class="flex items-center gap-2 text-sm"><span class="badge badge-success">{{ icon("check", "…` | c | unchanged in the template: `fmt_date` of a stored moment printed the UTC day; the filter now prints the day it was in the club |
| `app/modules/notifications/widgets.py:25` | `today = today or date.today()` | a | now `today = today or ctx.today()` |
| `app/modules/portal/router.py:77` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/portal/router.py:101` | `current = svc.my_athlete(a, date.today())` | a | now `current = svc.my_athlete(a, ctx.today())` |
| `app/modules/portal/router.py:117` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/portal/router.py:147` | `cr = PortalService(db, ctx).withdraw(change_id, date.today())` | a | now `cr = PortalService(db, ctx).withdraw(change_id, ctx.today())` |
| `app/modules/portal/router.py:157` | `athlete = PortalService(db, ctx).my_athlete(athlete_id, date.today()).athlete` | a | now `athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete` |
| `app/modules/portal/router.py:176` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/portal/router.py:233` | `athlete, values["relation"], values["display_name"], settings, date.today()` | a | now `athlete, values["relation"], values["display_name"], settings, ctx.today()` |
| `app/modules/portal/router.py:260` | `svc.link_account(athlete, values["user_id"], values["relation"], date.today())` | a | now `svc.link_account(athlete, values["user_id"], values["relation"], ctx.today())` |
| `app/modules/portal/router.py:326` | `rows = PortalService(session, ctx).links_of(athlete, date.today())` | a | now `rows = PortalService(session, ctx).links_of(athlete, ctx.today())` |
| `app/modules/portal/router.py:351` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/portal/router.py:371` | `athlete = svc.my_athlete(athlete_id, date.today()).athlete` | a | now `athlete = svc.my_athlete(athlete_id, ctx.today()).athlete` |
| `app/modules/portal/router.py:385` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/portal/router.py:395` | `PortalService(db, ctx).withdraw(change_id, date.today())` | a | now `PortalService(db, ctx).withdraw(change_id, ctx.today())` |
| `app/modules/portal/router.py:418` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/portal/router.py:459` | `inv, token = svc.invite(athlete, body.relation, body.display_name or "", settings, date.today())` | a | now `inv, token = svc.invite(athlete, body.relation, body.display_name or "", settings, ctx.today())` |
| `app/modules/portal/router.py:493` | `link = svc.link_account(athlete, body.user_id, body.relation, date.today())` | a | now `link = svc.link_account(athlete, body.user_id, body.relation, ctx.today())` |
| `app/modules/portal/router.py:495` | `row = next(r for r in svc.links_of(athlete, date.today()) if r.link.id == link.id)` | a | now `row = next(r for r in svc.links_of(athlete, ctx.today()) if r.link.id == link.id)` |
| `app/modules/portal/service.py:284` | `self.links.update(link, {"ended_at": utcnow()})` | b | unchanged: `ended_at` of a cabinet link |
| `app/modules/portal/service.py:352` | `if relation not in allowed_relations(athlete, date.today()):` | a | now `if relation not in allowed_relations(athlete, club_today(session, club_id)):` |
| `app/modules/portal/service.py:369` | `if athlete is None or relation not in allowed_relations(athlete, date.today()):` | a | now `if athlete is None: return if relation not in allowed_relations(athlete, club_today(session, club_id)):` |
| `app/modules/portal/service.py:388` | `if athlete is None or data.get("relation") not in allowed_relations(athlete, date.today()):` | a | now `if athlete is None: return False today = club_today(session, inv.club_id) if data.get("relation") not in allo…` |
| `app/modules/portal/templates/portal/account.html:33` | `<span class="block text-xs text-ink-500 dark:text-ink-400">{{ _("portal.relation." ~ r.link.rel…` | c | unchanged in the template: `fmt_date` of a stored moment printed the UTC day; the filter now prints the day it was in the club |
| `app/modules/profiles/router.py:189` | `cards = CoachService(db, ctx).cards(date.today(), former=former)` | a | now `cards = CoachService(db, ctx).cards(ctx.today(), former=former)` |
| `app/modules/profiles/router.py:202` | `card = svc.card(user_id, date.today())` | a | now `card = svc.card(user_id, ctx.today())` |
| `app/modules/profiles/router.py:230` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/profiles/router.py:321` | `svc.close(svc.get(assignment_id), date.today())` | a | now `svc.close(svc.get(assignment_id), ctx.today())` |
| `app/modules/profiles/router.py:454` | `return [_card_out(c) for c in CoachService(db, ctx).cards(date.today(), former=former)]` | a | now `return [_card_out(c) for c in CoachService(db, ctx).cards(ctx.today(), former=former)]` |
| `app/modules/profiles/router.py:461` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/profiles/router.py:489` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/profiles/router.py:503` | `return _assignment_out(a, _names(svc), date.today())` | a | now `return _assignment_out(a, _names(svc), ctx.today())` |
| `app/modules/profiles/router.py:511` | `return _assignment_out(svc.get(assignment_id), _names(svc), date.today())` | a | now `return _assignment_out(svc.get(assignment_id), _names(svc), ctx.today())` |
| `app/modules/profiles/router.py:521` | `return _assignment_out(a, _names(svc), date.today())` | a | now `return _assignment_out(a, _names(svc), ctx.today())` |
| `app/modules/profiles/router.py:529` | `a = svc.close(svc.get(assignment_id), date.today())` | a | now `a = svc.close(svc.get(assignment_id), ctx.today())` |
| `app/modules/profiles/router.py:531` | `return _assignment_out(a, _names(svc), date.today())` | a | now `return _assignment_out(a, _names(svc), ctx.today())` |
| `app/modules/profiles/router.py:552` | `return _assignment_out(a, _names(svc), date.today())` | a | now `return _assignment_out(a, _names(svc), ctx.today())` |
| `app/modules/profiles/router.py:560` | `card: CoachCard \| None = CoachService(session, ctx).card(user_id, date.today())` | a | now `card: CoachCard \| None = CoachService(session, ctx).card(user_id, ctx.today())` |
| `app/modules/profiles/seed.py:61` | `today = date.today()` | a | now `today = ctx.today()` (demo data is dated from the club's day) |
| `app/modules/profiles/service.py:146` | `values = self.clean(raw, today or date.today())` | a | now `values = self.clean(raw, today or self.ctx.today())` |
| `app/modules/profiles/templates/profiles/admin_coaches.html:42` | `{% elif a.is_current(today) %}<span class="badge badge-success">{{ _("profiles.status.current")…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/profiles/templates/profiles/admin_coaches.html:43` | `{% elif a.since > today %}<span class="badge badge-warning">{{ _("profiles.status.upcoming") }}…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/profiles/templates/profiles/admin_coaches.html:52` | `{% if a.until is none or a.until > today %}` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/profiles/widgets.py:16` | `return {"cards": CoachService(session, ctx).for_athlete(athlete, date.today())}` | a | now `return {"cards": CoachService(session, ctx).for_athlete(athlete, ctx.today())}` |
| `app/modules/regalia/grading_routes.py:39` | `data = svc.readiness(date.today(), member_club_id=club_id)` | a | now `data = svc.readiness(ctx.today(), member_club_id=club_id)` |
| `app/modules/regalia/grading_routes.py:148` | `data = svc.readiness(date.today(), show=show, member_club_id=club_id)` | a | now `data = svc.readiness(ctx.today(), show=show, member_club_id=club_id)` |
| `app/modules/regalia/router.py:61` | `else grading.for_athlete(athlete, awards, date.today()),` | a | now `else grading.for_athlete(athlete, awards, ctx.today()),` |
| `app/modules/regalia/seed.py:34` | `today = date.today()` | a | now `today = ctx.today()` (demo data is dated from the club's day) |
| `app/modules/regalia/service.py:119` | `"awarded_on": c.day("awarded_on", required=True, not_future=date.today()),` | a | now `"awarded_on": c.day("awarded_on", required=True, not_future=self.ctx.today()),` |
| `app/modules/regalia/service.py:161` | `"awarded_on": c.day("awarded_on", not_future=date.today()),` | a | now `"awarded_on": c.day("awarded_on", not_future=self.ctx.today()),` |
| `app/modules/regalia/templates/regalia/_section.html:30` | `<input class="input" id="{{ prefix }}-on" name="awarded_on" type="date" max="{{ today }}" value…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/regalia/templates/regalia/_section.html:87` | `<input class="input" id="{{ prefix }}-on" name="awarded_on" type="date" max="{{ today }}" value…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/reports/router.py:154` | `stamp = date.today().strftime("%Y%m%d")` | a | now `stamp = ctx.today().strftime("%Y%m%d")` (the date in the name of a downloaded file: the day in the club, see decision 6) |
| `app/modules/restrictions/router.py:46` | `"active": r.active_on(date.today()),` | a | now `"active": r.active_on(today),` |
| `app/modules/restrictions/router.py:55` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/restrictions/seed.py:33` | `today = date.today()` | a | now `today = ctx.today()` (demo data is dated from the club's day) |
| `app/modules/restrictions/service.py:37` | `"since": c.day("since", required="since" in raw) or date.today(),` | a | now `"since": c.day("since", required="since" in raw) or self.ctx.today(),` |
| `app/modules/restrictions/service.py:52` | `day = day or date.today()` | a | now `day = day or self.ctx.today()` |
| `app/modules/restrictions/service.py:66` | `rows = list(self.repo.list(self.repo.query().where(*_active_filter(date.today()))))` | a | now `rows = list(self.repo.list(self.repo.query().where(*_active_filter(self.ctx.today()))))` |
| `app/modules/restrictions/service.py:93` | `today = today or date.today()` | a | now `today = today or ctx.today()` |
| `app/modules/shop/cabinet.py:56` | `self.today = today or date.today()` | a | now `self.today = today or ctx.today()` |
| `app/modules/shop/cabinet.py:133` | `ShopOrder.created_at >= utcnow() - timedelta(days=1),` | b | unchanged: age of staged import files, order stamps, rate window |
| `app/modules/shop/cabinet.py:221` | `.values(status="cancelled", updated_at=utcnow(), updated_by=self.ctx.actor.user_id)` | b | unchanged: age of staged import files, order stamps, rate window |
| `app/modules/shop/staging.py:56` | `moment = time.time() if now is None else now` | b | unchanged: age of staged import files, order stamps, rate window (Unix time, never a date) |
| `app/modules/shop/staging.py:113` | `if _expired(path, time.time()):` | b | unchanged: age of staged import files, order stamps, rate window (Unix time, never a date) |
| `app/modules/sport/router.py:286` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/sport/router.py:318` | `"fee_state": fee_state(m, date.today()),` | a | now `"fee_state": fee_state(m, today),` |
| `app/modules/sport/seed.py:57` | `year = date.today().year` | a | now `today = ctx.today() year = today.year` (demo data is dated from the club's day) |
| `app/modules/sport/seed.py:75` | `fee_paid_on=date(year, rng.randint(1, max(1, date.today().month)), 1)` | a | now `fee_paid_on=date(year, rng.randint(1, max(1, today.month)), 1) if paid else None,` (demo data is dated from the club's day) |
| `app/modules/sport/service.py:554` | `today = date.today()` | a | now `today = self.ctx.today()` |
| `app/modules/sport/sheet.py:19` | `today = date.today()` | a | now `today = ctx.today()` |
| `app/modules/sport/templates/sport/_section.html:29` | `<input class="input" id="{{ prefix }}-paid-on" name="fee_paid_on" type="date" max="{{ today }}"…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/storage_monitor/service.py:107` | `if cached and time.time() - cached.at < CACHE_SECONDS:` | b | unchanged: age of the cached banner state (Unix time, never a date) |
| `app/modules/storage_monitor/service.py:116` | `state = BannerState(status, enabled, low, time.time())` | b | unchanged: age of the cached banner state (Unix time, never a date) |
| `app/modules/storage_monitor/service.py:155` | `today = today or date.today()` | a | now, inside the loop over the clubs, `day = today or club_today(session, club.id)`: one notice a day by the club's day |
| `app/modules/teams/router.py:94` | `return {"cards": cards, "legs": first_legs, "today": date.today()}` | a | now `return {"cards": cards, "legs": first_legs, "today": ctx.today()}` |
| `app/modules/teams/router.py:100` | `return {"teams": svc.for_athlete(athlete), "today": date.today()}` | a | now `return {"teams": svc.for_athlete(athlete), "today": ctx.today()}` |
| `app/modules/teams/router.py:138` | `today=date.today(),` | a | now `today=svc.today,` |
| `app/modules/teams/router.py:306` | `today=date.today(),` | a | now `today=svc.today,` |
| `app/modules/teams/router.py:595` | `name = output.filename(team, date.today())` | a | now `name = output.filename(team, svc.today)` (the date in the name of a downloaded file: the day in the club, see decision 6) |
| `app/modules/teams/router.py:640` | `today=date.today(),` | a | now `today=ctx.today(),` |
| `app/modules/teams/seed.py:46` | `today = datetime.now().date()` | a | now `today = ctx.today()` (demo data is dated from the club's day) |
| `app/modules/teams/service.py:164` | `return datetime.now().replace(microsecond=0)` | a | `local_now()` was the server's naive wall clock; replaced by `wall_clock(ctx)`: the club's wall clock without the zone, which is what `TeamLeg.starts_at` holds |
| `app/modules/teams/service.py:180` | `self.today = today or date.today()` | a | now `self.today = today or ctx.today()` |
| `app/modules/teams/service.py:289` | `now = local_now()` | a | the next leg of a trip: `now = wall_clock(self.ctx)` (compared with the wall-clock column `TeamLeg.starts_at`, see decision 5) |
| `app/modules/teams/templates/teams/_widget.html:14` | `{% if c.next_leg and c.next_leg.starts_at %}{{ _("teams.widget.departure") }}: {{ c.next_leg.st…` | c | unchanged: the time of a leg of a trip is the club's wall clock, kept as it was typed, not a moment in UTC (decision 5); printed as it is |
| `app/modules/teams/templates/teams/list.html:69` | `<p class="mt-auto flex items-center gap-1.5 text-xs text-ink-500 dark:text-ink-400">{{ icon("bu…` | c | unchanged: the time of a leg of a trip is the club's wall clock, kept as it was typed, not a moment in UTC (decision 5); printed as it is |
| `app/modules/teams/templates/teams/print.html:90` | `<p class="tp-foot">{{ _("teams.print.generated", date=fmt_date(today)) }}</p>` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/teams/templates/teams/team.html:42` | `<input class="input" type="datetime-local" id="{{ prefix }}-start" name="starts_at" value="{{ l…` | c | unchanged: the time of a leg of a trip is the club's wall clock, kept as it was typed, not a moment in UTC (decision 5); printed as it is |
| `app/modules/teams/templates/teams/team.html:47` | `<input class="input" type="datetime-local" id="{{ prefix }}-end" name="ends_at" value="{{ leg.e…` | c | unchanged: the time of a leg of a trip is the club's wall clock, kept as it was typed, not a moment in UTC (decision 5); printed as it is |
| `app/modules/teams/templates/teams/team.html:94` | `{% if can_write and team.tournament.starts_on >= today %} · <a class="text-accent-700 hover:und…` | a | unchanged in the template: `today` is handed in by the route or the widget, which now takes it from the club's clock |
| `app/modules/telegram_hub/schedule.py:39` | `return now.astimezone(ZoneInfo(get_settings().timezone)).date()` | a | `local_today(now)`, the installation's day at the moment an update is handled, is gone: `/events` asks the club's clock (`club_today(session, club_id)`, see decision 11) |
| `app/modules/telegram_hub/seed.py:37` | `now = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:356` | `chat.deleted_at = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:413` | `req.answered_at = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:726` | `post.next_attempt_at = scheduled or utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:732` | `req.answered_at = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:753` | `tzinfo=ZoneInfo(self.settings.timezone)` | a | the time typed for a scheduled post was read in `SCM_TIMEZONE`; now it is the club's wall clock (`club_timezone(self.session, self.ctx.club_id)`), so it agrees with what `fmt_dt` prints back |
| `app/modules/telegram_hub/service.py:759` | `if when <= utcnow() + timedelta(seconds=30):` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:761` | `if when > utcnow() + timedelta(days=365):` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:807` | `post.next_attempt_at = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:830` | `post.next_attempt_at = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:856` | `post.next_attempt_at = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:922` | `now = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:949` | `msg.next_attempt_at = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:1081` | `expires_at=utcnow() + timedelta(hours=hub_settings().link_code_hours),` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:1270` | `now = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/service.py:1340` | `b.finished_at = utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
| `app/modules/telegram_hub/templates/telegram_hub/settings.html:15` | `<li>{{ _("telegram_hub.admin.checked_at", when=status.get("checked_at", "")) }}</li>` | c | the "last check" of the bot was the raw ISO text in UTC; now `page.fmt_iso(...)`: the club's zone |
| `app/modules/telegram_hub/updates.py:223` | `session, row.club_id, row.schedule_mode, t, local_today(upd.now), months_arg(cmd[1])` | a | now `club_today(session, row.club_id),` |
| `app/modules/telegram_hub/updates.py:374` | `local_today(upd.now),` | a | now `club_today(session, conv.club_id),` |
| `app/modules/telegram_hub/worker.py:152` | `now = now or utcnow()` | b | unchanged: stamps of posts, link code expiry, retry backoff |
