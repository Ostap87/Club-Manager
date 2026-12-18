# Sport Club Manager — UI/UX audit report (main @ `fe83b83`)

## 0. Scope, method and limits

**Where the artefacts are.** The scripts, measurements and 713 screenshots of the audit were kept
outside the repository, on the coordinator's machine (called `A\` below; screenshots in
`A\shots\`, measurements in `A\data\*.json`). They are working material: every finding
below names the page, the width and the template, so it can be reproduced.

**What was covered.**
- Administrator: 123 URLs at 1280, 820 and 390 in light; all 123 at 1280 dark; 15 main ones at 390 dark.
- Coach: 10 URLs at three widths.
- Cabinet (parent): 12 URLs at three widths, plus dark at 1280 and 390.
- Signed out: `/login`, `/offline`, `/login/2fa` (redirects).
- Interactive probes: keyboard order, focus styles, four dialogs, the drawer, form errors on 10 forms, a slow network, offline, double submit.
- 713 screenshots; I looked at about 40 myself, the rest are measured only.

**Not covered.**
- `/password/forgot`, `/password/reset/…`, `/invite/…`, `/setup` returned 404 in the demo, so those pages were not seen.
- The athlete profile as a coach: the demo coach "taras" has no athletes (404). Role dependence is judged from `athletes/router.py:654-659` and the template.
- Print pages (`/athletes/{id}/sheet`, consent form, `/teams/{id}/print`), single help chapters (my "help-chapter" slug opened `/help/print`), and Telegram / mailbox detail pages.

**How to read the measurements.**
- Contrast is WCAG 2 ratio from computed colours, with semi-transparent layers composited over the flat page colour (`#f5f5f7` / `#0c0c12`). Blur and the faint background tints are ignored; gradients are reported at their worst stop. Text over photos is not reliable.
- Touch sizes come from Playwright's touch emulation (`pointer: coarse` was active: `.btn` measured 44 px).
- Native date fields showed `mm/dd/yyyy` and native validation bubbles were in English because headless Chromium has an English UI. That is a risk for users with a non-Ukrainian browser, not a confirmed defect.

Template paths are shortened: `athletes/list.html` means `app/modules/athletes/templates/athletes/list.html`; `core/…` means `app/core/templates/core/…`.

---

## 1. Inventory of sizes actually in use

Measured at 1280 light unless noted; counts are on-screen instances across the 123 admin pages.

| Element | What is in use (px) | Where it differs | Proposed single value |
|---|---|---|---|
| `.btn` primary / ghost / danger | 36 high, padding 8/14, 14 px/500, radius 12, icon 16 | — | 36 |
| `.btn-secondary` | **38** (the 1 px border adds 2 px), 65 instances | Mixed in one row: `/athletes` header is 36, 38, 36, 38, 36; also `/membership`, `/admin/users` | 36: give every `.btn` a transparent 1 px border, or `h-9` |
| `.btn` one-offs | 32 (`/athletes/{id}?tab=sport` weight "+"), 34 (`/membership/summary`, `/messages`), 24–26 (`btn btn-ghost px-2 py-1`, 18× on `/teams/{id}`) | `teams/team.html`, `teams/_member_row.html`, `athletes/profile.html` | 36; in tables use a small icon button |
| `.btn-sm` | ghost 28 (184×), primary 28 (24×) or 30 when stretched (home, `/telegram*`), secondary 30 (157×), 34 (`/lessons`), 36–38 (`/medical` «Довідка» 42×, `/mail`); radius 8 | Everywhere | 32 (`h-8`), 14 px text as the touch rule already does, radius 8 |
| Icon buttons | `.btn-icon` 36×36 with 20 px icon (484×); with 16 px icon (25× on `/admin/coaches`, profile sport, `/notifications/rules`); `btn btn-sm btn-icon` 36 with 16 px icon (156× on `/medical`, `/membership`); `.copy-btn` 24×24/14; `.nav-pin` 28×28 | Lists vs top bar | `.btn-icon` 36/20 everywhere; a `.btn-icon-sm` 32/16 for table rows; copy button 28 (44 on touch) |
| Text `.input` | 38 | — | 40 (`min-height: 2.5rem`) |
| `select.input` | **37** (219×) | Every select is 1 px shorter than the input beside it (`/athletes` toolbar 38 / 37 / 36) | 40 |
| Date / time / file | date 38; time 38.7; file 38, 46 (`athletes/form.html` consent scan), 34 (profile health upload) | — | 40 |
| Shrunk fields | `py-1` 29–30 (`/teams/{id}`, `/admin/cloud`, `/helpers/access`), `h-8` 32 (`/tournaments/{id}`), `py-1.5` 33–34 (`/lessons`, `/shop/orders`), `.level-select` 33 with radius 8 | In-table editing | One `.input-sm` 32, radius 12 |
| Textarea | 10 heights: 58, 78, 98, 112, 118, 128, 138, 192, 218, 298 | Per template `min-h-*` / rows | Two: about 88 (3 rows) and about 190 (long text) |
| Checkbox | `.checkbox` 16 (216×); raw 13 (`/admin/cloud`, `/helpers`, `/helpers/new`, `/mail`, mailbox); `size-3.5` 14 (106× `/admin/federations`, `/helpers/new`); bare `size-4` (`/teams/{id}`, `/tournaments/{id}`); `size-7` 24 (attendance sheet) | — | `.checkbox` 16 (20 on touch) everywhere; a `.checkbox-lg` 28 for attendance |
| Switch | 44×24 | Consistent | Keep |
| Card radius | 20 everywhere | Consistent | Keep |
| Card padding | 20 (297×); 24 (29×: `/account/password`, `/account/2fa`, `/admin/users/{id}`, `/club`, `/club/edit`, `/dashboard/customize`…); 16 (23×: home tiles, audit, form photo card); 12 (12×: schedule days, mail, permissions); `p-7` 28 (10 template uses); 0 (108 table cards) | — | 20 content, 16 tiles, 0 tables; drop 12 / 24 / 28 |
| Title inside `p-0` cards | Four paddings: `p-5 pb-3`, `px-5 pt-5`, `px-5 pt-4 pb-2`, `p-4 pb-2` | `/athletes/{id}/account`, `/admin/coaches`, `/admin/ranks`, `/messages` | One `.card-header` (20 / 20 / 12) |
| Gaps between cards | 24 (69 pages), 16 (34 pages), 12 (5 pages: `/`, `/schedule`, `/admin/permissions`, `/changes`), 20 (`/mail/compose`); the home page uses 12 and 16 together | — | 16 inside a grid, 24 between page sections |
| Page padding | 32 / 24 / 16 at 1280 / 820 / 390 | Consistent | Keep |
| `.badge` | 20 high, 12 px/500; 24 with a 20 px icon (`/tournaments/{id}`); 18 (`/admin/notifications`, `/admin/telegram`) | — | 22, icon 14 |
| `.chip` | 20 high, 12 px/**600**; 30 when stretched in a flex row (`/schedule/groups`, `/teams`) | Weight differs from badge | Same as badge (22, 500); `self-center` |
| `.pill` | 30; 34 (`/exchange`); 46–62 when the text wraps (`/reports`); 600 weight in `/admin/federations` | — | 32 (44 on touch), `max-w-full truncate` |
| Tab-like controls | `.tab` 36; `.subtab` 38; `.segmented-item` 32 (28 for the icon view switch; 52–92 when labels wrap on `/reports`); club tabs on `/athletes` are a private copy (32); `/insurance` tabs 46 (count on a second line) | Four components for one job | 36 everywhere (44 on touch); club tabs become `.segmented` |
| Icons | In buttons 16 (645×) but 20 in 4 (`/account/2fa`, `/changes/{id}`); card titles 20 (190×) but 16 in 7; breadcrumb 16 (31×) but 20 (13×, profile and athlete form); empty-state **20** although `.empty-state svg` says 32 | The size class from `icon()` in `core/partials/_icons.html` wins over the component rule | Buttons / tabs 16, badge 14, icon button and card title 20, empty-state 32 |
| Table rows (`.table`) | `th` 36.5 (52.5 when the header wraps on `/membership`); rows 45–107 (107 on `/membership`, 101 on `/grading`, 133 in the athlete table) | Names wrap to 3 lines plus a chip | Avatar plus two-line cell, about 56 |
| Tables not using `.table` | 5 of 52: `competitions/results.html:50`, `tournament.html:111`, `_weight.html:23`, `regalia/grading.html:113,141`; cell paddings 8/12, 10/20, 6/12; `th` weight 500 or 700 | — | `.table` / `.table-compact` |
| Page title | h1 28 px/600 on 113 pages; profile 36 (30 on phone) with a gradient; `/athletes/{id}/progress` h1 is 14 px; 404 page 20 | `athletes/progress.html`, `core/error.html` | 28 everywhere; the profile name may stay larger |
| h2 | `.card-title` 14/600 (202×); 16/600 (24×: `/admin/interface`, `/messages/announcements`); 16/400 (schedule days); `.section-title` 12 uppercase | — | `.card-title` 14/600 or `.section-title` only |
| Key–value pairs | Profile uses a private `kv` macro (12 px uppercase label, 15.2 px value); CSS has `.kv` (14 px label) | `athletes/profile.html:13-18` vs `app.css` `.kv` | One `.kv` |
| Avatar | 36 default; 32 (`/insurance`); 36 / 40 in athlete lists; 56 home | — | 36 lists, 56 headers |
| Empty-state | Padding 48/24 (8×), 24/24 (`py-6`, 6×), 64/24 (`/mail`) | — | Two variants: page (48) and in-card (24) |
| Dialog | `.dialog` radius 24, padding 24; the payment dialog is a `.card` (radius 20, padding 20) | `membership/_macros.html:19-26` | `.dialog` |

---

## 2. Findings per requirement

Priority: **H** blocks or misleads, **M** clearly worse than intended, **L** polish.

### 3.1 General

**Already satisfied.** One palette and one set of component classes; card radius and page paddings are consistent; skip link; icon-only buttons have accessible names (none found unnamed); a labelled field everywhere I measured; two themes; touch rules give 44 px buttons and 16 px field text on a phone; no sideways page scroll except one page.

**Not satisfied.**
- **R31-1 (H)** Sizes are not unified — see section 1. Source: `static/src/app.css` plus about 30 templates that override sizes with `py-1`, `h-8`, `px-2`. Fix: section 1 values in `app.css`, then remove the per-template overrides.
- **R31-2 (H)** Contrast failures — section 4 (A1–A10).
- **R31-3 (H)** Double submit — ST-1.
- **R31-4 (H)** Keyboard on tablet and phone — A11, A12.
- **R31-5 (M)** Form errors do not move focus — ST-3.
- **R31-6 (M)** Loading has no indicator — ST-2.
- **R31-7 (M)** Empty states are inconsistent — ST-5 to ST-7.
- **R31-8 (M)** Names, actions and dates — section 7.
- **R31-9 (M)** Duplicates — section 3.

### 3.2 Logo

**Already satisfied.** The club name is at the top left of the sidebar (`core/layout.html:54-63`); the manifest uses the club name; PWA icons and an apple-touch icon exist.

**Not satisfied.**
- **R32-1 (H)** every page · all widths. There is no club logo: a generic shield (40×40, `bg-brand`) is shown for every club and nothing can be uploaded. `/club/edit` has no logo field (fields are «Назва клубу», «Коротко про клуб», «Історія», «Адреса», …). Screenshot `admin-1280-light\home.png`. Source: `core/layout.html:55-57`, `clubinfo/form.html`. Fix: add an optional logo upload to `/club/edit`; when absent, generate an icon from the club initials on `bg-brand`; `layout.html` renders it through a template global, the same way as `quick_search`.
- **R32-2 (M)** 390 and 820. The top bar shows only the text «Garda» (46×24 px link), no icon. Screenshot `probe\home-390.png`. Source: `core/layout.html:39`. Fix: logo 28 px plus name, link at least 44 px high.
- **R32-3 (M)** The browser tab icon is not the app icon. `static/img/favicon.svg` is a **green** shield (`fill="#059669"`), a colour outside the palette, while `icon-192.png` and `icon-512.png` are the blue-violet-pink shield. Fix: redraw `favicon.svg` with the brand gradient; later serve the club icon.
- **R32-4 (L)** `/login`. Shows «Sport Club Manager» and the generic shield, not the club. Screenshot `probe\login-1280.png`. Source: `core/login.html`, `core/auth_shell.html`. Fix: club logo and name once R32-1 exists.

### 3.3 Home page

**Already satisfied.** Greeting «Вітаємо, Олена Коваль» with the role; date «середа, 16 грудня» by the club's time zone; actions by role (administrator: «Відмітити відвідуваність», «Додати спортсмена», «Новий абонемент»; coach: the first two); each user chooses their blocks («Налаштувати головну»); guided tours behind «?» work on touch (44×44 button).

**Not satisfied.**
- **R33-1 (H)** `/` · 1280. Five fact tiles sit in **one row** (178×206 each); the requirement is rows of three and two. Text wraps to 5 lines in a 178 px tile. Screenshot `admin-1280-light\home.png`. Source: `dashboard/index.html:27` (`xl:grid-cols-5`). Fix: `lg:grid-cols-6` with `col-span-2` (three per row) and `col-span-3` for the last two when there are five; `lg:grid-cols-4` when there are four.
- **R33-2 (H)** `/` · all widths. Tiles are not one size.
  - 1100: 244×150 and 244×110.
  - 820: 380×130, 380×110, 380×86 in a 2 + 2 + 1 layout.
  - 390: heights 130, 86, 110, 110, 86.
  - Widgets (11 for the administrator) by row at 1280: 218, 178, 270, 150 high, plus «Перші кроки» 936×431.
  - Screenshots `probe\home-820.png`, `probe\home-1100.png`. Source: `dashboard/index.html:27-56` and each module's `_widget*.html`.
  - Fix: fixed tile height (`min-h-[7.5rem]`, list clamped to 2 lines); widgets `h-64` with inner scroll or "ще N"; first steps folded once 4 of 5 are done.
- **R33-3 (H)** No short hints for unclear elements. The only hints are `title` attributes (30 on the home page, 26 of them on elements with no visible text), which do not exist on touch. The per-user on/off switch for tours is rendered only when the server option is on (`core/partials/_help.html:28`); in the demo the «Підказки» dialog has no switch. Fix: a small "i" popover component for tile and widget titles, plus a per-user «Показувати підказки» switch in the user menu, not tied to `settings.tours_auto`.
- **R33-4 (M)** The main actions are the smallest buttons in the app: `btn-sm`, 30 px high, 12 px text. Source: `dashboard/index.html:21`. Fix: normal `.btn`; on a phone a 2-column grid of full-width buttons.
- **R33-5 (M)** Only three quick actions for the administrator, and they cannot be customised. Fix: add «Прийняти оплату» (`/membership?tab=debtors`) and «Розклад»; make them part of `/dashboard/customize`.
- **R33-6 (M)** 1280. Names are cut in widgets 301 px wide: «Атаманчук Пана…», «Весняни…», «Масляк Н…» (8 truncated strings). Source: `restrictions/_widget.html`, `competitions/_widget_upcoming.html`, `_widget_weight.html`. Fix: badge on the second line; two columns of widgets at 1280.
- **R33-7 (L)** The h1 is «Сьогодні» while the menu and the browser title say «Головна».
- **R33-8 (L)** 390. The page is 3774 px long; the avatar is on its own row. Fix: avatar inline with the greeting; widgets as folded `.fold` cards on a phone.

### 3.4 Search

**Already satisfied.** Ctrl+K works in a Cyrillic layout; it finds by last name, first name, nickname («Спорт» finds «Ващенко Дарина «Спорт»») and phone digits; it respects rights; arrows and Enter work; an empty result has a text; on phone and tablet the search icon is at the top right.

**Not satisfied.**
- **R34-1 (H)** every page · 1280. The search box is at the top **left** of the content (x 312–600, 288×40). Source: `core/layout.html:112-117`. Fix: move it into the right-hand group, before the bell.
- **R34-2 (H)** It searches athletes only («Пошук спортсмена»); there is no choice of what to search. Source: `athletes/quick.py`, `athletes/_quick_dialog.html`. Fix: a core registry of search providers; a `.segmented` row in the dialog («Спортсмени», «Клуби», «Тренери», «Контакти», «Турніри»).
- **R34-3 (H)** A phone number typed the way the app shows it finds nothing. «+380» and «+38067» give 0 results; «380 67» gives 8; «0674600416» gives 1. The profile shows «+380 67 460 0416». Source: `athletes/queries.py` `search()`. Fix: strip `+`, spaces, brackets and dashes before the phone match.
- **R34-4 (M)** With text typed, the first Esc only clears the field and the dialog stays open (observed in Chromium), although the hint says «Esc — закрити». Source: `_quick_dialog.html:7` (`type="search"`). Fix: `type="text" role="combobox"`, or close on Escape in `static/js/app.js`.
- **R34-5 (L)** No listbox semantics: results have no roles and the active row is a CSS class only. Fix: `role="listbox"` / `option`, `aria-activedescendant`.
- **R34-6 (L)** Placeholders are longer than their fields; «Пошук за ім'ям, прізвищем, ніком або телефоном…» is cut at «…або т» (334 px field). Fix: «Прізвище, ім'я, нік або телефон».

### 3.5 Athlete list

**Already satisfied.** Filters apply at once; an active pill is clearly different (accent border and tinted fill); counters «Фільтри 1» and «15 спортсменів · 1 фільтр»; eight sort options; card and table views; on a phone the panel is folded and the cards are in two columns; a filtered empty list has an `empty-state`.

**Not satisfied.**
- **R35-1 (H)** The discipline list is not the required one. Defaults are «MMA», «Grappling (No-Gi)», «BJJ Gi», «BJJ No-Gi», «Pankration» (`athletes/service.py:438-444`). The requirement lists seven: MMA, grappling, grappling Gi, grappling No-Gi, BJJ Gi, BJJ No-Gi, pankration. Missing: plain «Grappling» and «Grappling Gi»; «Grappling (No-Gi)» should be «Grappling No-Gi». Fix: extend `DEFAULT_DISCIPLINES` plus a data migration; keep them editable in `/admin/disciplines`.
- **R35-2 (H)** Filters are not one style. One panel mixes pills, two `.segmented` groups, number fields and a checkbox; above the list there is a third tab-like control for clubs, then search, select and view switch. Screenshot `admin-1280-light\athletes.png`. Source: `athletes/list.html:27-150`. Fix: pills for every multi-choice, `.segmented` for either/or, club tabs via `.segmented`, all 36 px.
- **R35-3 (M)** 820. The filter panel is fully open above the list (about 620 px), so the first athlete starts at y ≈ 1033 of 1180. Screenshot `probe\athletes-820.png`. Source: `static/js/app.js:52` (folds only below 640 px) and `list.html:22` (side panel only from 1280). Fix: fold below 1280, or a side panel from 1024.
- **R35-4 (M)** «Скинути фільтри» is a 12 px text link 16 px high, and the empty state has no reset button. Source: `athletes/_filter_reset.html`, `_results.html:27-37`. Fix: `btn btn-ghost btn-sm`, repeated inside the empty state.
- **R35-5 (M)** 1280. Cards are 148 px wide; 8 of 61 chips («Grappling (No-Gi)», 135 px) reach the card edge; card heights are 264–336 (six different). Source: `_results.html:76` (`lg:grid-cols-4` beside a 17rem panel). Fix: `lg:grid-cols-3 2xl:grid-cols-4`, at most two chips plus «+N».
- **R35-6 (M)** The table view has no sortable headers; rows are 93–133 px high; the table is 852 px in a 638 px box at 1280 and 804 in 356 at 390. Source: `_results.html:38-74`. Fix: `.th-sort` links (the class exists), one chip plus «+N», a card list instead of the table below 640.
- **R35-7 (M)** Five header actions, three of them CSV. Fix: «Новий спортсмен» plus one «Ще» menu.
- **R35-8 (L)** 390. Club tabs scroll sideways (453 px in 358) with no hint; «Без клубу» is off-screen. Fix: a fading edge.
- **R35-9 (L)** The warning on a card or row is an amber icon with a hover-only `title`. Source: `_results.html:57,89`. Fix: `aria-label` plus a visible badge «Немає згоди».
- **R35-10 (L)** `/membership`, `/medical`, `/insurance` and `/grading` have no name search at all, only selects and tabs. Fix: the same search field on every athlete-based list.

### 3.6 User menu

**Already satisfied.** Name and role are shown; theme switch; «Пароль і безпека» (`/account/password`, plus `/account/2fa`); help; sign out; the install button appears when the browser allows it.

**Not satisfied.**
- **R36-1 (H)** every page · 1280. The menu is a 230×176 px block at the **bottom left** of the sidebar. Screenshot `admin-1280-light\home.png`. Source: `core/layout.html:84-103`. Fix: an avatar button with name and role at the top right, opening a compact menu with «Мій профіль», «Налаштування» (administrators), «Пароль і безпека», «Тема», «Довідка», «Встановити на пристрій», «Вийти».
- **R36-2 (M)** The menu's parts are scattered: profile is in the sidebar under «Клуб → Мій профіль»; settings is a gear at the top right; help is both «?» and «Довідка».
- **R36-3 (M)** 390 and 820. The block exists only inside the drawer (two taps to sign out or change theme). Screenshot `probe\drawer-open-390.png`. Fix: the same top-right avatar menu on narrow screens.
- **R36-4 (L)** The name is cut: «Олена Кова…», «Ірина Шевче…», role «Спортсмен або…».

### 12.1 Athlete profile — blocks by role

**Already satisfied.** Six tabs appear by permission; each module adds its cards to a tab; the pending-change card and the danger zone are for administrators only.

**Not satisfied.**
- **R121-1 (H)** 1280. Values are cut in the 2-column card grid: 8 truncated on «Огляд» («masokhafe…», «Демо-клуб …», «Максим Ав…», the address, coaches shown as «Dem…» / «Дорос…»). The badge «Обов'язково для неповнолітніх» runs 12 px out of its card. Screenshot `admin-1280-light\athlete-overview.png`. Source: `athletes/profile.html:137-183` (`xl:grid-cols-2` cards, each with a 2-column `dl`), `profiles/_athlete_section.html`. Fix: single-column `dl` in half-width cards, `break-words` instead of `truncate`, badge below the title.
- **R121-2 (M)** 1280. Half-empty rows: «Екстрений контакт», «Тренери», «Групи» (324×98) and «Федерації та внески» each sit alone in a two-column row. Screenshot `admin-1280-light\athlete-sport.png`. Source: `athletes/_profile_sections.html:5`. Fix: fixed order with pairing, or CSS columns.
- **R121-3 (M)** 390. The first screen shows no data. Photo card, three buttons, name on two lines, six chips and three rows of tabs (124 px) put the content at y ≈ 760 of 844. Screenshot `probe\profile-390.png`. Fix: tabs in one scrolling row, chips in one line, a compact header.
- **R121-4 (M)** Six actions in the left column, three of them export or print. Fix: keep «Редагувати» and «Зателефонувати»; move the rest into «Ще».
- **R121-5 (M)** 1280 and 390. The date field of the weight form is 98 px wide (128 on a phone), so the date is cut; the add button is 44×32 and icon-only. Source: `athletes/profile.html:240-257`. Fix: date and kg in one row at `minmax(9rem, 1fr)`, button below with the text «Додати зважування».
- **R121-6 (L)** «Небезпечна зона» sits on «Огляд» under the contacts. Fix: move to «Історія» or the «Ще» menu.

### 12.2 Documents and consents

**Already satisfied.** Every status has text plus colour; all badges are 20 px high.

**Not satisfied.**
- **R122-1 (H)** `/athletes/{id}?tab=health`. Not compact and not one size: five cards of four sizes («Згода» 324×164, «Особисті документи» 672×389, «Травми та обмеження» 324×150, «Медична довідка» 324×150, «Страхування» 324×228). Screenshot `admin-1280-light\athlete-health.png`. Source: `athletes/profile.html:286-345`, `medical/_profile.html`, `insurance/_section.html`, `restrictions/_section.html`. Fix: one card «Документи та згоди» with a grid of equal status tiles (name, status badge, date, action).
- **R122-2 (H)** The status words are not the required ones. In use: «Згоду зафіксовано» / «Згоду не зафіксовано», «Немає довідки», «Немає», «Дійсна», «Закінчується», «Прострочена», «Чинна», «Спливає». Required: «Наявний», «Відсутній», «Прострочений», «Не підтверджено». «Не підтверджено» does not exist in any locale file; «Наявн…» occurs only in the shop. Fix: one status macro with four states mapped to `badge-success`, `badge-muted`, `badge-danger`, `badge-warning`, used by consent, medical, insurance and identity documents.
- **R122-3 (M)** «Особисті документи» has no status at all — nine «—» values in the demo. Fix: a tile per document with the same status, details behind a fold.
- **R122-4 (M)** "Missing" is grey (`badge-muted`), the same as neutral labels such as «Діти (до 12)». Fix: give «Відсутній» its own treatment (`badge-warning` or an outlined danger badge).
- **R122-5 (L)** Labels overflow their columns: «НОМЕР СПОРТИВНОГО ПАСПОРТА» needs 97 px in 85. Fix: shorter labels («Номер», «Дата видачі») under the sub-heading.

### 12.3 Federations, achievements, sport titles

**Already satisfied.** Each federation membership and each title is a row that opens (`<details>`); the «Історія» tab already has blocks that remember open/closed in the browser (`data-progress-block`, `static/js/app.js`).

**Not satisfied.**
- **R123-1 (H)** `/athletes/{id}?tab=sport`. The blocks themselves do not collapse: «Регалії» (672×352), «Змагання» (672×260) and «Федерації та внески» are always open. Screenshot `admin-1280-light\athlete-sport.png`. Source: `regalia/_section.html`, `sport/_section.html`, `competitions/_section.html`, `athletes/_profile_sections.html:6-9`. Fix: render these sections as `<details class="fold" data-progress-block="…">` with a summary line (for example «Федерації: 1 · внесок сплачено»).
- **R123-2 (M)** One thing has three names: «Регалії» (profile), «Пояси та розряди» (settings), «Пояси, розряди, звання» (cabinet). See W-6.

### 16.1 Settings

**Already satisfied.** Four clear sections with sub-tabs (`core/admin/_tabs.html`): «Користувачі й права», «Довідники», «Зв'язок» (with «Сповіщення», «Пошта клубу» and «Telegram» as separate tabs), «Система». `/admin/options` states «Під кожним написано, на кого воно впливає» and its one option ends with «Діє на всіх користувачів клубу.».

**Not satisfied.**
- **R161-1 (M)** Backups and data exchange are not sections of their own: they are the 3rd and 7th of eight sub-tabs in «Система». Fix: split into «Система» and «Дані» («Резервні копії», «Хмара», «Обмін даними», «Сховище», «Кошик»).
- **R161-2 (M)** Other system pages do not say whom they affect: `/admin/backups`, `/admin/storage`, `/admin/cloud`, `/admin/trash`. Source: `core/admin/backups.html`, `cloud/admin.html`, `storage_monitor/admin.html`, `core/admin/trash.html`. Fix: reuse the «Діє на: …» line from `core/admin/_option.html` under every page intro.
- **R161-3 (M)** 390. Two levels of wrapped tabs take 204 px (84 + 120) before any content. Screenshot `probe\settings-users-390.png`. Fix: first level as a select on a phone, second level as one scrolling row.
- **R161-4 (H)** `/admin/permissions` · 390. The matrix cannot be used: the sticky first column is 360 px in a 356 px box, so the level selects stay under it (about 90 px of the first one is visible). The table is 2095–2135 px wide at every width. Screenshot `probe\settings-permissions-matrix-390.png`. Source: `core/admin/permissions.html`, `.matrix` in `app.css`. Fix: on a phone pick one coach from a select and show a two-column list; cap the sticky column at 45 % of the width.
- **R161-5 (M)** Every settings page has the h1 «Налаштування»; the section name is only in the tabs. Fix: «Налаштування · Користувачі».
- **R161-6 (L)** The time zone select lists about 430 raw names («Africa/Abidjan» …). Fix: a short list of likely zones, with «Інший…».
- **R161-7 (L)** «Інтерфейс» (what coaches see) and «Запити на зміни» sit under «Користувачі й права», while «Модулі» is under «Система»; these are two halves of one question.

---

## 3. Duplicated tiles and superfluous elements

| # | Page | Duplicate | Keep |
|---|---|---|---|
| D1 | `/` | «Тренувань сьогодні 3» is a fact tile **and** a number inside the «Відвідуваність» widget | The widget; the tile becomes «Відмічено 3 з 4» merged with D2 |
| D2 | `/` | «За розкладом сьогодні 4» next to «Тренувань сьогодні 3»: two tiles about the same trainings | One tile «Тренування сьогодні: 3 з 4 відмічено» with the times |
| D3 | `/` | Tile «Травми й обмеження 2 — Атаманчук Панас, Балабан Емілія» **and** widget «Травми та обмеження» with the same two people | The widget (it has reason and end date) |
| D4 | `/` | Tile «Понад вагову межу 1 — Масляк Назар (+0,1)» **and** widget «Вага перед змаганнями» with the same person | The widget |
| D5 | `/` | «Відмітити відвідуваність» (header), «Відмітити» (widget) and the menu item «Відвідуваність» | Header action and menu; drop the widget link |
| D6 | `/` | «Непрочитаних сповіщень: 5» in a widget, the bell with «5», and the link «Сповіщення» in the same widget header | The bell; the widget keeps only upcoming events |
| D7 | `/` | Widgets «Нові листи», «Нові повідомлення в Telegram» and «Абонементи» repeat menu items that already show counts | Keep the widgets for their content, drop the «Усі» / «Відкрити пошту» links, or make the title the link |
| D8 | `/` | «Додати фото» in the greeting repeats «Мій профіль» | The future user menu |
| D9 | `/` | «Перші кроки»: four of five steps done still take 936×431 px | Fold to one line «Виконано 4 з 5 · Де зберігаються дані →» |
| D10 | Every page | Help twice: «?» («Підказки», which contains «Довідка про цю сторінку») and «Довідка» in the user block | One entry in the user menu plus the «?» |
| D11 | Every page | «Запити на зміни 1»: menu item, bottom-bar item (the second of four on a phone) and a settings tab | Menu item and settings tab; give the phone slot to «Відвідуваність» |
| D12 | `/athletes` | «Кошик» in the header and Settings → Система → «Кошик» | Settings; in the list a filter «Показати видалених», as `/admin/users` already has |
| D13 | `/athletes` | Three CSV actions in the header | One «Експорт» menu |
| D14 | `/athletes/{id}` | «Історія прогресу» button, the «Історія» tab with the same section, and the chart icon in the table view | Tab and table icon |
| D15 | `/athletes/{id}` | «Зателефонувати» button and the phone number link (same `tel:` link) on desktop | The number on desktop; the button on a phone only |
| D16 | `/athletes/{id}` | Three "minor" labels in one view: «Неповнолітній», «Діти (до 12)», «Обов'язково для неповнолітніх» | Age group chip plus one «до 18» |
| D17 | `/athletes/{id}?tab=sport` | Current weight three times: photo card, first row of the list, last point of the chart | Acceptable; remove the «Вага» tile from the photo card on this tab only if space is needed |
| D18 | `/attendance` | Counter «✓ 2 / 2» at the top and again in the save bar | The save bar (it is sticky) |
| D19 | `/schedule` | Tabs «Розклад / План тижня / Групи» while the menu has only «Розклад»; the primary «Нова група» on the week view belongs to the «Групи» tab | Move the button to «Групи» |
| D20 | `/medical`, `/membership` | Per row: «+ Оплата», a renew icon and a chevron, plus the name link | Name link plus one primary row action; the rest in a row menu. Decision (T10a): no row menu on `/membership`; the one action is the payment owed, else the renewal of an ending membership, else a chevron to the membership page, where an active or frozen one is renewed |

---

## 4. Accessibility

### 4.1 Contrast (text needs 4.5:1; large text and control edges need 3:1)

| # | Element | Colours | Ratio | Where |
|---|---|---|---|---|
| A1 (H) | White text on `bg-brand`: every `.btn-primary`, `.nav-count`, the offline page button | `#fff` on `#3b82f6` / `#ec4899` ends | **3.5–3.7** at both ends (5.7 in the violet middle) | Every page, both themes; 12 px in `btn-sm`, 11.2 px in the menu counters |
| A2 (H) | `text-ink-400` used for content: «—», «Тренувань немає», counts, dates | `#9f9fa9` on `#fdfdfd` | **2.58** (2.21 on tab bars) | 344 instances light; 49 template uses (`athletes/profile.html` 5, `core/admin/audit.html` 3, `reports/builder.html` 3 …) |
| A3 (H) | Placeholder text | `#9f9fa9` on `#fff` | **2.62** | 142 fields (`.input` `placeholder:text-ink-400`) |
| A4 (M) | Muted text `text-ink-500` on anything darker than a card | `#71717b` on page `#f5f5f7` **4.43**; tab bar `#ebebed` **4.07**; `.badge-muted` **4.24**; segmented **3.96–4.21**; user block **4.37** | Just under 4.5 | Subheadings, breadcrumbs, inactive `.tab` / `.subtab` / `.segmented-item`, `.badge-muted`, role under the name: about 900 instances |
| A5 (H, dark) | `text-ink-500` **without** a `dark:` variant | `#71717b` on `#141418` | **3.81** (3.65 in nested cards) | 74 template uses in 37 files; most in `athletes/profile.html` (7), `competitions/_section.html` (6), `competitions/results.html` (6), `regalia/_section.html` (4), `teams/team.html` (4) |
| A6 (M) | Avatar initials | `#fff` on indigo-400 → fuchsia-500 | **3.13** | Every page (`.avatar`) |
| A7 (M) | `.btn-danger` text | `#fff` on rose-500 → red-600 | **3.75** | Delete buttons, confirm dialog |
| A8 (M) | Red and green text | rose-600 `#ec003f` on card **4.45**, on page **4.16**, on dark card **4.07**; rose-500 «*» **3.69**; emerald-600 `#009966` **3.59** | — | Debts, «+0,1 кг», «Прибрати фото», «Видалити турнір», required stars, `/membership/summary`, `/attendance/sessions/{id}` |
| A9 (M) | Status badges on the photo | «Пішов» (`badge-muted`) **1.1–1.2**; «Пауза» in dark (`badge-warning`) **2.16** | — | `/athletes` cards, profile photo. Source: `_results.html:85`, `profile.html:38` |
| A10 (L) | Finished steps at 70 % opacity | Text `#9b9ba2` on card **2.72**; «✓» **2.53** | — | `/` «Перші кроки» (`dashboard/_first_steps.html`) |
| A10b (L) | Others | `text-ink-300` «—» **1.45** (`/teams/{id}`); 10 px chart axis labels **4.35** light / **3.82** dark; 11 px month in `/tournaments` **2.6** (past rows) | — | — |
| A10c (M) | Control edges | Field, `.btn-secondary` and `.pill` border `#e5e5e9` on card: **1.24** (dark **1.32**); switch off `#d4d4da`: **1.45** (dark **1.55**); switch on in dark: **2.85** | Below 3:1 | Every form |

Fixes, all within the palette:
- A1: start the gradient darker (`#2563eb → #7c3aed → #db2777`, the stops `text-gradient` already uses; white gives 5.2 / 5.7 / 4.6) and use 600 weight for `btn-sm`.
- A2 / A3: `text-ink-500` for content and placeholders; keep `ink-400` for icons only.
- A4: muted text becomes `ink-600` (`#52525c`, about 7:1) in light.
- A5: add `dark:text-ink-400` — better, define one `.text-muted` class in `app.css` and replace the pairs.
- A6: `from-indigo-500 to-fuchsia-600`.
- A7: `from-rose-600 to-red-700`.
- A8: `rose-700` / `emerald-700` in light.
- A9: a solid `bg-white/90 text-ink-900` badge on photos.
- A10c: border `surface-400` for fields and the off switch (3:1) or a stronger fill difference; `accent-500` for the on switch in dark.

### 4.2 Keyboard

- **A11 (H)** 820 and 390. The closed drawer stays in the tab order: 13 invisible stops (stops 7–19 at 390, 8–20 at 820) before the first control of the page. Source: `core/layout.html:52` (the `aside.sidebar` is only translated off-screen). Fix: `inert` (or `visibility: hidden`) while closed below `lg`.
- **A12 (M)** The open drawer is not a dialog: focus stays on the opener, no `role="dialog"`, the page behind is not inert. Escape does close it and focus stays on the opener. Screenshot `probe\drawer-open-390.png`. Fix: move focus to the close button, make `main` and the bars inert.
- **A13 (M)** Field focus is weaker than everything else. Buttons, links, pills, tabs and switches get a 2 px `accent-500` outline. `.input` and `.level-select` remove the outline and show a 1 px border `#7c86ff` (3.1:1 against white, 2.5:1 against the unfocused border) plus a 4 px halo at 15 % opacity (about 1.2:1). Screenshot `probe\focus-input-1280-light.png`. Source: `app.css` `.input`, `.level-select`. Fix: `focus-visible:outline-2 outline-accent-500` like the rest, or a ring at 40 % or more.
- **A14 (M)** Confirm dialog (`core/base.html:50-67`): focus moves in, Escape closes, focus returns to the trigger. But:
  - it has no `aria-labelledby` / `aria-describedby`;
  - `autofocus` is on the **destructive** button, so Enter deletes at once;
  - the button always says «Підтвердити» under the title «Підтвердіть дію».
  - Screenshot `probe\dialog-confirm-1280.png`. Fix: label it, focus «Скасувати», and take the button text from a `data-confirm-label` («Видалити», «Перемістити у видалені»).
- **A15 (M)** The payment dialog (`membership/_macros.html:19-45`) is a `div` with `role="dialog"`: focus moves in and Escape closes, but afterwards focus is on `<body>` (not the «Оплата» button), and the page behind is not inert. Screenshot `probe\dialog-pay-1280.png`. Fix: a native `<dialog class="dialog">`.
- **A16 (L)** Profile tabs are `role="tab"` but arrow keys do nothing and every tab is a tab stop. Source: `athletes/profile.html:114-119`, `static/js/app.js` tabs block. Fix: roving `tabindex` and Left / Right / Home / End.
- **A17 (L)** Quick search: Esc twice (R34-4), no listbox roles (R34-5).
- **Satisfied.** The skip link is the first stop and works; the order at 1280 is logical (sidebar, top row, content; the first content stop is number 14); no traps; the help and progress dialogs move focus in, close on Escape and return focus; the tour popup takes focus and closes on Escape.

### 4.3 Names, labels, colour-only status

- No unnamed interactive control and no field without a label on any crawled page. The only weak names are two icon-only external links on `/admin/federations` whose name is the URL from `title` (`sport/federations.html`); add `aria-label="Сайт федерації"`.
- **A18 (M)** Status by icon or colour alone:
  - the amber warning on athlete cards and rows (hover `title` only, R35-9);
  - stale weigh-in dates in **orange** on `/tournaments/{id}` «Контроль ваги» (the meaning is only in the paragraph above; `competitions/_weight.html`);
  - «2 з 8» trainings left in orange on `/membership`.
  - Fix: a badge with text («Немає згоди», «давно», «мало»).
- **A19 (L)** Required fields: only `athletes/form.html` and `helpers/form.html` show the red «*». Six other forms have `required` fields with no mark (`/membership/new`, `/schedule/groups/new`, `/medical/new`, `/lessons/new`, `/shop/items/new`, `/account/password`). Fix: put the star into the `label` of the shared macro in `core/partials/_form.html` and use that macro everywhere.

### 4.4 Touch targets below 44×44 on the phone (390, touch emulation)

| Element | Size | Instances / pages |
|---|---|---|
| `.tab` | 36 high | 165 / 45 pages |
| `.subtab` | 38 high | 174 / 26 pages |
| `.btn-sm` (all variants) | 40 high | about 200 / 40 pages |
| Checkbox rows | 20–34 high: `.checkbox` in labels (212), `size-3.5` on `/admin/federations` (106, 20 px), `/teams/{id}` (38), `/tournaments/{id}` (31) | — |
| Club name in the top bar | 46×24 | every page |
| `.pill` as a link | 34 high | `/shop`, `/admin/trash`, `/my/shop` |
| `.copy-btn` | 24×24 | 28 / profile, `/club` |
| Breadcrumb links | 20 high | 29 pages |
| Name links in tables | 17–37 high | `/medical`, `/grading`, `/insurance` (32), `/reports` |
| «Відмітити» in the schedule | 57×16 | `/schedule` (10 per week) |
| Chips that are links | 20 high | profile club chip, group chips in `/schedule` |
| «Telegram» / «Viber» links | 20 high | profile |
| View switch | 40×32 | `/athletes` |
| `summary` toggles | 20 high: «Змінити план», «Редагувати турнір», «Використані тренування» | — |
| Sort links in `/reports` | 16 high | — |
| Mail folders | 32 high | `/mail` |
| Home widget rows | 36 high | `/` |
| «Спробувати ще раз» | 184×42 | `/offline` |

Fix in `app.css` under `@media (pointer: coarse)`: `min-height: 2.75rem` for `.tab`, `.subtab`, `.segmented-item`, `.pill`, `.btn-sm`, `summary`; label rows `min-h-11`; `.copy-btn` and `.contact-link` padded to 44; table name links `block py-2`.

---

## 5. States

- **ST-1 (H) Double submit.** Nothing disables a submit button: there are 254 POST forms and no code in `static/js/*.js` for it. On `/athletes/{id}?tab=sport`, with a 1.5 s network delay, two clicks on «Додати зважування» sent **2 POSTs and created 2 records** (rows 3 → 5); the button stayed enabled. Fix: one `submit` and `htmx:beforeRequest` listener in `static/js/app.js` that sets `disabled` and `aria-busy` on the submitter until the response, plus `hx-disabled-elt="find button"`.
- **ST-2 (M) Loading.** Only two HTMX requests have any feedback (`athletes/list.html:21`, `reports/builder.html:48`): the result area fades to 50 %. There is no spinner and no `aria-busy`. The classes `.htmx-indicator`, `.skeleton` and `.htmx-dim` exist in `app.css` and are used in **no** template. The permission selects fade to 60 %. The quick search, interface switches, attendance, team rows and mail test show nothing. Screenshot `probe\loading-athletes-filter-1280.png`. Fix: a thin top progress bar driven by `htmx:beforeRequest` / `afterRequest`, and `aria-busy` on the target.
- **ST-3 (M) Form errors.** Ten forms were submitted empty or invalid.
  - Server-validated forms (`athletes/form.html`, `helpers/form.html`, `notifications/rule_form.html`): a `role="alert"` box at the top, a message under each field, `aria-invalid` and (athletes, helpers) `aria-describedby`; values are kept. But **focus stays on `<body>`** and the box names no field. On the athlete form the first error can be about 900 px lower (phone error at y ≈ 1118 with the page at the top). Screenshot `probe\form-error-athlete-1280-top.png`.
  - Two wordings: «Перевірте позначені поля.» (athletes) and «Перевірте виділені поля.» (helpers, rules); «Обов'язкове поле» with and without a full stop.
  - `/teams/new`: field error only, no summary, no `aria-describedby`.
  - Six forms rely on the browser's own bubbles.
  - `/account/password`: «Паролі не збігаються.» at the top; the fields are not marked.
  - `/login`: «Невірний логін або пароль.»; login kept, password cleared, focus back in the login field — good.
  - Fix: one error summary partial that lists the fields as links; focus the summary (or the first invalid field) on load from `app.js`.
- **ST-4 (M) Offline.** A failed HTMX request shows the toast «Немає зв'язку із сервером.» for 8 s, but the pill stays checked while the list is unchanged. With the service worker, navigation shows «Немає зв'язку з клубом … Спробувати ще раз». Screenshots `probe\offline-htmx-toast-1280.png`, `probe\offline-page-390.png`. Fix: on `htmx:sendError`, restore form controls to their previous values (the code already does this for selects and checkboxes on `responseError`).
- **ST-5 (M) Empty lists with no next action.** `.empty-state` is present but without a button on:
  - `/athletes` filtered («Нікого не знайдено. Спробуйте змінити фільтри.»);
  - `/membership` («Абонементів за цими умовами немає.»);
  - `/results`, `/teams`, `/lessons` («Нічого не знайдено.»);
  - `/shop/orders`, `/admin/audit`, `/admin/changes`;
  - `/sharing` (twice, although «Надати доступ» is in the header);
  - `/admin/backups` (no icon either).
  - Only `/helpers` has one («Додати контакт»). Fix: «Скинути фільтри» for filtered lists, the create action for truly empty ones.
- **ST-6 (M) Empty text that is not an `empty-state`.** «Тренувань немає» (`/schedule`, 14 px at 2.58:1), «Шаблонів ще немає…» (`/reports`), «Імпортів ще не було.» (`/admin/exchange`), «Нічого не знайдено.» (`/mail` search), and on the profile «Не входить до жодної групи.», «Спортсмен ще не був у складі команд», «Зараз обмежень немає.», «Страхових полісів ще немає», «Довідку ще не додано.». Fix: the in-card empty-state variant.
- **ST-7 (L)** Three paddings for empty states; the icon is 20 px instead of 32 (section 1).

---

## 6. Phone and tablet

- **M-1 (H) Sideways page scroll.** `/tournaments/{id}` · 390: `scrollWidth` 410 against 390. The bottom bar stretches to 410 px and «Меню» is partly off-screen. Screenshot `probe\tournament-overflow-390.png`. Cause: `sr-only` labels inside a scrolling table whose wrapper is not positioned (`competitions/_weight.html:22`); absolutely positioned children escape an unpositioned scroll box. The same wrapper without `relative` is used in **50 of 52** places, so any table that gets an `sr-only` label will do the same. Fix: one `.table-scroll { position: relative; overflow-x: auto }` class used everywhere.
- **M-2 (H) The save button is covered on the athlete form.** `/athletes/new` and `/athletes/{id}/edit` · 390: the sticky bar sits at y 758–828 while the bottom navigation starts at 783, so «Зберегти» (771–815) is covered by 32 px until the very end of the page. Screenshot `probe\athlete-new-390-savebar-covered.png`. Source: `athletes/form.html:272` (`sticky bottom-4`). The attendance sheet uses `.save-bar` with `bottom: var(--bottom-bar)` and is fine (656–725). Fix: use `.save-bar` on the form.
- **M-3 (H)** Permission matrix on a phone — R161-4.
- **M-4 (M) Tables that do not fit** (inner scroll, with no visual hint that there is more):

  | Width | Page: table width in box width |
  |---|---|
  | 390 | `/admin/permissions` 2095 in 356; `/teams/{id}` 1679 and 1382; `/reports` 1450; `/grading` 925; `/membership` 887 (the action column, 220 px, is last and starts 530 px to the right); `/athletes?view=table` 804; `/attendance/sessions` 772; `/results` 772; `/admin/trash` 743; `/membership/summary` 706; `/medical` 659; `/admin/weight-categories` 656; `/insurance` 631; `/shop/orders` 623; `/admin/coaches` 621; `/admin/cloud` 558; `/admin/notifications` 891; `/notifications/rules` 524; `/telegram/posts` 507; `/tournaments/{id}` 501 |
  | 820 | `/attendance/sessions` 828 in 770; `/membership` 943; `/grading` 973; `/teams/{id}` 1807; `/reports` 1546; `/admin/permissions` 2135; `/admin/trash` 783; `/admin/notifications` 939 |
  | 1280 | `/grading` 973 in 934; `/teams/{id}` 1807; `/reports` 1546 in 622; `/admin/permissions` 2135; `/admin/coaches` 629 in 505; `/admin/notifications` 939 in 894 |

  Screenshot `probe\membership-390.png`. Fix: below 640 px render list rows as stacked cards (name, status, one action); keep a sticky first column where a table stays; add a fading right edge to `.table-scroll`.
- **M-5 (M)** Profile first screen on a phone — R121-3.
- **M-6 (M)** Filters push the list down on a tablet — R35-3.
- **M-7 (M)** Text cut off — R121-1 (profile, 1280 and 390), R33-6 (home widgets), R36-4 (user name), R34-6 (placeholders), R121-5 (date field 98 / 128 px).
- **M-8 (M) Cabinet home.** `/my` · 390: the photo is 358×358 and the first data row starts at y ≈ 718; the header is only «Garda». Screenshot `cabinet-390-light\my.png`. Source: `portal/cabinet.html`. Fix: a 96 px photo beside the name on a phone.
- **M-9 (L)** Bottom bar: 61 px high and the page padding is 60, so the end of a page is not covered. The labels are 10 px and «Запити на зміни» wraps to two lines; none is cut.
- **M-10 (L)** Tablet home — R33-2.
- **Satisfied on a phone.** Date fields are 316×44 with 16 px text; the confirm dialog is 358 wide with 44 px buttons; the tour popup fits (58–378); toasts come from the top; the drawer covers the bottom bar; the attendance sheet has large checkboxes and a sticky save bar; `/my/edit` buttons end above the bottom bar (628–728 against 783).

---

## 7. Clarity of words and dates

| # | Where | Now | Problem | Proposed |
|---|---|---|---|---|
| W-1 | Menu, Спортсмени | «Список» | A list of what? | «Усі спортсмени» |
| W-2 | `/athletes` header; settings tab; delete hint | «Кошик»; «Запис буде переміщено до кошика. Його можна відновити в налаштуваннях.» | The app also has «Магазин»; "кошик" reads as a shopping basket | «Видалені»; «Запис потрапить у «Видалені». Відновити: Налаштування → Система → Видалені записи.» |
| W-3 | `/athletes`, profile | «Експорт CSV», «Добірка CSV», «Сформувати CSV», «Додати в добірку CSV» | Four terms for export | «Експорт списку (CSV)», «Вибрані для експорту», «Експорт цього спортсмена», «Додати до вибраних» |
| W-4 | Menu, Звіти й обмін | «Обмін між клубами» and «Обмін даними» | Almost the same words for different things | «Спільний доступ між клубами» and «Перенесення даних (файл)» |
| W-5 | `/athletes` filters | «Форма» (Усі / Gi / No-Gi); «Неповнолітні» (Усі / Неповнолітні / Дорослі) | «Форма» is ambiguous; a group label equal to one of its options | «Одяг»: «Усі / У кімоно (Gi) / Без кімоно (No-Gi)»; «Вік»: «Усі / До 18 років / Дорослі» |
| W-6 | Profile, settings, cabinet | «Регалії» / «Пояси та розряди» / «Пояси, розряди, звання» | Three names | «Пояси та розряди» everywhere |
| W-7 | Athlete status | «Пішов», «Пауза» | Colloquial | «Вибув», «На паузі» |
| W-8 | `/attendance` | «Поважна» | A cut adjective | «Поважна причина» |
| W-9 | Settings | «2FA», «Увімкнути 2FA» | Abbreviation | «Двоетапний вхід», «Увімкнути двоетапний вхід» |
| W-10 | `/` tiles | «За розкладом сьогодні 4» and «Тренувань сьогодні 3» | The difference is not said | «Тренувань за розкладом: 4», «Відмічено тренувань: 3» |
| W-11 | `/` | «Понад вагову межу»; «Не було понад 30 днів»; «Найближчі 7 днів» | Unclear without context | «Вага понад категорію»; «Не тренувалися понад 30 днів»; «Нагадування на 7 днів» |
| W-12 | `/` tile vs widget | «Травми й обмеження» / «Травми та обмеження» | Two spellings | «Травми та обмеження» |
| W-13 | Roles | «Адміністратор» (sidebar), «Головний адміністратор» (`/admin/users`), «Ви — менеджер клубу з повним доступом.» (first steps), «Спортсмен або батьки» (a parent's role) | Three names for one role; a role that names two people | «Головний адміністратор» everywhere it applies; «Батьки спортсмена» or «Спортсмен» by the kind of link |
| W-14 | Top bar and user block | «Підказки» («?») and «Довідка» | Two helps | «?» = «Допомога», with «Підказки на цій сторінці» and «Інструкція» |
| W-15 | Confirm dialog | «Підтвердіть дію» / «Підтвердити» | The button does not say what happens | «Видалити» / «Перемістити у видалені» / «Вийти» |
| W-16 | Settings → Система | «Модулі», «Інтерфейс», «Параметри клубу», «Сховище», «Хмара», «Журнал змін» | System jargon | «Розділи програми», «Що бачать тренери», «Загальні налаштування», «Місце на диску», «Копії в хмарі», «Хто що змінив» |
| W-17 | Filter buttons | «Застосувати» (`/results`), «Показати» (`/teams`), «Фільтрувати» (`/lessons`, `/helpers`, `/attendance/sessions`, `/admin/audit`), as `btn-secondary`, `btn-secondary btn-sm` and `btn-primary` | Three verbs, three styles | «Застосувати», `btn btn-secondary` |
| W-18 | Athlete table | «<18» | A symbol | «до 18» |
| W-19 | Profile weight | «+3.5 кг за 2 зважувань» (`athletes.weight.delta` = «{delta} кг за {count} зважувань») | Wrong plural | Plural forms: «за 2 зважування», «за 5 зважувань» |
| W-20 | Numbers | «43.8 кг», «+3.5 кг» (profile, list) and «88,1 кг», «+0,1 кг» (tournament, home) | Dot and comma | Comma everywhere |
| W-21 | `/admin/audit` details | «athlete_id», «deleted_at — 2026-12-16T11:34:…» | Raw field names and ISO time | Field labels from the locale and `fmt_dt` |
| W-22 | Page names vs menu | «Чат» → h1 «Повідомлення»; «Атестація» → «Готовність до атестації»; «Команди» → «Команди на змагання»; «Головна» → «Сьогодні»; every settings page → «Налаштування» | The title does not match the item clicked | Same word in menu, h1 and browser title |
| W-23 | Error messages | «Перевірте позначені поля.» / «Перевірте виділені поля.»; «Обов'язкове поле» / «Обов'язкове поле.» | Two wordings | «Перевірте поля, позначені червоним.»; «Обов'язкове поле» |
| W-24 | Consent | «Згоду зафіксовано» / «Згоду не зафіксовано» | Not the required vocabulary | «Згода: наявна» / «Згода: відсутня» |

**Dates.**
- `dd.mm.yyyy` is used on 40 pages and `hh:mm` on 31 — consistent.
- Exceptions:
  - «середа, 16 грудня» (home; fine as a headline);
  - «14.12» without the year in schedule day headers and on `/teams`;
  - «6 СІЧ» calendar tiles on `/tournaments` (`competitions/tournaments.html`);
  - ISO timestamps in the audit details (W-21).
- Ranges use two dashes: «14.12.2026 – 20.12.2026» (schedule, cabinet membership) and «19.06.2026 — 18.12.2026» (`/medical/{id}`).
- Relative and absolute dates are mixed on home («через 21 день» next to «06.01.2027»), which is fine but should be one macro.
- On a browser with an English interface, native date fields read `12/16/2026` next to «16.12.2026» in the page (seen in my headless browser on `/attendance`); not checked on a Ukrainian browser.

---

## 8. Proposed split into parallel tasks

**Rule for shared files.** `static/src/app.css`, `static/js/app.js` and `core/layout.html` each belong to exactly one task. A task adds locale keys only to the locale file of a module it owns. The athletes module is shared by T3, T5, T6 and T7, so `app/modules/athletes/locale/uk.json` belongs to **T5**; the others add their athletes keys in a follow-up after T5 merges. `locale/uk.json` (core) belongs to **T3**; T2 and T9 hand their few core keys to it. Renames from section 7 go last in T11.

| Task | Content (finding ids) | Files it owns | Size | Order |
|---|---|---|---|---|
| **T1 Design tokens and components** | Section 1 values; A1–A10c colours; A13 field focus; touch sizes (4.4); `.table-scroll` (M-1); `.save-bar`; empty-state variants; `.card-header`; status badge and tile classes; `.text-muted` | `static/src/app.css`; `app/core/templates/core/partials/_icons.html` | Medium | **First** — everything else uses its class names |
| **T2 Global behaviour** | ST-1, ST-2, ST-3 (focus on errors), ST-4, A14, A16, R34-4 | `static/js/app.js`; `core/base.html`; `core/partials/_form.html`; `core/partials/_password.html` | Medium | Parallel with T1; before T7 |
| **T3 Layout shell** | R34-1, R34-2, R34-5, R36-1 to R36-4, A11, A12, R32-2, D10, D11, R33-3 (hint switch) | `core/layout.html`; `core/partials/_help.html`; `athletes/_quick_button.html`, `_quick_dialog.html`, `_quick_results.html`; `app/modules/athletes/quick.py`, `queries.py` (phone search, R34-3); `static/js/tours.js`, `pwa.js`, `theme-init.js`; `app/core/web/templating.py`, `tours.py`, `prefs.py`; `locale/uk.json` | Large | After T1 |
| **T4 Club logo and app icon** | R32-1, R32-3, R32-4 | `app/modules/clubinfo/**`; `app/core/web/pwa.py`; `static/img/*`; `scripts/make_icons.py`. It exposes a `club_logo()` template global that T3 calls if defined | Medium | Parallel; no shared file with T3 |
| **T5 Athlete list and filters** | R35-1 to R35-10, D12, D13 | `athletes/list.html`, `_results.html`, `_filter_count.html`, `_filter_reset.html`, `disciplines.html`, `csv.html`, `import.html`; `app/modules/athletes/service.py` (default disciplines) plus one migration; `app/modules/athletes/locale/uk.json` | Medium | After T1 |
| **T6 Athlete profile** | R121-1 to R121-6, R122-1 to R122-5, R123-1, R123-2, D14 to D17 | `athletes/profile.html`, `_profile_sections.html`, `_progress*.html`, `_weight_chart.html`, `_belt.html`, `progress.html`; every module's profile partial: `regalia/_section.html`, `_progress.html`; `sport/_section.html`; `competitions/_section.html`, `_progress.html`; `insurance/_section.html`; `medical/_profile.html`; `restrictions/_section.html`; `membership/_profile.html`; `teams/_profile.html`; `attendance/_profile.html`; `groups/_profile.html`; `messages/_profile.html`; `telegram_hub/_profile.html`; `mail/_profile.html`; `portal/_profile.html`; `profiles/_athlete_section.html` | Large | After T1 |
| **T7 Forms and dialogs** | M-2, A15, A19, ST-3 (templates), field sizes | `athletes/form.html`; `membership/form.html`, `_fields.html`, `_macros.html`; `groups/form.html`; `medical/form.html`, `_fields.html`; `teams/form.html`; `helpers/form.html`; `lessons/form.html`, `bulk.html`; `shop/form.html`; `notifications/rule_form.html`; `mail/compose.html`, `mailbox_form.html`; `telegram_hub/compose.html`, `broadcast_new.html`; `athletes/sharing_form.html`; `clubinfo/form.html` only after T4 | Large | After T1 and T2 |
| **T8 Home page** | R33-1, R33-2, R33-4 to R33-8, D1 to D9 | `app/modules/dashboard/**`; all `_widget*.html` (athletes ×2, attendance, competitions ×2, insurance, restrictions, membership, notifications, mail, telegram_hub, storage_monitor, medical, teams); `profiles/_home_header.html`; each module's home-fact provider function | Medium | After T1 |
| **T9 Settings** | R161-1 to R161-7, M-3 | `core/admin/*.html`; `core/admin_2fa.html`; `core/changes/*`; `app/core/admin/*.py`; `athletes/age_groups.html`, `member_clubs.html`; `membership/plans.html`; `sport/federations.html`, `ranks.html`, `weight_categories.html`; `profiles/admin_coaches.html`; `notifications/admin.html`, `club_mail.html`; `telegram_hub/settings.html`; `exchange/admin.html`; `cloud/admin.html`; `storage_monitor/admin.html` | Medium | After T1 |
| **T10 Lists and tables in other modules** | M-4, ST-5 to ST-7, A18, D18 to D20, W-17; can be split in four: (a) `attendance`, `groups`, `membership` lists, `lessons/library.html`; (b) `medical/list.html`, `detail.html`, `insurance/list.html`, `regalia/grading.html`; (c) `competitions/*` (except profile partials), `teams/list.html`, `team.html`, `_member_row.html`, `reports/*`, `exchange/export.html`, `import.html`, `athletes/sharing*.html`; (d) `messages/staff.html`, `news.html`, `mail/index.html`, `telegram_hub/*` (except settings, profile and forms), `notifications/inbox.html`, `rules.html`, `helpers/list.html`, `detail.html`, `access.html`, `shop/catalogue.html`, `orders.html`, `item.html`, `profiles/coaches.html`, `coach.html`, `me.html` | The files listed per group | Large (4 × medium) | After T1 |
| **T11 Cabinet, sign-in and wording** | M-8; cabinet touch sizes; then the renames of section 7 across all locale files | `portal/cabinet.html`, `edit.html`, `empty.html`, `account.html`; all `_portal.html` partials; `lessons/my.html`; `messages/my.html`; `shop/my*.html`; `notifications/my.html`, `prefs.html`; `core/login.html`, `login_2fa.html`, `password*.html`, `invite*.html`, `auth_shell.html`, `error.html`, `offline.html`, `account_2fa.html`, `core/setup/*`; the wording pass touches every `locale/uk.json` | Small (cabinet) + small (wording) | Cabinet after T1; wording **last**, when the others are merged |

**What must come first:** T1 (class names and sizes), with T2 alongside it. T3–T10 can then run in parallel. T4 is independent of all of them. The wording pass of T11 is last.

---

## Screenshots that best show the main problems

File names inside the auditor's `shots\` directory:

- `admin-1280-light\home.png` — five tiles in one row, uneven widgets, duplicates D1–D6, search at the left, user block at the bottom, tiny main actions
- `probe\home-820.png`, `probe\home-1100.png`, `probe\home-390.png` — tiles of different heights (R33-2)
- `admin-1280-dark\home.png` — the same page in dark
- `admin-1280-light\athletes.png` — five filter styles, 148 px cards, mixed 36 / 38 px buttons
- `probe\athletes-820.png` — open filter panel pushing the list off the first screen
- `probe\athletes-390.png`, `probe\athletes-390-dark.png` — phone list; «Пауза» badge on the photo in dark
- `probe\athletes-filter-active-1280.png`, `probe\athletes-empty-filtered-1280.png` — active filter; empty result without a reset action
- `admin-1280-light\athlete-overview.png` — truncated values, badge out of its card, six side actions
- `admin-1280-light\athlete-health.png` — documents and consents in cards of four sizes with mixed status words
- `admin-1280-light\athlete-sport.png` — blocks that do not collapse, half-empty rows, 98 px date field
- `probe\profile-390.png` — no data on the first phone screen
- `probe\athlete-new-390-savebar-covered.png` — «Зберегти» under the bottom navigation
- `probe\form-error-athlete-1280-top.png` — error summary without field names, focus not moved
- `probe\settings-permissions-matrix-390.png` — permission selects hidden under the sticky column
- `probe\settings-users-390.png` — two levels of wrapped settings tabs
- `probe\tournament-overflow-390.png` — sideways page scroll, stretched bottom bar
- `probe\membership-390.png`, `admin-1280-light\membership.png` — table that does not fit; rows up to 107 px
- `probe\drawer-open-390.png` — user block reachable only inside the drawer
- `probe\dialog-confirm-1280.png`, `probe\dialog-confirm-390-dark.png` — «Підтвердити» focused by default
- `probe\dialog-pay-1280.png` — custom payment dialog
- `probe\dialog-quick-search-1280.png`, `probe\dialog-quick-search-empty-1280.png` — athletes-only search
- `probe\focus-input-1280-light.png` — weak field focus
- `probe\loading-athletes-filter-1280.png`, `probe\offline-htmx-toast-1280.png`, `probe\offline-page-390.png` — loading and offline states
- `probe\login-1280.png` — sign-in without the club's name or logo
- `cabinet-1280-light\my.png`, `cabinet-390-light\my.png`, `probe\cabinet-home-390-dark.png` — cabinet home
- `admin-1280-light\schedule.png`, `admin-1280-light\attendance-sheet.png`, `probe\attendance-sheet-390.png`, `admin-1280-light\admin-users.png` — reference views of the other main screens
