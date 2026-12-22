# Contacts (`app.modules.helpers`)

"Контакти" (internal name `helpers`, routes `/helpers`) is every coach's and admin's
**private** list of useful people:

- people who help the club: they organise competitions, drive athletes, buy or order
  things, take photos, find sponsors (some are athletes of the club as well);
- people who have nothing to do with the club but are the ones to call: the IT
  administrator or the head of security of a hall where a competition takes place, a
  medic, a venue manager.

An entry can name the **organization** (a venue or company), the **position** (what the
person is responsible for) and the **place** (address or room). The list groups entries
by organization, and the search looks in the name, organization, position and place.
The module was called "Помічники" before; the data and the URLs are the same.

## Privacy model

The owner's requirement: a helper list belongs to the person who created it; only they
decide who else may see it, and nobody else sees it.

As implemented:

- Every `helper` row has `club_id` and `owner_user_id` (the user who created the list
  entry, or whose list a write-grantee added it to). Each user has exactly one list per
  club.
- A list is visible only to its owner. Other coaches, other admins and the super-admin
  do **not** see it — not in the UI, not in the API, not in CSV, not as the athlete
  badge — unless the owner shared it with them. Admin rights do not bypass this.
- The owner shares the whole list with specific users of the same club (active admins
  and coaches) at `/helpers/access` (`helper_share` rows):
  - `read`: see the list and every entry (including archived ones);
  - `write`: also add entries to the owner's list, edit, archive and restore them.
- The owner can change the level or revoke at any time (revoking soft-deletes the share;
  sharing again revives the same row). Grantees cannot reshare: share endpoints only
  ever operate on the actor's own list, and a share is looked up by owner = actor.
- Every query filters by `club_id` **and** `owner_user_id IN (actor, owners who shared
  with the actor)` (`HelperService.query()`). Every by-id route loads through
  `HelperService.get()`, so an entry you may not see answers **404** (no existence
  leak); a write attempt by a read-grantee answers **403**.
- Grantees see shared lists in a separate section "Списки, якими поділилися зі мною",
  grouped by owner (`GET /api/v1/helpers/shared-with-me`).

### Module gate (RBAC)

The module declares the permission resource `helper` (levels `read` / `write`, no
`propose`). A user whose level is `none` does not get the nav item and every page and
API route answers 403 (404 when the module is disabled for the club). Any level >=
`read` lets the user keep their own list and see lists shared with them; a grantee also
needs `helper >= read` to use a share. The level is a module gate only: what you can do
inside a list depends on ownership and the share level, not on `read` vs `write`.

Admins always have the module (admin level is `write` for every resource). The RBAC
core has no per-resource defaults for coaches, so **coaches start at `none`**; an admin
grants `helper: read` or `write` in Settings -> Користувачі й права -> Права тренерів. The demo seed grants
the demo coaches `write`.

### Archive instead of delete

Entries are never hard-deleted from the UI or API. The owner and write-grantees can
archive (soft delete) and restore entries in that list; the general "only admins
delete" rule of the app is therefore respected (it is about hard deletes / purges). The
list has an "Архів" toggle.

## Data

`helper`: first name (required), last name, organization, position, place, phone
(normalised to E.164 with the club's default region), Telegram username (`^@?[A-Za-z0-9_]{5,32}$`, stored without `@`),
e-mail (validated), `areas` (JSON list of stable codes: `competitions`, `transport`,
`purchases`, `orders`, `media`, `finance`, `venue`, `it`, `security`, `medical`, `other`; labels come from i18n
`helpers.area.<code>`), notes, `is_active`, optional `athlete_id` (same club; only
athletes the actor can read can be linked; `SET NULL` when the athlete is purged).

`helper_share`: `owner_user_id`, `grantee_user_id`, `level`, unique per
`(club_id, owner_user_id, grantee_user_id)`.

Migrations live in `app/modules/helpers/migrations` with the branch label `helpers`
(`helpers_0001` depends on `athletes_0001`).

## Audit

All create / update / archive / restore of entries and create / update / revoke of
shares are audited (`entity.helper`, `entity.helper_share`). Contact fields and notes
(`phone`, `telegram`, `email`, `notes`) are excluded from the automatic audit diff;
when they change, an explicit `update` entry records only the field names with `***`
values, so the audit log (visible to admins) never holds a helper's contacts. CSV
exports are audited as `export` (`helpers.csv rows=N`).

## UI

- `/helpers`: my list (cards with `tel:`, `https://t.me/<username>` and `mailto:` links,
  area chips), search, filter by area, archive toggle, "Додати контакт",
  "Доступ", "Експорт CSV"; below — lists shared with me.
- `/helpers/new` (`?owner=<user id>` adds to a list shared with you at `write`),
  `/helpers/{id}`, `/helpers/{id}/edit`.
- `/helpers/access`: grant (user + level), change level, revoke.
- `/helpers/export.csv`: your own active entries, UTF-8 with BOM, `;`, CRLF, cells passed
  through `csv_safe` (formula injection).
- Athlete profile: a "У контактах" chip under the name (`athlete.header_badges` extension
  point) shown only when the viewer can see a helper entry linked to that athlete. The
  `athlete.profile_section` point was not used because it always renders a section
  card; the athletes module is not modified.

## API

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/v1/helpers` | own list; `owner_user_id` for a shared list; `q`, `area`, `archived` |
| POST | `/api/v1/helpers` | 201; `owner_user_id` to add to a list shared with you at `write` |
| GET | `/api/v1/helpers/{id}` | 404 when not visible |
| GET | `/api/v1/helpers/{id}/contact.vcf` / `contact.svg` | the entry for a phone: vCard / QR code ([contact-links.md](contact-links.md)) |
| PATCH | `/api/v1/helpers/{id}` | partial; 403 for read-grantees |
| POST | `/api/v1/helpers/{id}/archive` / `restore` | soft delete / restore |
| GET | `/api/v1/helpers/shared-with-me` | lists shared with you, grouped by owner |
| GET | `/api/v1/helpers/shares` | your shares |
| POST | `/api/v1/helpers/shares` | `{grantee_user_id, level}`; creates or updates |
| DELETE | `/api/v1/helpers/shares/{id}` | revoke (204) |

Validation errors answer 422 with `{"errors": {field: i18n key}}`.

## Demo data

`seed-demo` adds five helpers to the admin's list (one linked to an athlete), shares the
list with `demo.coach1` at `read` and grants the demo coaches `helper: write`.
