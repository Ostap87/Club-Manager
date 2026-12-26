# How to add a module

This tutorial builds a small **injuries** module: a log of athletes' injuries with its own
permission, a page in the sidebar, a section on the athlete profile, a JSON API and a
domain event. The code below was run against the app as written. Read
[architecture.md](architecture.md) first for the concepts (registry, tenancy, RBAC,
events).

A module is a package under `app/modules/<name>/`:

```
app/modules/injuries/
    __init__.py          # module: ModuleSpec  (the only thing core looks at)
    models.py            # SQLAlchemy models
    service.py           # permissions, tenant-scoped queries, events
    router.py            # web + /api/v1 routes, profile section context
    templates/injuries/  # Jinja2 templates (namespaced by module name)
    locale/uk.json       # UI strings
    migrations/          # Alembic branch of this module
```

## 1. Model

Business tables inherit `BusinessModel`, which adds `id` (ULID), `club_id`,
`created_at/updated_at/created_by/updated_by`, `deleted_at/deleted_by`, and turns on the
field-level audit log. Use portable SQLAlchemy types only (SQLite is shipped, the tests run on PostgreSQL too).

```python
from __future__ import annotations

from datetime import date

from sqlalchemy import Date, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel


class Injury(BusinessModel, Base):
    __tablename__ = "injury"

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    occurred_on: Mapped[date] = mapped_column(Date)
    description: Mapped[str] = mapped_column(String(300))
    recovered_on: Mapped[date | None] = mapped_column(Date)
```

**Private fields.** The audit log keeps the before / after value of every column. Mark a
column private when it holds medical details (a diagnosis, an issuer, a scan) or free
text about a person (notes, where health details end up): for the example above,
`__audit_private__ = frozenset({"description"})` next to `__tablename__`. The log then
records that the field changed, never its value; a file column (`*_key`) shows as added /
replaced / removed (see [architecture.md](architecture.md#audit-log)). Secrets (password
hashes, tokens) go into `__audit_exclude__` instead: they do not appear at all. A field
you make private later keeps its old values in the log until a migration removes them,
as `core_0011` did.

**Everything is recorded.** The hook sees what goes through the ORM, many-to-many lists
(`secondary=`) included. A statement that goes past it (`update(Model)`, `insert(table)`,
`query(...).delete()`) needs a `record(...)` in the same transaction. A table, an
association or a statement that is left out on purpose is named with its reason in
`tests/unit/test_audit_coverage.py`, which fails otherwise. A route that serves a stored
document returns it through `record_download` (`drawn=True` only when your own page shows the whole
picture). Say in the `AuditEntity` whether the entries
are `important` (money, rights, medical and insurance documents, consents): they are kept
longer. Never read `audit_log` as the state of your module without an `AuditKeep`
(see [architecture.md](architecture.md#audit-log)).

## 2. Service: permissions, tenancy, events

* Declare a **resource** key; permissions are `<resource>.<action>`
  (`athlete.injury.read`, `.create`, `.update`). Never check roles directly.
* Subclass `TenantRepository` so every query is filtered by `club_id` and soft-deleted
  rows are hidden. Delete / restore / purge on it are admin-only.
* Data about athletes must also respect the **coach member-club scope**: join `Athlete`
  and apply `scoped()`, and load the athlete through `AthleteRepository` (it raises
  `NotFound` -> 404 for athletes the actor cannot see).
* Publish a **domain event** with `bus.publish(session, event)`; it is dispatched only
  after the commit of the whole transaction (not when a savepoint is released).

```python
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.events.bus import DomainEvent, bus
from app.core.rbac.service import PermissionService
from app.core.tenancy import TenantRepository
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import AthleteRepository
from app.modules.injuries.models import Injury

INJURY = "athlete.injury"  # permission resource: athlete.injury.read / .create / ...


@dataclass(frozen=True, kw_only=True)
class InjuryRecorded(DomainEvent):
    injury_id: str
    athlete_id: str


class InjuryRepository(TenantRepository[Injury]):
    model = Injury


class InjuryService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = PermissionService(session, ctx.actor)
        self.repo = InjuryRepository(session, ctx)

    def list(self, athlete_id: str | None = None) -> Sequence[Injury]:
        self.perms.require(f"{INJURY}.read")
        # Join the athlete so coaches only see their own member clubs.
        stmt = scoped(self.repo.query().join(Athlete, Athlete.id == Injury.athlete_id), self.ctx)
        if athlete_id:
            stmt = stmt.where(Injury.athlete_id == athlete_id)
        return self.repo.list(stmt.order_by(Injury.occurred_on.desc()))

    def add(self, athlete_id: str, occurred_on: date, description: str) -> Injury:
        self.perms.require(f"{INJURY}.create")
        athlete = AthleteRepository(self.session, self.ctx).get(athlete_id)  # 404 if not visible
        injury = self.repo.add(
            Injury(athlete_id=athlete.id, occurred_on=occurred_on, description=description)
        )
        self.session.flush()
        bus.publish(
            self.session,
            InjuryRecorded(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                injury_id=injury.id,
                athlete_id=athlete.id,
            ),
        )
        return injury
```

For *propose* support (coach edits become change requests), call
`perms.require(..., allow_propose=True)` and, on `Decision.PROPOSE`, store a change request
instead of writing. The existing record modules (`regalia`, `insurance`, `medical`) do
this through `app.modules.athletes.records` and register a `change.handler` that applies
an approved proposal; copy that pattern.

## 3. Routes

`api_router` is mounted under `/api/v1` (and appears in OpenAPI); `web_router` at `/`.
Both get a module guard, so when the module is switched off for a club or role, every
route returns 404. `PermissionDenied` is turned into 403, `NotFound` into 404 and
`ValidationFailed` into 422 by the core. Commit in the route, after the service call.

```python
from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from app.core.web.release import APIRouter  # not FastAPI's: a refusal lets the lock go
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession
from app.core.context import ClubContext
from app.core.web.templating import PageDep
from app.modules.athletes.models import Athlete
from app.modules.injuries.models import Injury
from app.modules.injuries.service import InjuryService

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["injuries"])


class InjuryIn(BaseModel):
    athlete_id: str
    occurred_on: date
    description: str = Field(min_length=1, max_length=300)


class InjuryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    athlete_id: str
    occurred_on: date
    description: str
    recovered_on: date | None


@api.get("/injuries", response_model=list[InjuryOut])
def list_injuries(db: DbSession, ctx: ClubCtx, athlete_id: str | None = None) -> Sequence[Injury]:
    return InjuryService(db, ctx).list(athlete_id)


@api.post("/injuries", response_model=InjuryOut, status_code=201)
def create_injury(body: InjuryIn, db: DbSession, ctx: ClubCtx) -> Injury:
    injury = InjuryService(db, ctx).add(body.athlete_id, body.occurred_on, body.description)
    db.commit()
    return injury


@web.get("/injuries")
def injuries_page(page: PageDep, db: DbSession, ctx: ClubCtx) -> Any:
    return page.render("injuries/list.html", injuries=InjuryService(db, ctx).list())


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    return {"injuries": InjuryService(session, ctx).list(athlete.id)}
```

## 4. Templates and strings

Templates live under `templates/<module>/` and extend `core/layout.html`. Never hardcode
text: use `_("key")`, and ship the keys in `locale/uk.json` (English later means adding
`locale/en.json`). A profile section template receives its data as `ctx`.

```html+jinja
{% extends "core/layout.html" %}

{% block title %}{{ _("injuries.page.title") }}{% endblock %}
{% block heading %}{{ _("injuries.page.title") }}{% endblock %}

{% block content %}
<div class="card p-5">
  {% for i in injuries %}
  <p>{{ fmt_date(i.occurred_on) }} · {{ i.description }}</p>
  {% else %}
  <p class="text-muted">{{ _("injuries.empty") }}</p>
  {% endfor %}
</div>
{% endblock %}
```

```html+jinja
{% for i in ctx.injuries %}
<p class="text-sm">{{ fmt_date(i.occurred_on) }} · {{ i.description }}</p>
{% else %}
<p class="text-sm text-muted">{{ _("injuries.empty") }}</p>
{% endfor %}
```

```json
{
  "module.injuries": "Травми",
  "nav.injuries": "Травми",
  "perm.athlete.injury": "Травми спортсменів",
  "injuries.section": "Травми",
  "injuries.page.title": "Травми",
  "injuries.empty": "Травм не записано"
}
```

## 5. Register the module

```python
"""Injuries: a log of athletes' injuries with a profile section and a JSON API."""

from pathlib import Path

from app.core.modules.registry import ModuleSpec, NavItem
from app.core.rbac.permissions import Resource
from app.modules.athletes.extensions import ProfileSection
from app.modules.injuries.router import api, profile_context, web
from app.modules.injuries.service import INJURY

module = ModuleSpec(
    name="injuries",
    label_key="module.injuries",
    package_dir=Path(__file__).parent,
    resources=[Resource(INJURY, "perm.athlete.injury", "injuries")],
    nav=[NavItem("nav.injuries", "/injuries", "heart", f"{INJURY}.read", order=90)],
    api_router=api,
    web_router=web,
    models="app.modules.injuries.models",
    depends_on=["athletes"],
    extensions={
        "athlete.profile_section": [
            ProfileSection(
                key="injuries",
                label_key="injuries.section",
                template="injuries/_section.html",
                context=profile_context,
                resource=INJURY,
                icon="heart",
                order=90,
            )
        ],
    },
)
```

* `resources` adds a row to the permission matrix (*Settings → Користувачі й права →
  Права тренерів*); coaches
  start at **none**.
* `nav` shows "Травми" in the sidebar only to users who can read the resource.
* `extensions` contributes to named extension points. Available points:
  `athlete.profile_section`, `athlete.timeline` (what happened and when, a plain sentence a
  line, for the history in the profile and in the cabinet: `TimelineProvider`),
  `athlete.header_badges`,
  `athlete.progress` (a collapsible block of the athlete progress history),
  `athlete.sheet_section` (printable sheet), `athlete.flags` (a short warning next to
  the athlete's name in lists of other modules; `training_only=True` keeps it to the
  attendance sheet, `today_only=True` to the coach's page «Сьогодні», `holds` names those who may not
  train at all: «Решта присутні» leaves them alone, «Решта відсутні» marks them excused), `training.action`
  (a quick action on a training of that page), `training.day` (the viewer's own trainings
  of a day outside the groups, listed there too), `athlete.training_count` (trainings attended since a date, answered
  by attendance), `athlete.pauses` (days an absence is not counted, `PauseSource`), `athlete.expected` (since which day an
  athlete is expected at trainings, `ExpectedSource`), `athlete.training_visits` (the single trainings attended between two
  days, for your own arithmetic: read it with `athletes.training.training_visits` and
  show single visits only when `may_read_visits` allows), `athlete.family_links` (what ties
  athletes of one family besides the parents' contacts, for arithmetic only: read it with
  `athletes.family.family_links`), `athlete.portal_card` (a read-only
  card in the personal cabinet of the athlete, see below), `portal.link` (an account
  got an athlete's cabinet or lost it), `athlete.files` (the documents
  your module keeps for athletes, asked for many of them at once, with the keys of their files: named in the warning of a
  deletion for good and removed with it), `athletes.member_club` (what your module keeps
  about a member club, see `MemberClubData`), `athlete.bulk_action` (an action over the
  athletes chosen in the list, see `BulkAction`), `athlete.selection_link` (a button that
  takes the chosen athletes to a page of yours, see `SelectionLink`), `attendance.roster_source` (the
  marking sheet for a list of athletes of your own, as groups do), `report.dataset` /
  `report.extension`
  (report builder columns and filters; also makes fields shareable between clubs),
  `change.handler`, `tournament.registration_check`, `tournament.section` (a card on the
  tournament page), `scheduler.job` (background jobs on
  a cron schedule), `topbar.item` (an icon with an optional counter in the top bar),
  `topbar.panel` (a template beside the club's mark on every page),
  `invitation.first_step` (the page a new person begins with),
  `invitation.option` (a choice made when a person is invited, applied when they create
  the account; with `usable` it can declare a waiting invitation void), `club.option` (a
  setting of the whole club, see "A setting of the club" below), `retention.kind` / `retention.keep` (what
  grows old, and whose card must stay; see "Personal data" in
  [architecture.md](architecture.md)), `attention.source` (what
  in your records waits for somebody to act, see "An item on «Потребує уваги»" below),
  `core.actor_role_label`
  (a callable `(session, actors) -> {user id: locale key}` that names the people's
  role in the user menu, on «Мій профіль» and in the administrator's list of users better than
  `role.<value>`: the portal names an athlete-role account «Спортсмен», «Батьки
  спортсмена»; with both kinds of link it is «Спортсмен»; read it with
  `registry.actor_role_label`) and `profile.tab` (a tab in the user's own area). See the dataclasses in
  `app/modules/athletes/extensions.py`, `app/modules/attendance/extensions.py`,
  `app/core/reports.py`,
  `app/core/changes/handlers.py`, `app/core/jobs.py`, `app/core/modules/registry.py`,
  `app/core/invitations/service.py`, `app/core/options.py` and
  `app/modules/profiles/extensions.py`.
* A daily job, for example, is one line in `extensions`:
  `{JOB_EXTENSION_POINT: [ScheduledJob("injuries.daily_check", session_job(daily_check),
  {"hour": 6, "minute": 20}, "Remind about open injuries")]}`. Check it with
  `python -m app.cli jobs list` and `python -m app.cli jobs run injuries.daily_check`.
* Optional: `widgets` (dashboard), `admin_tabs` (pages of the settings, below), `seed` (demo
  data for `seed-demo`),
  `on_startup` (e.g. `bus.subscribe(InjuryRecorded, notify)`).
* A page of the settings is an `AdminTab` in `admin_tabs` (see "The settings map" in
  `docs/architecture.md`):
  - `key` (unique), `label_key`, `href`, `icon`, `order` (the place in its section; two
    pages of one section may not share it), `title_key` (optional): when set, it is the
    page's name everywhere in the settings — the heading, the navigation rows and list,
    the card on the settings home and the browser title (`title_key or label_key`);
    otherwise `label_key` is used;
  - `group`: the section, `people` «Користувачі й права», `reference` «Довідники»
    (default), `comms` «Зв'язок», `system` «Система» or `data` «Резервні копії та дані»;
  - `lead_key` (one or two sentences under the heading) and `affects` (whom the page's
    settings touch: `all`, `admins`, `coaches`, `cabinet`, or one of the pairs
    `admins`+`coaches`, `coaches`+`cabinet`, `admins`+`cabinet`) are required;
  - `affects_note_key`: an optional sentence after «Діє на: …»; `head_affects_note_key`:
    the sentence the super-administrator reads instead (never name the
    super-administrator in a text other users read);
  - `head_only=True`: listed for the super-administrator only (the route must still check);
  - `rare=True`: a page opened seldom (a list filled in once) goes under «Додатково» of its
    section. If something on it can break or wait for a person, give `waiting` as well
    (`waits(source)` of `app/core/attention.py`): the page then leaves the fold by itself.

  `create_app` refuses an unknown section, a missing lead or audience, `self`, a duplicate
  key or a taken `order` (`settings_nav.check`). The page is listed only while the module
  is on for the club and to administrators whose rights open it. Its template extends
  `core/admin/layout.html`, which draws the header, and fills
  `{% block settings_content %}`, not `content`; the shared parts are in
  `core/admin/_parts.html` (see "Settings pages" in `docs/interface.md`).
* The page «Розділи програми» shows your module as a function the club can switch off.
  Fill in for it:
  - `about_key`: one sentence about what the function is for; by default
    `module.<name>.about` in your locale, so add that key;
  - `audiences`: which audience switches it has, from `("coach", "athlete")`: `coach` if
    coaches use it, `athlete` if it shows in the personal cabinet; with none, every role
    follows the club switch;
  - `requires`: other functions that must be on for yours to work (not `depends_on`,
    which is about installation; a need that is not installed is ignored, a cycle stops
    the start);
  - `area`: its group on that page (`athletes`, `competitions`, `comms`, `data`, `club`,
    `service`); by default the group of its first menu entry.

  Check access with `ModuleAccess(session, club_id).is_enabled(name, role)`, never by
  reading `module_setting` yourself.

## 6. Enable it and create the migration

Add the dotted path to `DEFAULT_MODULES` in `app/core/config.py` (or set
`SCM_MODULES` to a comma-separated list), then:

```bash
uv run python -m app.cli db upgrade                                   # bring the DB to head first
uv run python -m app.cli db revision -m "injuries initial" --module injuries
```

The first revision of a module starts its own Alembic branch labelled with the module
name. Before committing it:

* rename the file and `revision` to `injuries_0001` (project convention);
* set `depends_on` to the migration that creates the tables you reference: here the
  table has a foreign key to `athlete`, so use `("athletes_0001",)` instead of the
  generated `"core_0001"`;
* run `uv run ruff format .`.

Then `uv run python -m app.cli db upgrade` creates the table. Migrations must work from
an empty database: run `db upgrade` on a fresh `SCM_DATA_DIR` to check.

## 7. Tests

Add API tests under `tests/api/` with the existing fixtures (`admin_client`,
`coach_client`, `seed`) and `set_level(...)` to grant coach levels. At minimum cover:
admin can create and list; a coach with *none* gets 403; a coach with *read* cannot
create; a coach does not see athletes outside their member clubs; with the module
switched off the routes return 404.

**Who may open what.** `tests/api/test_rights_matrix.py` asks every route as five people
who must not get everywhere and compares the answers with `tests/support/rights.txt`. A
new route fails there until it is in the list: run the test once with
`SCM_RIGHTS_UPDATE=1`, then read every line that changed, it is the review of your rights.

**Time in tests.** The club's clock stands still for the whole run, at the moment the run
began (`tests/conftest.py`: every test starts with `app.core.clock._utcnow` held), so a
run that crosses midnight has one "today" from the first test to the last.

- A test builds its dates from `tests.conftest.club_day()` (`TODAY = club_day()` at the
  top of a file is fine: it is the same day at collection time and in the last test),
  never from `date.today()` or `datetime.now()`: that is the day of the machine, which
  is not the club's for some hours around midnight wherever the machine is in another
  zone. `tests/unit/test_clock_rule.py` refuses them in `tests/**` (its `TESTS_ALLOWED`
  lists the few files that may read the machine's clock, with the reason).
- A test about a certain moment sets it for itself:
  `monkeypatch.setattr(clock, "_utcnow", lambda: datetime(2026, 3, 1, 22, 30, tzinfo=UTC))`
  (see `tests/api/test_club_today.py`).
- Stored moments (`app.core.db.utcnow()`: `created_at`, the expiry of a token, a rate
  window) are **not** held: they read the real clock, and a test that needs one "now"
  takes it from `utcnow()`. So the day of a stored moment is not `club_day()`: when a
  test looks at the day a row was created or a letter was queued, it works the day out
  from the stored moment, or sets the moment it is stored with. Give a reminder that the
  scan must send a send time of `00:00` (or hand the scan its `now`): the club's time of
  day is whatever it was when the run began.
- `SCM_TEST_NOW` sets the moment the clock is held at (ISO, UTC when it has no offset),
  to run the suite on purpose at another time of day, or on a day that is not the
  machine's:

  ```
  SCM_TEST_NOW=2026-12-16T23:58:00 uv run pytest tests/api/test_medical.py
  ```

  The suite must pass at any moment: just before midnight UTC, at 22:30 UTC (already
  tomorrow in a club in Kyiv, still today on a machine in UTC) and at 02:30 UTC.
- The browser tests (`tests/e2e`) drive a real server in another process, which reads
  the real clock: there a date typed into a page comes from
  `tests.e2e.conftest.server_day()`, not from `club_day()`.

## Checklist

- [ ] every table inherits `BusinessModel`; every query goes through a `TenantRepository`
- [ ] athlete data is limited with `scoped()` / `AthleteRepository`
- [ ] permissions are strings on a declared `Resource`; no role checks
- [ ] no hardcoded UI text; keys in `locale/uk.json`
- [ ] files go through `app.core.storage` and authorized endpoints only; a file stored for a row is written with `put_for_row(session, storage, key, data)` (it goes again when the save is rolled back), and a file a row no longer names (replaced, purged, a rejected proposal's upload) is removed with `delete_after_commit(session, storage, keys)`: never `storage.put` / `storage.delete` of such a file directly inside a transaction (see "Storage and files" in [architecture.md](architecture.md))
- [ ] events for things other modules may care about
- [ ] what an administrator can delete is in the trash (`trash.kind`), or has a restore of its own
- [ ] "today" and "now" come from the club's clock (`ctx.today()`, `ctx.local_now()`, `club_today(...)`), never from `date.today()` or `datetime.now()`; `local_now()` is never stored or compared with a column (that is `utcnow()`)
- [ ] a setting of the whole club is a club option (`club.option`), not a column or an environment variable; never a secret
- [ ] a savepoint is `with savepoint(session):` from `app.core.db`, never `session.begin_nested()` (see "Two first saves at once" in [architecture.md](architecture.md)); what must wait for the commit or undo a rollback (removing or keeping a file, telling somebody) is `after_commit(session, fn)` / `after_rollback(session, fn)` from `app.core.db`, never a listener of the session's `after_commit` / `after_rollback` events (see "After the commit, after the rollback" there)
- [ ] migration branch with correct `depends_on`; works from scratch
- [ ] no `style="…"` and no `<style>` in templates: the Content-Security-Policy drops them
      (a bar is a class, `w-[{{ share|percent }}%]`)
- [ ] the new lines of `tests/support/rights.txt` are read, not only generated
- [ ] `ruff check`, `ruff format --check`, `mypy`, `pytest` pass

## Menu group

Give the menu entry a group so it appears inside one of the sidebar groups instead of at
the top level: `NavItem("nav.injuries", "/injuries", "heart", "athlete.injury.read",
order=62, group="athletes")`. The groups are `athletes`, `competitions`, `comms`, `data`
and `club` (`NAV_GROUPS` in `app/core/web/templating.py`). `comms` «Зв'язок» is a group of
`NAV_TABBED`: one entry of the menu, and its pages are tabs drawn by the layout above each of
them (nothing to add to a template; a switch of the page's own is then `.subtabs`, not
`.tabs`). `child_label_key` is a shorter label used inside the group or on the tab, and `role_order=(("coach", 5),)` moves the entry for one
role. On a phone the first four entries of the menu also make the bar at the bottom of
the screen, so the order decides what a role has under the thumb.

## A chapter of the user manual

A module explains itself: put a Markdown file into `app/modules/<name>/help/uk/`
(`30-injuries.md` is the chapter `/help/injuries`) and it is in "Довідка", for the readers
its header names, for as long as the module is on and the reader can use it. Give it
`paths: /injuries`, and the "?" button of your pages opens it. Format, writing rules and
pictures: [manual.md](manual.md). `tests/unit/test_manual.py` checks every chapter.

## Deleted records in the trash

Deletes are soft, so tell the administrator's trash ("Налаштування → Резервні копії та дані → Видалені записи")
about the records of your module, otherwise a record deleted by mistake can only be
brought back by hand in the database. In `app/modules/<name>/trash.py`:

```python
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name


def _injury(session: Session, i: Injury) -> str:
    return join(athlete_name(session, i.athlete_id), i.title, day(i.since))


KINDS = [
    TrashKind(
        "injury",
        Injury,
        "injuries.trash.injury",
        _injury,
        parents=(("athlete_id", Athlete),),
        order=60,
    ),
]
```

and in the module spec `extensions={TRASH_EXTENSION_POINT: KINDS}`. `title` gets deleted
rows whose relatives may be deleted too: read them with `session.get`, not through scoped
queries. `parents` are the records the row belongs to; while one of them is deleted, the
row waits for it. Give `restore=` when a plain restore is not enough (an event to publish,
a number to recount), and when your service keeps "one live record" by a check of its
own instead of a unique index: repeat the check there and raise `TrashError` (or your
usual `ValidationFailed`), else the trash brings back a second copy. The trash is opt-in on purpose: do not list tables that are private
to one user or hold secrets. `tests/api/test_trash.py` puts one record of every kind into
the trash and restores it, so the demo data (`seed`) should have a record of yours.

Every kind also needs `purge=`: how the record goes for good, by hand («Видалити
назавжди», «Очистити все») and by the daily removal after the club's 90 days.
`tests/api/test_trash_purge_kinds.py` refuses a kind without one. Most kinds take
`purge_kind()` of `app/core/purge.py`, which follows the foreign keys of the schema: rows
with `SET NULL` keep living without the link, rows with `CASCADE` go along (name the
tables of the record's own rows, `purge_kind("injury_note")`; a live row of any other
table refuses the purge: «на цей запис посилаються інші записи»), anything else refuses
while a row points at the record. `files=lambda row: [row.scan_key]` removes its files
after the commit; `children=` lists rows the ORM must delete first (a relationship
without a cascade would empty their link instead). A record with more of its own (the
athlete) gives its own function, and `purge_note=` says in the confirm dialog what goes
with it; when the note takes queries, `purge_words=` says the notes of a whole page at once.

## Time: the club's today

Never call `date.today()` or `datetime.now()` in a module: they answer by the server's
clock, and a club lives by its own time zone (the club option `core.timezone`, see
[architecture.md](architecture.md), "Time: the club's today"). Ask the club:

```python
# A route, a service, a widget: you have a ClubContext.
today = ctx.today()  # a date
hour = ctx.local_now().hour  # the club's wall clock: to show, or for the time of day

# A background job or an event subscriber: a session and a club id.
from app.core.clock import club_local_now, club_today

for club_id in club_ids:
    today = club_today(session, club_id)

# A route that hands "today" to its template (a template may call page.today() itself).
return page.render("injuries/list.html", today=page.today())
```

**Never store `local_now()`, bind it into a query or compare it with a column.** It is
an aware datetime in the club's zone, and SQLite's `DateTime` drops the offset without
converting: `injury.seen_at = ctx.local_now()` or `Injury.seen_at <= ctx.local_now()`
would be wrong by two or three hours, silently, and comparing it in Python with a
loaded value raises. A moment that is stored or compared is `app.core.db.utcnow()`
(`created_at` and the like stay in UTC); `local_now()` is for showing the time and for
taking the date or the time of day from it.

A function that takes `today: date | None = None` so that tests can pass a day keeps
the parameter and asks the club when it is empty: `today = today or ctx.today()`. A pure
function (a status rule, a validator, the `out(record, today)` of
`mount_record_routes`) reads no clock: its caller gives it the club's day. A check
"not in the future" is made in the service with the club's day
(`Cleaner.day(..., not_future=self.ctx.today())`), never in a Pydantic schema, which has
no club: a date that is tomorrow on the server may be today in the club. In
tests the club's clock is held at the moment the run began, a test that needs "today"
for its data takes it from `tests.conftest.club_day()`, not `date.today()`, and one
about a certain moment replaces `app.core.clock._utcnow` (section 7, "Time in tests").
When you build a context yourself and have a session, use
`app.core.clock.club_context(session, club_id, actor)` (or
`dataclasses.replace(ctx, actor=...)` from an existing one): it knows the club's zone
and needs no lookup of its own later.

A moment you show is stored in UTC and printed in the club's zone: `fmt_dt(value)` and
`fmt_date(value)` in a template, never `value.strftime(...)`.

`tests/unit/test_clock_rule.py` fails when a file under `app/` reads a clock that is not
the club's (`date.today`, `datetime.now`, `datetime.today`, `datetime.utcnow`,
`fromtimestamp` without a zone, `time.localtime` / `gmtime` / `strftime`, the day of a
UTC reading as in `utcnow().date()`, `func.current_date()` or `CURRENT_DATE` in SQL) or
reads `settings.timezone`. If your code really must (it almost never does: a stored
moment is `utcnow()`), add the file, the function and the reason to `ALLOWED` in that
test.

## A setting of the club

Something an administrator switches or sets for the whole club (a function of the
module on or off, a number of days, a price) is a **club option**: declared in code,
shown on "Налаштування → Система → Загальні налаштування" with the other settings of the
club, stored and audited by core. In `app/modules/<name>/options.py`:

```python
from app.core.options import ClubOption, OptionKind

FREEZE = "injuries.freeze"

OPTIONS = [
    ClubOption(
        key=FREEZE,  # starts with the module's name
        kind=OptionKind.BOOL,  # BOOL, INT (min, max), CHOICE (choices), TEXT (max_length)
        default=True,
        label_key="injuries.options.freeze.label",
        hint_key="injuries.options.freeze.hint",  # one sentence: what it does and whom it affects
        group="injuries.options.group",  # the heading on the page (a label key)
        order=60,
        affects=("coaches",),  # required: whom it touches ("Діє на: …")
    ),
]
```

and in the module spec `extensions={CLUB_OPTION_EXTENSION_POINT: OPTIONS}`. Read it
where it matters: `ClubOptions(session, ctx.club_id).get(FREEZE)` in a service,
`page.option(FREEZE)` in a route, `{% if option("injuries.freeze") %}` in a template.
Reading costs no query on most requests (the values are cached per club). A key nobody
declared raises `KeyError`. Enforce the option in the service, not only in the template:
a hidden button does not stop a request. While the module is switched off for a club
its options are not shown and cannot be set; the stored value is kept. Whom the option
touches is `affects` (required; `self` is refused): the page shows it as the option's own
«Діє на: …» line, because the page is read by an
administrator who decides for other people. An option is never a secret (a password, a
token, a key of an outside service): its values are written to the audit log, which
every administrator of the club reads, and an invalid stored value is written to the
server log. A club that did not choose follows the default; when the default is a
function (it may change while the application lives), a club that chooses the
default's value of today keeps it as its own, and "Скинути" makes it follow again.
`create_app` refuses to start with a duplicate key or a key outside your module's
namespace. `tests/api/test_club_options.py` checks every declared option: translated
texts, a default the option itself accepts, unique keys.

## An item on «Потребує уваги»

When something in your module waits for a person (a thing not returned, a certificate
running out), contribute a source; the page, the block of the home page and the API show
it. In the module's own `attention.py`:

```python
from collections.abc import Iterator

from app.core.attention import DANGER, AttentionItem, AttentionQuery, AttentionSource


def overdue(q: AttentionQuery) -> Iterator[AttentionItem]:
    # Only the records q.ctx may see, in a fixed number of queries.
    for r in LoanService(q.session, q.ctx, q.perms).overdue(q.today):
        yield AttentionItem(
            key=r.id,  # unique within the source, at most 120 characters
            occurrence=f"overdue:{r.due_on.isoformat()}",
            title=q.t.gettext("loans.attention.overdue"),
            subject=r.person_name,
            due=r.due_on,
            tone=DANGER,
            href=f"/loans/{r.id}",
            action_key="loans.return",  # the words of the button; default «Відкрити»
        )


SOURCES = [
    AttentionSource(
        "loans.overdue",
        "loans.attention.title",
        overdue,
        icon="package",
        order=50,
        permissions=("loan",),
    )
]
```

and in the module spec `extensions={ATTENTION_EXTENSION_POINT: ATTENTION_SOURCES}`. Do not
add `attention` to `depends_on`: the contract is in core.

* `permissions` are resources the viewer must *all* be able to read; name the money's
  resource too when the item shows money. `actions=("loan.update",)` is for items that only
  wait for an answer: who could not give it does not see them. `admin_right="admin.options"` is for matters of
  the club's settings, `superadmin_only=True` for those of the installation. Module
  switches and hidden sections are checked for you; which *records* a coach sees is up to
  `items`, as on your own pages.
* `occurrence` decides when a postponed or solved item is shown again: put in the state,
  the date, the amount; leave out what changes by itself every day.
* An item that stands for several events (three failed notices, a conversation) has a
  constant `occurrence` and a `moment`, the time of the newest event: a decision holds
  until something newer happens, not until the group merely changes.
* `quiet=True` for a cause that is there while nothing is to be done just now: the item is
  not shown, and the decisions about it hold. Leaving it out would clear them.
* Leave out trouble that passes by itself (one failed connection): an item that comes and
  goes several times a day teaches people to ignore the page.
* `href` leads to where the person acts. Check the right the target needs and choose
  another page when the viewer lacks it.
* Two sources over the same records share them:
  `q.once("loans.rows", lambda: service.rows(q.today))`.
* A request nobody answered is an item when it is older than `q.unanswered_before` (the
  club sets the hours); `q.day(moment)` turns a stored moment into the club's date for
  `since`; something that failed for good is shown for `FAILURES_SHOWN`.
* No raw server error in `title` or `detail`: say in words what to do.
* Test the source both ways: the condition gives an item, the removed condition takes it
  away; and that a coach without the right does not see it (`tests/api/test_attention.py`).

## A card in the monthly summary

The page «Підсумок місяця» (module `summary`) is a list of sections, and a module adds
its own through the extension point `summary.section`:
`SummarySection(key, title_key, template, build, lines=None, order=100, icon="chart",
requires=())` of `app/modules/summary/extensions.py` (declare `summary` in `depends_on`,
or import the dataclass only where the summary is installed).
`build(session, ctx, month)` gets the first day of the month and returns a JSON-friendly
`dict` (the template gets it as `data`, `GET /api/v1/summary` returns it as it is) or
`None` when there is nothing to say or the viewer may not see it: scope by `ctx` and
check the viewer's permissions yourself. `lines(data, t)` gives the plain-text lines of
the letter of the 1st: totals only, never a name, a contact or money of one athlete.
Compare with the month before with `app.modules.summary.service.figure(value,
previous)`. A section of a module switched off for the club or the viewer's role is
skipped, and so is one whose `requires` names such a module.

## Profile tab and dashboard default

`ProfileSection(..., tab="health")` puts the section on one of the tabs of the athlete
profile: `overview` (default), `training`, `health`, `sport`, `competitions`, `contact`,
`history`. `payments`, the old key of `training`, is still accepted.

The profile wraps every section in a block (`athletes/_block.html`): the card with the
title (`label_key`) and the `icon`; your template is only its body and gets the result of
`context` as `ctx`. Blocks of one tab follow `order`; on «Огляд» and «Спорт» an order below
50 comes before the core's «Нотатки» and «Вага», 50 and above after them.

- `collapsible=True` (default) makes the block a `<details>` that folds by its head.
  Nothing interactive goes into the head: actions and forms stay in the body. The state
  the user chooses is kept in the browser per `key` (`localStorage["scm-block:<key>"]`)
  for every athlete; under 640 px only the first block of each tab starts open unless a
  choice was remembered; printing opens every block. `collapsible=False` is for a block
  that must never hide its content.
- `default_open` is the state before any remembered choice. `context` may put
  `block_open` into its result to decide it for one athlete ("open while a restriction is
  active").
- `summary(ctx, t)` returns a `BlockSummary(text, status, pending, attention)` or
  `None`. `text` is one short line shown while the block is folded ("BJJ: синій пояс,
  2 смужки"); `status` is a `BlockStatus(label, tone, icon)` badge and `pending` the
  number of changes waiting for approval («На схваленні: 2»), both shown open or folded;
  `attention=True` puts a warning icon before the line. Tones are `success`, `warning`,
  `danger`, `accent` and `muted`, the same as `status_badge(tone, text, icon)` of
  `athletes/_status.html`, which draws a status anywhere on the athlete pages.
- `records.pending_count(session, ctx, entity_type, athlete, record_ids)` counts the
  change requests of one block that the viewer may see: proposed new records of the
  athlete and proposed edits of `record_ids`. It is
  `ChangeRequestService.count_pending(*where)` with the conditions of a
  `RecordService`; call that directly for records of another shape.

A filter of your `report.extension` on the `athletes` dataset is also offered in the
filters of the lists of people (the athletes, the memberships) when it sets
`ReportFilter(..., list_filter=True)` and its kind is `choice`, `multi`, `bool`, `range` or
`dates` (the value is `{"min": "2010-01-01", "max": None}`). `section` is its fold:
`person`, `training`, `money`, `papers` or `other`. The list shows it to those who may read
its `resource` while the module is on for them and the panel is not hidden in
*Settings → Система → Що бачать тренери*; the address carries it as `f.<key>` (`f.<key>.min` /
`f.<key>.max` for a range), a value the filter does not offer is dropped, a chosen value
gets a chip, and the CSV export applies it like the report builder does. Its `options`
are the choices of the panel, so keep them short; `list_options` are those of a list when
they are fewer, and an empty answer hides the filter (nothing to choose from in this club).
`apply` adds a condition to one query: never a query for each athlete.

### The filters of a list

A list page of yours uses the shared bar:

```python
params = multi_params(request.query_params.multi_items())
people = athlete_filters(db, ctx, perms, page.t, params, own=PERSON)  # a list of people
bar = FilterBar(
    "mylist",
    "/mylist",
    [Field("club", label, "choice", options, place=QUICK), *people.fields],
    params,
    page.t,
    placeholder=page.t.gettext(search_placeholder(perms)),
    keep=[("tab", tab)],  # stays with «Скинути все»
)
rows = svc.rows(club=bar.one("club"), narrow=people.ids(people.read(params), bar.q))
pager = paginate(rows, q.get("page"), "/mylist", [("tab", tab), *bar.filter_params()])
```

```jinja
{% block head %}<script src="{{ static('js/filters.js') }}" defer></script>{% endblock %}
{# also: other parts of the page that carry the filters (a CSV button, arrows of months) #}
{{ filter_bar(bar, total, also="#export") }}
<div id="results">{{ filter_chips(bar) }}{{ filter_found(total) }} … the list, its tabs and pages … </div>
```

`people.ids` is a subquery of the athletes the viewer may see; the condition goes into the
query of the list, so a page costs the same for ten athletes and for a thousand. The search
line finds a name in any order and spelling (`app.core.names.fold_name`), a birth date for
those who may read the athletes and a phone for those who may read contacts. What was typed
is masked in the access log; the name of a new parameter that may hold a name, a phone or a
birth date goes to `PERSONAL` of `app/core/web/log_mask.py`.

`ModuleSpec.home_actions` and `ModuleSpec.home_facts` put a module on the top of the home
page ("Сьогодні"): a `HomeAction` is a shortcut shown to users whose level on its
permission is at least "propose"; a `HomeFact` is a number worth knowing today, given
either as `count(session, ctx)` or as `items(session, ctx)` returning `(text, link)`
pairs that are named under the number (`FactItem` with `off` for one that is shown crossed
out and not counted). A fact that is zero is not shown; both functions
must scope by `ctx` (tenant and the coach's member clubs).

`athlete.portal_card` shows something of your module to the athlete (or a parent) in
the personal cabinet: `PortalCard(key, label_key, template, context, icon, order, section)`.
`section` is the page it is on: `PORTAL_TRAINING`, `PORTAL_PAYMENT`, `PORTAL_DOCUMENTS` or
`PORTAL_RESULTS`.
`context(session, club_id, athlete, today)` returns the data the template gets as
`card`, or `None` when there is nothing to say. It runs for a user without any
permission, so it gets no viewer: query your tables by `club_id` and `athlete.id`
yourself, do not call services that scope by the signed-in user, leave out what is
written for the staff (notes), and do not link to pages of the staff from the template.
The card disappears when the module is switched off for the athlete role.

`brief(session, ctx, athlete, data, t)` puts lines on the first page of the cabinet:
`PortalBrief(text, tone, href)`, only for what needs the person now or is worth knowing
today (a debt, a certificate about to expire), never for "all is well". `out(data)` gives
the same data to the API, JSON-safe. A module with a page of its own in the cabinet gives
no template and no `context`, only `brief`. Trainings ahead come from the point
`athlete.portal_training`. `training(athlete, data, training, t)` returns a `PortalAction`
beside the next training of a group on the first page («Не прийду»), or what was done
already (`done`); `PortalTraining.key` says which training it is. To let a family call a coach,
name the coach only: `coaches(data)` returns the user ids and `PortalTraining.contact_of` one of
them. The portal answers with `card.contacts` (user id -> `FamilyContact`) for whom it may; see
[contact-links.md](contact-links.md).

A page for accounts of athletes needs three things: the path in
`ModuleSpec.athlete_paths` (every other path is refused for the role), a menu entry with
`NavItem(..., roles=("athlete",))`, and its own ownership check through
`PortalService.my_athlete` (declare `portal` in `depends_on`). Entries of the staff that
need no permission carry `roles=STAFF_ROLES`.

`NavItem(..., tab_of="/path")` makes the entry a tab of another page: the menu shows that
one instead. `NavItem(..., count=fn)` shows a number next to the menu entry:
`fn(session, ctx)` returns it for the signed-in user (unread items, things to do). Keep it
one cheap query;
a failing counter is logged and shows nothing.

Two hooks leave an entry out of the menu when its page would be empty. Both are a matter of
convenience, never the check of a right: the address still answers and checks its own.

- `NavItem(..., useful=fn)`, `fn(session, actor, perms, access)`: decided from the rights and
  switches already read («Потребує уваги» for somebody none of whose rights feeds it).
- `NavItem(..., shown=fn)`, `fn(session, ctx)`: may look at the person's own data (a page of
  the cabinet without a card). Asked last, on every page: keep what it reads for the request.

Declared for the shell of stage 2 and filled by its tasks (until then they change
nothing on a page): `NavItem(..., place="user")` moves an entry from the sidebar to the
user menu of the top bar; `HomeAction(..., caption_key=..., count=fn)` gives a tile of the
home page a second line and a number; the extension point `search.entity`
(`SearchEntity` in `app/core/search.py`, the module's list in its own `search.py`) puts
the module's records into the search of the top bar; the point `user.avatar`
(`UserAvatar` in `app/core/usermenu.py`) gives the photo of the signed-in user.

A `change.handler` may let coaches decide requests: return a condition on
`ChangeRequest` from `decidable(session, ctx)` (usually "the record is one the coach may
see"), set `section` to the pages the records live under (`"/athletes"`: a coach from
whom they are hidden decides nothing) and pass `decide_permission="<resource>.update"`
to `ChangeRequestService.propose`. Without both, only administrators decide.
A handler may also return a `NeedsConfirmation` (`app/core/errors.py`) from
`confirmation(session, ctx, cr)`: the request page shows its template to whoever decides,
and approving needs the confirmation (`confirm: true` in the API, else 409). Put in it
only what `ctx.actor` may see; the athletes module warns about a possible duplicate so.

The list of requests asks for a page at once: give `titles` and `currents` (the names and
the present values of many requests) when `title` and `current` read the database, else
every row costs queries of its own. `tests/api/test_query_counts.py` counts them.

`ModuleSpec.tours` gives a page of the module a guided tour: a `Tour(key, path,
title_key, steps)` with `TourStep(title_key, text_key, target)` hints. `path` is the
exact page; `target` names the element a step is about by its `data-guide` attribute in
the template (`data-guide="athletes-add"`); a step whose element is not on the page for
this user is left out, and a step without a target is a card in the middle.
`roles`, `admin_only` and `permission` limit who is offered the tour. It starts by
itself once per user and stays in the "?" dialog. Keep the texts short and plain: they
are shown as text, not HTML.

`DashboardWidget(..., default_on=False)` keeps a widget off a new user's home page until
the user switches it on in "Налаштувати головну". A widget with a `label_key` (or a
`pick_label_key`, for admin-only widgets) appears in that list; one with neither is
always shown. A widget may also return `{}` from its context to stay away when it has
nothing to report.
