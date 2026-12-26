# Interface settings: what coaches see

The administrator decides which parts of the interface coaches see. The settings are on
two settings pages: **Settings → Система → Що бачать тренери** and
**Settings → Довідники → Вікові групи**. Disciplines are switched on and off in
**Settings → Довідники → Дисципліни**.

Administrators always see everything. The settings apply to every other user of the
club.

## Settings → Що бачать тренери

The page lists every part that can be hidden, grouped by section of the program: a section
is a row that opens, with «Приховано n з m» on it when something is hidden. Each element
names its kind («меню», «блок», «частина сторінки»). A section switched off for coaches on
**Розділи програми** shows «Розділ вимкнено для тренерів…» instead of its switches.

- **Menu entries:** every section of the side menu, except "Головна" and the user's own
  profile ("Мій профіль"). The tabs of «Зв'язок» are entries of their own here: each is
  hidden separately and then has no tab.
- **Dashboard widgets.** Hiding a section also hides that module's widgets.
- **Parts of sections:**
  - **Спортсмени:**
    - the member-club tabs;
    - the filter panel as a whole, or any of its filters: disciplines, attire, age group,
      minors, status, weight, missing consent, age, birth date, birthday, sex. Hiding the panel also takes away the chips
      of the chosen filters and the filters other modules add to it (the membership
      state).
  - **Абонементи:**
    - the tabs "Закінчуються", "Прострочені", "Вичерпані", "Ще не почались", "Боржники" and "Усі" ("Активні" always
      stays);
    - the member-club filter and the plan filter.
  - **Сьогодні:** «"Сьогодні" відкривається першою». On (the default): a coach who may read
    attendance and the schedule of the groups, or gives private trainings, starts on
    `/today`, and «Головна» in the menu leads to `/?home=1`. Off: a coach starts on the home page; «Сьогодні» stays the first tab of «Відвідуваність». Hiding «Відвідуваність» leaves «Сьогодні» as a menu entry of its own; hiding «Сьогодні» removes the tab. Like every other row it
    has a default for all the coaches and an exception for one.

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
- **A hidden filter** disappears from the page, with its chip, and is ignored when its
  parameter is passed by hand: in the list, the CSV export and `GET /api/v1/athletes`.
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

**Settings → Довідники → Вікові групи** lists the club's age groups. Each club starts with four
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

A discipline switched off in **Settings → Довідники → Дисципліни** disappears for coaches
everywhere:

- filters and athlete cards;
- forms and the report builder;
- `GET /api/v1/disciplines`;
- the `disciplines` field of `GET /api/v1/athletes/{id}`;
- coach cards and data exchange packages;
- filtering by it matches nobody.

Athlete links and history are kept, also when the athlete is edited meanwhile, so
switching it on again restores everything.
Administrators still see switched-off disciplines on the settings page and in the API, so they
can switch them back on.

A discipline may be a variant of another one (`Discipline.parent_id`: «Греплінг Gi» and
«Греплінг No-Gi» are variants of «Греплінг»). Choosing the general discipline in the
athletes filter, the CSV export or `GET /api/v1/athletes?discipline=` also finds the
athletes of its variants (`athletes.disciplines.expand_ids`); choosing a variant finds
only that variant.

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

The athlete pages share a few pieces a module reuses rather than draws again:

- **Filters of a list:** every list has the same bar, `core/partials/_filter_bar.html` over
  `app.core.filters.FilterBar`: one search line, two or three quick filters
  (`place="quick"`), the rest in the folds of «Більше фільтрів» (`SECTIONS`), a chip for
  every chosen value with its own remove link, «Скинути все» and the number found. Pills
  and segments are real checkboxes and radios; a checked pill is solid accent with a check
  icon. A page offers only what the viewer has the right to and what has something to
  choose from. How to put it on a page: [adding-a-module.md](adding-a-module.md), «The
  filters of a list».
- **Blocks of the profile:** `block(key, title, icon, collapsible, open, summary)` in
  `athletes/_block.html`; a `ProfileSection` gets it without asking. A collapsible block
  folds to its one-line summary, its status and «На схваленні: N» badges stay visible.
- **Statuses:** `status_badge(tone, text, icon)` in `athletes/_status.html`, tones
  `success`, `warning`, `danger`, `accent`, `muted`. The status is said in words, never by
  colour alone.

## Page behaviour (for template authors)

Every page loads `core/base.html` and `static/js/app.js`, so these rules hold on every
page without any code in the template. The styles are in `static/src/behaviour.css`.

### A form is sent once

- A POST form (ordinary or HTMX) disables its submit buttons, with `aria-busy="true"`,
  from the click until the answer comes. A second click, or Enter in a field, sends
  nothing. This is what stops two quick clicks from creating two records.
- GET forms (filters, search) are never blocked.
- The submitter is disabled a moment after the click, so its `name` / `value`, a
  `formaction` and the CSRF token are sent as usual.
- The buttons come back:
  - HTMX: when the request ends in any way (answer, error, no connection, timeout);
  - an ordinary form: with the next page; when the browser stays on the page (a file
    download, the back button) on `pageshow`, or after 15 seconds at the latest.
- A form whose answer opens elsewhere (`target="_blank"`) is not blocked.
- **Opt out** with `data-allow-resubmit` on the form, the button or a parent of them.
  Use it for a form that may be sent again at once on purpose; a form that answers with
  a file download is a good candidate.
- Buttons the page renders `disabled` stay as they are.

### Loading

- An HTMX request that takes longer than 300 ms shows a thin bar at the top of the
  page (`<div data-page-progress>`); so does a POST form that waits for its next page.
- Its target carries `aria-busy="true"` while it loads.
- With `prefers-reduced-motion` the bar stands still.

### Form errors

- Put the error summary above a form that came back with errors:

  ```html+jinja
  {% from "core/partials/_form.html" import error_summary with context %}
  {{ error_summary(errors, {"last_name": _("athletes.field.last_name")}) }}
  ```

  - `errors`: field -> i18n key (as the services return it), or a list of keys;
  - `labels`: field -> its label, shown as «Label: message»;
  - each field links to `#f-<field>` (the ids of the `input` macro); `ids` maps a field
    to another id; the keys `_` and `form` (the form as a whole) link nowhere;
  - a list of keys links to `target`, when given.
- Password forms use `password_errors(errors)` of `core/partials/_password.html`: every
  message links to the new password field.
- The summary is `role="alert"`. When a page (or an HTMX answer) comes with it, the
  focus goes to it; without a summary, to the first field with `aria-invalid="true"`.
  A field in a hidden tab opens its tab first. A link of the summary focuses its field.
- Mark every invalid field with `aria-invalid="true"` and `aria-describedby` (the
  `input` macro does it). The macros `input` and `select` name the hint, the password rules
  and the error there, in this order. The error has the id `<name>-error`, or `<id>-error`
  for a field with an `id` of its own: give one to a field whose name is on the page twice.
- A refused payment reopens the payment dialog with the entered values and its errors
  (no second flash); when the page cannot show that dialog, the error comes as the flash.

### Messages

- A success or a piece of news goes away after 4 seconds, not while the pointer or the
  focus is on a message. An error and a warning stay until they are closed.
- At most three that stay are shown at once, two on a phone, and one that goes away by
  itself; the same message again replaces the old one. Closing one with the keyboard gives the focus to the next, or back to the page.

### No connection

- When an HTMX request cannot reach the server, the toast «Немає зв'язку із сервером.»
  appears.
- The control whose change started the request (a switch, a select, a pill) goes back to
  its previous value. Its previous value is the one the page rendered or the last request
  that succeeded.
- A form sent with its button keeps what was typed, so it can be sent again.

### Confirm dialog

- `data-confirm="question"` on a form (or `hx-confirm`) opens the dialog of
  `core/base.html`.
- It is named by its title and question (`aria-labelledby`, `aria-describedby`), and the
  focus starts on «Скасувати»: Enter never confirms by itself.
- Name the action on the trigger (the form, its button or the `hx-confirm` element):
  - `data-confirm-label`: the button, a verb that says what happens: «Видалити»,
    «Перемістити у видалені» (a soft delete), «Вийти», «Скасувати запрошення»;
  - `data-confirm-title`: the title, when the question alone does not say enough.
- Without them the dialog says «Підтвердіть дію» / «Підтвердити».
- Do not call the browser's `confirm()`: the dialog would ask a second time.

### Tabs

- Every `role="tablist"` works by keyboard (the WAI-ARIA tabs pattern):
  - only the selected tab is a Tab stop;
  - Left / Right move to the previous / next tab and select it, around the ends;
  - Home / End go to the first / last tab;
  - with `aria-orientation="vertical"`, Up / Down instead of Left / Right.
- Tabs with `data-tabs` / `data-tab` / `data-tab-panel` also show their panel and
  remember the choice, as with a click.

## The personal cabinet (for template authors)

- The first page (`/my`) stays within about one and a half screens of a phone: the next
  training, one line for each thing that needs the person, links to the other pages. A new
  module adds a line (`PortalCard.brief`), not a block.
- Each other page has one subject and carries the cards of that `section`.
- The phone's bar holds «Мій кабінет», «Тренування», «Оплата», «Повідомлення»: the first
  four top-level entries by `NavItem.order`. The rest is in the menu: «Про спортсмена»
  (`group="mine"`) for the athlete's papers, results and data, «Клуб» for what the club
  offers to everybody.
- The children's tabs are `portal/_switch.html`; set `here` to the page's own address.

## The entry «Зв'язок» (for template authors)

Chats, broadcasts, mail, Telegram, notifications, contacts and the pages of writing to the
administrator are one entry of the menu. The layout draws their tabs above the header
(`core/partials/_section_tabs.html`, `section_tabs` in the context); a page adds nothing.

- The tabs are the entries of the group that this person's menu would hold: rights,
  switched-off functions and hidden entries work for each of them as before. The entry opens
  the first one. One page left: the entry is that page under its own name. None: no entry.
- The number on the entry is the sum of the tabs' numbers.
- On the first page of a tab the row wraps, so on a phone every page is in sight; further in
  it is one line that scrolls sideways.
- A switch of the page's own is `.subtabs` (underlined), never a second row of `.tabs`.
- The star after the tabs pins the current page to the top of the menu.

## Settings pages (for template authors)

Every page of the settings extends `core/admin/layout.html`. The header comes from the
page's `AdminTab` (see "The settings map" in `architecture.md`); the page itself fills
only `{% block settings_content %}`.

- **The header** (`layout.html`): the breadcrumb («Налаштування», plus the section name
  under 768 px), the navigation, the heading (`title_key` or `label_key`), the lead
  (`lead_key`) and the "Діє на: …" line (`affects`, with `affects_note_key`; the
  super-administrator sees `head_affects_note_key` instead when the page has one). Under
  768 px the heading is for screen readers only, because the select already names the page.
- **A sub-page** (one user, one coach's list): set `settings_subpage = true` and name the
  page in `{% block heading %}`. The breadcrumb then links back to the page, and the lead
  and "Діє на" line are left out. `{% block actions %}` and `{% block subheading %}` are
  available on every page.
- **The navigation** (`core/admin/_nav.html`, included by the layout):
  - a skip link to `#settings-content` comes first;
  - from 768 px, two rows of links: the five sections, then the pages of the current
    section, each row on one line and scrolling sideways when it does not fit;
  - the rare pages of a section («Додатково», `AdminTab.rare`) are in its row only while one
    of them is open; otherwise the last link of the row, «Додатково», opens them on the
    settings home page (`/admin#settings-more-<section>`);
  - under 768 px, one select «Сторінка налаштувань» with every page grouped by section, the
    rare ones last («Додатково: Довідники»).
    It opens `/admin/go?to=<key>`; without JavaScript a «Перейти» button sends it.
  - Only the pages this user may open are listed (`settings_nav.build`); empty sections
    are left out.
- **Shared parts** (`core/admin/_parts.html`):
  - `affects(audiences, note_key=none)`: the "Діє на: …" line. `audiences` are keys of
    `settings_nav.AUDIENCES` (`all`, `admins`, `coaches`, `cabinet`); the phrase comes
    from `affects_key()`. Import it `with context`.
  - `list_card(title, icon_name=none)`: a card with a heading and a `<ul>`; the rows come
    from the `{% call %}` body.
  - `empty(text, icon_name="inbox", action=none)`: the empty state of a list, with an
    optional button (`action.href`, `action.label`).
- **A row that opens** (`core/partials/_fold.html`, `{% call fold(title, lead=…) %}`). A
  page over about three phone screens is cut into rows: a list of records (belts, plans,
  member clubs) shows names, a tap opens the form of one; the groups of a long page
  (`/admin/options`, `/admin/modules`, `/admin/interface`, the rights of one coach) show
  the title and one line that says what is inside. It is a native `<details>`: it works
  without scripts and with a keyboard. The rules:
  - the form that adds a record is folded under the list, and open while the list is empty
    or the form came back with errors (`open=(errors or not items)`);
  - a page that names one element in its address opens that row: by `?focus=` on the server,
    by `#fragment` in `app.js`, whether the fragment is the row or anything inside it;
  - what would change a decision (switched off, a price, how many are hidden) stays on the
    closed row, in `before` or `after`.
  - the rows of one form (the athlete's: `part` in `athletes/form.html`) are sent also when they
    are closed; `data-fold-filled` in the line says that the row holds something, and a row
    with an error or with fields required now is open.
- **A long table on a phone** (`core/partials/_rows.html`, `static/src/rows.css`). One markup
  for every width; under 640 px `<table class="table row-list">` shows a row as its
  `td.row-head` (the name and the one state that matters, in `sm:hidden`), and a tap on it
  (`row_toggle(name)`, a native `<details>`) opens the other cells with their `data-label`
  and the actions (`td.row-wide`). The rules:
  - what needs an action stands first in the list, on every width;
  - a row whose form came back with errors is open (`row_toggle(name, open=…)`);
  - the opening handle covers the head, links included: a link of the head is repeated in the
    opened row (`<td class="row-wide sm:hidden">`, `data-open-row`);
  - `cell-empty` leaves out a cell that has nothing to say;
  - a row that HTMX replaces after a change comes back open (`teams/_member_row.html`);
  - a table of a few short cells without headings is `table-stacked`: nothing is hidden;
  - a part of a page (a day of the schedule, the filters) folds the same way:
    `phone-fold`, `phone-fold-head`, `phone-fold-body`; the day or part a link names is open.
  The tables of the reports do it in one place (`reports/_preview.html`).
- **What is ticked** (`data-ticks` in `app.js`): a count (`data-ticks-count`) or a list of names
  (`data-ticks-names`) follows the boxes themselves, also after the browser's Back; words that
  scripts would have to keep true are in `data-ticks-shown` and stay hidden without them. A
  button with `data-ticks-need` waits until something is ticked. Never keep such a number in
  Alpine: Back ticks the boxes again without a `change`.
- A field the browser refuses opens the closed rows around it (`invalid` in `app.js`).
- **The pages of a long list** (`app.core.web.paging.paginate`, `core/partials/_pager.html`):
  twenty rows, the filters kept in the links, «Показати всі (N)» (`?page=all`) to print or
  to search in the page. Sort the whole list before cutting it,
  with the id as the last key; a form of a row returns to
  `pager.here`.
- `/admin/interface` groups the sections as the menu does (`AREAS`): a group `ui-group-<area>`
  holds the sections `ui-<module>`, and an address of a section opens both.
- One setting on «Загальні налаштування» is drawn by `core/admin/_option.html` from its
  `ClubOption` (label, hint, its own "Діє на" line from `affects`).
