# Roles: head coach, coach, assistant, parent, athlete (Q2, requirement 4.1)

Scope: `app/core/rbac`, `app/core/models.py` (`UserClub`, a new `role_grant` table),
`app/core/admin` (users list, invitation dialog, permission matrix), `app/core/invitations`,
the cabinet (`app/modules/portal`), `/api/v1/admin`, locale, help chapters
`10-users.md`, `20-permissions.md`, the cabinet chapter.

Owner's decision Q2 (17.12.2026): «Ролі, головний тренер, асистент, батьки, спортсмен
повинні бути окремими ролями.» Each role has its own default rights, the administrator
can change them. Replaces the "presets of the coach role". Also (Q8, a separate later
task): the super-administrator is never shown; other roles may be shown; a coach may also
hold administrator rights; the super-administrator grants rights to coaches and
assistants.

## 1. Current model (main `072e738`)

- `UserClub(user_id, club_id, role)` — one membership per user and club; `role` is one of
  `admin`, `coach`, `athlete` (`app.core.models.Role`). `User.is_superadmin` is a flag,
  never shown (`registry.actor_role_label` returns no label for it).
- `athlete` is the cabinet account. Whether it is the athlete's own or a parent's is not a
  role: it is the `relation` (`self` / `parent`) of each `portal_link` row; the label in
  the user menu is computed from the live links (`portal.role.*`; an account with both
  kinds is «Спортсмен», decided 17.12.2026).
- Rights of a coach: one `permission_grant(club_id, user_id, resource, level)` row per
  resource, level `none / read / propose / write`. **No row means `none`.** The admin edits
  the rows in the permission matrix (`/admin/permissions`, one column per coach), or
  replaces all of them at once with a preset (`app/core/rbac/presets.py`: `none`,
  `viewer`, `assistant`, `coach`, `head`). An invitation of a coach may carry a preset,
  applied on acceptance (`invitation.preset`). The preset is not remembered on the
  membership; only the audit log (`permission_preset`, summary = key) and the invitation
  know it.
- `decide()` (`app/core/rbac/permissions.py`) is the only place that interprets roles:
  admin allows everything; athlete denies everything (the cabinet reads by ownership);
  coach goes by the level, and delete / restore / purge / approve are always denied,
  export only on `exportable` resources with `write`.
- Module toggles per role (`module_setting.role` in `*`, `coach`, `athlete`).

## 2. Target model

### 2.1 Roles

| Key | Label (uk) | Tier (`UserClub.role`) | Rights come from |
|---|---|---|---|
| `admin` | «Адміністратор» | `admin` | everything (Q8 will narrow it) |
| `head_coach` | «Головний тренер» | `coach` | role defaults + personal overrides |
| `coach` | «Тренер» | `coach` | role defaults + personal overrides |
| `assistant` | «Помічник тренера» | `coach` | role defaults + personal overrides |
| `parent` | «Батьки» | `athlete` | cabinet, by `portal_link` (children only) |
| `athlete` | «Спортсмен» | `athlete` | cabinet, by `portal_link` (own record; also an athlete who is a parent) |

The super-administrator stays a hidden flag on `User`; it is not a role, is never listed
or shown, and is not offered in any select.

**Two columns, one truth.** `UserClub.role` keeps its meaning: the *access tier*
(`admin` / `coach` / `athlete`). Every existing check (`actor.role == Role.ATHLETE` in the
cabinet guard, `decide()`, `ModuleAccess.is_enabled(module, role)`, the recipient lists
`UserClub.role.in_(STAFF_ROLES)`) keeps working unchanged, in core and in every module.
The new column `UserClub.club_role` holds the role the people see and choose
(`ClubRole`, six values). `ClubRole.tier` maps it to the tier. SQLAlchemy validators on
`UserClub` keep both consistent (setting `club_role` sets `role`; setting `role` to
another tier resets `club_role` to the tier's plain role), and a CHECK constraint
refuses an inconsistent pair. Rationale: one column with six values would change ~40
call sites, among them files other streams are editing (notifications, summary, mail),
for no behaviour gain; the tier is exactly what those sites mean.

`Actor` gets `club_role` (from the session's membership); `Actor.role` stays the tier.

### 2.2 Rights of the staff roles

The effective level of a person (tier `coach`) for a resource:

1. the person's own level (`permission_grant` row — now an *override*), else
2. the club's level for the role (`role_grant(club_id, role, resource, level)` — the
   administrator changed the role's default), else
3. the role's built-in default (`app/core/rbac/defaults.py`, see 2.3), clamped to what
   the resource supports (`propose` → `read` where not supported).

`UserClub.inherit_defaults` (bool): `true` — steps 2–3 apply; `false` — a missing row
is `none` as before (only accounts migrated without a known preset, see 4).

`decide()` does not change: the tier `coach` never deletes, restores, purges or approves,
whatever any level says; `admin_only` resources are never in the matrix.

### 2.3 Built-in defaults per role

Built from today's presets: `head_coach` = preset «Старший тренер», `coach` = preset
«Тренер», `assistant` = preset «Помічник тренера». A resource of a module the table does
not know (a new module) gets the role's default level.

| Resource | head_coach | coach | assistant |
|---|---|---|---|
| default for others | write | read | none |
| `athlete.core` | write | propose | read |
| `athlete.contacts` | write | read | read |
| `athlete.weight` | write | write | write |
| `athlete.notes` | write | write | none |
| `athlete.documents` | write | read | none |
| `athlete.identity` | write | none | none |
| `athlete.share` | write | none | none |
| `athlete.restriction` | write | write | read |
| `athlete.regalia` | write | propose | read |
| `athlete.results` | write | write | read |
| `attendance` | write | write | write |
| `team` | write | write | read |
| `helper` | write | write | none |
| `staff.appoint` | write | write | none |
| `tournament` | write | read | read |
| `coach` | write | read | read |
| `membership.payment` | write | none | none |
| `mail` | write | none | none |
| `cloud` | read | none | none |
| `exchange` | read | none | none |

Everything else (`report`, `athlete.federation`, `athlete.insurance`, `membership`,
`medical`, `profile`, `notification`, `telegram`, `training.group`, `training.plan`,
`shop.*`, `athlete.account`, `message`, `lesson`): head_coach `write`, coach `read`,
assistant `none`.

`parent` and `athlete` have no matrix: `decide()` denies every permission string to the
tier `athlete`. The cabinet shows the linked athletes only (`PortalService.mine`:
`portal_link` of this user, live, a parent's link only until the child is 18). Which
cabinet pages are open is the module toggle of the tier `athlete` (shared by both roles
for now; a separate toggle per cabinet role is an open question, section 9).

### 2.4 How the administrator edits rights

`/admin/permissions` («Права»):

- **«Права ролей»** — a matrix with three columns (Головний тренер, Тренер, Помічник
  тренера). Each cell is the club's level for the role; a cell the club changed is marked
  («змінено»), with «Як типово» to go back to the built-in default. A change applies at
  once to everybody of the role who has no own level for that row.
- **«Права людей»** — today's matrix, one column per head coach / coach / assistant,
  showing the *effective* level. A cell with the person's own level is marked; the
  select has «Як у ролі» (drops the override). «Повернути права ролі» on a person drops all
  their overrides and switches `inherit_defaults` on.
- The presets block («Готові набори прав») goes away: the roles replace it.

Changing a person's staff role (users list, person's page) drops the person's own levels
and switches `inherit_defaults` on, so a demotion never keeps a wider level by accident
(see open question 3). Every change is audited: `role_grant` and `permission_grant`
through the audit hook (value before / after), `user_club` (role) likewise, and one entry
`permission_reset` naming the person when the overrides are dropped.

### 2.5 Invitations and new accounts

- The admin invitation dialog and «Новий користувач» offer `admin`, `head_coach`,
  `coach`, `assistant` (`admin` only to the super-administrator: only they create,
  invite, promote, demote, deactivate, delete or restore an administrator; anyone else
  gets 403 `admin.users.error.superadmin_only`). The «Набір прав» select is removed. `invitation.role` stores the
  club role (`String(16)` fits).
- A pending invitation from before the change (`role = coach`, `preset` set) is accepted
  as: `head` → `head_coach`, `assistant` → `assistant`, `coach` → `coach`; `viewer` /
  `none` → `coach` with the preset written as the person's own levels (as today). The
  `preset` column stays for these and is no longer written.
- Cabinet invitations stay `role = athlete` + the `relation` option; on acceptance the
  membership gets `club_role` `parent` or `athlete` from the link (2.6).

### 2.6 Parent or athlete: kept in step with the links

A cabinet account's role is not chosen in the users list (as today: "it is given and
taken away where the athlete is"). It follows its live links: **`athlete`** when it has a
live `self` link or no live link at all; **`parent`** when all its live links are
`parent`. `PortalService` recomputes it when a link is created (invitation accepted,
«Додати доступ» of an existing account) or ended. A parent's link that stops counting at
the child's 18th birthday does not rewrite anything (computed, as today).

## 3. What stays invariant

- No tier-`coach` person (head coach, coach, assistant) can delete, restore, purge or
  approve, whatever the role default or the override says (`decide()`); tests pin it.
- Every role and permission change is audited (hook on `user_club`, `permission_grant`,
  `role_grant`; explicit entry for resets).
- Tenant scoping: `role_grant` has `club_id`; every read and write filters by the
  actor's club; the services refuse non-admins.
- The super-administrator is never shown (no label, not in role selects).
- The cabinet never reads by permission; ownership (`portal_link`) only.

## 4. Migration of existing data (`core_0012_roles`)

Upgrade:

1. `user_club`: add `club_role` (`String(16)`, filled with `role`) and
   `inherit_defaults` (bool); add the CHECK constraint.
2. Staff with tier `coach`: the last preset known for the person in the club — the
   latest of the audit entry `permission_preset` (summary) and the accepted invitation's
   `preset` — decides: `head` → `head_coach`, `assistant` → `assistant`, `coach` →
   `coach`; these get `inherit_defaults = true` and their `permission_grant` rows equal to
   the role's built-in default are deleted (they would only shadow future role changes).
   Rows that differ stay as the person's own levels. No preset known, or `viewer` /
   `none`: `coach` with `inherit_defaults = false` — their rights stay exactly what they
   are (a missing row is still `none`).
3. Tier `athlete`: `parent` when the account's live `portal_link` rows (if the portal
   table exists) are all `parent`; else `athlete`.
4. Create `role_grant` (empty: every club starts from the built-in defaults).
5. Pending coach invitations (not accepted, not revoked) with no preset get
   `preset = none`, so they are still accepted with no rights rather than the full coach
   defaults; the downgrade leaves every preset it did not write as it is.

Downgrade: the deleted `permission_grant` rows are written back from the snapshot of the
built-in defaults kept in the migration (resource keys of the table in 2.3), for the
people with `inherit_defaults = true` and their club role's `role_grant` rows applied;
then `role_grant` and the two columns are dropped. Fail-safe: a resource the snapshot
does not name falls back to `none` (the old meaning of a missing row), so a downgrade may
narrow a right, never widen one.

Effective rights before and after the upgrade are the same for every person, except a
resource that had no row because its module was switched off when the preset was applied:
it now gets the role's default (what the preset would have given).

## 5. API (`/api/v1`)

- `GET /admin/users`, `GET /admin/users/{id}`: `role` is the club role (six values);
  new read-only `tier` (`admin` / `coach` / `athlete`). `POST`/`PUT` accept `role` in
  `admin`, `head_coach`, `coach`, `assistant` (cabinet accounts: role not changeable,
  as today).
- `GET /admin/roles`: the staff roles with their effective default level per resource and
  whether the club changed it.
- `PUT /admin/roles/{role}/permissions` `{resource, level}`; `DELETE
  /admin/roles/{role}/permissions/{resource}` (back to built-in).
- `GET /admin/permissions`: per person `role`, `inherit_defaults`, effective levels,
  `own` (the overrides). `PUT /admin/permissions` unchanged (sets an override); new
  `DELETE /admin/permissions/{user_id}/{resource}`; `POST
  /admin/permissions/{user_id}/reset`.
- `GET /admin/permissions/presets`, `POST /admin/permissions/preset`: deprecated (kept one
  release, documented as such): the preset is written as the person's own levels.
- `PATCH /admin/users/{id}`: `role` equal to the person's current tier (what old clients
  send) keeps the role; the optional `club_role` sets the exact role. `is_superadmin` is
  returned to the super-administrator only, and the list leaves the super-administrator
  out for everyone else (as do the audit entries about their club membership).
- `POST /admin/invitations`: `role` takes the four staff roles; `preset` deprecated and
  accepted with the plain `coach` role only.
- `GET /auth/me`: adds `club_role`.

## 6. UI and locale

- Labels: `role.admin` «Адміністратор», `role.head_coach` «Головний тренер»,
  `role.coach` «Тренер», `role.assistant` «Помічник тренера», `role.parent` «Батьки»,
  `role.athlete` «Спортсмен» (was «Кабінет спортсмена»; «Спортсмен» also for an athlete who
  is a parent, decided 17.12.2026). The user menu, the users list and the person's page
  name the `club_role`; the super-administrator nothing.
- Module toggles keep the tier columns; their headers become «Тренери й помічники» and
  «Кабінети» so they do not read as one role.
- Help: `10-users.md` (roles, invitation without a preset), `20-permissions.md` («Права
  ролей», «Права людей», the reset), the cabinet chapter (parent and athlete roles).
- Glossary (`docs/manual.md`): the row "The first administrator" — the roles are decided
  now; add the six role names.

## 7. Q8 hooks

Built in Q8, see §10: administrators' rights are per person (`permission_grant` rows with
`admin.*` keys), not `role_grant` rows, and `decide()` keeps its "admin" branch for the
club's business data. "A coach may also hold administrator rights" is the per-membership
flag `user_club.admin_rights`; the CHECK constraint is unchanged.

## 8. Tests

Unit: built-in defaults per role and clamping; effective level order (override → club role
→ built-in); `inherit_defaults = false` keeps "missing = none"; tier/club-role validators
and the CHECK; `decide()` never lets the tier `coach` delete for any role and level.
API: role defaults edited and audited; override drop and reset audited; users created and
invited with each staff role; parent sees only the linked children; migration of a
legacy database (presets → roles, parent links → parent, downgrade fail-safe).

## 9. Owner's decisions (18.12.2026)

1. The parent role is labelled «Батьки або представник» (`role.parent`); the cabinet
   keeps its own labels.
2. One «Кабінети» switch for parents and athletes; no separate module toggles.
3. Changing a person's role drops their own levels (as built).
4. The head coach defaults stay as they are (documents, payments, identity documents,
   mail, «Поділитися»).
5. The coaches' rights matrix stays with the administrator.
6. A coach with the administrator's powers works as built (§10.3). New: a coach may
   appoint his own helpers (head coach → coach or assistant, coach → assistant) with
   rights no wider than his own; wider powers come only from the super-administrator.
   Built in `feat/coach-appoint`: §9.1.

### 9.1 A coach appoints his own helpers (decision Q2-6)

Module `myteam` (page «Моя команда», `/my-team`, API `/api/v1/my-team`), rules in core
(`app/core/rbac/appoint.py`, used by the invitations too).

- **Who appoints whom.** A head coach invites coaches and assistants, a coach assistants,
  an assistant nobody. Never a head coach, an administrator, or the administrator's
  powers (`user_club.admin_rights`); a staff role out of scope answers 403, a non-staff
  role 422. The page is for the coach tier only; an administrator (and a coach with the
  administrator's powers) uses the users page.
- **The switch.** Resource `staff.appoint` in the rights matrix: `read` shows the list,
  `write` invites, narrows and removes. Defaults: head coach write, coach write (his scope
  is assistants only), assistant none; the viewer preset none. The administrator turns it
  off per person or per role; without `read` the menu item and the page go away (403).
- **The same invitation.** `InvitationService.create(..., appointing=True)`: the same
  one-time link, expiry, acceptance page and audit (actor = the coach). No preset and no
  invitation options (member clubs stay the administrator's choice). The coach renews or
  revokes only his own invitations. An invitation stops working when its author loses
  `staff.appoint` or the role scope (checked again at acceptance).
- **Rights of the appointee.** The role's defaults of the club, clamped per resource to the
  appointer's effective level at acceptance (`apply_caps`: an own level where the cap is
  below the default, audited under the coach's name). Afterwards the coach may narrow per
  resource (`PUT /my-team/{id}/permissions`, the form on `/my-team/{id}`); the cap is
  `min(role default, coach's own level)`, a wider level is 403 (`myteam.error.too_wide`),
  a nonsense level 422. Back to the default, the coach's own row is removed. A level the
  administrator set (a row last changed by somebody else, or every level when the person's
  defaults are off after a preset) is a ceiling too: the coach lowers it (audited under
  his name, the row stays the administrator's), never removes or raises it.
- **A helper never has more than his coach.** When the administrator lowers the
  appointer (his own level, cleared level, reset, preset, role change, or a role's
  default), the appointees' levels above the appointer's new level come down to it, down
  the whole line (`rbac.appoint.clamp_appointees` / `clamp_club`); the new rows are the
  administrator's (audited under his name), so raising the coach again does not raise the
  helpers: only the administrator widens anybody (the matrix stays his, decision 5).
  Pending invitations the coach no longer may make (a head coach made a coach) are listed
  without renew/revoke (`can_manage: false` in the API).
- **Whom he manages.** `user_club.appointed_by` (migration `core_0014_appointed_by`,
  filled from accepted staff invitations; downgrade drops it). A coach manages only the
  people he appointed, still of a role in his scope and without the administrator's
  powers; someone appointed by another coach or by an administrator: 403; another club:
  404. The users list (page and `GET /admin/users`) shows who appointed whom
  (`appointed_by`, `appointed_by_name`); a super-administrator is not named to others.
- **Removal is soft.** `DELETE /my-team/{id}` (form «Вивести з клубу» with a confirm
  dialog): the account is switched off (`is_active = false`), its sessions and password
  resets end, the invitations it issued are revoked; audit `staff_removed` plus the
  field-level change of the user. An account in other clubs too is the administrator's
  (403 `myteam.error.other_clubs`). The administrator switches the account on again.
- **Owner's follow-up decisions** (after PR #164):
  1. Levels the clamp lowered stay lowered when the coach is raised again (as above).
  2. A coach does not pass his member clubs to new helpers; that stays the
     administrator's choice (as above).
  3. Removal ends only this club's membership; an account in other clubs is the
     administrator's (as above).
  4. An account an administrator creates directly (`UserAdminService.create`) records him
     as `appointed_by`, like an accepted administrator's invitation, so the appointer
     column is consistent. The super-administrator is recorded too but never named to
     other administrators (`_appointers`, the API omits the fields). A coach-tier person
     acting with the administrator's powers is recorded as nobody's appointer on that
     path (`rbac.appoint.records_appointer`, both the users page and an accepted
     invitation), so taking the powers away leaves his own «Моя команда» (the helpers he
     appointed as a coach) and its capping as they are. An administrator (role
     `admin`) brought down to the coach tier takes nobody along into «Моя команда»:
     `rbac.appoint.release_appointees` clears `appointed_by` of the people he appointed
     in that club (audit `appointees_released`) before any clamp, so their levels stay
     as they are.
  5. A coach has at most `rbac.appoint.MAX_ACTIVE_INVITES` (10) staff invitations waiting
     (not accepted, revoked or expired, to a role he still appoints) at once: the 11th,
     or renewing an expired one at
     the limit, is 422 `{"_": "invite.error.too_many_active"}` (the page shows the
     message). Renewing a waiting one does not count; administrators are not limited.
  6. When a coach-tier person is switched off, deleted or demoted by an administrator (or
     removed by his head coach), the people he appointed stay active as they are, and
     core publishes `AppointerLeft` (`rbac.appoint.appointer_left`) if there are any. The
     notifications module (`appointees_notice.py`, kind `appointer_left`, an
     administrators' kind) puts an in-app notice to every administrator of the club
     listing them, with a link to the users page. A super-administrator is never listed
     to (nor is his leaving told to) another administrator. An account switched off or
     deleted is so in all its clubs: each club where he is of the coach tier is told of
     its own helpers (`appointer_gone`); an account already switched off is not told of
     again.
- **Tests:** `tests/api/test_coach_appoint.py`, `tests/api/test_myteam_followups.py`.

## 10. Administrators and the super-administrator (Q8)

Owner's decision Q8: the owner is the only super-administrator and has every right. Only
he makes administrators, assigns them to clubs and gives them their rights; an
administrator's default rights are much narrower. He can give the administrator's powers
to a coach or an assistant too.

### 10.1 Scope: the clubs of the administrator

An administrator acts only in the clubs where he has a `user_club` row; the session is
bound to one of them and every tenant query filters by its club. There is no "all clubs"
shortcut, and nobody but the super-administrator moves a session to another club, so
nothing reaches another club's data. The sign-in binds the session to the first
membership (no club choice there).

The super-administrator, too, works in the club of his session, one club at a time, but
he may move his session to any club of the installation with the club switcher
(`app/core/auth/club_switch.py`, owner's decision Q8-5):

- In every club he acts as an administrator by his flag (`users.is_superadmin`, resolved
  in `AuthService.resolve`), whatever row he has there: a coach, athlete or parent row
  never confines him. In a club where he has no `user_club` row none is
  written; the session simply points at the club, and losing the flag ends such a
  session. He is therefore not listed among that club's users.
- The web form `POST /account/club` (CSRF) and the API `GET`/`POST /api/v1/account/club`
  rebind `user_session.club_id` and send him to the home page, never to a record of the
  club left. Anybody else is refused with 403 (no audit entry for a refusal), an unknown
  club gives 404.
- Each switch is one audit entry `club_switch` on the entity `club` (the club entered,
  `club_id` of the entry), with the clubs left and entered in `changes`.
- What a session carries from the club left goes away: the cookies carrying a token of
  that club over a redirect (`CLUB_SCOPED_COOKIES`: invitation link, exchange resume,
  attendance device link) are deleted; personal preferences, tours and hints are
  `user_pref` rows keyed by user and club; the rest (theme, open menu groups, pinned
  entries, filtered by what the new club offers) is not about a club's data.
- The menu sits in the top bar next to the club's mark, labelled neutrally «Клуб» (his
  role is never named), lists the clubs with their marks and checks the current one. It
  is not drawn for anybody else, nor for an installation with one club.

### 10.2 Rights in the admin area

The business data of the club (athletes, coaches of the club, attendance, payments,
reports, export) stays open to an administrator as before (`decide()`: admin allows). The
admin area (`/admin/*`, `/api/v1/admin/*`, invitations, staff two-step reset, the logo)
opens section by section. A router-level dependency (`require_admin_area`) maps the path
to a right (`app/core/rbac/admin_rights.py::route_right`): reading needs "read", any other
method "write". An unmapped path under this check is super-administrator only; a test
walks every admin route, so a new page has to name its right (or be super-administrator
only). Deleting an athlete for good from the profile needs `admin.purge` as well. The
tabs, the modules' tabs too, show only what opens.

Settings pages of modules that reach outside the club's own data need `admin.options`:
the club's cloud storage (`/admin/cloud`, `/api/v1/cloud/{settings,connect,disconnect,
areas,retry}`, restoring a file from the cloud), the Telegram bot (`/admin/telegram`,
`/api/v1/telegram/status`), club mail (`/admin/club-mail`,
`/api/v1/notifications/club-mail`), where notifications are delivered
(`/admin/notifications`, `/api/v1/notifications/{destinations,deliveries,status}`) the
attendance scanners (`/admin/attendance-devices`, `/api/v1/attendance/devices`) and the
data exchange page (`/admin/exchange`, `/api/v1/exchange/imports`: installation id and
import history). The core
mounts every module router with `require_module_area`, which checks these prefixes
(`module_area_right`) for administrators and lets everything else through to the route's
own check. The storage monitor (`/admin/storage`, `/api/v1/storage`) is the
super-administrator's alone (`MODULE_SUPERADMIN_AREAS`, `module_superadmin_only`): the
disk and the backups belong to the whole installation; its banner, home widget and daily
notice go to him only. Reference data (disciplines, age groups, ranks,
weight categories, federations, member clubs, membership plans, coaches) is the club's
business data and stays open.

A person's level of a right: super-administrator, "write"; else their own
`permission_grant` row (resource `admin.*`); else the built-in default below. The coaches'
rights code (matrix, role defaults, resets) ignores `admin.*` rows.

**Defaults for administrators (accepted by the owner, 18.12.2026).**

| Right | What it covers | Default | Levels |
|---|---|---|---|
| `admin.users` | Staff accounts of the club, invitations, resetting staff two-step sign-in. Never an administrator's account. | write | none / read / write |
| `admin.permissions` | The coaches' rights: role defaults and people's own levels. | read | none / read / write |
| `admin.interface` | Pages and blocks hidden from coaches. | none | none / read / write |
| `admin.modules` | Sections of the program switched on or off for the club. | none | none / read / write |
| `admin.options` | The club's settings, including the logo; the cloud storage, Telegram bot, club mail, notification destinations, attendance scanners and the data exchange page. | none | none / read / write |
| `admin.trash` | Deleted records: see and restore. | write | none / read / write |
| `admin.purge` | Delete records for good, one or all. | none | none / write |
| `admin.payment_details` | Where the parents send the money (`/admin/payment-details`, its API); without it an administrator does not give `membership.details` to a coach either. Owner's decision, 23.12.2026. | none | none / write |

The change log page («Журнал змін», `/admin/audit`, its API and CSV export) was the right
`admin.audit` (read) until S2.SD; since then it is the super-administrator's alone
(settings specification 4.5, 2.8) and the right is gone. Old `admin.audit` rows are inert.

Super-administrator only, never a right: backups and their downloads, where the files
are kept, the storage monitor, the administrators' rights page, making, promoting, demoting, deactivating,
deleting or restoring an administrator, and changing an administrator's password, e-mail
or sessions (Q8 adds the last three; before, any administrator could). These either reach
every club of the installation or would let one administrator take over another. So is
the change log (S2.SD).

### 10.3 A coach with the administrator's powers

`user_club.admin_rights` on a coach-tier membership (head coach, coach, assistant) makes
the person's tier `admin` in that club only (`UserClub.tier`); the shown role stays
theirs. They get the administrators' defaults and their own `admin.*` levels like any
administrator. Only the super-administrator sets the flag (the user page, or
`PUT /api/v1/admin/admin-rights/people/{user_id}`); setting or clearing it ends the
person's sessions, and clearing it removes their `admin.*` rows and cancels the staff
invitations they issued and nobody used yet (their athlete invitations stay). While they
hold the flag, their staff invitations are honoured like an administrator's. Demoting an
administrator to a non-administrator role removes their `admin.*` rows too, one audit
entry each, so powers given later start from the defaults; so does any change of a
powered coach's role out of the coach tier (`app/core/models.py`,
`_drop_lost_admin_levels`, next to `_reconcile_role` that clears the flag). Their coach levels are
kept and apply again once the flag is cleared. For every other administrator they count
as an administrator: only the super-administrator changes their role, activity,
password, e-mail, sessions or deletes them.

Nobody but the super-administrator changes their own coach levels or those of a coach
with the powers (the matrix, presets, clearing, resetting a person); and such a coach does
not change the defaults of the role he holds (`rbac.defaults.guard_person`,
`guard_role`; 403 on the page and the API). Fixed after the Q8 review: a powered coach
with `admin.permissions` could raise his own levels, which outlived his powers.

### 10.4 API and UI

`GET /api/v1/admin/admin-rights` (rights with defaults, people with levels and own keys),
`PUT /api/v1/admin/admin-rights` `{user_id, right, level}`,
`DELETE /api/v1/admin/admin-rights/{user_id}/{right}` (back to the default),
`PUT /api/v1/admin/admin-rights/people/{user_id}` `{enabled}`. Page
`/admin/admin-rights` (tab "Administrators' rights", super-administrator only). A right
denied gives 403 with `message` `admin.rights.error.denied`. Every change is a
`permission_grant` or `user_club` row and so is audited.

### 10.5 Migration (`core_0013_admin_rights`)

Adds `user_club.admin_rights` (false). Existing administrators lose nothing: each gets,
as their own level, the widest level of every right whose new default is narrower
(`admin.permissions`, `interface`, `modules`, `options`, `purge`: write). `users`,
`trash` and `audit` already default to their widest level, so they get no row.
Only administrators made after the upgrade start from the narrow defaults. The downgrade
removes the `admin.*` rows and the column.

### 10.6 Owner's decisions (18.12.2026)

1. The defaults in the table above are accepted, with `admin.audit` read.
2. Existing administrators keep their full rights (the migration, §10.5).
3. Scoping an administrator to member clubs (gyms) inside one tenant club: backlog.
4. The storage monitor (`/admin/storage`, `/api/v1/storage`) is super-administrator
   only; the data exchange page (`/admin/exchange`) is governed by `admin.options`.
   Built in this branch.
5. A club switcher for the super-administrator: built (branch `feat/club-switch`, §10.1).
6. A coach with the administrator's powers is not counted as an administrator in the
   "last active administrator" check: kept.
7. Defaults per person only; no per-club defaults editor.
8. The follow-ups 1–4 of §10.7 are fixed in a follow-up pull request.
9. Hiding `is_superadmin` in audit details (§10.7 item 8): delegated task E3.

### 10.7 Follow-up (from the Q8 review)

1. Done (follow-up branch): restoring a deleted record from a module's own page (a
   `.../restore` route outside `/admin/trash`, web and API) needs `admin.trash` "write"
   like the trash page (`module_restore_right`, checked in `require_module_area`; 403
   otherwise), and the restore buttons are hidden without it (`may_restore()`; on the
   trash page too, at "read"). Not a
   record: restoring a cloud file stays under `admin.options`; restoring a user account
   stays under `admin.users`.
2. Done (follow-up branch): an athlete's change history on the profile and the home
   page's "recent changes" widget need `admin.audit`; without it the block and the
   widget are not shown (the widget is not offered in the customisation either).
   Coaches never saw them, as before. Superseded by S2.SD: the right is gone; the history
   and the widget are every administrator's, their link to the full log only the
   super-administrator's (`can_open_audit`).
3. Done (follow-up branch): other administrators do not see the super-administrator at
   all: not on the users page, its API list, the search or the two-step sign-in list;
   his page answers 404, and so does resetting his two-step sign-in. He still sees himself.
   Nor in the modules (`visible_users`): the home page's team count, the people pickers
   of Telegram, helpers' sharing, team staff, coaches and notification recipients, and
   staff birthdays; saving such a form keeps him where he was (`kept_hidden`). The
   last-administrator check still counts him: only the super-administrator removes
   administrators, so it never answers anyone else.
4. Done (follow-up branch): with "read" the admin pages under the rights (users,
   permissions, interface, modules, options, two-step sign-in, and the module settings
   under `admin.options`: notifications, club mail, cloud, Telegram) render no forms;
   the values are shown as text with a "read only" notice (`admin_can()` in templates).
   Coaches' pages already hide forms below "write". Left to the module's owner: the
   attendance pages (the devices page under "read", the session's restore button, whose
   route is already refused).
5. Resolved in this branch: `/api/v1/storage` showed backup sizes, which are
   installation-wide, to any administrator; it is super-administrator only now.
6. The last-active-administrator check counts `role == "admin"` only and ignores coaches
   with the administrator's powers (kept, §10.6 item 6).
7. The grants `core_0013` inserts for existing administrators are not in the audit log
   (a migration has no audit context).
8. Audit details of a `user_club` change expose `is_superadmin`; the audit team owns
   `app/core/audit/**` and should filter it in `visible_changes` (task E3).