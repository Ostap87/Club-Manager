# Competition teams

Module `teams` (`app/modules/teams/`): who goes to a tournament, who accompanies them and
how they travel. Menu item "Команди на змагання" (`/teams`), permission resource `team`.

## What a team holds

| Part | Model | Notes |
|---|---|---|
| Team | `Team` | name, optional tournament, discipline ("sport"), owning member club, dates, destination, status (draft / confirmed / travelling / finished / cancelled), notes |
| Roster | `TeamMember` | athlete, role (main roster / reserve), status (invited / confirmed / declined / withdrawn), discipline, weight class, age category, travels, needs accommodation, notes. One live row per athlete and team. |
| Staff | `TeamStaff` | a user of the installation or a free-text name (parent, driver), role (head coach, coach, second, escort, medic, driver, other), travels, phone, notes |
| Logistics | `TeamLeg`, `TeamLegPerson` | ordered timeline: departure, transfer, accommodation, weigh-in, competition, return, other; time from / to (the club's wall clock, kept as it was typed), place, transport, details, map link (`http`/`https` only). A leg without people applies to everyone travelling. |

Picking a tournament fills the empty name, dates and destination. Adding an athlete who
is registered for that tournament copies discipline, weight class and age category
from the registration.

## Pages

- `/teams`: cards with roster / confirmed / staff counts and the next leg; filters by
  status, upcoming / past, member club, discipline and name.
- `/teams/new`, `/teams/{id}/edit`: the form (`?tournament=<id>` prefills from a
  tournament).
- `/teams/{id}`: sections Склад (athlete picker with search, member club, discipline,
  weight and age group filters, multi-select, "add as reserve"; inline status, role,
  weight class, age category and travel flags), Тренери та супровід, Логістика (add,
  edit, move up / down) and Документи (CSV with section choice, print, copy the roster
  as text for messengers).
- `/teams/{id}/print`: A4 list (club, team, tournament, dates, destination, roster,
  staff with phones, travel plan, "Тренер ____" signature). It is always light and has a
  print button; it never prints by itself.
- Dashboard widget "Найближчі виїзди" (next 3 trips, departure time, confirmed / total)
  and a "Команди" section on the athlete profile.

## Permissions

Resource `team`, levels none / read / propose / write, exportable.

| Action | Coach needs | Admin |
|---|---|---|
| See teams | `team.read` and the team's member club among the coach's clubs | all |
| Create a team | `team.write` (a team for one of the coach's member clubs) | yes |
| Edit team fields, edit a roster row | `team.write`; with `team.propose` the change goes to approval | yes |
| Add athletes, staff, legs; reorder legs | `team.write` and read access to every athlete added | yes |
| Download CSV | `team.write` (export) | yes |
| Print | `team.read` | yes |
| Delete / restore team, roster row, staff, leg | never | yes (soft delete) |

**Why creating a team cannot be proposed.** A team is a container that is filled step by
step (roster, staff, legs). A single change request can carry one record, not a whole
trip, and an approved empty team would still need write access to be filled. So
`propose` covers updates of a team and of a roster row (change handlers `team` and
`team_member`); creating a team needs `write`.

**Which athletes a viewer sees.** The roster follows the athletes module rules:

- athletes visible to the viewer (admin: all; coach: own member clubs, with
  `athlete.core` read) are shown with the columns the viewer may read (phone only with
  `athlete.contacts`, belt only when regalia is on and readable);
- athletes shared with the viewer's club through "Sharing between clubs" are shown with
  the shared fields only;
- everyone else is hidden and counted: "1 спортсмен прихований" on the page, in the CSV
  and on the print sheet. The same rows feed all three (`output.build`).

## CSV

`GET /teams/{id}/export.csv` and `GET /api/v1/teams/{id}/export.csv`, query
`sections=roster&sections=staff&sections=logistics` (default: all three).

- One file with a block per section (title row, header row, rows, empty row) instead of
  a zip: it opens with a double click in Excel and LibreOffice, nothing to unpack.
- UTF-8 with BOM, `;` delimiter, CRLF line ends, headers from the i18n catalog, every
  cell passed through `csv_safe` (formula injection).
- Roster columns: №, last name, first name, birth date, age (on the first day of the
  trip), member club, belt, discipline, weight class, age category, role, status,
  travels, accommodation, phone. Columns nobody on the roster may be shown are left out.
- File name `team-<slug>-<yyyymmdd>.csv` (the slug is the transliterated team name).
- Every download and every print is written to the audit log (`export` / `print`) with
  the sections, columns and counts only, never names or other personal values.

## API

All under `/api/v1` and in the OpenAPI document (tag `teams`):

```
GET    /teams                                 list (status, when=upcoming|past, club, discipline)
POST   /teams                                 create (201)
GET    /teams/{id}                            team + visible roster, hidden count, staff, legs
PATCH  /teams/{id}                            update (200, or 202 with change_id under propose)
DELETE /teams/{id}                            admin, soft delete (204)
POST   /teams/{id}/restore                    admin
POST   /teams/{id}/members                    {"athlete_ids": [...], "role": "athlete|reserve"}
PATCH  /teams/{id}/members/{member_id}        update a roster row (200 or 202)
DELETE /teams/{id}/members/{member_id}        admin
POST   /teams/{id}/staff                      add a person
PATCH  /teams/{id}/staff/{staff_id}           change a person (only the fields sent)
DELETE /teams/{id}/staff/{staff_id}           admin
POST   /teams/{id}/legs                       add a leg (member_ids / staff_ids optional)
PATCH  /teams/{id}/legs/{leg_id}              change a leg (only the fields sent; people
                                              lists are replaced only when sent)
DELETE /teams/{id}/legs/{leg_id}              admin
GET    /teams/{id}/export.csv                 the CSV described above
```

## Events and extension points

- Domain events (ids only): `TeamCreated`, `TeamUpdated`, `TeamMemberAdded`
  (`app/modules/teams/events.py`).
- Uses: `athlete.profile_section` (section "Команди"), `change.handler` (team and
  roster row proposals), dashboard widget `upcoming_trips`.
- The tournament page shows the teams going to it and a "Створити команду" button through
  the competitions extension point `tournament.section`; a coach sees only teams of their
  member clubs.
- Reminder kind `team_departure` (notifications module): N days before a team's start
  date, skipping cancelled and finished teams. Coaches receive it only for teams of
  their member clubs; teams without a member club go to administrators only.

## Demo data

`python -m app.cli seed-demo` adds two teams: an upcoming one for the next demo
tournament (7–8 athletes including one reserve, 2 staff, 4 legs) and a finished one.

## Turning it off

Like any module: admin → Modules. With the module off, `/teams`, the API, the menu item,
the dashboard widget and the profile section disappear; data stays in the database.
