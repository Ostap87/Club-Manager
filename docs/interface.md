# Interface settings: what coaches see

The administrator decides which parts of the interface coaches see. The settings are on
two admin tabs: **Administration → Інтерфейс** and **Administration → Вікові групи**.
Disciplines are switched on and off in **Administration → Дисципліни**.

Administrators always see everything. The settings apply to every other user of the
club.

## Administration → Інтерфейс

The page lists every part that can be hidden, grouped by module:

- **Menu entries:** every section of the side menu, except "Головна" and the user's own
  profile ("Мій профіль").
- **Dashboard widgets.** Hiding a section also hides that module's widgets.
- **Parts of sections:**
  - **Спортсмени:**
    - the member-club tabs;
    - the filter panel as a whole, or any of its filters: disciplines, attire, age group,
      minors, status, weight, missing consent.
  - **Абонементи:**
    - the tabs "Закінчуються", "Прострочені", "Боржники" and "Усі" ("Активні" always
      stays);
    - the member-club filter and the plan filter.

The selector "Налаштування для" has two modes:

- **Усі тренери (типово):** the club default. A switch per element.
- **One coach:** an exception for that coach. Each element offers:
  - "Як типово": follows the club default;
  - "Показати" or "Приховати": overrides the default for this coach only.

  "Скинути винятки цього тренера" removes all of that coach's exceptions.

This matches the way the club works: the administrator sets the default view for
coaches. If a coach needs more, the administrator turns it on for that coach.

### Hidden means unavailable, not only invisible

- **A hidden menu entry** answers 404 on its pages and on its API (`/api/v1/<section>`),
  including direct links and CSV export.
- **A section with all its menu entries hidden** is switched off for that coach as a
  whole: every route of the module wherever it lives (for example insurance records
  under `/athletes/{id}/insurance`), its dashboard widgets, its part of the athlete
  profile and printable sheet, and its icon in the top bar.
- Athlete photos stay reachable when "Спортсмени" is hidden, because attendance,
  memberships and teams show them. Links to an athlete's page from those sections
  answer 404 for that coach.
- **A hidden filter** disappears from the page and is ignored when its parameter is
  passed by hand: in the list, the CSV export and `GET /api/v1/athletes`.
- **A hidden list tab** falls back to "Активні", in the web page and in
  `GET /api/v1/membership`.

The report builder ("Звіти") has its own menu entry. Hide that entry to take the report
builder away.

`GET /api/v1/auth/me` returns `hidden_ui`: the keys hidden for the signed-in user.

### API

- `GET /api/v1/admin/interface?user=<id>` returns:
  - the elements, grouped by module;
  - for each element: the club default, the coach's exception and the effective state.

  Without `user`, it returns the club default.
- `PUT /api/v1/admin/interface` takes `{"element": "nav:/athletes", "user_id": "*", "visible": false}`:
  - `user_id` `"*"` is the club default;
  - for a coach, `visible: null` removes the exception.

Both are for administrators only. Changes are recorded in the audit log (table
`ui_setting`).

## Age groups

**Administration → Вікові групи** lists the club's age groups. Each club starts with four
built-in groups (they are saved for the club when an administrator first opens this page;
until then the built-in ones are used as they are):

- діти: 0–11;
- юніори: 12–17;
- дорослі: 18–29;
- ветерани: 30+.

The administrator can:

- rename a built-in group (an empty name keeps the standard one);
- change a group's age limits;
- switch a group off;
- add new groups.

Age is counted on today's date. When groups overlap, an athlete's badge shows the first
group in sort order, and each filter value matches its own age range.

The groups are used by:

- the athletes filter and the age badge on the profile;
- the report builder (filter and column);
- the athlete picker of competition teams.

A switched-off group disappears from all of these. The "age category" fields of
tournament registrations, results and weight categories stay free text.

## Disciplines

A discipline switched off in **Administration → Дисципліни** disappears for coaches
everywhere:

- filters and athlete cards;
- forms and the report builder;
- `GET /api/v1/disciplines`;
- the `disciplines` field of `GET /api/v1/athletes/{id}`;
- coach cards and data exchange packages;
- filtering by it matches nobody.

Athlete links and history are kept, also when the athlete is edited meanwhile, so
switching it on again restores everything.
Administrators still see switched-off disciplines in the admin tab and the API, so they
can switch them back on.

## For module authors

Add hideable parts to `ModuleSpec.ui_elements`:

```python
UiElement("ui:mymodule.filter.x", "mymodule.filter.x", parent="ui:mymodule.filters")
```

Then enforce the element in the module:

- check `"ui:mymodule.filter.x" not in ui_hidden` in templates;
- check `app.core.ui.hidden_ui(db, actor)` in routes and queries.

Menu entries become elements automatically, unless they set `NavItem(..., hideable=False)`.
So do widgets that set a `label_key`. An element with `paths` is refused with 404 on
those path prefixes. A menu entry whose routes do not all live under its `href` lists
the other prefixes in `NavItem(paths=...)`; `NavItem(allow=...)` takes regular
expressions of paths that stay reachable. Use `app.core.ui.module_hidden(db, actor,
module)` when showing another module's contribution on your page.
