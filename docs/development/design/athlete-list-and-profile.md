# Athlete list and athlete profile (3.5, 12.1–12.3; places kept for 12.4, 12.5, 7.1, 7.2) — screen specification

Scope: the page `/athletes` (filters, table, cards, empty states), the built-in disciplines, the page `/athletes/{id}` (header, tabs, blocks, documents and consents, federations and sport level).
Not in scope: the shell (top bar, search dialog, user menu, home), membership screens, settings pages (two reference pages get one field or note each), the content of the cabinet (12.5), associations and their fees (12.4), equipment and orders (7.x), the edit form `/athletes/{id}/edit`, the A4 sheet.

Read on `main` on 16.12.2026. Nothing was run: no browser, no tests. Contrast numbers are calculated from the nominal palette, not measured.

**Fixed words (use only these)**

| Thing | Word | Not |
|---|---|---|
| Built-in discipline names | «MMA», «Греплінг», «Греплінг Gi», «Греплінг No-Gi», «BJJ Gi», «BJJ No-Gi», «Панкратіон» | «Grappling (No-Gi)», «Pankration», «грепплінг» |
| A discipline that belongs to another one | «варіант дисципліни» | «піддисципліна» |
| The owner's «вид» (12.3) | «Дисципліна» (the existing name of the reference list) | «Вид» |
| One part of the profile | «блок» | «секція», «розділ» |
| The personal list for a CSV file (`basket.py`) | «Добірка CSV» (existing) | «кошик» (that is the trash) |
| Passport, ID card or birth certificate, as one tile | «Особистий документ» | |
| Document statuses | «Наявний», «Відсутній», «Прострочений», «Не підтверджено»; the first three agree with the noun («Згода» → «Наявна») | «Є», «Немає», «Дійсний» for these tiles |
| Organisation that runs competitions and has its own disciplines, categories and levels | «федерація»; its fee «членський внесок федерації» | «Федерація / асоціація» |
| Union of clubs with a yearly fee (12.4, later) | «асоціація»; its fee «річний внесок асоціації» | «внесок» without the owner's name |
| Belts, ranks, sport titles | block «Спортивний рівень» | «Регалії» as a block title (the module keeps its name in the settings) |
| Champion titles and awards | block «Досягнення»; kinds «Титул», «Інше» | «Звання» for a champion's title («спортивне звання» is МС, КМС) |

**What the code does today that this spec relies on**

- F1. `list.html` puts the filters in a side panel (`aside`, `details.fold[data-filters]`, 17 rem wide from 1280 px). At 1280 px the results get about 640 px.
- F2. The filter form already swaps `#results` with `hx-push-url` and sends the count, reset link and export link out of band (`_results.html`). `base.html` sets `historyCacheSize: 0` and `refreshOnHistoryMiss: true`, so Back reloads the page from the server and the form matches the address. Keep.
- F3. Control heights: `.btn` 36 px, `.input` 38 px, `.segmented` 40 px, `.pill` 30 px. On `pointer: coarse`: `.pill` 34 px, `.segmented-item` and `.tab` 36 px.
- F4. The checked look of `.pill` is defined twice in `app.css` (lines 198–204 and 218–220). The result is a pale lavender pill with a glow.
- F5. Modules add nothing to the athlete list today. `athlete.flags` feeds the attendance sheet and the team picker only. Module filters exist only in the report dataset (`report.extension`, `ReportFilter`).
- F6. `DEFAULT_DISCIPLINES` (`athletes/service.py:438`) has five rows. `ensure_defaults()` adds missing built-ins by `code` on every `list()`, soft-deleted rows included. There is no parent relation. Codes are used by `sport` (a federation's discipline codes) and by `regalia/grading.py` (prefix `bjj`).
- F7. A coach without an assigned club sees nobody (`queries.coach_scope`) and gets «Спортсменів ще немає» with the create buttons. The trash view (`deleted=1`) shows the same text when empty.
- F8. The profile renders all tabs in one response. Modules add blocks through `athlete.profile_section` (`ProfileSection`: `tab`, `order`, `wide`). `app.js` (lines 248–301) opens the tab that holds the address fragment. Record routes redirect to `/athletes/{id}#<anchor>`.
- F9. Documents in the data:
  - consent: `consent_given`, `consent_date`, `consent_doc_key` (the only scan), resource `athlete.documents`, served by `/athletes/{id}/consent-doc`;
  - personal document `id_doc_*`, birth certificate `birth_cert_*`, sport passport `sport_passport_number` and `sport_passport_issued_on`, resource `athlete.identity`, no scans;
  - only `id_doc_valid_until` is a validity date. The `sport` module stores no passport.
- F10. The profile lists pending change requests with `entity_id = athlete id`: core fields and *creations* of module records. Updates of module records carry the record's id and are not listed.
- F11. The cabinet can propose names and contacts only (`selfedit.SELF_FIELDS`). It cannot send documents.
- F12. `sport`:
  - `Federation.disciplines` holds discipline codes; `Rank.scale` (`bjj`, `bjj_kids`, `sport`) is not linked to a federation;
  - `WeightCategory` has `federation_id`, `discipline_id`, `sex`, `age_group`, `attire`;
  - `FederationMembership` holds the fee;
  - labels say «Федерація / асоціація» and the block is «Федерації та внески»;
  - `DEFAULT_FEDERATIONS` has no «AGP»; the closest is «AJP» (question 1).
- F13. `regalia/_section.html` is one block with current ranks, award history and titles. Its forms list every rank, discipline and federation.
- F14. Shell task B edits `athletes/queries.py::search` and `service.py::rebuild_search`, removes `athletes/quick.py`, and adds `athletes.search.placeholder` and `athletes.search.placeholder.contacts`.
- F15. `badge-muted` is `text-ink-500` on `bg-black/5`: about 4.3:1 on a card in the light theme (calculated).
- F16. One edit form serves the whole core record (`form.html`, anchors `g-core`, `g-weight`, `g-contacts`, `g-docs`, `g-identity`, `g-notes`). Module records are edited inside their blocks.

## 1. Scenarios per role

**Administrator**
- Opens «Спортсмени», picks a club, «Греплінг» and «Активний», sees the three conditions as chips, removes one, shares the address with a coach.
- In a new club sees «Спортсменів ще немає» with «Новий спортсмен» and «Імпорт».
- On the profile sees every tab and block and the status of each document; opens «Федерації», picks IBJJF and gets its disciplines and categories.

**Coach with write rights**
- Same list, limited to the coach's clubs. No «Кошик», no delete.
- On the profile sees only the blocks whose resource the coach may read; adds a belt, a federation, a weigh-in directly.

**Coach with propose**
- Same forms with «Зміни в цьому блоці буде надіслано на схвалення».
- After saving: the field, tile or block carries a pending mark until the administrator decides.

**Coach with read only**
- Statuses, dates and summaries. No forms, no «Редагувати», no upload actions. The scan of the consent opens if the coach may read `athlete.documents`.

**Coach without the right to a block**
- The block is not in the page. A tab with nothing left is not in the tab bar. Fragment addresses of the block answer 403.

**Coach without an assigned club**
- The list page says «Вам ще не призначено жодного клубу» and shows no filters and no create button.

**Athlete / parent (cabinet)**
- Nothing changes in this stage. `/athletes…` stays closed (403). Rules for a later cabinet card are in 2.9.

## 2. Screen by screen

### 2.1 List: page frame — `list.html`

- The side panel is removed. The results use the full content width.
- Order, top to bottom: page heading and actions (keep) → club switch → toolbar → primary filters (from 1024 px) → panel «Фільтри» → `#results` (chips, count, list, pages).
- Header actions stay as today: «Кошик» / «До активних» (administrator), «Експорт CSV», «Добірка CSV», «Імпорт», «Новий спортсмен». «Добірка CSV» shows its count: «Добірка CSV: 3» (`#csv-selection-link`, updated out of band).
- Keep `data-guide="athletes-add"`, `athletes-import`, `athletes-search`, `athletes-results`.
- The inline Alpine `@click` of the view switch is replaced by `data-view` handled in `static/js/athletes-list.js`.

### 2.2 Filter bar — `_filters.html`, `list.html`, `athletes-list.js`

**Every filter and its final control**

| # | Filter | URL parameter | Control | Label | Rendered when | Place |
|---|---|---|---|---|---|---|
| 1 | Club | `club` (id or `none`) | `.segmented`, one choice, scrolls sideways; items «Усі клуби», each club (dot + short name), «Без клубу» | `aria-label` «Клуб» | clubs exist; `ui:athletes.club_tabs` not hidden; administrator, or a coach with two or more clubs. «Без клубу» for administrators only | row 1, always visible |
| 2 | Search in the list | `q` | `input[type=search]` with the search icon | `aria-label` «Пошук у списку» | always | toolbar |
| 3 | Disciplines | `discipline` (repeated) | pills, many, colour dot | «Дисципліни» + hint HL1 | filter not hidden | primary |
| 4 | Status | `status` (repeated) | pills, many | «Статус» | filter not hidden | primary |
| 5 | Attire | `attire` | `.segmented`: «Усі», «Gi», «No-Gi» | «Форма» | filter not hidden | panel |
| 6 | Age group | `age` (repeated) | pills, many | «Вікова група» | filter not hidden | panel |
| 7 | Legal age | `minor` (`yes`, `no`) | `.segmented`: «Усі», «Неповнолітні», «Повнолітні» | «Повноліття» | filter not hidden | panel |
| 8 | Weight | `wmin`, `wmax` | two number inputs «від», «до» | «Вага, кг» | `athlete.weight` read | panel |
| 9 | Consent | `consent=missing` | one pill «Без згоди» | «Згода» | `athlete.documents` read | panel |
| 10 | Module filters | `f.<key>` | by kind, see below | the filter's `label_key` | module on, resource readable | panel, after 9, by `order` |
| — | Sort | `sort` | `select` | `aria-label` «Сортування» | always | toolbar |
| — | View | `view` | `.segmented`, two icon buttons | `aria-label` «Вигляд» | from 640 px | toolbar |

- Values inside one filter are joined by "or"; filters are joined by "and" (as today).
- **One style, by kind of choice:**
  - several from a list → pills;
  - one of two or three → segmented control with «Усі» first;
  - a range → two inputs;
  - one of many (module `choice`) → `select` with «Усі» first.
- The seven `ui:athletes.filter.*` keys and `ui:athletes.filters` keep working. With `ui:athletes.filters` hidden there are no primary filters, no «Фільтри» button and no chips; search and sort stay.

**Layout by width**

| | ≥1280 | ~820 (640–1023) | 390 (<640) |
|---|---|---|---|
| Club switch | one row, scrolls if needed | same | same; the chosen item is scrolled into view |
| Toolbar | search (`flex-1`, min 16 rem), «Ще фільтри», sort (`w-56`), view | search, «Фільтри», sort, view in one row | row 1: search; row 2: «Фільтри» and sort (`flex-1`); no view switch |
| Primary filters (3, 4) | always visible under the toolbar, one wrapping row (`flex flex-wrap gap-x-6 gap-y-2`), label to the left of its pills | inside the panel, first | inside the panel, first |
| Panel (5–10) | inline card under the primary row, opened by «Ще фільтри»; `grid grid-cols-4 gap-x-6 gap-y-4` | inline card with all groups (3–10); `grid-cols-2` | full-screen sheet with all groups, one column |

- 1024–1279: as ≥1280; the primary row wraps to two or three lines.
- One wrapper holds all groups: `div#filter-panel[data-filter-panel]`. Groups 3 and 4 have the class `filter-primary`.
  - From 1024 px primary groups are always shown; the others only with `.is-open`.
  - Under 1024 px nothing is shown without `.is-open`.
- The button is `a.btn.btn-secondary[data-filter-toggle][aria-expanded][aria-controls="filter-panel"]`, `icon("filter")`, with `href` = the same address plus `panel=1`. The server renders `.is-open` for `panel=1`, so the panel works without JavaScript; `athletes-list.js` toggles it in place.
- The button has two labels and two counts; CSS shows one pair:
  - from 1024 px: «Ще фільтри» and the count of active filters 5–10;
  - under 1024 px: «Фільтри» and the count of active filters 3–10.
- The count is `span.badge.badge-accent[data-filter-count]`, hidden at 0, with `span.sr-only` «Активних фільтрів: {n}». A filter counts once, whatever the number of values (as `active_count` today). Club and search are not counted.
- From 1024 px the open state is remembered per device (cookie `scm_athletes_filters=1`). Under 1024 px the panel always starts closed.
- **Phone sheet** (`.is-open` under 640 px):
  - `fixed inset-0 z-40 overflow-y-auto bg-white p-4 dark:bg-surface-900`;
  - sticky head: `h2` «Фільтри» and a close `btn-icon` (`icon("x")`, «Закрити»);
  - sticky foot: `btn btn-ghost` «Скинути все» and `btn btn-primary flex-1` «Показати результати: {n}»;
  - changes apply at once behind the sheet; the number in the button follows them (out of band, `#filter-apply-count`); the button only closes the sheet.

**Active state**

| Control | Inactive | Active |
|---|---|---|
| Pill | white, `border-surface-200`, `text-ink-700` | `bg-accent-600 border-accent-600 text-white` + `icon("check", "size-3.5")` before the text (and before the colour dot). Same in the dark theme |
| Segmented | «Усі» raised | another segment raised (`bg-white shadow-sm`, dark `bg-white/12`) |
| Input, `select` | `border-surface-200` | `border-accent-500 ring-1 ring-accent-500/30` while it holds a value (`:not(:placeholder-shown)`, `select:has(option:checked:not([value=""]))`) |

- The glow on the pill is removed; the two rules of F4 become one (section 3).
- **Chips row** `ul[data-filter-chips]` (`aria-label` «Активні фільтри»): the first element inside `#results`, so it follows every swap. Rendered only when a filter or the search is active.
  - One chip per chosen value, in the order of the table above.
  - Look: `inline-flex h-8 items-center gap-1 rounded-full bg-accent-50 pl-3 pr-1 text-xs font-medium text-accent-800 ring-1 ring-accent-600/20 dark:bg-accent-500/15 dark:text-accent-200`.
  - Remove control: `a[data-filter-remove]` (`size-6 rounded-full`, `icon("x", "size-3.5")`), `aria-label` «Прибрати фільтр: {name}». Its `href` is the address without that value, so it works without JavaScript. The script instead clears the matching control in the form and fires the form's `change`.
  - After the chips: `a.btn.btn-ghost.btn-sm[data-filter-reset]` «Скинути все», `href="/athletes"` (plus `deleted=1` in the trash). It clears every filter and the search; it keeps sort and view.

| Chip for | Text |
|---|---|
| search | «Пошук: «{q}»» |
| club (only when the address holds more than one) | «Клуб: {name}» |
| discipline | dot + name |
| status | «Статус: {value}» |
| attire | «Форма: Gi» |
| age group | the group's name |
| legal age | «Неповнолітні» / «Повнолітні» |
| weight | «Вага: 60–70 кг» / «Вага: від 60 кг» / «Вага: до 70 кг» |
| consent | «Без згоди» |
| module filter | «{label}: {option}» |

**Filters from modules**
- Extension point: the existing `report.extension` (`DatasetExtension` for the dataset `athletes`). New field in `app/core/reports.py`: `ReportFilter.list_filter: bool = False`.
- A module provides nothing else. The list takes `label_key`, `options`, `resource` and `apply` from the filter. It is shown when the module is on for the viewer, not hidden, and the resource is readable (what `ReportEngine.dataset("athletes")` already resolves).
- Control by `kind`:
  - `choice` → `select.input` with «Усі»;
  - `multi` → pills;
  - `bool` → segmented «Усі», «Так», «Ні»;
  - `range` → two inputs;
  - `text` → not supported in the list.
- Address: the report builder's own format, `f.<key>` (repeated for `multi`, `f.<key>.min` and `.max` for a range).
- The CSV export of the list passes them on (`report_filters`).
- Switched on in this stage: one, `membership_state` (label «Абонемент»), as the reference. Others follow by setting the flag.
- A parameter of a filter the viewer may not use is ignored: no chip, no effect.

**URL parameters**
- No renames. `q`, `club`, `discipline`, `attire`, `age`, `minor`, `status`, `wmin`, `wmax`, `consent`, `deleted`, `sort`, `view`, `page` keep their names and values. The home links `?minor=yes`, `?consent=missing`, `?status=active` and the search link `?club=` keep working.
- New: `f.<key>` and `panel=1`.
- A filter change drops `page`.

**Remembering the last filters: no.**
- The address is the only source of truth: a link from the home page or from a colleague must show exactly what it says.
- A remembered filter hides athletes silently, which a coach reads as lost data.
- Remembered per device: the view (`scm_athletes_view`, used when `view` is absent) and the open state of the panel from 1024 px.

**HTMX behaviour**
- Keep the form's `hx-get="/athletes"`, `hx-target="#results"`, `hx-push-url="true"`, `hx-trigger="change, input from:#q delay:300ms, submit"`. Add `hx-sync="this:replace"` so a stale answer never overwrites a newer one.
- Loading: `#results` gets `opacity-50` (existing) and `aria-busy="true"`.
- Focus: controls are outside `#results`, so focus stays on the control that was used.
  - After a chip is removed, focus goes to the next chip's remove control; when none is left, to the «Фільтри» button.
  - After a page change, focus goes to the count line (`#results-count`, `tabindex="-1"`) and the page scrolls to it.
- Back and Forward: full reload by the existing htmx configuration (F2).
- Count: `p#results-count[role="status"][data-results-count]` with `ngettext("athletes.list.count", total)`: «1 спортсмен», «3 спортсмени», «12 спортсменів». The old suffix «· 2 фільтри» is removed (the chips say it).

### 2.3 Disciplines — `athletes/service.py`, `models.py`, migration, `disciplines.py`

**Data**
- New nullable column `Discipline.parent_id` (self reference, `ON DELETE SET NULL`). One level only.
- New built-ins: `grappling_gi`, `grappling_nogi`, both with the parent `grappling`.

**New installation** (`DEFAULT_DISCIPLINES`)

| Order | Code | Name | Attire | Colour | Parent |
|---|---|---|---|---|---|
| 10 | `mma` | MMA | — | `red` | — |
| 20 | `grappling` | Греплінг | — | `emerald` | — |
| 22 | `grappling_gi` | Греплінг Gi | `gi` | `teal` | `grappling` |
| 24 | `grappling_nogi` | Греплінг No-Gi | `nogi` | `orange` | `grappling` |
| 30 | `bjj_gi` | BJJ Gi | `gi` | `blue` | — |
| 40 | `bjj_nogi` | BJJ No-Gi | `nogi` | `violet` | — |
| 50 | `pankration` | Панкратіон | — | `amber` | — |

**Existing installation** — a data migration, per club, that touches only what the club did not edit:
1. The row with code `grappling` whose attire is still `nogi` becomes `grappling_nogi`. Its athletes, groups, rank awards and weight categories stay attached (the id does not change).
   - Its name becomes «Греплінг No-Gi» only if it is still exactly «Grappling (No-Gi)».
   - Its order becomes 24 only if it is still 20.
   - Colour, active state and deletion are not touched.
2. If the club changed that row's attire, the row keeps the code `grappling` and everything else. It is then the general discipline.
3. The missing rows of the three are inserted with the values of the table. They are active only if the old row was active and not deleted; otherwise switched off, so a club that retired grappling gets nothing new in its filters.
4. `parent_id` of the two variants points to the `grappling` row.
5. The row `pankration` named exactly «Pankration» becomes «Панкратіон».
6. A club with no discipline rows yet is skipped; `ensure_defaults()` creates the seven on first use.

**Filtering by a discipline with variants**
- Choosing a discipline finds athletes marked with it **or with any of its variants**. «Греплінг» finds «Греплінг», «Греплінг Gi» and «Греплінг No-Gi».
- Choosing a variant finds only that variant.
- The seven pills are flat, in sort order. Nothing is checked automatically.
- Hint HL1 next to «Дисципліни» explains it; it is rendered only when an active discipline has variants.
- The same rule in `sport`: a federation listed for `grappling` is offered to an athlete of a variant (`disciplines.codes_with_parents`).
- «Форма» keeps reading `Discipline.attire`; the general «Греплінг» has none.

**Admin page «Дисципліни»:** under the name of a variant, one line `field-hint`: «Варіант дисципліни «Греплінг»». The relation is not editable in this stage (question 8).

### 2.4 Results — `_results.html`, `_athlete_card.html`

**Table** (view «Таблиця», from 640 px)

| # | Column | Content | Sorts | ≥1536 | 1280–1535 | 640–1023 |
|---|---|---|---|---|---|---|
| 1 | selection | checkbox (see below) | — | ✓ | ✓ | ✓ |
| 2 | «Спортсмен» | photo `size-9`; line 1 full name (`truncate`, `title`); line 2 `text-xs`: «нік», the phone (below 1536, with `athlete.contacts`), the club (below 1024) | `name` / `-name` | ✓ | ✓ | ✓ |
| 3 | «Вік» | number + `badge badge-accent` «<18» (`aria-label` «Неповнолітній») | `age` / `-age` | ✓ | ✓ | ✓ |
| 4 | «Клуб» | dot + short name, or «—» | — | ✓ | ✓ | — |
| 5 | «Дисципліни» | one line: at most 2 chips, then `chip chip-muted` «+N» | — | ✓ | ✓ | ✓ |
| 6 | «Вага» | «72.4 кг», right aligned; with `athlete.weight` | `weight` / `-weight` | ✓ | ✓ | — |
| 7 | «Телефон» | `tel:` link; with `athlete.contacts` | — | ✓ | — | — |
| 8 | «Статус» | status badge; «Видалено» in the trash; then at most 2 flags and «+N» | — | ✓ | ✓ | ✓ |
| 9 | action | `btn-icon` «Історія прогресу: {name}» (keep) | — | ✓ | ✓ | ✓ |

- Row height: 60 px with the existing `.table td` padding; the name cell has at most two lines.
- The table sits in `card overflow-x-auto p-0`.
- **No sticky header:** a page holds 24 rows, and the horizontal-scroll wrapper would break `position: sticky`. The shell's top bar is already sticky.

**Sorting**
- The `select` stays at every width; it is the only sort control for cards and on a phone.
- Options and default as today (`name`). Two texts change: «Вага: від меншої», «Вага: від більшої».
- In the table, sortable headers are `a.th-sort[data-sort-set]` (existing class): text + `icon("arrow-up")` or `icon("arrow-down")` on the sorted column, `icon("sort")` in `text-ink-400` on the others. The `th` carries `aria-sort`.
- A click sets the `select` and fires the form's `change`; a second click reverses. `href` is the fallback.

**Cards** (view «Картки»; one markup, two layouts)

- From 640 px: photo cards as today, `grid sm:grid-cols-3 lg:grid-cols-4 2xl:grid-cols-5 gap-4`.
  - On the photo: status badge when not active, «Видалено», age, weight.
  - The amber icon-only circle is removed; flags go into the body as badges.
  - Body: last name; first name · «нік»; club line; one chips block; one flags block.
- Under 640 px: a one-column list of row cards, whatever `view` says in the cookie. An address with `view=table` still gives the table, which scrolls inside its card.

```
[photo 56]  Шевченко Андрій                 [Пауза]
            «Кобзар» · 12 років · <18
            ● Гарда  [MMA] [Греплінг Gi] [+1]
            [! Без згоди] [! Не тренується до 20.12]
```

  - Photo `size-14 rounded-xl`, or initials on the avatar gradient.
  - Chips: club chip, then at most 2 discipline chips and «+N»; the block is cut at two lines (`max-h` + `overflow-hidden`).
  - Flags: at most 2 and «+N».
  - The whole card is one link. No checkbox, no progress button.

**Flags** — one size, icon + text: `span.badge[data-athlete-flag]` with `icon("alert")`.

| Flag | Text | Class | Source |
|---|---|---|---|
| minor without a consent | «Без згоди» | `badge-warning` | core, with `athlete.documents` |
| minor without an emergency contact | «Без екстреного контакту» | `badge-danger` | core, with `athlete.contacts` |
| module flags | the flag's `label` | `amber` → `badge-warning`; `red`, `rose` → `badge-danger`; other → `badge` | `athlete.flags` through `flags.athlete_flags(...)` for the ids of the page, `training=False`. Today: restrictions («Не тренується до 20.12») |

- «+N» is `badge badge-muted` with `aria-label` «Ще позначок: {n}».
- No module is asked to add a flag provider in this stage. Membership state is a filter (2.2).

**Selection for «Добірка CSV»** (table view only, with `athlete.core.export`, not in the trash)
- Column 1: `input.checkbox[data-select-athlete]`, checked when the athlete is in the viewer's selection. `aria-label` «Додати до добірки CSV: {name}».
- The checkbox has `form="csv-select-form"`, so it is not part of the filter form.
- New route `POST /athletes/csv/select` (`a` repeated, `on=1` or absent). It answers with the «Добірка CSV: N» link out of band.
- Over the limit of 500: 422 with the existing «У добірці вже 500 спортсменів…»; the checkbox returns to its state (existing `htmx:responseError` handler) and a toast shows the text.
- Header checkbox `[data-select-page]`, «Позначити всіх на сторінці»: one request for the page's ids.
- The buttons on the profile stay. The selection needs JavaScript.

**Pages:** keep 24 per page and «Назад» / «Сторінка 2 з 7» / «Далі» (`common.*`). No "show more": pages keep the address shareable and Back predictable.

### 2.5 Empty results, loading, error

| `data-empty` | When | Icon | Text | Actions |
|---|---|---|---|---|
| `no-clubs` | not an administrator and no assigned live club | `shield` | «Вам ще не призначено жодного клубу» / «Тренер бачить спортсменів лише своїх клубів. Попросіть адміністратора призначити вам клуб — і список з'явиться тут.» | none; no filter bar, no «Новий спортсмен», no «Імпорт» |
| `none` | no filter, no search, not the trash, total 0 | `users` | «Спортсменів ще немає» / with the create right: «Внесіть спортсмена вручну або завантажте готовий список із таблиці (CSV).»; without it: «Спортсмени з'являться тут, щойно їх внесе адміністратор або тренер.» | with the create right: «Новий спортсмен» (primary), «Імпорт» (secondary) |
| `filtered` | a filter or the search is active, total 0 | `search` | «За цими умовами нікого не знайдено.» / «Приберіть одну з умов над списком або скиньте всі.» | `btn btn-secondary` «Скинути фільтри». The chips row stays above the card |
| `trash` | `deleted=1`, total 0 | `trash` | «У кошику немає спортсменів.» | «До активних» |

- All four are `div.card.empty-state`.
- Loading: see 2.2.
- Error (no answer, or 5xx): the old results stay. Above them, `div.alert.alert-error[role="alert"]`: «Не вдалося оновити список. Перевірте зв'язок і спробуйте ще раз.» and `btn btn-secondary btn-sm` «Повторити», which sends the form again. The markup comes from a `<template>` in the page.

### 2.6 Profile: header — `profile.html`

The sticky side column is replaced by one header card across the content width: `section.card[data-profile-head]`. The tab bar and the blocks then get the full width (936 px at 1280 instead of about 730).

| Part | Content | ≥1280 | ~820 | 390 |
|---|---|---|---|---|
| Photo | photo or initials; status badge on it (keep) | `size-40` | `size-28` | `size-20` |
| Identity | eyebrow «Спортсмен»; `h1` with the copy button (keep); «нік»; chips row 1: club (link to the list), «Неповнолітній», age group, disciplines; chips row 2: `athlete.header_badges` (belt, rank, restriction) | next to the photo, `flex-1` | next to the photo | name next to the photo; chips under, full width |
| Attention | `ul` (`aria-label` «Потребує уваги») of badge links: «Немає екстреного контакту» (`badge-danger`, to `#emergency`), «Згоду не зафіксовано» (`badge-warning`, to `#documents`) | under the chips | same | same |
| Key numbers | «Вік», «Вага» (weight only with `athlete.weight`) | right column `w-60`, above the actions | second row, left | second row |
| Actions | «Редагувати» (primary); «Зателефонувати» (under 1024 px, with contacts and a phone); `details.fold` «Друк та експорт» with «Друк», «Сформувати CSV», «Додати в добірку CSV» / «У добірці CSV (прибрати)», «Добірка CSV: N» | right column, stacked | second row, right, wrapping | two equal buttons, then the fold |

**Leaves the header or its surroundings as a duplicate**
- «у клубі з …» in the eyebrow (the date stays in «Особисті дані»).
- The button «Історія прогресу» (it is the first block of the tab «Історія»; the list keeps its row button).
- The two alert boxes (they become the attention badges).
- The row «Клуб» in «Особисті дані» (the header chip stays; its `title` is the full name).
- The rose ring around «Екстрений контакт» (the badge «Обов'язково для неповнолітніх» stays).

**Reserved for 12.4:** the association badge («ZR Confirmed») will come through `athlete.header_badges` into chips row 2, as a non-interactive badge. Nothing is built now.

### 2.7 Profile: tabs and blocks

**Tabs** (`PROFILE_TABS`)

| # | Key | Label | Change | Reason |
|---|---|---|---|---|
| 1 | `overview` | «Огляд» | keep | |
| 2 | `training` | «Тренування» | new; replaces `payments` «Оплата» | the owner lists memberships next to attendance; the only block of «Оплата» was the membership |
| 3 | `health` | «Здоров'я й документи» | keep | holds the documents grid first, then health blocks |
| 4 | `sport` | «Спорт» | keep, narrowed | federations, level, achievements, weight |
| 5 | `competitions` | «Змагання» | new, split from `sport` | «Спорт» held seven blocks; the owner lists competitions, teams and results as their own run |
| 6 | `gear` | «Спорядження» | reserved | not rendered and no text added until 7.1 or 7.2 registers a block |
| 7 | `contact` | «Зв'язок» | keep | |
| 8 | `history` | «Історія» | keep | |

- `payments` stays an accepted alias of `training`, in `ProfileSection.tab` and in `?tab=`.
- A tab with no block for the viewer is not rendered (existing rule). `overview` is always there.
- Tab bar: one row that never wraps (`flex-nowrap overflow-x-auto`).
  - Icons from 1280 px only.
  - If the bar does not fit (a phone), it scrolls sideways; the active tab is scrolled into view and the cut edge fades.
  - Scroll, not a `select`: the same control at every width, one tap.
- The chosen tab is remembered per athlete in the browser tab (existing `sessionStorage`). Keep.

**Blocks**

Shown to: the administrator always; a coach when the module is on for coaches, not hidden in «Інтерфейс», and the coach's level for the resource is read or higher; forms inside appear at propose or write. Cabinet accounts: never, for every row.

| Tab · order | Block (key) | Title | Source | Resource | Collapsible · default |
|---|---|---|---|---|---|
| overview · — | `pending` | «Зміни, що очікують схвалення» | core | `athlete.core` | no; only when requests exist |
| overview · 10 | `personal` | «Особисті дані» | core | `athlete.core` | no |
| overview · 20 | `contacts` | «Контакти» | core | `athlete.contacts` | no |
| overview · 30 | `emergency` | «Екстрений контакт» | core | `athlete.contacts` | no |
| overview · 35 | `parents` | «Батьки / опікуни» | core | `athlete.contacts` | no |
| overview · 40 | `coaches` | «Тренери» | profiles | `coach` | yes · open |
| overview · 50 | `notes` | «Нотатки» | core | `athlete.notes` | no; only when filled |
| overview · 90 | `danger` | «Небезпечна зона» | core | administrator only | no (keep) |
| training · 10 | `membership` | «Абонемент» | membership | `membership` | yes · open |
| training · 20 | `attendance` | «Відвідуваність» | attendance | `attendance` | yes · open |
| training · 30 | `groups` | «Групи» | groups | `training.group` | yes · open |
| health · 10 | `documents` | «Документи та згоди» | core | `athlete.identity` or `athlete.documents` | no (2.9) |
| health · 20 | `restrictions` | «Травми та обмеження» | restrictions | `athlete.restriction` | yes · open while a restriction is active, else closed |
| health · 30 | `medical` | «Медична довідка» | medical | `medical` | yes · closed |
| health · 40 | `insurance` | «Страхування» | insurance | `athlete.insurance` | yes · closed |
| sport · 10 | `federations` | «Федерації» | sport | `athlete.federation` | yes · closed |
| sport · 20 | `associations` | (reserved, 12.4) | later | later | absent until built |
| sport · 30 | `regalia` | «Спортивний рівень» | regalia | `athlete.regalia` | yes · open |
| sport · 40 | `achievements` | «Досягнення» | regalia | `athlete.regalia` | yes · closed |
| sport · 50 | `weight` | «Вага» | core | `athlete.weight` | yes · closed |
| competitions · 10 | `registrations` | «Змагання» | competitions | `athlete.results` | yes · open |
| competitions · 20 | `teams` | «Команди» | teams | `team` | yes · open |
| competitions · 30 | `results` | «Результати» | competitions | `athlete.results` | yes · open |
| gear · 10 | `equipment` | (reserved, 7.1) | later | later | absent until built |
| gear · 20 | `orders` | (reserved, 7.2) | later | later | absent until built |
| contact · 10 | `messages` | «Повідомлення в кабінет» | messages | `message` | no |
| contact · 20 | `telegram` | «Telegram» | telegram_hub | `telegram` | yes · open |
| contact · 30 | `portal` | «Особистий кабінет» | portal | `athlete.account` | no |
| contact · 40 | `mail` | «Листування» | mail | `mail` | yes · open |
| history · 10 | `progress` | «Історія прогресу» | core + `athlete.progress` | `athlete.core`; each inner block its own resource | no; the inner blocks collapse as today (keep `_progress.html`) |
| history · 20 | `changes` | «Історія змін» | core | administrator only | yes · closed |

- Blocks from the registry are stacked at full width; `ProfileSection.wide` is ignored. The core cards of «Огляд» keep their two-column grid from 1280 px.
- The competitions section is split into two blocks with the same data:
  - `competitions/_registrations.html`: coming entries and «add an entry»; record anchor `registrations`;
  - `competitions/_results.html`: numbers, chart, history and «add a result»; anchor `results`.
- The regalia section is split the same way:
  - `regalia/_level.html`: current belts and ranks, award history, «add»; key and anchor stay `regalia`;
  - `regalia/_achievements.html`: titles and awards; the title routes redirect to `#achievements`.
- **Remembered state:** per device and per block key, for all athletes: `localStorage["scm-block:<key>"]` = `1` or `0` (the pattern `_progress.html` uses today). Not stored on the server: no write on every toggle.
- Under 640 px every collapsible block starts closed, except the first collapsible block of each tab (existing `data-fold-narrow` mechanism). A remembered choice wins.
- A block that holds the address fragment (after a save, or after a refused save) is opened without changing the remembered choice.

### 2.8 Block and module contract — `_block.html`, `extensions.py`, `blocks.js`

**Markup**
- Collapsible: `details.card.block#<key>[data-block="<key>"]` with `open` by default state.
  - `summary.block-head`: icon `size-5`, `h2.card-title`, `span.block-summary[data-block-summary]`, pending badge, status badge, chevron (`icon("chevron-right")`, turned 90° when open).
  - `div.block-body`.
- Not collapsible: `section.card.block#<key>` with `div.block-head` (no chevron, no summary line) and `div.block-body`.
- While a block is open, the summary text is hidden; the status and pending badges stay.
- Nothing interactive inside `summary`. Actions and forms live in the body, as today.
- Classes (in `static/src/profile.css`):
  - `.block` = `card p-0`;
  - `.block-head` = `flex min-h-14 cursor-pointer list-none items-center gap-3 rounded-[var(--radius-card)] px-5 py-3`;
  - `.block-summary` = `min-w-0 flex-1 truncate text-sm text-ink-600 dark:text-ink-400`;
  - `.block-body` = `px-5 pb-5 pt-1`.
- 390 px: the head wraps. Line 1: title, badges, chevron. Line 2: the summary, at most two lines.

**New fields** (`app/modules/athletes/extensions.py`; defaults keep today's behaviour)

```python
@dataclass(frozen=True)
class BlockStatus:
    label: str  # translated text
    tone: str = "muted"  # success | warning | danger | accent | muted
    icon: str = ""  # icon name; default by tone


@dataclass(frozen=True)
class BlockSummary:
    text: str = ""  # one line of plain text
    status: BlockStatus | None = None
    pending: int = 0  # change requests waiting in this block
    attention: bool = False  # alert icon before the text


class ProfileSection:  # existing fields stay
    collapsible: bool = True
    default_open: bool = True
    summary: Callable[[Mapping[str, Any], Translator], BlockSummary | None] | None = None
```

- `summary` receives the block's own context, so it costs no second query.
- The context may hold `block_open: bool` to override `default_open` for this athlete (restrictions).
- Reused as they are: `athlete.profile_section`, `athlete.header_badges`, `athlete.flags`, `athlete.progress`, `report.extension`. The core collects through `registry.extensions(...)` and never imports a module.
- Macro: `{% from "athletes/_block.html" import block with context %}`, then `{% call block(key, title, icon, collapsible, open, summary) %}…{% endcall %}`. Core blocks (`weight`, `changes`) use the same macro.
- Status badge: `status_badge(tone, text, icon)` from `athletes/_status.html`. Default icons: `success` → `check`, `warning` → `clock`, `danger` → `alert`, `accent` → `info`, `muted` → none.
- Pending badge: `span.badge.change-pending[data-block-pending]` with `icon("clock")` and «На схваленні: {n}».
- Helper for record-based modules: `records.pending_count(session, ctx, entity_type, athlete, record_ids)` counts pending requests for creations (`entity_id` = athlete) and updates (`entity_id` in the block's records).
- **Blocks are not loaded lazily; no per-block address exists.** The only fragment addresses of the profile are the two `…/fields` routes of 2.10, `/athletes/{id}/consent-doc` and the progress dialog.

**Summary of every collapsible block**

| Block | Summary text | Status badge | Empty |
|---|---|---|---|
| `coaches` | names, at most 3, then «+N» | — | existing `profiles.athlete_section.empty` |
| `membership` | «{тариф} · до 03.04.2026 · Залишилось 3 з 8» (the last part only with counted trainings) | the membership state with its existing class | existing `membership.profile.none` |
| `attendance` | «Відвідано тренувань: 24 · 80% · останнє відвідування 12.12.2026» | — | existing `attendance.profile.empty` |
| `groups` | group names, at most 3, then «+N» | — | existing `groups.profile.empty` |
| `restrictions` | the active restriction's short label («Не тренується до 20.12.2026»); `attention` on | the level, `warning` or `danger` by the level's colour | «Активних обмежень немає» |
| `medical` | existing «Дійсна до {date}» | the existing `medical.status.*` with the module's tone | existing `medical.profile.none` |
| `insurance` | «{страховик} · {період}» | the existing `insurance.status.*` | existing `insurance.status.none` |
| `federations` | «IBJJF, AJP · 1 внесок не сплачено» or «IBJJF, AJP · внески сплачено»; short names of the current season, at most 3, then «+N»; `attention` on while a fee is unpaid | — | existing `sport.empty` |
| `regalia` | current levels joined by « · »: «Синій пояс, 2 смужки · КМС» | — | existing `regalia.empty` |
| `achievements` | «3 досягнення · останнє: Чемпіон України 2026» | — | «Досягнень ще немає» |
| `weight` | «72.4 кг · зважування 12.12.2026» | — | existing `athletes.weight.empty` |
| `registrations` | «2 заявки · найближче: Кубок Києва, 20.12.2026» | — | «Заявок на найближчі змагання немає» |
| `teams` | «2 команди» | — | existing `teams.profile.empty` |
| `results` | «12 виступів» | — | «Виступів ще не записано» |
| `telegram`, `mail` | none (short blocks, open) | — | — |
| `changes` | «Остання зміна: 12.12.2026 14:05» | — | existing `athletes.profile.no_history` |

### 2.9 Documents and consents — `_documents.html`, `documents.py`

One block `section.card.block#documents`: the title «Документи та згоди» with hint HP1, then ONE grid of tiles of equal size, then one disclosure with the details.

**Which documents**

| Tile (`data-doc-tile`) | Title | Fields | Resource | Gender | Validity | Scan |
|---|---|---|---|---|---|---|
| `identity` | «Особистий документ» | `id_doc_*`; when no `id_doc_number`, the birth certificate `birth_cert_*` | `athlete.identity` | m | `id_doc_valid_until`, else «без строку» | none in the data |
| `sport_passport` | «Спортивний паспорт» | `sport_passport_number`, `sport_passport_issued_on` | `athlete.identity` | m | «без строку» | none in the data |
| `consent` | «Згода» | `consent_given`, `consent_date`, `consent_doc` | `athlete.documents` | f | «без строку» | `consent_doc_key` |

- One tile for the passport, the ID card and the birth certificate: a child has only the certificate, an adult only the passport; two tiles would always show one false «Відсутній».
- **Medical certificate and insurance policy stay in their own blocks** right under the grid, collapsed, with a status badge of the same shape in the head. They are not tiles. Reasons:
  - each has its own permission (9.2), its own history and its own words driven by validity («Дійсна», «Закінчується»);
  - stage 3 reworks health statuses;
  - a tile plus a block would show the same status twice.

**Anatomy of a tile** — `li.doc-tile[data-doc-tile][data-doc-status]`
1. Title: `h3.text-sm.font-medium`.
2. Status: `status_badge` with text, colour and icon.
3. Facts: `p.text-xs.tabular-nums.text-ink-600.dark:text-ink-400`.
   - `identity`: the kind («ID-картка», «Паспорт (книжечка)», «Закордонний паспорт», «Свідоцтво про народження») · «до 31.12.2027» or «без строку».
   - `sport_passport`: «від 12.05.2024 · без строку».
   - `consent`: «від 01.09.2026 · без строку», or «дату не вказано»; plus «скан не додано» when there is none.
   - Missing: «Дані не внесено».
   - No document numbers on a tile.
4. Notes (only when they apply), icon + text:
   - 30 days or fewer left: `icon("clock")` «Закінчується через 12 днів» (`text-amber-800 dark:text-amber-300`); on the last day «Строк дії закінчується сьогодні»;
   - expired: «Строк дії минув 31.12.2025» (`text-rose-700 dark:text-rose-300`);
   - consent of a minor missing: `icon("alert")` «Обов'язково для неповнолітніх» (`text-rose-700 dark:text-rose-300`);
   - a pending request: `icon("clock")` «Зміна очікує схвалення».
5. Actions: at most two `btn btn-ghost btn-sm`, at the bottom (`mt-auto`).

Look: `flex min-h-[8.5rem] flex-col gap-1 rounded-2xl bg-black/[0.025] p-3 ring-1 ring-black/5 dark:bg-white/[0.04] dark:ring-white/8` (the surface of today's current-rank tiles).

**Status rule** (today = the club's date)

| Saved data | Pending request with a field of this tile | Status | Note |
|---|---|---|---|
| nothing | no | «Відсутній» | |
| nothing | yes | «Не підтверджено» | «Зміна очікує схвалення» |
| present, not expired | no | «Наявний» | |
| present, not expired | yes | «Наявний» | «Зміна очікує схвалення» |
| expired (`id_doc_valid_until` before today) | no | «Прострочений» | |
| expired | yes | «Не підтверджено» | «Зміна очікує схвалення» |

- "Present" means:
  - `identity`: `id_doc_number` is filled, or else `birth_cert_number` is filled;
  - `sport_passport`: the number is filled;
  - `consent`: `consent_given` is true.
- Only `identity` can be «Прострочений»: it is the only document with a validity date in the data.
- **«Не підтверджено» in the data:** a change request with status pending, entity `athlete`, this athlete, whose payload holds at least one field of the tile. Today such a request comes from a coach with the propose level. Nothing has to be added to the data. When a later stage lets the cabinet send a document, it files the same kind of request and the tile needs no change.
- **No fifth status.** "Ends soon" is a note inside «Наявний» (30 days, the medical module's threshold).

| Status | Class | Icon | m | f |
|---|---|---|---|---|
| present | `badge-success` | `check` | Наявний | Наявна |
| missing | `badge-muted` (corrected, section 3) | `x` | Відсутній | Відсутня |
| expired | `badge-danger` | `alert` | Прострочений | Прострочена |
| unconfirmed | `badge-warning` | `help` | Не підтверджено | Не підтверджено |

**Actions by permission**

| Tile, state | May edit the group (write or propose) | Read only |
|---|---|---|
| `identity`, `sport_passport`: filled | «Реквізити» (opens `#doc-details`), «Змінити» (`/athletes/{id}/edit#g-identity`) | «Реквізити» |
| `identity`, `sport_passport`: missing | «Внести дані» (same address) | — |
| `consent`: present with a scan | «Переглянути скан» (`/athletes/{id}/consent-doc`, new tab), «Змінити» (`…/edit#g-docs`) | «Переглянути скан» |
| `consent`: present without a scan | «Додати скан» (`…/edit#g-docs`) | — |
| `consent`: missing | «Бланк згоди» (existing `/athletes/{id}/consent-form`), «Внести дані» | «Бланк згоди» |
| any, with a pending request | «Відкрити запит» (`/changes/{id}`) replaces «Змінити» / «Внести дані» | «Відкрити запит» |

- No new upload route: the scan is added in the existing form.
- The actions are not rendered for an athlete in the trash.
- **Details:** `details.fold#doc-details[data-doc-details]` «Реквізити документів», closed, only with `athlete.identity`. Inside: today's three lists (document, birth certificate, sport passport) and the tax number, with the copy buttons (keep the `kv` macro).

**Who sees what**
- Without `athlete.identity`: no `identity` and `sport_passport` tiles and no details. Without `athlete.documents`: no `consent` tile. Without both: no block.
- Read-only coach: statuses, dates, notes, «Реквізити», «Переглянути скан», «Бланк згоди».
- Cabinet: nothing in this stage. Rule for 12.5: the same tile macro in a cabinet mode shows title, status and validity only; no numbers, no scan, no actions; «Не підтверджено» only for a request the cabinet itself filed.

**Grid** `ul.doc-grid`: `grid gap-3 md:grid-cols-3`.

| ≥1280 | ~820 | 390 |
|---|---|---|
| three tiles in one row, equal height | three in one row | one column; title left and badge right on one line; height by content |

### 2.10 Federations, sport level, achievements — `sport/*`, `regalia/*`

Three collapsible blocks in the tab «Спорт»: «Федерації» (closed), «Спортивний рівень» (open), «Досягнення» (closed). Between the first two is the reserved place of «Асоціації».

**Data that must be added** (migration `sport_0002`)
- `Federation.rank_scales`: comma-separated scale keys, like `disciplines`; empty = every scale.
- `FederationMembership.discipline_id` and `FederationMembership.weight_category_id`: nullable, `ON DELETE SET NULL`.
- Built-in defaults for `rank_scales`, set by the migration where the value is empty, and by `ensure_defaults()` for new clubs:
  - `ibjjf`, `ajp`, `sjjif`, `jjif`, `ufbjj`, `ubjjf`, `ua_jj_league` → `bjj,bjj_kids`;
  - `uww`, `vfgu`, `ua_mma`, `ua_pankration` → `sport`;
  - the others stay empty.

**Block «Федерації»** — `sport/_section.html`
- Title with hint HP2.
- Row of the list: pill with the short name · «сезон 2026» · discipline · category («Adult · Feather») · «№ …» · fee badge.
- Fee badge texts: «Внесок сплачено» (`badge-success`), «Внесок не сплачено» (`badge-danger`), «Строк дії минув» (`badge-muted`).
- Form, add and edit, in this order:
  1. «Федерація» — `select`, required, first option «Оберіть федерацію» (empty value). The options are the federations of the athlete's disciplines and those already used (keep `profile_context`), with the variant rule of 2.3.
  2. Dependent fields `div#<prefix>-deps[data-deps]`:
     - «Дисципліна» — `select`: «— не вказано», then the federation's disciplines and their variants (all active ones when the federation lists none);
     - «Категорія» — `select`: «— не вказано», then the federation's weight categories for the chosen discipline and the athlete's sex, in `optgroup`s by age group («Без вікової групи» for rows without one). Option text: «Feather · до 70 кг», «Light · 70–76 кг», «Ultra Heavy · понад 100.5 кг».
  3. «Сезон (рік)», «Членський №» (existing).
  4. Group «Членський внесок федерації»: «Внесок сплачено», «Дата оплати», «Сума, грн», «Дійсне до» (existing).
  5. «Примітка».
- Before a federation is chosen, the dependent area shows `p.field-hint`: «Спершу оберіть федерацію: з'являться її дисципліни та категорії.»
- A federation without categories: instead of the `select`, «Для цієї федерації ще немає вагових категорій.»; for an administrator also the link «Додати в довіднику» (`/admin/weight-categories`).

**Dependent fields: behaviour**
- Fragment: `GET /athletes/{athlete_id}/federations/fields?prefix=…&federation_id=…&discipline_id=…&weight_category_id=…` returns the `div#<prefix>-deps`.
- The federation `select` and the discipline `select` carry `hx-get` (that address), `hx-trigger="change"`, `hx-target="#<prefix>-deps"`, `hx-swap="outerHTML"`, `hx-include="closest form"`, `hx-sync="closest form:replace"`.
- Access: the athlete must be visible to the viewer and the viewer's decision for `athlete.federation` create or update must be allow or propose; otherwise 403. The answer holds reference names only.
- **Values chosen for another federation:**
  - the discipline is kept when the new federation also has it, else cleared with «Дисципліну скинуто: федерація {name} її не має.»;
  - the category is always cleared (a category belongs to one federation) with «Категорію скинуто: вона належала федерації {name}.»;
  - both notes are `field-hint` under the field.
- A saved value always stays in its list when the record is edited, also if the reference changed since.
- Keyboard: the `select`s keep stable ids, so focus stays on the changed `select` after the swap. Tab order: federation → discipline → category → season.
- Screen reader: `p.sr-only[role="status"]` outside the swapped area gets «Списки оновлено для федерації {name}.» plus any reset note.
- Loading: the dependent area gets `opacity-50` and `aria-busy="true"`.
- Error: `p.field-error` «Не вдалося оновити списки. Спробуйте обрати федерацію ще раз.»; the old fields stay.
- Without JavaScript the record is saved with the federation only; the dependent fields do not appear.
- Server check on save (the fragment is a convenience, not the rule):
  - «Ця федерація не має такої дисципліни.»
  - «Ця категорія належить іншій федерації.»
  - «Ця категорія призначена для іншої дисципліни.»

**Block «Спортивний рівень»** — `regalia/_level.html`
- Current level tiles and the award history: keep.
- Form order: «Федерація» («— без федерації» first) → dependent `div`: «Дисципліна», «Пояс / розряд» → «Смужки», «Дата присвоєння», «Хто присвоїв», «№ посвідчення», «Примітка».
- With a federation chosen:
  - «Пояс / розряд» lists only the ranks of the federation's scales, in `optgroup`s by scale;
  - «Дисципліна» lists only its disciplines.
- Without a federation: everything, as today.
- Fragment `GET /athletes/{athlete_id}/ranks/fields`, same behaviour and access rule with `athlete.regalia`.
- A rank chosen for another federation is cleared when the new one has other scales: «Пояс або розряд скинуто: федерація {name} має інші рівні.»
- Server check: «Цей рівень не належить до шкал обраної федерації.»

**Block «Досягнення»** — `regalia/_achievements.html`
- Today's titles list and form. «Звання» as a kind becomes «Титул»; the button becomes «Додати досягнення».

**Reference data for the examples IBJJF and AJP**

| Data | Exists today | Who enters it |
|---|---|---|
| The federations and their disciplines (`bjj_gi`, `bjj_nogi`) | yes, built in | — |
| Level scales `bjj`, `bjj_kids` | yes, built in | — |
| Which scales a federation uses | no | built-in defaults above; the administrator edits them in «Налаштування» → «Федерації», new field «Шкали рівнів» (checkboxes, hint «Без позначок — доступні всі шкали.») |
| Weight categories | only in the demo data (IBJJF, adult, male, Gi) | the administrator in «Вагові категорії», by hand or CSV (existing page). The demo data gets a second illustrative set for AJP |

Real clubs get no built-in weight tables: rule books change, and the club must own them.

**Separation from associations**
- The block «Федерації» shows federations, the membership in them and the *federation's* fee. It will never show an association's fee: that belongs to the block «Асоціації» (12.4).
- Wording changes:
  - the block title «Федерації та внески» → «Федерації»;
  - the field «Федерація / асоціація» → «Федерація», in both modules;
  - the group title «Членський внесок федерації»;
  - the hint of the reference page no longer says «та асоціації»;
  - the label «Рівень» of a federation's scope → «Охоплення», because «рівень» now means the sport level.
- A new rule in `test_terms.py` bans «федерація / асоціація».
- A club may have entered an association as a federation, since the old label invited it. Nothing is moved now; stage 7 must offer the move.

### 2.11 Edit entry points, pending marks, print

**Edit entry points** (by what the code does, F16)
- The core record has one form, so there is ONE «Редагувати»: the primary button of the header. Core blocks have no edit button of their own.
- The document tiles deep-link into that form (2.9).
- Module records keep their inline forms inside the block, behind «Додати …» and the row disclosure.
- The weight block keeps its inline form.

**Marks of the propose flow**
- Card «Зміни, що очікують схвалення» at the top of «Огляд»: keep.
- Core fields: a field whose name is in a pending request gets `span.badge.change-pending[data-field-pending]` with `icon("clock")` and «очікує схвалення» after its label. The `kv` macro gets a `field` argument.
- Document tiles: status and note of 2.9.
- Module blocks: the pending badge in the head (`BlockSummary.pending`). In this stage `federations`, `regalia`, `achievements`, `registrations`, `results`, `insurance` and `restrictions` fill it.
- Forms: keep «Зміни в цьому блоці буде надіслано на схвалення».

**Print**
- «Друк» opens the A4 sheet `/athletes/{id}/sheet`. Unchanged.
- The browser's print of the profile page: `blocks.js` opens every block on `beforeprint` and restores the state on `afterprint`. All tab panels print, as today. Actions, forms and the tab bar stay `print:hidden`.

## 3. States and their look

**Sizes (one per variant)**

| Thing | Fine pointer | `pointer: coarse` |
|---|---|---|
| Toolbar controls: search, «Фільтри», sort, view switch, club switch | 40 px (`h-10`) | 44 px (`min-h-11`) |
| Pill and segmented item inside a filter group | 32 px, in a 40 px row | 44 px |
| Number inputs and `select` in the panel | 40 px | 44 px, 16 px text |
| Filter chip · its remove control | 32 px · 24 × 24 | 44 px · 44 × 44 |
| Table row · photo | 60 px · 36 px | same |
| Selection checkbox | 16 px inside a 44 × 44 cell | 20 px inside 44 × 44 |
| Phone card photo · grid card photo | 56 px · square, full width | same |
| Flag and status badges | existing `.badge` (`text-xs`, icon `size-3.5`) | same |
| Tab of the profile | 36 px in a 44 px bar | 44 px |
| Block head | min 56 px (`min-h-14`) | same |
| Document tile | `min-h-[8.5rem]`, `p-3`; height by content at 390 | same; action buttons 44 px |
| Profile photo ≥1280 · ~820 · 390 | 160 · 112 · 80 px | same |

**Design-system corrections that go with this** (`static/src/app.css`, task AP0)
1. `.pill`: one rule for the checked state: `border-accent-600 bg-accent-600 text-white`, no glow, in both themes; `.pill-active` the same. The second rule (lines 218–220) is deleted.
2. On `pointer: coarse`: `label.pill, a.pill, button.pill, .segmented-item, .tab { min-height: 2.75rem }`. Static `span.pill` counters do not grow.
3. `.badge-muted` in the light theme: `text-ink-600` (was `text-ink-500`, F15).
4. New files `static/src/athletes-list.css` and `static/src/profile.css`, imported from `app.css`. If the build refuses partial imports, two marked sections at the end of `app.css`.

Corrections 1–3 change every screen that uses these classes (question 3).

**Interactive states**

| Element | Hover | Focus-visible | Active / chosen | Disabled | Loading | Error | Empty |
|---|---|---|---|---|---|---|---|
| Filter pill | `border-surface-300` | `ring-2 ring-accent-500/60` | solid accent + check icon; the input is `checked` | not rendered when hidden or not allowed | results at `opacity-50` | the pill returns to its state; error alert of 2.5 | a filter without options is not rendered |
| Segmented item | `text-ink-900` | ring as above | raised segment; the radio is `checked` | — | same | same | — |
| Input, `select` | — | existing input ring | accent border while filled | — | same | same | — |
| «Фільтри» button | `.btn-secondary` hover | global outline | panel open: `aria-expanded="true"`; count badge when > 0 | not rendered with `ui:athletes.filters` hidden | — | — | no badge at 0 |
| Chip remove, «Скинути все» | `bg-accent-600/15` · `.btn-ghost` hover | outline | — | — | — | — | the row is not rendered |
| Sort header | `.th-sort` hover | outline | arrow on the sorted column, `aria-sort` | not a link on other columns | — | — | — |
| Table row · card | `bg-accent-50/40` · `card-hover` | outline on the link | — | — | — | — | states of 2.5 |
| Selection checkbox | — | outline | checked | absent without the export right | — | returns; toast with the reason | — |
| Page buttons | `.btn-ghost` hover | outline | — | a missing direction is not rendered | results at `opacity-50` | as the list | no bar for one page |
| Tab | `text-ink-900` | outline | `tab-active`, `aria-selected="true"` | not rendered without a block | — | — | — |
| Block head | `bg-black/[0.03] dark:bg-white/[0.04]` | outline, offset −2 | open: chevron turned, summary hidden | no chevron when not collapsible | — | — | the block's empty text in the summary and in the body |
| Document tile action | `.btn-ghost` hover | outline | — | not rendered without the right or in the trash | — | — | missing: status «Відсутній», «Дані не внесено» |
| Dependent fields | — | input ring | — | not shown before a federation is chosen | `opacity-50`, `aria-busy` | `field-error` under the area; old fields stay | «Для цієї федерації ще немає вагових категорій.» |

**Both themes:** every new surface uses existing pairs:
- card `bg-white/80` ↔ `dark:bg-surface-900/70`;
- tile `bg-black/[0.025]` ↔ `dark:bg-white/[0.04]`;
- text `ink-900` ↔ `ink-100`;
- secondary text on tinted surfaces `ink-600` ↔ `ink-400`.

**Contrast** (calculated from the nominal palette, to be measured by the reviewer; target ≥ 4.5:1 for text, ≥ 3:1 for icons)

| Pair | Light | Dark |
|---|---|---|
| `badge-success` | about 5.0 | about 10 |
| `badge-warning` | about 7.5 | about 9 |
| `badge-danger` | about 5.6 | about 8 |
| `badge-muted` after correction 3 | about 6.7 | about 5.9 |
| active pill, white on `accent-600` | about 6.3 | about 6.3 |
| chip `accent-800` on `accent-50` | about 9 | about 9 |
| note text `amber-800` / `rose-700` on a tile | above 5 | `amber-300` / `rose-300`: above 7 |

## 4. New interface texts

Plural keys follow `.one / .few / .many`. Every text was checked by hand against the rules of `tests/unit/test_terms.py`; the test itself was not run on them. Discipline names are data, not locale keys (2.3).

**Core — `locale/uk.json`**

| Key | Ukrainian | Where |
|---|---|---|
| `common.retry` | Повторити | list error |
| `common.more_n` | +{n} | cut lists of chips, flags, names |

**Athletes, list — `app/modules/athletes/locale/uk.json`**

| Key | Ukrainian | Where |
|---|---|---|
| `athletes.list.search` | Пошук у списку | `aria-label` of the search field |
| `athletes.filter.more` | Ще фільтри | button from 1024 px |
| `athletes.filter.count_label` | Активних фільтрів: {n} | hidden text of the count |
| `athletes.filter.chips` | Активні фільтри | `aria-label` of the chips row |
| `athletes.filter.remove` | Прибрати фільтр: {name} | chip remove control |
| `athletes.filter.reset_all` | Скинути все | chips row, phone sheet |
| `athletes.filter.adulthood` | Повноліття | group label |
| `athletes.filter.adults` (changed) | Повнолітні | segment; was «Дорослі», the name of an age group |
| `athletes.filter.consent` | Згода | group label |
| `athletes.filter.consent_missing` | Без згоди | pill, chip |
| `athletes.filter.sheet_done` | Показати результати: {n} | phone sheet button |
| `athletes.chip.q` | Пошук: «{q}» | chip |
| `athletes.chip.club` | Клуб: {name} | chip |
| `athletes.chip.status` | Статус: {value} | chip |
| `athletes.chip.attire` | Форма: {value} | chip |
| `athletes.chip.weight` | Вага: {min}–{max} кг | chip |
| `athletes.chip.weight_from` | Вага: від {min} кг | chip |
| `athletes.chip.weight_to` | Вага: до {max} кг | chip |
| `athletes.chip.module` | {label}: {value} | chip of a module filter |
| `athletes.sort.weight` (changed) | Вага: від меншої | sort option |
| `athletes.sort.desc_weight` (changed) | Вага: від більшої | sort option |
| `athletes.sort.by` | Сортувати за колонкою «{column}» | `aria-label` of a sort header |
| `athletes.list.error` | Не вдалося оновити список. Перевірте зв'язок і спробуйте ще раз. | error alert |
| `athletes.list.empty_readonly` | Спортсмени з'являться тут, щойно їх внесе адміністратор або тренер. | empty, no create right |
| `athletes.list.empty_filtered` (changed) | За цими умовами нікого не знайдено. | empty with filters |
| `athletes.list.empty_filtered_hint` | Приберіть одну з умов над списком або скиньте всі. | same |
| `athletes.list.no_clubs.title` | Вам ще не призначено жодного клубу | coach without a club |
| `athletes.list.no_clubs.text` | Тренер бачить спортсменів лише своїх клубів. Попросіть адміністратора призначити вам клуб — і список з'явиться тут. | same |
| `athletes.list.trash_empty` | У кошику немає спортсменів. | empty trash |
| `athletes.flag.consent` | Без згоди | flag |
| `athletes.flag.emergency` | Без екстреного контакту | flag |
| `athletes.flag.more` | Ще позначок: {n} | `aria-label` of «+N» |
| `athletes.disciplines_more` | Ще дисциплін: {n} | `aria-label` of «+N» |
| `athletes.select.one` | Додати до добірки CSV: {name} | row checkbox |
| `athletes.select.page` | Позначити всіх на сторінці | header checkbox |
| `athletes.select.column` | Добірка CSV | hidden column heading |
| `athletes.disciplines.variant_of` | Варіант дисципліни «{name}» | reference page |
| `athletes.ui.club_tabs` (changed) | Перемикач клубів над списком | «Інтерфейс» |

Reused unchanged: `athletes.filter.title` («Фільтри»), `athletes.filter.reset` («Скинути фільтри»), `athletes.filter.any`, `athletes.filter.minors`, `athletes.filter.attire`, `athletes.filter.age_group`, `athletes.filter.weight`, `athletes.filter.from`, `athletes.filter.to`, `athletes.list.count.*`, `athletes.list.empty`, `athletes.list.empty_hint`, `athletes.sort.*` (other six), `athletes.view.*`, `athletes.csv.*`, `athletes.search.placeholder` and `.placeholder.contacts` (shell), `common.prev`, `common.next`, `common.page_of`, `common.close`.
Removed: `athletes.search_placeholder`, `athletes.filter.active.*`, `athletes.tab.payments`.

**Athletes, profile — same file**

| Key | Ukrainian | Where |
|---|---|---|
| `athletes.tab.training` | Тренування | tab |
| `athletes.tab.competitions` | Змагання | tab |
| `athletes.profile.attention` | Потребує уваги | `aria-label` of the attention badges |
| `athletes.profile.more_actions` | Друк та експорт | fold in the header |
| `athletes.block.pending` | На схваленні: {n} | pending badge of a block |
| `athletes.field.pending` | очікує схвалення | mark after a field label |
| `athletes.section.documents` | Документи та згоди | block title |
| `athletes.doc.identity` | Особистий документ | tile |
| `athletes.doc.status.present.m` / `.f` | Наявний / Наявна | status |
| `athletes.doc.status.missing.m` / `.f` | Відсутній / Відсутня | status |
| `athletes.doc.status.expired.m` / `.f` | Прострочений / Прострочена | status |
| `athletes.doc.status.unconfirmed` | Не підтверджено | status |
| `athletes.doc.valid_until` | до {date} | facts line |
| `athletes.doc.no_expiry` | без строку | facts line |
| `athletes.doc.issued` | від {date} | facts line |
| `athletes.doc.no_date` | дату не вказано | consent without a date |
| `athletes.doc.no_scan` | скан не додано | consent without a scan |
| `athletes.doc.none` | Дані не внесено | missing |
| `athletes.doc.expired_note` | Строк дії минув {date} | note |
| `athletes.doc.expires_in.one` | Закінчується через {n} день | note |
| `athletes.doc.expires_in.few` | Закінчується через {n} дні | |
| `athletes.doc.expires_in.many` | Закінчується через {n} днів | |
| `athletes.doc.expires_today` | Строк дії закінчується сьогодні | note |
| `athletes.doc.pending` | Зміна очікує схвалення | note |
| `athletes.doc.pending_open` | Відкрити запит | action |
| `athletes.doc.required_minor` | Обов'язково для неповнолітніх | note |
| `athletes.doc.details` | Реквізити документів | disclosure |
| `athletes.doc.details_open` | Реквізити | action |
| `athletes.doc.scan_open` | Переглянути скан | action |
| `athletes.doc.scan_add` | Додати скан | action |
| `athletes.doc.enter` | Внести дані | action |
| `athletes.doc.change` | Змінити | action |
| `athletes.summary.weight` | {value} кг · зважування {date} | block summary |
| `athletes.summary.changes` | Остання зміна: {when} | block summary |

Reused unchanged: `athletes.identity.sport_passport`, `athletes.field.consent_given` («Згода»), `athletes.id_doc_type.*`, `athletes.identity.birth_cert`, `athletes.identity.id_doc`, `athletes.consent.form`, `athletes.consent_missing`, `athletes.emergency_missing`, `athletes.emergency_required`, `athletes.form.propose_hint`, `athletes.profile.pending`, `athletes.section.*`, `common.edit`.

**Sport — `app/modules/sport/locale/uk.json`**

| Key | Ukrainian | Where |
|---|---|---|
| `sport.section` (changed) | Федерації | block title |
| `sport.field.federation_id` (changed) | Федерація | field |
| `sport.field.scope`, `sport.federations.scope` (changed) | Охоплення | reference page |
| `sport.federations.hint` (changed) | Федерації, у змаганнях яких беруть участь спортсмени клубу. Список уже містить основні міжнародні й українські федерації; можна додати власні або вимкнути непотрібні. Для кожної вкажіть її дисципліни та шкали рівнів: саме їх програма запропонує у профілі спортсмена. | reference page |
| `sport.ranks.hint` (changed) | Шкали рівнів: пояси BJJ (дорослі та дитячі) зі смужками, спортивні звання й розряди для греплінгу, панкратіону та MMA. Можна додати власну шкалу для нової дисципліни. | reference page |
| `sport.federations.rank_scales` | Шкали рівнів | reference page |
| `sport.federations.rank_scales_hint` | Без позначок — доступні всі шкали. | reference page |
| `sport.field.choose_federation` | Оберіть федерацію | first option |
| `sport.field.discipline_id` | Дисципліна | dependent field |
| `sport.field.weight_category_id` | Категорія | dependent field |
| `sport.field.none` | — не вказано | first option |
| `sport.deps.wait` | Спершу оберіть федерацію: з'являться її дисципліни та категорії. | before a choice |
| `sport.deps.no_categories` | Для цієї федерації ще немає вагових категорій. | empty |
| `sport.deps.add_categories` | Додати в довіднику | administrator's link |
| `sport.deps.reset_discipline` | Дисципліну скинуто: федерація {name} її не має. | note |
| `sport.deps.reset_category` | Категорію скинуто: вона належала федерації {name}. | note |
| `sport.deps.updated` | Списки оновлено для федерації {name}. | status for screen readers |
| `sport.deps.error` | Не вдалося оновити списки. Спробуйте обрати федерацію ще раз. | error |
| `sport.category.no_age` | Без вікової групи | `optgroup` |
| `sport.category.to` | до {max} кг | option |
| `sport.category.range` | {min}–{max} кг | option |
| `sport.category.over` | понад {min} кг | option |
| `sport.fee.group` | Членський внесок федерації | form group |
| `sport.fee.badge.paid` | Внесок сплачено | row badge |
| `sport.fee.badge.unpaid` | Внесок не сплачено | row badge |
| `sport.fee.badge.expired` | Строк дії минув | row badge |
| `sport.summary.unpaid.one` | {n} внесок не сплачено | block summary |
| `sport.summary.unpaid.few` | {n} внески не сплачено | |
| `sport.summary.unpaid.many` | {n} внесків не сплачено | |
| `sport.summary.paid` | внески сплачено | block summary |
| `sport.error.discipline_federation` | Ця федерація не має такої дисципліни. | validation |
| `sport.error.category_federation` | Ця категорія належить іншій федерації. | validation |
| `sport.error.category_discipline` | Ця категорія призначена для іншої дисципліни. | validation |

**Regalia — `app/modules/regalia/locale/uk.json`**

| Key | Ukrainian | Where |
|---|---|---|
| `regalia.section` (changed) | Спортивний рівень | block title |
| `regalia.titles` (changed) | Досягнення | block title |
| `regalia.titles_empty` (changed) | Досягнень ще немає | empty |
| `regalia.add_title` (changed) | Додати досягнення | button |
| `regalia.kind.title` (changed) | Титул | kind |
| `regalia.entity.athlete_title`, `regalia.trash.title` (changed) | Досягнення | change requests, trash |
| `regalia.field.federation_id` (changed) | Федерація | field |
| `regalia.flash.saved` (changed) | Запис збережено | flash |
| `regalia.grading.empty.none` (changed) | Тут з'являться активні спортсмени, у яких записано пояс. Пояс додають у профілі спортсмена, у блоці «Спортивний рівень». | grading list |
| `regalia.field.no_federation` | — без федерації | first option |
| `regalia.deps.reset_rank` | Пояс або розряд скинуто: федерація {name} має інші рівні. | note |
| `regalia.deps.updated` | Списки оновлено для федерації {name}. | status |
| `regalia.error.rank_federation` | Цей рівень не належить до шкал обраної федерації. | validation |
| `regalia.error.discipline_federation` | Ця федерація не має такої дисципліни. | validation |
| `regalia.summary.achievements.one` | {n} досягнення | block summary |
| `regalia.summary.achievements.few` | {n} досягнення | |
| `regalia.summary.achievements.many` | {n} досягнень | |
| `regalia.summary.last` | останнє: {name} | block summary |

**Other modules** (each in its own locale file)

| Key | Ukrainian |
|---|---|
| `competitions.block.results` | Результати |
| `competitions.summary.upcoming.one` / `.few` / `.many` | {n} заявка / {n} заявки / {n} заявок |
| `competitions.summary.next` | найближче: {name}, {date} |
| `competitions.summary.no_upcoming` | Заявок на найближчі змагання немає |
| `competitions.summary.results.one` / `.few` / `.many` | {n} виступ / {n} виступи / {n} виступів |
| `competitions.summary.no_results` | Виступів ще не записано |
| `teams.summary.count.one` / `.few` / `.many` | {n} команда / {n} команди / {n} команд |
| `membership.summary` | {plan} · до {date} |
| `attendance.summary` | Відвідано тренувань: {n} · {pct}% · останнє відвідування {date} |
| `restrictions.summary.none` | Активних обмежень немає |
| `insurance.summary` | {provider} · {period} |

**Hints** (`hint(key, about=…)` of the shell specification; plain text, at most 200 characters)

| # | Element | Key | Text |
|---|---|---|---|
| HL1 | List, label «Дисципліни» (only when a discipline has variants) | `athletes.hints.discipline_family` | «Загальна дисципліна знаходить і спортсменів її варіантів: «Греплінг» покаже й тих, у кого позначено «Греплінг Gi» чи «Греплінг No-Gi».» |
| HL2 | List, next to «Добірка CSV» | `athletes.hints.selection` | «Позначте спортсменів у таблиці, щоб зібрати їх в один файл CSV. Добірка особиста й зберігається, доки ви її не очистите.» |
| HP1 | Profile, title «Документи та згоди» | `athletes.hints.doc_status` | «Наявний — дані внесено. Відсутній — даних немає. Прострочений — строк дії минув. Не підтверджено — зміну подано, але ще не схвалено.» |
| HP2 | Profile, title «Федерації» | `sport.hints.federation` | «Федерація проводить змагання та має власні дисципліни, категорії й рівні. У цьому блоці — лише членство у федераціях і членські внески федерацій.» |

**Glossary (`docs/manual.md`):** add rows for the discipline names («греплінг», not «грепплінг»; the official name of a federation stays as registered), «варіант дисципліни», «блок» of the profile, the four document statuses, «федерація» against «асоціація» with their fees, «Спортивний рівень», «Досягнення», «Добірка CSV» against «Кошик».
**`tests/unit/test_terms.py`:** two new rules, each with a text it catches and one it lets through:
- `\bгрепплінг\w*` → «греплінг»;
- `федераці\w+\s*/\s*асоціаці\w+` → «федерація».

## 5. Accessibility and phone notes

- **Filters:**
  - every group is `role="group"` with `aria-labelledby` (a `legend` cannot be laid out inline with its pills);
  - pills and segments are real checkboxes and radios, so the state is announced without colour;
  - the active pill also carries a check icon.
- **«Фільтри» button:** `aria-expanded` and `aria-controls`; its count has hidden text.
- **Phone sheet:**
  - on opening, focus goes to its heading and the rest of the page is `inert`;
  - Escape and «Закрити» close it and return focus to the button;
  - the sticky foot never covers the last group (bottom padding of the foot's height).
- **Chips:** each remove control has the name of what it removes; focus after removal is defined in 2.2.
- **Results:**
  - the count line is a `status` region and announces the new number after every swap;
  - `aria-busy` during loading;
  - the error is `role="alert"`.
- **Table:**
  - `th scope="col"`; `aria-sort` on sortable headers;
  - the selection column has a hidden heading;
  - the progress button has a name with the athlete's name (keep).
- **Cards:** one link per card; badges and chips inside are plain text. «+N» has a spoken form.
- **Flags and statuses:** always icon + text + colour. Two red or two amber badges differ by the word.
- **Tabs:**
  - keep `role="tablist"`, `tab`, `tabpanel`;
  - add ArrowLeft, ArrowRight, Home and End on the tab bar;
  - the active tab is scrolled into view.
- **Blocks:** native `details` and `summary`, reachable by Tab, toggled by Enter or Space; the title is an `h2` inside `summary` (the pattern of `_progress.html`); nothing interactive inside `summary`. Screen-reader heading navigation with this pattern was not checked.
- **Document tiles:** a list (`ul`) of items with an `h3` each; the status is text; the validity is text, never colour only.
- **Dependent fields:** defined in 2.10 (stable ids, focus kept, a `status` message, `aria-busy`).
- **Touch targets** ≥ 44 px on `pointer: coarse`: every row of the sizes table.
- **390 px:**
  - no page scrolls sideways; only the club switch, the tab bar and a table opened with `view=table` scroll inside themselves;
  - inputs are 16 px (no zoom in Safari);
  - the list is row cards;
  - the profile header stacks;
  - blocks start closed except the first of a tab.
- **~820 px:** toolbar in one row; the panel is an inline card with two columns; the table hides «Клуб», «Вага», «Телефон»; the document grid has three columns.
- **Dates** always `fmt_date` (dd.mm.yyyy) with `tabular-nums`.
- **Reduced motion:** the existing global rule covers the chevron and the swaps.
- **CSP:** behaviour lives in `static/js/athletes-list.js` and `static/js/blocks.js`; no inline script, no `on*` handler, no new inline Alpine expression.

## 6. Acceptance criteria

**List: filter bar**
1. At 1280 px there is no side panel. Top to bottom: club switch, toolbar (search, «Ще фільтри», sort, view), the groups «Дисципліни» and «Статус», the results.
2. Search, «Ще фільтри», sort, the view switch and the club switch are each 40 px high at 1280 px. With a touch pointer every control of the bar, every pill, segment and chip is at least 44 px high.
3. «Ще фільтри» opens a card with «Форма», «Вікова група», «Повноліття», «Вага, кг», «Згода», «Абонемент», in this order. A second click closes it. The state survives a reload at 1280 px.
4. At 820 px the toolbar is one row and the button reads «Фільтри»; the card holds all groups starting with «Дисципліни» and «Статус». At 390 px «Фільтри» opens a full-screen sheet with «Показати результати: n»; Escape closes it and focus returns to the button.
5. A checked pill is solid accent with a check icon; an unchecked one is white. A filled weight input and a chosen «Абонемент» have an accent border.
6. Choosing «MMA», «Активний» and «Gi» shows three chips in the order discipline, status, attire. At 1280 px the button count is 1; at 820 px it is 3.
7. Removing a chip unchecks its control, updates results and address, and puts focus on the next chip's remove control, or on the button when none is left.
8. «Скинути все» clears every filter and the search text and keeps sort and view. No chips row remains.
9. The address after any change holds the same parameter names as before this work (`q`, `club`, `discipline`, `attire`, `age`, `minor`, `status`, `wmin`, `wmax`, `consent`, `sort`, `view`). Opening that address in another browser gives the same list, chips and control states.
10. `/athletes?minor=yes`, `?consent=missing`, `?status=active` and `?club=<id>` show the matching chips or club and the matching list.
11. `/athletes` without parameters shows no chips, whatever was filtered before.
12. A filter change replaces only the results: the heading does not flash, the changed control keeps focus, the results are dimmed while loading, and the count line is updated.
13. Browser Back after three filter changes shows the previous list with matching controls and chips, three times in a row.
14. The count reads «1 спортсмен», «3 спортсмени», «12 спортсменів».
15. With `ui:athletes.filter.discipline` hidden for a coach, the group is absent and `?discipline=<id>` changes nothing and shows no chip. With `ui:athletes.filters` hidden there are no groups, no button and no chips; search and sort remain.
16. A coach without `membership` read has no «Абонемент» filter; `?f.membership_state=<value>` changes nothing and shows no chip. With the right, the filter narrows the list and «Експорт CSV» gives the same athletes.
17. With JavaScript off, the «Фільтри» link opens the panel (`panel=1`), «Застосувати» applies, and chip links remove a condition.
18. A coach with one club has no club switch. An administrator sees «Усі клуби», every club and «Без клубу»; a coach with two clubs sees no «Без клубу».

**Disciplines**
19. A new installation lists exactly: «MMA», «Греплінг», «Греплінг Gi», «Греплінг No-Gi», «BJJ Gi», «BJJ No-Gi», «Панкратіон», in this order, in the filter, the athlete form and «Налаштування» → «Дисципліни».
20. After the update of an installation with untouched defaults: the same seven; athletes who had «Grappling (No-Gi)» now have «Греплінг No-Gi»; groups, rank awards and weight categories that pointed to it still do.
21. A club that renamed «Grappling (No-Gi)» keeps its name, colour and order. A club that switched it off gets «Греплінг» and «Греплінг Gi» switched off. A club that changed its attire keeps that row as the general discipline and gets the two variants.
22. Running the update twice changes nothing the second time.
23. The filter «Греплінг» finds athletes marked «Греплінг», «Греплінг Gi» or «Греплінг No-Gi». «Греплінг Gi» finds only those marked «Греплінг Gi». «Форма: No-Gi» finds «Греплінг No-Gi» and «BJJ No-Gi», not the general «Греплінг».
24. The hint next to «Дисципліни» opens by click and by Enter, and is absent when hints are off or no discipline has variants.
25. The reference page shows «Варіант дисципліни «Греплінг»» under the two variants.
26. An athlete marked only «Греплінг No-Gi» is offered the federations listed for grappling in «Федерації».

**List: results**
27. Table at 1536 px: selection, «Спортсмен», «Вік», «Клуб», «Дисципліни», «Вага», «Телефон», «Статус», action. At 1280 px without «Телефон» (the phone is on line 2 of the name cell for those with `athlete.contacts`). At 820 px without «Клуб», «Вага», «Телефон».
28. An athlete with four disciplines shows two chips and «+2» in the table and on a card. An athlete with three flags shows two and «+1».
29. Every flag is a badge with an icon and text. A minor without a consent shows «Без згоди» only to a viewer with `athlete.documents`; an active restriction shows its label only to a viewer with `athlete.restriction`.
30. Clicking «Вік» sorts by age and shows an arrow; a second click reverses; the sort `select` shows the same choice; `aria-sort` is set. The default is «Прізвище А–Я».
31. At 390 px the list is one column of row cards (photo 56 px, name, «нік» · age, chips in at most two lines, flags). There is no view switch, no checkbox, and the page does not scroll sideways.
32. With the export right, checking a row adds the athlete to «Добірка CSV» and the header link shows the new count without a reload. Unchecking removes. The header checkbox adds the page. The state survives a reload. The 501st athlete is refused with the existing text and the checkbox returns.
33. Without the export right there is no selection column, and `POST /athletes/csv/select` answers 403.
34. Pages: 24 per page; «Далі» keeps the filters, adds `page=2`, and moves focus to the count line.

**List: empty, loading, error**
35. A club without athletes: «Спортсменів ще немає» with «Новий спортсмен» and «Імпорт» for a user who may create; the other text and no buttons for a read-only coach.
36. Filters that match nobody: the chips stay, the card reads «За цими умовами нікого не знайдено.» with «Скинути фільтри», which restores the full list.
37. A coach without an assigned club: «Вам ще не призначено жодного клубу», no filter bar, no «Новий спортсмен», no «Імпорт».
38. The administrator's empty trash reads «У кошику немає спортсменів.»
39. With the server stopped, changing a filter keeps the old results and shows the error alert with «Повторити»; after the server returns, «Повторити» shows the results.

**Profile: structure**
40. The header is one card across the content width at 1280, 820 and 390 px, with photo, name, chips, «Вік», «Вага» and «Редагувати». There is no sticky side column. The page has exactly one «Редагувати» for the core record.
41. The header has no «у клубі з …», no «Історія прогресу» button and no alert boxes. A minor without a consent or without an emergency contact has the matching badge under the chips; activating it opens the tab and scrolls to the block.
42. An administrator with all modules sees the tabs, in order: «Огляд», «Тренування», «Здоров'я й документи», «Спорт», «Змагання», «Зв'язок», «Історія». There is no «Оплата» and no «Спорядження».
43. `?tab=payments` opens «Тренування». `?tab=health` opens «Здоров'я й документи». An unknown value opens «Огляд».
44. Each tab holds the blocks of the table in 2.7 in that order.
45. Collapsed by default at 1280 px: «Федерації», «Досягнення», «Вага», «Медична довідка», «Страхування», «Історія змін». «Травми та обмеження» is open only for an athlete with an active restriction.
46. A collapsed block shows its summary in one line. Examples: «IBJJF, AJP · 1 внесок не сплачено»; «{тариф} · до 03.04.2026 · Залишилось 3 з 8» with the state badge. An empty block shows its empty text as the summary.
47. Closing «Відвідуваність» on one athlete leaves it closed on another athlete and after a reload in the same browser, and not in another browser.
48. Saving a federation record returns to the tab «Спорт» with «Федерації» open and in view, although it is closed by default.
49. At 390 px the tab bar is one row that scrolls sideways with the active tab in view; only the first collapsible block of a tab is open.
50. A block is toggled by Enter and by Space on its head. The summary contains no link or button.
51. Printing the profile page from the browser shows every block's content. «Друк» opens the same A4 sheet as before.
52. A coach with the propose level for contacts, after proposing a new phone, sees «очікує схвалення» next to «Телефон» and the request in «Зміни, що очікують схвалення». After approval both are gone.
53. A proposed new belt shows «На схваленні: 1» in the head of «Спортивний рівень».

**Documents and consents**
54. The block shows three tiles of equal height in one row at 1280 and 820 px and in one column at 390 px: «Особистий документ», «Спортивний паспорт», «Згода». The consent and identity cards of the old layout are gone.
55. Each tile shows a status badge with an icon and a word. Screenshots in greyscale still tell the four statuses apart.
56. Athlete with an ID card valid until 31.12.2027: «Наявний», «ID-картка · до 31.12.2027». Valid until yesterday: «Прострочений» and «Строк дії минув …». Valid until today: «Наявний» and «Строк дії закінчується сьогодні». Valid for 12 more days: «Наявний» and «Закінчується через 12 днів».
57. A child with only a birth certificate number: «Наявний», «Свідоцтво про народження · без строку». Nothing filled: «Відсутній», «Дані не внесено».
58. Consent given with a date and a scan: «Наявна», «від … · без строку», «Переглянути скан» opens the file. Without a scan: «скан не додано» and, for an editor, «Додати скан». A minor without a consent: «Відсутня» and «Обов'язково для неповнолітніх».
59. A coach with the propose level for `athlete.identity` enters a passport for an athlete without one: the tile reads «Не підтверджено» with «Зміна очікує схвалення» and «Відкрити запит». After approval: «Наявний». After rejection: «Відсутній».
60. The same proposal for an athlete with a valid document leaves «Наявний» and adds the note «Зміна очікує схвалення».
61. A read-only coach sees statuses, dates, «Реквізити», «Переглянути скан» and «Бланк згоди», and no «Змінити», «Внести дані» or «Додати скан».
62. No tile shows a document number. «Реквізити документів» is closed by default and holds the numbers.
63. «Медична довідка» and «Страхування» are blocks under the grid with a status badge in the head. They are not tiles.

**Federations and sport level**
64. «Федерації», «Спортивний рівень» and «Досягнення» are three separate collapsible blocks. No interface text reads «Федерація / асоціація» or «Федерації та внески». Nothing in «Федерації» mentions an association.
65. In «Додати членство» the first field is «Федерація» with «Оберіть федерацію». Before a choice, the line «Спершу оберіть федерацію…» is shown instead of the dependent fields.
66. Choosing IBJJF shows «Дисципліна» with «BJJ Gi» and «BJJ No-Gi» only, and «Категорія» with the IBJJF categories only, grouped by age group, without a page reload. Focus stays on «Федерація».
67. Choosing «BJJ Gi» narrows «Категорія» to categories of that discipline or without one.
68. After choosing a category for IBJJF, switching to AJP empties «Категорія» with «Категорію скинуто: вона належала федерації IBJJF.» and keeps «BJJ Gi».
69. A federation without categories shows «Для цієї федерації ще немає вагових категорій.»; the administrator also sees «Додати в довіднику».
70. A request that sends a category of another federation is refused with «Ця категорія належить іншій федерації.» and nothing is saved.
71. The saved record shows discipline and category in its row, and opens with them selected.
72. In «Додати пояс, смужку або розряд», choosing IBJJF limits «Пояс / розряд» to the belt scales and «Дисципліна» to BJJ. Choosing ВФГУ limits it to «Спортивні звання та розряди». «— без федерації» lists everything.
73. The reference page «Федерації» has «Шкали рівнів» per federation; unchecking a scale for IBJJF removes its ranks from the form of criterion 72.
74. A coach with the propose level uses the same forms; the record appears only after approval.

**Access: the refused side**
75. A coach without `athlete.identity` and `athlete.documents`: the profile HTML has no `data-doc-tile` and no `id="documents"`. With only `athlete.documents`: only the consent tile, no «Реквізити документів». `GET /athletes/{id}/consent-doc` without `athlete.documents` answers 403.
76. A coach without `athlete.federation`: no `data-block="federations"` in the HTML; `GET /athletes/{id}/federations/fields?federation_id=…` answers 403. The same for `athlete.regalia` with the blocks `regalia` and `achievements` and with `/athletes/{id}/ranks/fields`.
77. A read-only coach for `athlete.federation` sees the block without forms; the `…/fields` address answers 403.
78. For each other block of 2.7: a coach without its resource gets no `data-block="<key>"`. A tab left without blocks is not in the tab bar and has no panel.
79. A module switched off for coaches, or its section hidden in «Інтерфейс», removes its blocks for the coach and keeps them for the administrator.
80. A coach of club A opening `/athletes/{id}` of an athlete of club B gets the existing "not found" answer; the same for both `…/fields` addresses.
81. `GET /athletes` with the header `HX-Target: results` answers 403 for a user without `athlete.core.read`, with no athlete name in the body.
82. A cabinet account gets 403 for `/athletes`, `/athletes/{its own athlete id}`, both `…/fields` addresses, `/athletes/{id}/consent-doc` and `POST /athletes/csv/select`. The pages under `/my` contain no `data-block`, `data-doc-tile` or `data-filter-chips`.

**General**
83. Every criterion that names a look holds in the light and in the dark theme.
84. Text and badge contrast of the new elements measures at least 4.5:1 in both themes.
85. All new controls work by keyboard alone, with a visible focus outline.
86. `tests/unit/test_terms.py`, the locale tests and the hint-key test pass.

## 7. Development tasks

One preparatory task, then five tasks that share no file, then documentation.

**AP0 Foundation** (first, alone; main looks the same to the user)
- Locale files: every key of section 4 (new, changed), and the removed keys once their last user is gone. After AP0 nobody else edits locale files; a correction goes through the coordinator.
- `app/modules/athletes/extensions.py`: `BlockStatus`, `BlockSummary`, the three new `ProfileSection` fields.
- `app/core/reports.py`: `ReportFilter.list_filter`.
- A mechanical split of `athletes/router.py`, with no change of behaviour:
  - `views.py`: `AthleteView`, `STATUS_COLORS`;
  - `list_routes.py`: the list and the export;
  - `profile_routes.py`: profile, progress, photo, consent file, weight, delete, restore, purge;
  - `router.py` keeps create and edit, the reference pages and the API;
  - `__init__.py` includes the routers in the same order.
- `PROFILE_TABS` with the new keys and the alias `payments` → `training`.
- Stubs with the final names:
  - `athletes/disciplines.py`: `expand_ids`, `codes_with_parents`, both returning their input;
  - `athletes/documents.py`: `tiles`, returning nothing;
  - `athletes/_block.html`: the macro, rendering today's card;
  - `athletes/_status.html`: the final `status_badge`;
  - `athletes/_documents.html`: today's consent and identity cards, moved unchanged;
  - `athletes/_filters.html`: the final macros `filter_group`, `filter_pill`, `filter_segment`;
  - empty `static/js/athletes-list.js` and `static/js/blocks.js`, with their script tags.
- `static/src/app.css`: the corrections of section 3 and the two imports.
- `docs/manual.md`: the glossary rows. `tests/unit/test_terms.py`: the two rules.

**D. Disciplines**
- Owns: `athletes/models.py`, `athletes/service.py`, `athletes/schemas.py`, `athletes/disciplines.py`, `athletes/migrations/athletes_0006_discipline_variants.py`, `templates/athletes/disciplines.html`, `athletes/exchange.py` and `athletes/importer.py` (check that a package or a CSV naming «Grappling (No-Gi)» still finds its discipline).
- Tests: the migration cases of criteria 20–22, the family rule.

**L. List**
- Owns:
  - `athletes/list_routes.py`, `athletes/queries.py`, `athletes/reports.py` (`report_filters`), `athletes/basket.py`;
  - `templates/athletes/list.html`, `_results.html`, `_filters.html`, `_filter_count.html`, `_filter_reset.html` (removed), new `_chips.html`, `_athlete_card.html`, `_basket_button.html`;
  - `static/js/athletes-list.js`, `static/src/athletes-list.css`;
  - one flag in `membership/reports.py`.
- Tests: new `tests/api/test_athletes_list.py`; the list lines of `e2e/test_smoke.py` and `e2e/test_phone.py`.
- Needs: `disciplines.expand_ids` (the stub is enough to build); the `hint` macro.

**P1. Profile structure**
- Owns:
  - `athletes/profile_routes.py`, `athletes/records.py` (`pending_count`);
  - `templates/athletes/profile.html`, `_block.html`, `_profile_sections.html` (removed);
  - `static/js/blocks.js`, `static/src/profile.css`;
  - in each of `groups`, `attendance`, `membership`, `competitions`, `teams`, `medical`, `insurance`, `restrictions`, `profiles`, `messages`, `portal`, `telegram_hub`, `mail`: the `ProfileSection` arguments in `__init__.py` and a new `summary.py`;
  - the split of `competitions/_section.html` into `_registrations.html` and `_results.html`, with the anchors of their record routes.
- Tests: `tests/api/test_profile_tabs_widgets.py`; new tests for blocks, summaries and the refused side.
- Needs: `_documents.html` and the `sport` and `regalia` blocks only as they are on main; they keep working through the defaults.

**P2. Documents and consents**
- Owns: `athletes/documents.py`, `templates/athletes/_documents.html`.
- Tests: new `tests/api/test_athlete_documents.py` (the status table, the permission cases).
- Needs: the `hint` macro; `status_badge` (AP0).

**P3. Federations and sport level**
- Owns: everything under `app/modules/sport/` and `app/modules/regalia/` except their locale files: models, the migration `sport_0002`, services, routers (the two `…/fields` routes), templates, seeds, the `ProfileSection` registrations and summaries of the three blocks.
- Tests: new tests for the dependent fields, the server checks, the access rule.
- Needs: `disciplines.codes_with_parents` (the stub is enough to build).

**E. Documentation and sweep** (last)
- Manual chapters `10-athletes`, `12-athlete-profile`, `45-reference-lists`, `50-grading`, and their pictures.
- `docs/architecture.md` (the `athlete.profile_section` row, the list filter flag), `docs/adding-a-module.md` (block fields, summary, list filter), `docs/interface.md`.
- `CHANGELOG.md`, `STATE.md`.
- A run of the e2e suite at 1280, 820 and 390 px in both themes.

**Contract between the tasks** (names fixed by AP0)

| Name | Owner | Used by |
|---|---|---|
| `block(key, title, icon, collapsible, open, summary)`; `BlockSummary`, `BlockStatus` | P1 | P2, P3, modules |
| `status_badge(tone, text, icon)` | AP0 | P1, P2, P3, L |
| `documents.tiles(athlete, view, pending, today)`; template `athletes/_documents.html` | P2 | P1 (one include) |
| `disciplines.expand_ids(session, ctx, ids)`, `disciplines.codes_with_parents(disciplines)` | D | L, P3 |
| `filter_group`, `filter_pill`, `filter_segment` | L | later lists |
| `ReportFilter.list_filter` | AP0 | L, modules |
| `records.pending_count(...)` | P1 | P3, modules |
| `AthleteView` in `athletes/views.py` (frozen after AP0) | AP0 | L, P1, P2 |
| List hooks: `data-filter-toggle`, `data-filter-panel`, `data-filter-group`, `data-filter-count`, `data-filter-chips`, `data-filter-remove`, `data-filter-reset`, `data-results-count`, `data-athlete-flag`, `data-sort-set`, `data-select-athlete`, `data-select-page`, `data-empty`, `data-view`; existing `data-guide` values | L | tests, tours |
| Profile hooks: `data-profile-head`, `data-tabs`, `data-tab`, `data-tab-panel`, `data-block`, `data-block-summary`, `data-block-pending`, `data-field-pending`, `data-doc-tile`, `data-doc-status`, `data-doc-details`, `data-deps` | P1, P2, P3 | tests |

**Order of merging**
- Shell first: T2.0 before AP0 (it brings the `hint` macro, the `app.css` corrections and the import pattern). Shell B before L and D (B edits `athletes/queries.py` and `athletes/service.py`, removes `quick.py`, and brings the placeholder keys). P1, P2 and P3 need only T2.0.
- Then AP0 → D, L, P1, P2, P3 in any order, each rebased on main → E.
- If they are reviewed one after another: P1 first (the other blocks are easier to check in the final frame), then P2, P3, D, L.
- No test file is shared between two tasks.

## 8. Open questions for the coordinator

1. **«AGP».** The reference list has no federation with this name; the closest is «AJP» (Abu Dhabi Jiu-Jitsu Pro). This spec uses IBJJF and AJP as the examples. Recommended: ask the owner. If AGP is another organisation, the club adds it in «Федерації» and nothing else changes.
2. **The tab «Оплата» disappears**; the membership with its payments moves to «Тренування». Recommended: accept. A payments tab can return in stage 8 if tournament fees or other payments need a home; the key `payments` stays an alias until then.
3. **Design-system corrections with a wide effect** (section 3): the checked pill becomes solid accent on every screen (reports, exchange, teams, sharing, the athlete form, the shell's search scope); interactive pills, segments and tabs become 44 px on touch devices everywhere; muted badges get darker text. Recommended: accept, as 3.1 asks for one look. The alternative is a filter-only variant, which leaves two looks of one control.
4. **The profile header replaces the sticky photo column** (2.6). The photo is smaller (160 px), and the blocks and tabs get the full width. Recommended: accept. If the owner wants the large photo column back, the tab bar loses its icons below 1440 px and the document grid stays at three narrow tiles.
5. **Medical certificate and insurance policy are not tiles** of the documents grid (2.9). Recommended: accept now and decide again with 9.2 in stage 3, when health data gets its "admitted / not admitted" statuses.
6. **Three additive data changes in `sport` during stage 2** (`Federation.rank_scales`, discipline and category on a federation record), although stage 7 reworks federations and associations. Recommended: accept; they are nullable and do not constrain stage 7. Without them only the level form can be narrowed by a federation, and "categories" would have nothing to choose.
7. **Selection for «Добірка CSV» in the table** needs one new route. Recommended: accept. It can be dropped (criteria 32 and 33, hint HL2) without touching anything else.
8. **Variants of the club's own disciplines.** The relation is set for the built-in grappling only and shown read-only. Recommended: no editing now; add a field on the reference page if a club asks.
9. **Status words agree with the document's gender** («Згода — Наявна»), while the owner named the masculine forms. Recommended: agree the gender; the four statuses stay the owner's.
10. **Scans of the personal document and the sport passport** are not stored today and this spec adds none; the only scan is the consent. Recommended: decide in stage 3 (privacy) whether the club should keep copies of identity documents at all.
11. **A documents card in the cabinet** is defined (2.9) but not built. Recommended: build it with 12.5.
12. **«BJJ» or «БЖЖ».** Discipline names use «BJJ» (the owner's word); six older texts say «БЖЖ» («Пояси БЖЖ», «Пояс БЖЖ»). This spec changes only `sport.ranks.hint`. Recommended: one name, «BJJ», in a later terms sweep.

## 9. Coordinator's decisions (16.12.2026)

1. «AGP»: asked of the owner (question Q10 in `STATE.md`). Until he answers the spec's examples (IBJJF, AJP) stand; nothing in the tasks depends on the answer.
2. The tab «Оплата» goes; the membership and its payments move to «Тренування»; `payments` stays an alias. Accepted.
3. One look of pills, segments and tabs everywhere (solid accent when checked, 44 px on touch devices, darker muted badges). Accepted. These corrections belong to `static/src/app.css`, which is owned by task S2.T1: S2.T1 makes them, AP0 adds only its two imports after S2.T1 is merged.
4. The profile header replaces the sticky photo column. Accepted.
5. Medical certificate and insurance policy are not document tiles now; decided again with 9.2 in stage 3. Accepted.
6. The three nullable data changes in `sport` are accepted.
7. Selection for the CSV export in the table (one new route) is accepted. Its words follow the owner's approved wording W-3: «Експорт списку (CSV)», «Вибрані для експорту», «Експорт цього спортсмена», «Додати до вибраних».
8. No editing of variants of the club's own disciplines now. Accepted.
9. Status words agree with the document's gender. Accepted; for the consent the owner's approved wording W-24 applies: «Згода: наявна» / «Згода: відсутня».
10. Scans of identity documents: decided in stage 3 (privacy). Accepted.
11. The cabinet's documents card is built with 12.5. Accepted.
12. «BJJ» or «БЖЖ»: asked of the owner (question Q11); default «BJJ».

**Words.** The owner approved the 24 replacements of the UI audit (W-1…W-24) on 16.12. Where a text of section 4 of this spec differs from them (W-1 «Усі спортсмени», W-2 «Видалені», W-3, W-5 «Одяг» and «Вік», W-6 «Пояси та розряди», W-7 «Вибув» and «На паузі», W-18 «до 18», W-19 plural forms, W-20 decimal comma), the approved word wins. Task S2.W (word replacements) runs before AP0; AP0 writes its keys on top of it.

**Task names and order in `STATE.md`.** The tasks of section 7 are recorded as S2.AP0 (foundation), S2.AD (disciplines), S2.AL (list), S2.AP1 (profile structure), S2.AP2 (documents and consents), S2.AP3 (federations and sport level), S2.AE (documentation). Order: S2.0 → S2.W and S2.T1 → S2.AP0 → S2.B (it edits `athletes/queries.py` and `athletes/service.py`) before S2.AL and S2.AD; S2.AP1, S2.AP2, S2.AP3 in parallel after S2.AP0 → S2.AE.