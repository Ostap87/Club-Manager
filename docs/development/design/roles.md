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

## 7. Q8 hooks (not in this task)

- `ClubRole.ADMIN` already maps to a tier and can get rows in `role_grant` later; `decide()`
  gets its "admin" branch replaced by levels when the admin's defaults are narrowed.
- "A coach may also hold administrator rights": a per-person flag or the tier `admin` with a
  coach's `club_role` label; decided with Q8, the CHECK constraint is the one place to
  relax.
- Admin scoping to clubs stays `user_club` per club; nothing here assumes one club.

## 8. Tests

Unit: built-in defaults per role and clamping; effective level order (override → club role
→ built-in); `inherit_defaults = false` keeps "missing = none"; tier/club-role validators
and the CHECK; `decide()` never lets the tier `coach` delete for any role and level.
API: role defaults edited and audited; override drop and reset audited; users created and
invited with each staff role; parent sees only the linked children; migration of a
legacy database (presets → roles, parent links → parent, downgrade fail-safe).

## 9. Open questions for the owner

1. «Батьки» or «Батьки спортсмена» (today's cabinet label) or «Батьки або представник»
   (requirements 4.1) for the parent role?
2. Should parents and athletes get separate module toggles (e.g. a page open to parents
   but not to athletes), or is one «Кабінети» switch enough?
3. When an administrator changes a person's role (e.g. coach → assistant), drop the
   person's own levels (proposed, safer) or keep them?
4. Head coach default includes documents, payments, identity documents, mail and
   «Поділитися» (as the old preset «Старший тренер»): keep, or start narrower?
5. Requirement 4.1 says the head coach manages coaches: should a head coach see and
   change the assistants' and coaches' rights, or does that stay with the administrator?
