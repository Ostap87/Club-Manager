# Application shell and home page (3.1–3.4, 3.6; shell part of 12.5; 16.2) — screen specification

Scope: the top bar, the user menu, the search, the club logo, the application icon, the home page (`app/modules/dashboard`), hints, the page «Мої налаштування».
Not in scope: the navigation tree of the sidebar, pages inside modules, the structure of «Налаштування», the content of the cabinet (12.5).

**Fixed words (use only these):**

| Thing | Word | Not |
|---|---|---|
| Uploaded picture of the club | «логотип клубу» | «лого», «емблема» |
| Generated default | «стандартний значок» | «аватар» |
| Icon of the program | «значок програми» | «іконка», «значок застосунку» |
| Personal settings | «Мої налаштування» | «профіль» for it |
| Administrator's settings, as a menu item | «Налаштування клубу» (the page heading stays «Налаштування») | |
| Short explanation next to an element | «підказка» | |
| Guided tour of a page | «огляд сторінки»; the home one stays «Знайомство з програмою» | «підказки» (today's name) |
| The "?" dialog | «Допомога на цій сторінці» | «Підказки» |
| The manual | «Довідка» (unchanged) | |
| Theme values | «Світла», «Темна», «Авто» (long form «Авто — як на пристрої») | «Як у системі» (trips `test_terms.py`) |

**What the code does today that this spec relies on:**
- F1. `rebuild_search` (`app/modules/athletes/service.py:278`) puts phone and e-mail into `search_text`, so the quick search and `/athletes?q=` match them without `athlete.contacts`. This contradicts 3.4 and is fixed in task B.
- F2. `static/img/favicon.svg` is a green shield (`#059669`); the PNG icons are a shield on the brand gradient. Both are replaced.
- F3. «Підказки» already names the guided tours (`help.*` keys, the glossary row "The user manual"). See the renaming above and question 1.
- F4. `/manifest.webmanifest` is public and already puts the club's name under the icon (`app_title`, `app/core/web/pwa.py`). Keep.
- F5. The home date already uses the club's clock (`page.today()`). Keep; the STATE row "date (server clock)" is outdated.
- F6. On touch devices `.btn-sm` and `.nav-link` are 40 px high and `.nav-pin` is 28 px. `.avatar` puts white text on `indigo-400`, which is very likely under 4.5:1 (not measured). All are fixed in T2.0.
- F7. `/account` is already open to cabinet accounts (`ATHLETE_PATHS`), so one settings page serves every role.

## 1. Scenarios per role

**Administrator**
- Sees the club's logo and name at the top left of every page; a sticky bar with search, bell, "?" and their own name and role at the top right.
- Opens the user menu for: «Мій профіль», «Мої налаштування», «Налаштування клубу», theme, «Довідка», «Встановити на пристрій», «Вийти». There is no gear in the bar.
- Presses Ctrl+K, picks «Спортсмени», «Клуби», «Групи», «Тренери», «Турніри», «Користувачі» or «Довідка», types, opens a result.
- Uploads or deletes the club's logo on «Налаштування» → «Параметри клубу».
- Home: greeting, date, four tiles of one size, «Що важливо сьогодні», blocks.

**Coach with few rights** (attendance write, athletes read)
- Same bar. The menu has no «Налаштування клубу»; the page source has no link to `/admin`.
- The search offers only the entities the coach may read, limited to the coach's clubs.
- Home: one tile «Відмітити відвідуваність»; facts and blocks by rights.

**Coach with read only**
- No tiles: the «Швидкі дії» region is not rendered.

**Athlete / parent (cabinet)**
- Logo and name link to `/` (which redirects to `/my`). The cabinet's own navigation is unchanged.
- No search, no "?", no bell in the bar. The menu has «Мої налаштування», theme, «Довідка», «Встановити на пристрій», «Вийти».
- `GET /search` answers 403.

**Anyone not signed in**
- The sign-in page shows the club's logo and name when the installation has exactly one club; otherwise the program's icon and name.

## 2. Screen by screen

### 2.1 Top bar — `core/layout.html`

One `<header class="topbar" data-topbar-row data-no-print>` replaces both the `lg:hidden` header (lines 40–48) and the desktop row (lines 108–113).

- `.topbar`: `sticky top-0 z-30 border-b border-topbar-line bg-topbar backdrop-blur-xl lg:ml-[17.5rem]` (the tokens `--color-topbar` / `--color-topbar-line`: white @75 % / @60 % in light, surface-900 @75 % / white @8 % in dark; each interface style sets its own).
- Inner wrapper: `mx-auto flex h-14 max-w-[96rem] items-center gap-2 px-4 sm:px-6 lg:px-8`.
- `html { scroll-padding-top: 4.5rem; }` so anchors are not hidden under the bar.
- It is sticky at every width (today the desktop row scrolls away), so the bell's count and the user menu stay reachable.
- DOM order stays: skip link → bar → sidebar → main.

| Slot (left to right) | ≥1280 | ~820 (768–1023) | 390 (<640) |
|---|---|---|---|
| 1. Menu button (`btn-icon`, `icon("menu")`, `data-guide="menu"`) | absent: the sidebar is visible from 1024 | shown | hidden when the bottom navigation exists (as today) |
| 2. Brand: `club_mark("sm")` + name, link to `/`, `data-home-link` | absent: the brand is the head of the sidebar | name on one line, `truncate max-w-64 text-sm font-semibold` | name `min-w-0 flex-1 truncate` |
| `ml-auto` spacer | | | |
| 3. Search trigger (2.4) | field `h-10 w-72` with «Пошук» and `kbd` | field `w-56`, no `kbd` | `btn-icon` |
| 4. Module items (`topbar.item`: the bell) | `btn-icon` with the count badge — keep `topbar_items()` | same | same |
| 5. Help «?» (`data-help-open`, `data-guide="help"`) | `btn-icon` | `btn-icon` | not in the bar: an item of the user menu |
| 6. User menu trigger (2.3) | avatar + name + role + chevron | avatar | avatar |

- 640–767: as 390, but slot 5 is in the bar. 1024–1279: as ≥1280 with the search field `w-56`.
- At 390 the name gets about 170 px (390 − 32 padding − 32 mark − 3 × 44 buttons − gaps).
- One icon size in the bar: `size-5` inside `btn-icon` (36 × 36; 44 × 44 on `pointer: coarse`, existing rule).
- **Settings entry:** there is no gear icon at any width, for any role. Settings live in the user menu only: «Мої налаштування» for everyone, «Налаштування клубу» for administrators. Remove `settings_gear()` and `data-settings-gear`.
- While `user.must_change_password`: slots 3–5 are not rendered; the menu holds only the theme control and «Вийти».

### 2.2 Sidebar, bottom navigation, «Меню» sheet

- **Head** (lines 53–64): `club_mark("md")` replaces the shield tile. The name is `text-sm font-semibold leading-tight line-clamp-2 break-words` with `title` = full name. The tagline «База спортсменів клубу» is removed.
- **Bottom user block** (lines 83–102): removed entirely. Nothing remains at the bottom; the navigation gets the height.

| Was in the block | Goes to |
|---|---|
| Avatar, name, role | user menu trigger and menu header |
| Theme button | theme control in the user menu and on «Мої налаштування» |
| «Пароль і безпека» | tab of «Мої налаштування» |
| «Довідка» | user menu |
| «Встановити на пристрій» | user menu |
| «Вийти» | user menu |

- **«Мій профіль»** leaves the sidebar and becomes the first item of the user menu. The `NavItem` stays registered with a new field `place="user"`, so `section_keys()` of the profiles module does not change and hiding «Тренери» still does not close `/me`.
- **Bottom navigation** on a phone and the «Меню» sheet: unchanged, except that the sheet no longer contains the user block.

**The entry «Зв'язок» (1.5.1)**

The menu had more than 30 entries, 8 of them about communication. They are one entry now.

- One entry for the staff, in the place of the group; it opens the first page the person may open. Order of the tabs: «Чати», «Розсилки», «Електронна пошта», «Telegram», «Сповіщення», «Контакти», «Написати адміністратору» (coaches) or «Повідомлення від тренерів» (the super-administrator).
- «Контакти» stays here: it is an address book whose rows are phones, messengers and mail of the people a coach writes to or calls; it is no list of the club's records.
- Tabs: `core/partials/_section_tabs.html`, above the page header on every page of these addresses. Addresses, rights, hidden entries and switches are unchanged; a page without a right has no tab. One page left: a plain entry under its own name.
- First page of a tab: the row wraps (at 360 px three or four lines, everything in sight). Further in: one line that scrolls sideways, the current tab in view.
- The switch a page has of its own («Розмови» / «Оголошення», the four parts of Telegram, «Усі» / «Лише непрочитані») is underlined (`.subtabs`): two rows never look alike. The folders of the mail are a card, not a row.
- The number: the sum on the entry, its own on the tab.
- Pins of these pages keep working (a copy at the top of the menu, the bar of a phone). The star is now beside the tabs.
- The cabinet of athletes and parents is unchanged.

### 2.3 User menu — `core/partials/_user_menu.html`, `static/js/menu.js`

**Trigger** `<button type="button" id="user-menu-btn" class="user-trigger" aria-haspopup="menu" aria-expanded="false" aria-controls="user-menu" data-user-menu-open data-guide="user-menu">`
- `aria-label`: «Меню користувача: {name}».
- Avatar `.avatar` (`size-9`): the photo when the profiles module gives one (`alt=""`), else initials (first letters of the first two words of `display_name`, upper case).
- ≥1024 adds: name `max-w-40 truncate text-sm font-medium leading-tight`; role `truncate text-xs text-ink-500 dark:text-ink-400`; `icon("chevron-down", "size-4")`, turned 180° when open.
- Role text: `admin.users.superadmin` («Головний адміністратор») for the head administrator, else `role.<value>`.
- `.user-trigger`: `flex h-10 items-center gap-2 rounded-xl pl-1 pr-2 hover:bg-black/5 dark:hover:bg-white/8`; the open state has the hover background. Under 1024 it is `size-10 justify-center p-0` (`size-11` on coarse pointers).

**Panel** `<div id="user-menu" role="menu" aria-labelledby="user-menu-btn" data-user-menu hidden>`
- `absolute right-0 top-full mt-2 w-72 rounded-2xl border border-white/70 bg-white/95 p-1.5 shadow-[var(--shadow-lift)] backdrop-blur-xl dark:border-white/10 dark:bg-surface-850/95`.
- Under 640: `fixed right-3 top-[3.75rem] w-[calc(100vw-1.5rem)] max-w-72 max-h-[calc(100dvh-5rem)] overflow-y-auto`.
- Items use `.nav-link` (icon `size-5`, `text-sm font-medium`), `min-h-11` on coarse pointers, `role="menuitem"`, `tabindex="-1"`, `data-user-menu-item="<key>"`.
- The item of the current page has `nav-link-active` and `aria-current="page"`.

| # | Key | Text | Icon | Target | Shown to |
|---|---|---|---|---|---|
| — | header | avatar `size-10`, name, role (`role="presentation"`, `lg:hidden`) | | | everyone, under 1024 only |
| 1 | `profile` | «Мій профіль» | `user` | `/me` | staff, when the profiles module is on. Cabinet: no item (see below) |
| 2 | `settings` | «Мої налаштування» | `sliders` | `/account/settings` | everyone |
| 3 | `club-settings` | «Налаштування клубу» | `settings` | `/admin` | administrators only; active on `/admin…` except `/admin/changes` |
| — | separator `my-1 border-t border-black/5 dark:border-white/8` | | | | |
| 4 | theme | label «Тема» + three segments | `sun`, `moon`, `monitor` | see below | everyone |
| — | separator | | | | |
| 5 | `help-here` | «Допомога на цій сторінці» | `help` | opens `#help-dialog` | staff, under 640 only |
| 6 | `manual` | «Довідка» | `book` | `/help` (`data-manual-link`) | everyone |
| 7 | `install` | «Встановити на пристрій» | `download` | `data-install-open`, `hidden` until `pwa.js` shows it | everyone |
| — | separator | | | | |
| 8 | `logout` | «Вийти» | `logout` | `<form method="post" action="/logout">` with `csrf()`; the submit button is the `menuitem` | everyone |

- **"My profile" by role:** administrator and coach → `/me`. A cabinet account has no item in this stage: its profile is the cabinet's own first page and navigation entry, and a second link would be a duplicate. Specification 12.5 may add one with `NavItem(..., place="user", roles=("athlete",))`.
- «Пароль і безпека» is not a menu item: it is a tab of «Мої налаштування» (2.9).

**Theme control**
- `<div role="group" aria-label="Тема">`: label `px-3 pt-1 text-xs font-medium text-ink-500` «Тема»; under it `.segmented w-full` with three `<button role="menuitemradio" aria-checked class="segmented-item flex-1 justify-center" data-theme-choice="light|dark|auto">`.
- Each segment is icon + text: «Світла», «Темна», «Авто». The third has `aria-label` «Авто — як на пристрої».
- Choosing does not close the menu. The page changes at once.
- Storage: `localStorage["scm-theme"]` = `light | dark | auto`, and `POST /account/settings` with `theme=` (fetch with `X-CSRF-Token`; a failure is ignored).
- Order on page load (`static/js/theme-init.js`): `<html data-theme>` from the user's saved choice (mirrored into `localStorage`) → `localStorage` → `auto`. In `auto` the page follows `prefers-color-scheme` live.
- Default: `auto` (today's behaviour before the first toggle).
- The two-state `data-theme-toggle` on the sign-in and setup pages stays; it writes `light` / `dark`.

**«Встановити на пристрій»** — keep `static/js/pwa.js`; only the trigger moves.

| Situation | Item | Click |
|---|---|---|
| The browser offered `beforeinstallprompt` (Chrome, Edge over HTTPS) | shown | the menu closes, the install card opens with «Встановити» → the browser's prompt |
| Safari on iPhone / iPad, not installed | shown | the card with the «Поділитися» → «На початковий екран» instruction |
| Android without HTTPS | shown | the card with the browser-menu instruction |
| Already installed (`display-mode: standalone`, `navigator.standalone`) or after `appinstalled` | not shown | |
| Any other browser without a prompt (desktop Firefox, desktop Safari) | not shown: no dead item | |

The card's shield tile becomes `app_mark("md")`, because what is installed carries the program's icon (2.6).

**Keyboard and screen reader**
- Trigger: Enter, Space or ArrowDown open and focus the first item; ArrowUp opens and focuses the last.
- In the menu: ArrowDown / ArrowUp move and wrap; Home / End; Escape closes and returns focus to the trigger; Tab closes and moves on.
- In the theme group: ArrowLeft / ArrowRight move between the three; Enter or Space chooses.
- A click outside closes. Opening the search (Ctrl+K) closes the menu.
- `aria-expanded` follows the state.

### 2.4 Search — `core/partials/_search.html`, `core/_search_results.html`, `app/core/search.py`, `static/js/search.js`

**Trigger**
- ≥768: `.quick-search-btn` (existing class) with `icon("search", "size-4")`, «Пошук», and `kbd.quick-kbd` «Ctrl K» («⌘ K» on a Mac; ≥1280 and fine pointers only).
- <768: `btn-icon`.
- Both: `data-quick-search-open`, `data-guide="search"`, `aria-haspopup="dialog"`, `aria-keyshortcuts="Control+K Meta+K"`.
- Keep the Ctrl+K handler with `e.code === "KeyK"` (it works in a Cyrillic layout).
- Rendered only when the user has at least one entity. Never for a cabinet account.

**One entity at a time** (decision). Reasons:
- the owner asks to "choose" what to search;
- every entity has its own right and club scope, so mixed results would run up to seven queries per keystroke on a small local server;
- most searches are for an athlete, and mixed results would push athletes out of the eight rows;
- Enter opens the first row, which is predictable inside one entity.

The empty state offers the same query in the other entities with one tap, so nothing is lost.

**Dialog** `<dialog id="quick-search" class="dialog quick-search" aria-labelledby="quick-search-h">` (`max-w-2xl`)
1. `h2.sr-only` «Пошук».
2. Input row.
   - `input.input.pl-10#quick-search-input`, `type="search"`, `maxlength="100"`, `autocomplete="off"`.
   - `role="combobox"`, `aria-expanded`, `aria-controls="quick-search-list"`, `aria-activedescendant`, `aria-label` «Пошук: {entity}».
   - Placeholder from the chosen entity.
   - To the right, a close `btn-icon` (`icon("x")`, «Закрити»).
   - `hx-get="/search"`, `hx-trigger="input changed delay:200ms, change from:[name=scope]"`, `hx-include="[name=scope]"`, `hx-target="#quick-search-results"`, `hx-sync="this:replace"`.
3. Scope row.
   - `fieldset role="radiogroup"`; legend `text-xs font-medium text-ink-500` «Де шукати» with hint S1 (2.8).
   - `.pill` labels with hidden radios `name="scope"`, `data-search-scope="<key>"`.
   - `flex flex-wrap gap-2`; under 640 `flex-nowrap overflow-x-auto`, with the chosen pill scrolled into view.
   - Not rendered when the user has one entity.
4. `#quick-search-results`: the list `ul#quick-search-list role="listbox"` with `aria-label` «Результати пошуку»; a separate `p.sr-only role="status"` for the count.
5. Footer `text-xs` «↑ ↓ — вибрати · Enter — відкрити · Esc — закрити»; hidden on coarse pointers.

- **Default entity:** `athletes` when available, else the first by `order`.
- **Remembered:** `localStorage["scm-search-scope"]` (per device). A stored key that is not offered to this user is ignored.
- **Minimum:** 2 characters after trimming (`min_chars` of the entity). **Limit:** 8 rows.
- **Server:** `GET /search?scope=<key>&q=<text>` returns the fragment.
  - It checks on every request: role, module enabled for the role, section not hidden, permission.
  - An unknown or refused `scope` answers **403** with the text `search.forbidden` and no data.
  - Cabinet accounts get 403: `/search` is not in `ATHLETE_PATHS`.
- **Phone (<640):** a full-screen sheet: `m-0 h-dvh max-h-none w-full max-w-none rounded-none`. The input row is sticky at the top; the list scrolls with `overscroll-contain`; the footer is hidden.
- **Result row** `a.quick-item role="option" id aria-selected data-quick-item`:
  - leading: a thumbnail in `.avatar`, or initials, or an icon tile `grid size-9 place-items-center rounded-xl bg-black/5 dark:bg-white/8`, or a coloured `dot`;
  - title `block truncate font-medium`; subtitle `block truncate text-xs text-ink-500 dark:text-ink-400`, parts joined by « · »;
  - optional `badge badge-muted` on the right.
- Below the list, when the entity gives one: «Показати всі: {n}» (`data-quick-all`).
- Keep the "stale list" logic of `app.js` lines 322–338 (Enter waits for the answer to the typed text). It moves to `search.js`.

**Entities supported now**

| Key · label · order | Registered by | Matches | Row | Leads to | Needs | A coach limited to clubs sees |
|---|---|---|---|---|---|---|
| `athletes` · «Спортсмени» · 10 | athletes | every word in last name, first name, patronymic, nickname. **Only with `athlete.contacts` read:** phone (digits only; spaces, «+», brackets, dashes ignored; from 3 digits) and e-mail | photo or initials; «Прізвище Ім'я «нік»»; «12 років · {club} · {status when not active}»; the phone is added when the query was digits and the viewer may read contacts | `/athletes/{id}`; all: `/athletes?q=` | `athlete.core.read`; module on; `nav:/athletes` not hidden | athletes of the assigned clubs only (`coach_scope`); nobody without an assignment |
| `clubs` · «Клуби» · 20 | athletes (`MemberClub`) | name, short name, city | dot of the club's colour; name; «{city} · {n} спортсменів»; badge «Неактивний» | `/athletes?club={id}` | same as athletes | assigned clubs only; deleted clubs never |
| `groups` · «Групи» · 30 | groups | group name | dot of the group's colour; name; «{club} · {discipline} · тренер {name}»; badge «Неактивна» | `/schedule/groups/{id}` | `training.group.read`; module on; section not hidden | the groups the list `/schedule/groups` shows them |
| `coaches` · «Тренери» · 40 | profiles | display name | photo or initials; name; clubs and disciplines as on the coach card | `/coaches/{user_id}` | `coach.read`; module on; `nav:/coaches` not hidden | the same people as the page `/coaches` |
| `tournaments` · «Турніри» · 50 | competitions | name, location, organiser | `trophy`; name; «20.12.2026 – 21.12.2026 · {location}»; badge «Минув». Coming first, then past, newest first | `/tournaments/{id}` | `tournament.read`; module on; section not hidden | all (tournaments belong to the installation's club) |
| `users` · «Користувачі» · 80 | core | display name, login, e-mail | initials; name; «{role} · {login}»; badge «Неактивний» | `/admin/users/{id}` | administrator only | never offered; 403 |
| `help` · «Довідка» · 90 | core | existing `chapters.search` over `visible_chapters` | `book`; chapter title; snippet | `/help/{slug}` | any staff role | the chapters the manual shows them |

Teams, video lessons, shop items and partner clubs register later through the same point.

**Extension point `search.entity`**
- Constant `SEARCH_EXTENSION_POINT` and the dataclasses live in `app/core/search.py`. Core collects with `registry.extensions(...)` and never imports a module. Core's own two entities are `CORE_ENTITIES`, like `CORE_TOURS`.

`SearchEntity`:

| Field | Meaning |
|---|---|
| `key: str` | the value of `scope`; unique |
| `label_key: str` | pill text |
| `icon: str` | default leading icon of a row |
| `search: Callable[[Session, ClubContext, PermissionService, str, int], SearchPage]` | `(db, ctx, perms, query, limit)`; returns only what the viewer may see |
| `permission: str \| None` | read permission needed; `None`: any allowed role |
| `admin_only: bool = False` | |
| `nav: str \| None` | UI key of the section (`"nav:/athletes"`); hidden section → entity not offered |
| `placeholder_key`, `hint_key`, `empty_key` | a key, or a function of `PermissionService` returning a key (athletes: with or without contacts) |
| `min_chars: int = 2`, `order: int = 100`, `roles: tuple[str, ...] = STAFF_ROLES` | |

- `SearchPage`: `rows: list[SearchRow]`, `total: int`, `more_href: str | None`.
- `SearchRow`: `title`, `href`, `subtitle=""`, `image: str | None`, `initials=""`, `icon: str | None`, `color: str | None`, `badge=""` (translated text).

### 2.5 Club logo — `app/core/branding.py`, `core/partials/_brand.html`, `core/admin/_logo.html`

- **Whose:** the club of the installation (the tenant, `Club`). Member clubs keep their coloured dot and chip (`MemberClub.color`); they get no logo.
- **Stored:** `Club.settings["logo"] = {"key", "plate", "v"}`; the file goes through `app/core/storage` (`new_key(club_id, "branding", "png")`).
- **Where uploaded:** «Налаштування» → «Параметри клубу» (`/admin/options`), a new first card `section.card#logo`. Administrators only.
  - `clubinfo/form.html` gets one `field-hint` under «Назва клубу», linking to `/admin/options#logo`.
- **Accepted:** JPEG, PNG, WebP by magic bytes (existing `IMAGE_TYPES`); SVG is refused. Up to `settings.max_upload_mb` (15); at most `MAX_PIXELS`; at least 128 × 128 px.
- **Fit rule:** never cropped. The image is scaled down to fit a 512 × 512 square, centred on a transparent square canvas, and re-encoded as PNG (metadata stripped, transparency kept). This is a new function `logo()` in `app/core/storage/images.py`, beside `square_photo`. No crop tool.
- **Plate (dark theme):** an uploaded logo always stands on a plate of its own, the same in both themes.
  - «Світле» (default): `bg-white`. «Темне»: `bg-surface-900`.
  - Ring `ring-1 ring-black/10 dark:ring-white/15`; padding `p-0.5`; image `object-contain`.
  - So a dark transparent logo stays visible on the dark bar, and a white transparent logo is shown on the dark plate.
- **Served:** `GET /branding/logo?v=…` (`image/png`, long cache with `v`).
  - Signed in: the session's club.
  - Not signed in: only when the installation has exactly one club; otherwise 404.
- **Removing:** «Видалити логотип» with a confirmation; the file is deleted and the standard mark returns.
- **Audit:** replacing and deleting are recorded (who, when; no file content).

**Standard mark** — pure HTML and CSS, no file.
- Shape: a rounded square (user avatars are circles).
- Letters:
  1. Characters that are neither letters nor digits become spaces; apostrophes inside a word are dropped; split into words.
  2. Drop the words «клуб», «спортивний», «спортклуб», «ск», «го», `club`, `sport`, `sports`, `sc` (case-insensitive). If nothing is left, keep the original words.
  3. One word → its first character; two or more → the first characters of the first two. Upper case.
  - Examples: «Гарда» → «Г»; «СК „Гарда“» → «Г»; «Gracie Barra Київ» → «GB»; «Спортивний клуб» → «СК».
- Colour: index = `int.from_bytes(sha256(name.strip().casefold().encode()).digest()[:4], "big") % 10` into the fixed list `blue, indigo, violet, fuchsia, pink, rose, orange, emerald, teal, sky`.
  - Background: the `-700` shade of that family (the shade the existing chips use for text). Text: `text-white font-semibold`. The same in both themes, plus `dark:ring-1 dark:ring-white/15`.
  - A unit test computes the contrast of white on each of the ten backgrounds and requires ≥ 4.5:1.

**Macro `club_mark(size)`**

| Size | Box | Radius | Letters | Used |
|---|---|---|---|---|
| `sm` | `size-8` | `rounded-xl` | `text-xs` | top bar under 1024 |
| `md` | `size-10` | `rounded-2xl` | `text-sm` | head of the sidebar |
| `lg` | `size-14` | `rounded-[1.1rem]` | `text-xl` | sign-in page |

The mark is decorative where the name stands next to it: `alt=""` / `aria-hidden="true"`. It carries `data-club-mark="logo|generated"`.

**Where the logo appears**

| Place | Decision |
|---|---|
| Top left: head of the sidebar; top bar under 1024 | yes, with the name |
| Cabinet (`/my…`) | yes, the same shell |
| Sign-in page | yes when the installation has one club: `club_mark("lg")`, `h1` = club name (`text-gradient text-2xl font-bold break-words`), and under the form `text-xs` «Sport Club Manager» with `app_mark("xs")`. Otherwise `app_mark("lg")` + «Sport Club Manager» as today |
| Install card, installed-app icon, browser tab | no: the program's icon (2.6) |
| Printed sheets | not in this stage. When the document specifications add it: only an uploaded logo, never the coloured standard mark |

**Card «Логотип клубу»**
- `h2.card-title` + lead `text-sm text-ink-500`.
- Two previews side by side, each a mini bar `rounded-xl p-3` with `club_mark("md")` and the name:
  - «У світлій темі» on `bg-white ring-1 ring-black/5`;
  - «У темній темі» on `bg-surface-900 text-ink-100`.
- State line: «Завантажено власний логотип.» or «Зараз показано стандартний значок: перші літери назви клубу на кольоровому тлі.»
- Form `POST /admin/branding/logo` (multipart):
  - file field «Файл логотипа» with `field-hint`;
  - `.segmented` radios «Тло під логотипом»: «Світле» / «Темне», with hint S2;
  - `btn btn-primary` «Зберегти»; after the first click it is disabled and reads «Завантаження…».
- With a logo: a separate form `POST /admin/branding/logo/delete`, `btn btn-ghost btn-sm text-rose-600` «Видалити логотип», `data-confirm`.
- 390 px: previews stack; the buttons keep one row.

### 2.6 Application icon — `scripts/make_icons.py`, `static/img/`, `app/core/web/pwa.py`

- **One mark of the program, not of the club:** an **octagon with a check mark inside** — the mat or cage seen from above, and the attendance mark, the most frequent action.
- It must not be: a shield, a person silhouette, a glove or a fist, a letter.
- Colours: the existing brand gradient (`bg-brand`: `#3b82f6` → `#7c3aed` → `#ec4899`, 120°) as the tile; the mark white.
- Geometry on a 32-unit grid:
  - tile `rx="8"`;
  - regular octagon centred at (16, 16), flat sides up and down, vertex radius 10, stroke 2.4, round joins, no fill;
  - check: polyline (11.2, 16.4) → (14.6, 19.6) → (20.8, 12.6), stroke 2.4, round caps.
  - If the check closes up at 16 px, `favicon.svg` and `favicon-32.png` use stroke 3 and radius 10.5.

| File | Size | Content | Use |
|---|---|---|---|
| `favicon.svg` | vector | tile with rounded corners + mark | `<link rel="icon" type="image/svg+xml">` |
| `favicon-32.png` | 32 × 32 | same | `<link rel="icon" sizes="32x32" type="image/png">` |
| `icon-192.png`, `icon-512.png` | 192, 512 | tile with rounded corners (radius 22 %), transparent corners | manifest, purpose `any` |
| `icon-maskable-512.png` | 512 | full-bleed gradient, no transparency; the mark inside the central circle of 80 % of the side (mark's bounding circle ≤ 56 %) | manifest, purpose `maskable` |
| `icon-mono-512.png` | 512 | white mark on transparent, inside the same safe zone | manifest, purpose `monochrome` |
| `apple-touch-icon.png` | 180 × 180 | full-bleed gradient square, no transparency, no rounded corners, mark at 86 % | `<link rel="apple-touch-icon">` |

- **Light and dark tabs:** the tile carries its own background, so one favicon serves both; no `prefers-color-scheme` variant.
- **Macro `app_mark(size)`** (`xs` 16 px, `md` 40 px, `lg` 56 px) replaces every `bg-brand` + shield tile that stands for the program: `login.html` lines 8–10, the install card in `layout.html`, and any other in `app/core/templates` (check setup, offline, invitation pages with grep).
- **Installed PWA shows the program's icon, not the club's logo** (decision). Reasons:
  1. The manifest is public and read before sign-in; an installation may hold several clubs.
  2. Home-screen icons are copied at install time, so a changed logo would stay stale on phones.
  3. An arbitrary upload cannot guarantee the maskable safe zone.
  4. The third bullet of 3.2 asks for a separate recognisable icon of the application for the browser and the installed version.
- The name under the icon stays the club's name (`app_title`, keep). No fallback rule is needed.

### 2.7 Home page — `dashboard/index.html`, `dashboard/router.py`

Order on the page:

1. **Page header** (the standard `block header`, no card).
   - `h1`: «Вітаємо, {name}» (`dashboard.greeting`; one text, no time-of-day variants).
   - Under it: `<p class="mt-1 text-sm text-ink-600 first-letter:uppercase dark:text-ink-400"><time datetime="2026-12-16">середа, 16 грудня</time></p>` from `page.today()` and the existing `dashboard.date`, `dashboard.weekday.*`, `dashboard.month.*`. It is displayed as «Середа, 16 грудня».
   - Actions: «Налаштувати головну» (`btn btn-ghost btn-sm`, keep).
   - The page `<title>` stays «Головна».
2. **«Перші кроки»** (administrator, new club): the existing `first_steps` block, rendered here as a full-width card above the tiles instead of inside the block grid.
3. **«Швидкі дії»**: `section` with `h2.section-title` and hint H1, then `ul.tile-grid[data-home-actions][data-count="N"]`. Not rendered when the user has no action.
4. **«Що важливо сьогодні»**: `h2.section-title` and hint H2, then the facts list (`data-home-facts`, keep the card look). Grid `grid gap-3 sm:grid-cols-2 md:gap-4 xl:grid-cols-4`.
5. **Blocks**: `h2.sr-only` «Блоки розділів»; grid `grid gap-4 md:grid-cols-2 xl:grid-cols-3` (keep), `section.card.p-5`.

Sections are separated by `mt-6`.

**Tile** — `li > a.card.card-hover.tile[data-tile="<href>"]`
- `.tile`: `relative flex min-h-[6.5rem] flex-col gap-2 p-4 active:scale-[0.98]`.
- Icon chip `grid size-10 place-items-center rounded-2xl`, icon `size-5`.
  - First tile: `bg-brand text-white shadow-[var(--shadow-glow)]`.
  - The others: `bg-accent-500/10 text-accent-700 dark:bg-accent-400/15 dark:text-accent-300`.
- Title `text-sm font-semibold line-clamp-2 text-ink-900 dark:text-ink-100`.
- Optional caption `truncate text-xs text-ink-500 dark:text-ink-400`, one line, hidden under 768.
- Optional counter `badge badge-accent tabular-nums absolute right-3 top-3` («99+» above 99). The link then has `aria-label` «{title}: {n}».
- `HomeAction` gains `caption_key: str | None = None` and `count: Callable[[Session, ClubContext], int] | None = None`. The first set uses neither.
- Rules:
  - a tile is an action (a verb), never only a section name;
  - no two tiles share a target;
  - at most 8 tiles; a ninth registration and later ones (by `order`) are not shown.

**Grid** — `.tile-grid`: `grid gap-3 md:gap-4`, `grid-auto-rows: 1fr`. All tiles on a page have one size. Rows are left-aligned.

| Tiles | 390 (<768): 2 columns | ≥768 (~820 and ≥1280) |
|---|---|---|
| 1 | 1 (one column, full width) | 1 (of 4 columns) |
| 2 | 2 | 2 (of 4) |
| 3 | 2 + 1 | 3 (of 4) |
| 4 | 2 + 2 | 4 in one row |
| 5 | 2 + 2 + 1 | 3 + 2 (3 columns) |
| 6 | 2 + 2 + 2 | 3 + 3 (3 columns) |
| 7 | 2 + 2 + 2 + 1 | 4 + 3 (4 columns) |
| 8 | 2 + 2 + 2 + 2 | 4 + 4 (4 columns) |

CSS: `grid-cols-2`; `[data-count="1"]` → `grid-cols-1`; from 768 `grid-cols-4`, and `[data-count="5"]`, `[data-count="6"]` → `grid-cols-3`.

**Actions today and the proposed set**

| Order | Tile | Target | Module | Needs (level "propose" or higher) | Icon | Status |
|---|---|---|---|---|---|---|
| 10 | «Відмітити відвідуваність» | `/attendance` | attendance | `attendance.create` | `check` | exists |
| 20 | «Додати спортсмена» | `/athletes/new` | athletes | `athlete.core.create` | `user-plus` | exists |
| 30 | «Новий абонемент» | `/membership/new` | membership | `membership.create` | `wallet` | exists |
| 40 | «Написати оголошення» | `/messages/announcements` | messages | `message.update` | `megaphone` | new |

- Administrator (all modules on): the four, in one row at ≥768 and 2 + 2 at 390.
- Coach with attendance write only: one tile. Read-only coach: none.
- A module switched off or a hidden section takes its tile away (existing `_visible_modules`).
- Cabinet home is `/my` (portal module): no staff tiles. The shell only offers the macro `tile_grid(actions)` (`core/partials/_tiles.html`) so that 12.5 can use tiles of the same size.

**What stays, what goes**

| Element | Decision |
|---|---|
| Card «Хто ввійшов» (`data-home-header`, `profiles/_home_header.html`, extension `home.header`) | goes: name, role and photo are now in the user menu; the greeting becomes the `h1`. The coach's clubs and disciplines stay on «Мій профіль» |
| Action buttons inside that card | become the tiles |
| `h1` «Сьогодні» | goes (the date line says it) |
| `attendance/_widget.html` header button «Відмітити» → `/attendance` | duplicate of tile 1: becomes the link «Усі» → `/attendance/sessions` |
| `notifications/_widget.html`: header link «Сповіщення» and the badge «Непрочитаних сповіщень: n» | duplicates of the bell: both go. The badge of failed deliveries stays |
| A fact whose `widget` is rendered on the same page (`trainings_today`, `restricted`, `tournaments_week`, `overweight`) | not shown as a fact. It appears when the user switched that block off in «Налаштувати головну». The rule "hidden by the administrator → no fact" stays |
| Header control of every block | one look: `a.text-sm.font-medium.text-accent-700.hover:underline.dark:text-accent-400` («Усі», «Керувати», or the module's own word). This replaces the `btn btn-ghost btn-sm` + chevron variant in the attendance, medical, membership, mail and telegram blocks. On coarse pointers `py-3 -my-3` |
| All registered blocks and «Налаштувати головну» (`customize.html`) | stay |

**Empty states** (`div.card.empty-state` with an icon)

| Case | Where | Text |
|---|---|---|
| Athletes module on and the club has no athlete | in place of the facts list; tiles and blocks as usual | `icon("users")` «У клубі ще немає спортсменів. Додайте першого — і тут з'являться відвідуваність, абонементи та найближчі події.» |
| No tile and no block allowed | under the header | `icon("lock")` «Адміністратор ще не відкрив вам жодного розділу. Зверніться до адміністратора клубу.» |
| Blocks all switched off and no fact today | under the tiles | `icon("check")` «Сьогодні нічого термінового. Блоки розділів можна ввімкнути кнопкою «Налаштувати головну».» |

### 2.8 Hints — `core/partials/_hint.html`, `static/js/hints.js`, `app/core/hints.py`

- **What:** one or two sentences attached to one unclear element, shown on demand.
- **Control:** a small round button with `icon("info", "size-4")`.
- **Opens** on click, tap, Enter or Space. Never on hover.
- **Closes** on a second activation, Escape (focus stays on the button), a click or tap outside, or when focus leaves. One hint is open at a time.
- **Macro:** `{% from "core/partials/_hint.html" import hint with context %}` … `{{ hint("dashboard.hints.actions", about=_("dashboard.actions")) }}`. It renders nothing when the user switched hints off.
- **Markup:**
  - `span.hint[data-hint="<key>"]`;
  - `button.hint-btn[type=button][aria-expanded][aria-controls]` with `aria-label` «Підказка: {about}»;
  - `span.hint-pop[role="status"][data-hint-pop][hidden]`. The text is put into the `status` element on opening and cleared on closing, so a screen reader announces it.
- **Next to a heading:** the hint is a sibling of the heading in one `flex items-center gap-1` row, not inside the `h2`.
- **Look:**
  - `.hint-btn`: `inline-grid size-6 place-items-center rounded-full text-ink-500 hover:bg-black/5 hover:text-accent-700 dark:text-ink-400 dark:hover:bg-white/8 dark:hover:text-accent-300`. Open: `bg-accent-500/10 text-accent-700 dark:text-accent-300`. Coarse pointers: 44 × 44 hit area (`size-11 -m-2.5`).
  - `.hint-pop`: `absolute z-40 mt-2 w-64 max-w-[calc(100vw-1.5rem)] rounded-xl border border-black/5 bg-white p-3 text-sm font-normal normal-case tracking-normal text-ink-700 shadow-[var(--shadow-lift)] dark:border-white/10 dark:bg-surface-850 dark:text-ink-200`.
  - Position: under the button; above it when there is no room; always at least 12 px inside the window, also at 390 px.
- **How a module declares one:** it calls the macro in its own template; the text lives in its own locale file under `<module>.hints.<element>`. Plain text, at most 200 characters. No registry.
  - A unit test finds every `hint("…")` in the templates and checks that the key exists and the length.
- **Personal switch:** «Мої налаштування» → «Показувати підказки біля елементів», on by default. Stored as `UserPref` `ui.hints`, a row only when off.

**How the three kinds of help differ (no duplication)**

| | For | Starts |
|---|---|---|
| Підказка («i») | what one element means | on demand; can be switched off per user |
| Огляд сторінки | where things are on a page, several steps | by itself on the first visit (can be switched off); again from «?» |
| Довідка | how to do a task, step by step, searchable | user menu; «?» links to the chapter of the page |

A hint never repeats the text of a tour step.

**First set**

| # | Element | Key | Text |
|---|---|---|---|
| H1 | Home, heading «Швидкі дії» | `dashboard.hints.actions` | «Тут дії, які ви виконуєте найчастіше. Набір залежить від ваших прав: якщо потрібної дії немає, зверніться до адміністратора.» |
| H2 | Home, heading «Що важливо сьогодні» | `dashboard.hints.facts` | «Числа за сьогодні за часом клубу. Плитка з'являється лише тоді, коли є про що сказати. Натисніть число, щоб відкрити список.» |
| H3 | Home, block «Неповні дані спортсменів» (athletes), next to its title | `athletes.hints.attention` | «Спортсмени, у чиїх даних чогось бракує: наприклад, згоди батьків або фото. Натисніть рядок, щоб побачити список.» |
| H4 | Home, block «Відвідуваність», row «Не було понад N днів» | `attendance.hints.absent` | «Активні спортсмени, які за цей час не відвідали жодного тренування. Натисніть рядок, щоб відкрити список у звітах.» |
| S1 | Search dialog, «Де шукати» | `search.hints.scope` | «Пошук іде в одному розділі за раз. Оберіть розділ — програма запам'ятає його на цьому пристрої.» |
| S2 | Logo card, «Тло під логотипом» | `branding.hints.plate` | «Якщо логотип світлий і має прозоре тло, оберіть темне тло — інакше його не буде видно.» |

H3 and H4 are written from the block templates only (the links `?minor=yes`, `?consent=missing`, the reports link). The developer checks them against the block's actual queries before merging.

### 2.9 «Мої налаштування» and «Пароль і безпека» — `core/account_settings.html`, `core/password.html`

One area, reachable from the user menu, for every role.
- `h1` «Мої налаштування»; subheading «Ці налаштування діють лише для вашого облікового запису. Інші користувачі налаштовують свій вигляд самі.»
- `nav.tabs`:
  - «Вигляд і підказки» → `/account/settings` (new);
  - «Пароль і безпека» → `/account/password` (existing page, same address; also active on `/account/2fa`).
- While `must_change_password`: no tabs; the password page as today.
- The page is `max-w-2xl`.

**Tab «Вигляд і підказки»** — every control saves at once (`hx-post="/account/settings"`, toast «Збережено.»). A failed save puts the control back (existing `htmx:responseError` handling).

| Card | Control | Text | Default |
|---|---|---|---|
| «Вигляд» (`icon("sun")`) | `fieldset`, legend «Тема»; `.segmented` radios (stacked under 640) | «Світла» · «Темна» · «Авто — як на пристрої»; `field-hint`: «Світла, темна або така сама, як на вашому телефоні чи комп'ютері. Вибір збережеться для вашого облікового запису на всіх пристроях.» | «Авто» |
| «Підказки та огляди» (`icon("info")`) | `label.flex.items-center.gap-3.text-sm` with `span.switch` | «Показувати підказки біля елементів»; `field-hint`: «Підказка — це значок «i» поруч із назвою чи кнопкою: натисніть його, щоб прочитати коротке пояснення.» | on |
| same card; staff only, when `settings.tours_auto` | switch | «Запускати огляд сторінки під час першого відвідування»; `field-hint`: «Огляд коротко показує, що де на сторінці. Його завжди можна запустити кнопкою «?» угорі.» | on |
| same card; staff only | `btn btn-secondary btn-sm` (form `POST /tours/reset`, `next=/account/settings`) | «Показати всі огляди знову» | |

- The language choice gets a card here when a second locale exists; nothing is rendered now.
- The cabinet's own notice settings and «Налаштувати головну» stay where they are.

**Tab «Пароль і безпека»** — what changes on `password.html`
- The `h1` and tabs above; the page's own `h1` «Пароль і безпека» goes.
- Card «Зміна пароля»: unchanged.
- The card «Пошта облікового запису» is renamed **«Відновлення пароля»** (`icon("mail")`); its fields are unchanged.
  - When reset by mail is available and the account has an address: a second form in the card posts the user's login to the existing `/password/forgot`.
    - Lead: «Якщо ви забули поточний пароль, отримайте лист із посиланням і встановіть новий.»
    - Button `btn btn-secondary`: «Надіслати мені посилання для відновлення».
  - Without an address: `field-hint` «Щоб відновлювати пароль самостійно, збережіть адресу електронної пошти вище.»
- Link card to two-factor authentication and the list of sessions: unchanged.
- Resetting another user's password stays on «Налаштування» → «Користувачі» (`/admin/users/{id}`). Phone and Telegram recovery belong to 4.3 (stage 3).

### 2.10 «Допомога на цій сторінці» and the tours — `core/partials/_help.html`, `dashboard/tours.py`

- The «?» button and the dialog title become «Допомога на цій сторінці».
- The dialog holds only what is about this page:
  - the tours of the page under «Огляд цієї сторінки:»;
  - «Знайомство з програмою» (not on the home page);
  - «Довідка про цю сторінку» when a chapter exists.
- The link to the whole manual is shown only when the page has neither a tour nor a chapter. The whole manual is the «Довідка» item of the user menu.
- The two forms at the bottom (automatic start, reset) move to «Мої налаштування». In their place: one link «Налаштувати підказки та огляди» → `/account/settings`.
- Home tours:
  - the steps `gear` (administrator) and `account` (coach) are replaced by one step on `data-guide="user-menu"`;
  - the `search` step's text names all entities.

## 3. States and their look

**Sizes (one per variant)**

| Thing | Fine pointer | `pointer: coarse` |
|---|---|---|
| Top bar | `h-14` (56 px) | same |
| `btn-icon` in the bar, icon `size-5` | 36 × 36 | 44 × 44 (existing) |
| Search field | `h-10` | `min-height: 2.75rem` |
| `.btn` / `.btn-sm` | 36 / 28 px | 44 / **44** px (`.btn-sm` was 40) |
| User menu item, sidebar `.nav-link` | 36 px | **44 px** (`.nav-link` was 40) |
| Theme segment in the menu, scope pill in the search | as `.segmented-item` / `.pill` | `min-h-11` |
| `.nav-pin` | 28 px | **44 px** (`.nav-row > a` gets `pr-12`) |
| Avatar / club mark `sm` · `md` · `lg` | 36 / 32 · 40 · 56 px | same inside a 44 px target |
| Tile | `min-h-[6.5rem]`, `p-4`, chip `size-10` | same |
| Hint button | 24 × 24 | 44 × 44 hit area |
| Search row | ≥ 44 px (`py-2`, two lines) | same |

**Design-system corrections that go with this** (`static/src/app.css`, task T2.0):
- the three bold values above;
- `.avatar` gradient becomes `from-indigo-600 to-fuchsia-600`;
- secondary text that stands directly on the page background uses `text-ink-600 dark:text-ink-400`; `text-ink-500` stays for text on cards.

**Interactive states**

| Element | Hover | Focus-visible | Active / open | Disabled | Loading | Error | Empty |
|---|---|---|---|---|---|---|---|
| Bar icon buttons | existing `btn-icon` | global 2 px `accent-500` outline, offset 2 | current page: `text-accent-600 dark:text-accent-300` + `aria-current` | — | — | a failing counter shows no badge (existing) | no badge at 0 |
| User trigger | `bg-black/5 dark:bg-white/8` | outline | open: hover background, chevron turned | — | — | — | — |
| Menu item | `.nav-link` hover | outline `-outline-offset-2` | current page: `nav-link-active` | — | — | — | install item absent when not offered |
| Theme segment | `.segmented-item` hover | `ring-2 ring-accent-500/60` | chosen: `segmented-active`, `aria-checked="true"` | — | applies at once | failed save: nothing shown; the device keeps the choice | — |
| Search trigger | `hover:bg-white dark:hover:bg-white/8` | outline | — | not rendered without entities | — | — | — |
| Search input and list | row: `bg-accent-500/10 dark:bg-accent-400/15` | input ring (existing); the active row has the hover look and `aria-selected="true"` | — | — | after 150 ms a spinner replaces the search icon; the list has `opacity-50` and `aria-busy="true"` | `alert alert-error` «Не вдалося виконати пошук. Перевірте зв'язок і спробуйте ще раз.» + `btn btn-secondary btn-sm` «Повторити»; 403: «У вас немає доступу до цього розділу пошуку.» | under the minimum: the entity's hint text; nothing found: see below |
| Tile | `card-hover` lift | outline | `scale-[0.98]` | not rendered when not allowed | ordinary page load | — | region not rendered |
| Hint button | see 2.8 | outline | open look, `aria-expanded="true"` | not rendered when switched off | — | — | — |
| Logo form | — | field ring | — | «Зберегти» disabled after the first click | «Завантаження…» | `field-error` under the file field, `aria-invalid`, `aria-describedby`; nothing saved | standard mark and its state line |
| Settings switches | — | switch ring (existing) | on: `accent-600` track | — | saved at once | toast «Сталася помилка.»; the switch returns | — |

**Search, nothing found:** `p` «Нічого не знайдено за запитом «{q}».» + the entity's tip + when the user has other entities, «Пошукати в іншому розділі:» and one `btn btn-secondary btn-sm` per entity, which switches the pill and repeats the query.

**Validation of the logo**

| Rule | Text |
|---|---|
| no file chosen | «Оберіть файл із логотипом.» |
| empty file | existing «Файл порожній» |
| over the size limit | existing «Файл завеликий» |
| not JPEG / PNG / WebP (SVG included) | existing «Файл не є зображенням (JPEG, PNG або WebP)» |
| over the pixel limit | existing `error.upload.too_many_pixels` |
| smaller than 128 × 128 | «Зображення замале: потрібно щонайменше 128 × 128 пікселів.» |

**Confirmation:** «Видалити логотип клубу? Замість нього програма покаже стандартний значок із літер назви.»
**Flash:** «Логотип збережено.» / «Логотип видалено. Показано стандартний значок.» / «Збережено.» (existing).

**Both themes:** every new surface uses the existing pairs: panel `bg-white/95` ↔ `dark:bg-surface-850/95`; text `ink-900` ↔ `ink-100`; secondary `ink-500/600` ↔ `ink-400`. The club mark, its plate and the program icon look the same in both themes.

## 4. New interface texts

Plural keys follow `.one / .few / .many`. Every text was checked by hand against the rules of `tests/unit/test_terms.py`; the test itself has not been run on them.

**Core — `locale/uk.json`**

| Key | Ukrainian | Where |
|---|---|---|
| `nav.user_menu` | Меню користувача: {name} | trigger `aria-label` |
| `nav.my_settings` | Мої налаштування | menu, page heading |
| `nav.club_settings` | Налаштування клубу | menu, administrators |
| `nav.help_here` | Допомога на цій сторінці | «?» button, dialog title, menu item under 640 |
| `theme.label` | Тема | menu, settings |
| `theme.light` | Світла | |
| `theme.dark` | Темна | |
| `theme.auto` | Авто | menu segment |
| `theme.auto.long` | Авто — як на пристрої | settings, `aria-label` in the menu |
| `search.title` | Пошук | dialog heading |
| `search.input` | Пошук: {scope} | input `aria-label` |
| `search.scope` | Де шукати | legend |
| `search.results` | Результати пошуку | list `aria-label` |
| `search.keys` | ↑ ↓ — вибрати · Enter — відкрити · Esc — закрити | footer |
| `search.found.one` | Знайдено {n} результат | status for screen readers |
| `search.found.few` | Знайдено {n} результати | |
| `search.found.many` | Знайдено {n} результатів | |
| `search.none` | Нічого не знайдено за запитом «{q}». | empty |
| `search.elsewhere` | Пошукати в іншому розділі: | empty |
| `search.all` | Показати всі: {n} | under the list |
| `search.error` | Не вдалося виконати пошук. Перевірте зв'язок і спробуйте ще раз. | error |
| `search.retry` | Повторити | error |
| `search.forbidden` | У вас немає доступу до цього розділу пошуку. | 403 |
| `search.hints.scope` | (S1 in 2.8) | hint |
| `search.users.label` | Користувачі | pill |
| `search.users.placeholder` | Ім'я, логін або електронна пошта | |
| `search.users.hint` | Почніть вводити ім'я, логін або електронну пошту: щонайменше дві літери. | idle |
| `search.help.label` | Довідка | pill |
| `search.help.placeholder` | Наприклад: абонемент, пароль, турнір | |
| `search.help.hint` | Введіть слово, щоб знайти розділ довідки: щонайменше дві літери. | idle |
| `hint.open` | Підказка: {about} | hint button |
| `account.settings.lead` | Ці налаштування діють лише для вашого облікового запису. Інші користувачі налаштовують свій вигляд самі. | subheading |
| `account.settings.tab.general` | Вигляд і підказки | tab |
| `account.settings.look` | Вигляд | card |
| `account.settings.theme_hint` | Світла, темна або така сама, як на вашому телефоні чи комп'ютері. Вибір збережеться для вашого облікового запису на всіх пристроях. | |
| `account.settings.hints` | Підказки та огляди | card |
| `account.settings.hints.switch` | Показувати підказки біля елементів | |
| `account.settings.hints.hint` | Підказка — це значок «i» поруч із назвою чи кнопкою: натисніть його, щоб прочитати коротке пояснення. | |
| `account.settings.tours.switch` | Запускати огляд сторінки під час першого відвідування | |
| `account.settings.tours.hint` | Огляд коротко показує, що де на сторінці. Його завжди можна запустити кнопкою «?» угорі. | |
| `account.settings.tours.reset` | Показати всі огляди знову | |
| `auth.recovery.title` | Відновлення пароля | card on the security tab |
| `auth.recovery.lead` | Якщо ви забули поточний пароль, отримайте лист із посиланням і встановіть новий. | |
| `auth.recovery.send` | Надіслати мені посилання для відновлення | button |
| `auth.recovery.no_email` | Щоб відновлювати пароль самостійно, збережіть адресу електронної пошти вище. | |
| `branding.logo.title` | Логотип клубу | card |
| `branding.logo.lead` | Логотип видно вгорі ліворуч на кожній сторінці, на сторінці входу та в особистих кабінетах. Діє на всіх користувачів клубу. | |
| `branding.logo.own` | Завантажено власний логотип. | state |
| `branding.logo.generated` | Зараз показано стандартний значок: перші літери назви клубу на кольоровому тлі. | state |
| `branding.logo.file` | Файл логотипа | label |
| `branding.logo.file_hint` | JPEG, PNG або WebP, до {mb} МБ, щонайменше 128 × 128 пікселів. Найкраще підходить квадратне зображення: інше буде вписано у квадрат без обрізання. | |
| `branding.logo.plate` | Тло під логотипом | |
| `branding.logo.plate.light` | Світле | |
| `branding.logo.plate.dark` | Темне | |
| `branding.logo.preview.light` | У світлій темі | |
| `branding.logo.preview.dark` | У темній темі | |
| `branding.logo.saving` | Завантаження… | button while sending |
| `branding.logo.delete` | Видалити логотип | |
| `branding.logo.delete_confirm` | Видалити логотип клубу? Замість нього програма покаже стандартний значок із літер назви. | |
| `branding.logo.saved` | Логотип збережено. | flash |
| `branding.logo.deleted` | Логотип видалено. Показано стандартний значок. | flash |
| `branding.logo.error.required` | Оберіть файл із логотипом. | |
| `branding.logo.error.too_small` | Зображення замале: потрібно щонайменше 128 × 128 пікселів. | |
| `branding.hints.plate` | (S2 in 2.8) | hint |
| `help.settings_link` | Налаштувати підказки та огляди | «?» dialog |

**Core — changed**

| Key | New text |
|---|---|
| `help.title` | Допомога на цій сторінці |
| `help.here` | Огляд цієї сторінки: |
| `help.none_here` | Для цієї сторінки огляду немає. |
| `help.flash.reset` | Огляди знову запускатимуться на кожній сторінці. |
| `pwa.install.prompt` | Додайте значок програми на головний екран — і клуб відкриватиметься одним дотиком, на весь екран. |
| `pwa.install.ios` | Торкніться «Поділитися» внизу браузера, а потім «На початковий екран». Значок програми з'явиться поруч з іншими програмами. |

Removed: `help.auto_off`, `help.auto_on`, `help.reset`, `auth.email.title`, and (with the `POST /tours/auto` route) `help.flash.auto_off`, `help.flash.auto_on`.

**Modules**

| Key | Ukrainian | File |
|---|---|---|
| `dashboard.actions` | Швидкі дії | dashboard |
| `dashboard.blocks` | Блоки розділів | dashboard |
| `dashboard.tile.count` | {title}: {n} | dashboard |
| `dashboard.empty.no_athletes` | У клубі ще немає спортсменів. Додайте першого — і тут з'являться відвідуваність, абонементи та найближчі події. | dashboard |
| `dashboard.empty.no_access` | Адміністратор ще не відкрив вам жодного розділу. Зверніться до адміністратора клубу. | dashboard |
| `dashboard.empty.quiet` | Сьогодні нічого термінового. Блоки розділів можна ввімкнути кнопкою «Налаштувати головну». | dashboard |
| `dashboard.hints.actions`, `dashboard.hints.facts` | (H1, H2 in 2.8) | dashboard |
| `dashboard.tour.user.title` | Ваше меню | dashboard |
| `dashboard.tour.user.text` | Тут ваш профіль, особисті налаштування, тема, довідка й вихід. Тут само налаштування клубу: користувачі, права тренерів, модулі, резервні копії. | dashboard, administrator |
| `dashboard.tour.user_coach.text` | Тут ваш профіль, особисті налаштування з паролем і безпекою, тема, довідка й вихід. | dashboard, coach |
| `dashboard.tour.start.text` (changed) | За хвилину покажемо, де що лежить. Огляд можна пропустити й запустити знову кнопкою «?» вгорі. | dashboard |
| `dashboard.tour.start_coach.text` (changed) | За хвилину покажемо, де що лежить. Ви бачите ті розділи, до яких адміністратор дав вам доступ. Огляд можна пропустити й запустити знову кнопкою «?» вгорі. | dashboard |
| `dashboard.tour.search.text` (changed by task B, not by T2.0: the text is true only once the search covers these) | Знайдіть спортсмена, клуб, тренера чи розділ довідки з будь-якої сторінки: натисніть тут або Ctrl+K і почніть писати. | dashboard |
| `dashboard.tour.help.title` (changed) | Допомога завжди поруч | dashboard |
| `dashboard.tour.help.text` (changed) | Кнопка «?» запустить огляд сторінки, на якій ви зараз, і відкриє розділ довідки про неї. | dashboard |
| `messages.home.announce` | Написати оголошення | messages |
| `athletes.search.label` | Спортсмени | athletes |
| `athletes.search.placeholder` | Прізвище, ім'я або нік | athletes |
| `athletes.search.placeholder.contacts` | Прізвище, ім'я, нік або телефон | athletes |
| `athletes.search.hint` | Почніть вводити прізвище, ім'я або нік: щонайменше дві літери. | athletes |
| `athletes.search.hint.contacts` | Почніть вводити прізвище, ім'я, нік або телефон: щонайменше дві літери. | athletes |
| `athletes.search.none` | Перевірте написання або спробуйте частину прізвища. | athletes, tip under `search.none` |
| `athletes.search.clubs.label` | Клуби | athletes |
| `athletes.search.clubs.placeholder` | Назва клубу або місто | athletes |
| `athletes.search.clubs.hint` | Почніть вводити назву клубу або місто: щонайменше дві літери. | athletes |
| `athletes.search.clubs.count.one` | {n} спортсмен | athletes |
| `athletes.search.clubs.count.few` | {n} спортсмени | athletes |
| `athletes.search.clubs.count.many` | {n} спортсменів | athletes |
| `athletes.search.inactive` | Неактивний | athletes |
| `athletes.hints.attention` | (H3) | athletes |
| `attendance.hints.absent` | (H4) | attendance |
| `groups.search.label` | Групи | groups |
| `groups.search.placeholder` | Назва групи | groups |
| `groups.search.hint` | Почніть вводити назву групи: щонайменше дві літери. | groups |
| `groups.search.coach` | тренер {name} | groups |
| `groups.search.inactive` | Неактивна | groups |
| `profiles.search.label` | Тренери | profiles |
| `profiles.search.placeholder` | Ім'я або прізвище тренера | profiles |
| `profiles.search.hint` | Почніть вводити ім'я або прізвище тренера: щонайменше дві літери. | profiles |
| `competitions.search.label` | Турніри | competitions |
| `competitions.search.placeholder` | Назва турніру або місто | competitions |
| `competitions.search.hint` | Почніть вводити назву турніру або місто: щонайменше дві літери. | competitions |
| `competitions.search.past` | Минув | competitions |
| `clubinfo.hint.logo` | Логотип клубу змінюють у налаштуваннях, на сторінці «Параметри клубу». | clubinfo |

Removed:
- `athletes.quick.*`;
- `dashboard.today`, `dashboard.header`, `dashboard.empty`;
- `dashboard.tour.gear.*`, `dashboard.tour.account.*`;
- `profiles.home.*`.

Reused unchanged:
- `nav.search`, `nav.me`, `nav.security`, `nav.logout`, `manual.title`, `pwa.install.open`;
- `dashboard.greeting`, `dashboard.date`, `dashboard.facts`, `dashboard.customize`;
- `common.*`, `admin.users.superadmin`, `admin.users.inactive`.

**Glossary (`docs/manual.md`):** add rows for «підказка», «огляд сторінки», «Допомога на цій сторінці», «Мої налаштування» / «Налаштування клубу», «логотип клубу» / «стандартний значок» / «значок програми», and the theme names. Change the last sentence of the row "The user manual". No new rule in `test_terms.py` is required.

## 5. Accessibility and phone notes

- **Landmarks:** one `header` (the bar), `nav` (sidebar, `aria-label` «Головна навігація»), `main#main`, `nav` (bottom bar). The skip link stays first.
- **User menu:** see 2.3. Focus returns to the trigger on Escape. The sign-out button is a real form submit, so it works without JavaScript once the menu is open.
- **Search:** the input is a combobox owning a listbox; the active option is exposed through `aria-activedescendant`, not only by colour. The count and "nothing found" are announced through the `status` paragraph. Closing returns focus to the trigger (native `dialog`).
- **Hints:** not hover-only, reachable by Tab, activated by Enter or Space, announced on opening, closed by Escape without moving focus. The "i" has a text name («Підказка: …»).
- **Colour is never the only signal:** the current page has `aria-current`, the chosen theme `aria-checked`, the search scope a checked radio, badges carry text.
- **Club mark** is decorative next to the name. On a phone the name stays visible, truncated, with the full name in `title` and in the page `<title>`.
- **Contrast:** ≥ 4.5:1 for text and ≥ 3:1 for icons and the marks, in both themes. The ten standard-mark colours are checked by a unit test.
- **Touch targets** ≥ 44 px on `pointer: coarse`: bar buttons, user trigger, menu items, theme segments, scope pills, result rows, tiles, hint buttons, small buttons, sidebar links and pins.
- **390 px:**
  - the page never scrolls sideways;
  - the bar is logo, name, search, bell, avatar;
  - the user menu is a panel under the bar, scrolling inside itself;
  - the search is a full-screen sheet with a 16 px input (no zoom in Safari);
  - tiles are in two columns;
  - a hint popover stays 12 px inside the window.
- **~820 px:** the menu button is in the bar; there is no bottom navigation (it ends at 768); the search is a field.
- **Reduced motion:** the existing global rule covers the new transitions.
- **Print:** the bar is hidden (existing `header` rule, plus `data-no-print`).
- **CSP:** all behaviour is in `static/js/*.js` and Alpine attributes; no inline script or `on*` handler.

## 6. Acceptance criteria

**Top bar and user menu**
1. At 1280 px the bar stays at the top while the page scrolls. From left to right on the right side: search field, bell, «?», trigger with avatar, name and role. No gear icon exists on any page for any role (`data-settings-gear` is gone).
2. At 1280 px the head of the sidebar shows the club mark and the name (up to two lines) and no tagline. The sidebar has no user block: no theme button, «Пароль і безпека», «Довідка», install entry or «Вийти» inside `aside`.
3. At 820 px the bar shows: menu button, club mark, name, search field, bell, «?», avatar. At 390 px: club mark, name (truncated), search icon, bell, avatar; «?» is the menu item «Допомога на цій сторінці».
4. Administrator's menu, in order: «Мій профіль» (`/me`), «Мої налаштування» (`/account/settings`), «Налаштування клубу» (`/admin`), theme, «Довідка» (`/help`), «Встановити на пристрій» (only when offered), «Вийти».
5. A coach's page contains no `href="/admin"` and no «Налаштування клубу». A cabinet account's menu has neither «Мій профіль» nor «Налаштування клубу» nor «Допомога на цій сторінці».
6. «Мій профіль» is not in the sidebar. `/me` opens for an administrator and for a coach. A coach from whom «Тренери» is hidden still opens `/me`.
7. Keyboard: Enter, Space and ArrowDown open the menu on its first item; ArrowUp on the last; arrows wrap; Home and End work; Escape closes and focus is on the trigger; Tab closes. `aria-expanded` matches the state.
8. Theme: each of the three choices changes the page at once without closing the menu and survives a reload. After signing in with the same account in another browser the saved theme is applied without a flash of the other theme. With «Авто», switching the device's theme changes the page without a reload.
9. «Вийти» sends `POST /logout` with the CSRF token; a request without the token does not sign out.
10. «Встановити на пристрій»: absent in an installed (standalone) window and in a browser without an install offer; present in Chrome over HTTPS and in Safari on an iPhone; clicking opens the install card, whose picture is the program's icon.
11. With a temporary password (`must_change_password`) the bar has no search, bell or «?», and the menu holds only the theme and «Вийти».
12. The bell keeps its count and its `aria-label` «Сповіщення (n)»; a cabinet account has no bell in the bar.

**Search**
13. Ctrl+K and Cmd+K open the dialog from any staff page, also with a Cyrillic keyboard layout. The trigger is at the top right at all three widths.
14. An administrator with all modules sees seven pills in the order: «Спортсмени», «Клуби», «Групи», «Тренери», «Турніри», «Користувачі», «Довідка». «Спортсмени» is chosen the first time.
15. A coach without `athlete.core.read` has no «Спортсмени» and no «Клуби» pill, and `GET /search?scope=athletes&q=<existing name>` and `scope=clubs` answer 403 with no name in the body. The same holds for `groups` without `training.group.read`, `coaches` without `coach.read`, `tournaments` without `tournament.read`.
16. `GET /search?scope=users&q=…` answers 403 for every coach; the pill «Користувачі» is in no coach's page.
17. A module switched off for coaches, or a section hidden in «Інтерфейс», removes its pill for that coach and makes its `scope` answer 403; the administrator still has it.
18. A cabinet account's pages contain neither `data-quick-search-open` nor `id="quick-search"`; `GET /search?scope=help&q=абонемент` answers 403; Ctrl+K does nothing.
19. A coach assigned to club A does not find an athlete of club B, club B itself, or a group of club B; an unassigned coach finds no athlete and no club.
20. Without `athlete.contacts`, typing the digits of an existing athlete's phone, or the athlete's e-mail, finds nobody; the placeholder is «Прізвище, ім'я або нік». With the right, both find the athlete and the placeholder names the phone. The same holds for `/athletes?q=`.
21. One character shows the entity's hint text and sends no data request beyond the debounce; two characters show results within the limit of eight rows and, where more exist, «Показати всі: n».
22. Nothing found shows «Нічого не знайдено за запитом «…».» and a button per other entity; pressing one switches the pill and shows that entity's results for the same text.
23. With the server stopped, typing shows the error alert and «Повторити»; after the server returns, «Повторити» shows results.
24. The chosen entity is chosen again after closing and reopening the dialog and after a reload. A remembered entity that the user may no longer use falls back to the first available.
25. ArrowDown and ArrowUp move the active row (also exposed to a screen reader); Enter opens it; Enter pressed while the list is stale opens the first row of the new answer; Escape closes and focus returns to the trigger.
26. At 390 px the dialog fills the screen, the pills scroll sideways in one row, and the input does not make Safari zoom.
27. A test module that registers a `SearchEntity` appears as a pill and returns its rows without any change in `app/core`.

**Club logo**
28. A club without a logo shows the standard mark: for «СК „Гарда“» the letter «Г»; for «Gracie Barra Київ» «GB». The colour is the same after a restart and on every page.
29. An administrator uploads a PNG with transparency (300 × 120): it appears whole, not cropped, at the top left of every page, in the cabinet and on the sign-in page of a one-club installation.
30. With «Тло під логотипом» = «Темне» the logo stands on a dark plate in both themes; with «Світле» on a white plate in both themes. The two previews show this before saving a new file.
31. A 100 × 100 image, a text file renamed to `.png`, an SVG and a file over the limit are each refused with the text of section 3, and the previous logo stays.
32. «Видалити логотип» asks for confirmation; afterwards the standard mark is back everywhere and the file is gone from storage.
33. A coach gets 403 on `POST /admin/branding/logo` and on the delete route, and sees no logo card. Upload and deletion each leave an audit record.
34. `GET /branding/logo` without a session answers the image in a one-club installation and 404 when there are two clubs.
35. Member clubs still show their coloured dot or chip; no logo field exists for them.
36. A name of 60 characters takes at most two lines in the sidebar and one truncated line in the bar at 390 px, with the full name in `title`.

**Application icon**
37. The browser tab, the install card, the sign-in page of a multi-club installation and the installed application show the octagon-and-check mark on the brand gradient. No shield remains as the program's mark, and no green favicon.
38. `/manifest.webmanifest` lists 192 and 512 (`any`), 512 `maskable` and 512 `monochrome`; the name is still the club's name in a one-club installation.
39. In Chrome's maskable preview (circle and squircle) the mark is not cut; on an iPhone the home-screen icon has no transparent or doubled corners.
40. The favicon is recognisable at 16 px on a light and on a dark tab strip.

**Home page**
41. The `h1` is «Вітаємо, {display name}»; under it is the club's date in the form «Середа, 16 грудня» inside `<time datetime="…">`. With the club's time zone a day ahead of the server's, the club's day is shown.
42. The card «Хто ввійшов» is gone; the page has no second place with the user's role.
43. An administrator with all modules sees four tiles in this order: «Відмітити відвідуваність», «Додати спортсмена», «Новий абонемент», «Написати оголошення». All four have one width and height.
44. Grid: with 1–8 tiles (test data) the rows are exactly those of the table in 2.7 at 390, 820 and 1280 px, left-aligned.
45. A coach with only attendance write sees exactly one tile; a read-only coach sees no «Швидкі дії» region; switching the messages module off removes the fourth tile for everyone.
46. No element on the home page links to the same address as a tile: the attendance block's header link goes to `/attendance/sessions`.
47. With the block «Відвідуваність» shown, there is no fact «Тренувань сьогодні»; after switching the block off in «Налаштувати головну», the fact appears (on a day with a training). The same holds for restrictions, tournaments of the week and weight.
48. The notifications block has no link to `/notifications` and no unread badge; the failed-delivery badge remains for the administrator.
49. Every block header uses the same link style on the right; no block has a ghost button with a chevron there.
50. A new club without athletes shows «Перші кроки» above the tiles (administrator) and the "no athletes" card in place of the facts. A coach without any right sees the "no access" card.

**Hints**
51. With hints on (the default for a new user) the home page shows an «i» next to «Швидкі дії» and «Що важливо сьогодні», the search dialog next to «Де шукати», and the logo card next to «Тло під логотипом».
52. A hint opens by click, by tap on a phone and by Enter or Space; it does not open on hover; Escape closes it and focus stays on the button; opening a second hint closes the first; a screen reader announces the text.
53. At 390 px an opened hint is fully inside the window.
54. After switching «Показувати підказки біля елементів» off, no page contains `data-hint`; another user of the same club still sees hints.
55. Every `hint("…")` key exists in a locale file and its text is at most 200 characters (unit test).

**«Мої налаштування», security, help**
56. `/account/settings` opens for an administrator, a coach and a cabinet account, with the tabs «Вигляд і підказки» and «Пароль і безпека». Each switch and the theme save without a «Зберегти» button and survive a reload.
57. A cabinet account sees the theme and the hints switch, and no tour controls.
58. «Пароль і безпека» has the cards «Зміна пароля» and «Відновлення пароля», the two-factor link and the sessions. With mail configured and an address saved, «Надіслати мені посилання для відновлення» produces the reset letter. Without an address the button is absent and the explanation is shown.
59. The «?» dialog is titled «Допомога на цій сторінці», lists the tours of the page and the chapter about it, has no automatic-start or reset buttons, and links to `/account/settings`.
60. The home tour of both roles has a step on the user menu and none on a gear or on the sidebar's bottom; it runs to the end at 1280 and at 390 px.

**General**
61. At 390 px none of `/`, `/account/settings`, `/account/password`, `/admin/options`, `/athletes` scrolls sideways.
62. Measured in the browser in both themes, text contrast is ≥ 4.5:1 for: the date line, tile titles, menu items, the role under the name, search subtitles, hint text. The white letters of every standard-mark colour pass the unit test.
63. On a touch device every control listed in section 5 is at least 44 × 44 px.
64. `tests/unit/test_terms.py`, `tests/unit/test_i18n.py` and the template tests pass; no «підказк…» remains in a text that means a tour.
65. The browser console shows no Content-Security-Policy violation on the home page, with the menu, the search and a hint opened.

## 7. Development tasks

One small preparatory task, then four tasks that share no file, then documentation.

**T2.0 Foundation** (first; main stays unchanged for the user)
- `locale/uk.json` and the module locale files: every key of section 4 (new, changed), and the removed keys once their last user is gone. After T2.0 nobody else edits locale files; a correction goes through the coordinator. The one exception is `dashboard.tour.search.text`, which task B changes (see B).
- `core/partials/_icons.html`: `chevron-down`, `monitor`, `sliders`.
- `static/src/app.css`: `@import` of `shell.css`, `search.css`, `brand.css`, `home.css` (created empty); the corrections of section 3 (`.btn-sm`, `.nav-link`, `.nav-pin`, `.avatar`, `scroll-padding-top`).
  - If the Tailwind build refuses partial imports, use four marked sections at the end of `app.css` instead, merged in the order below.
- `core/base.html`: `<html data-theme="{{ theme_pref }}">`; script tags for `theme.js`, `menu.js`, `search.js`, `hints.js`; the icon links of 2.6.
- `static/js/app.js`: move the theme block to `theme.js` and the quick-search block to `search.js`, unchanged.
- `app/core/modules/registry.py`: `NavItem.place = "sidebar"`, `HomeAction.caption_key`, `HomeAction.count`.
- Stubs with the final names:
  - `app/core/search.py` (dataclasses, `scopes_for` returning nothing);
  - `app/core/branding.py` (`brand_for`);
  - `app/core/hints.py` (`enabled`, `set_enabled`);
  - `app/core/personal.py` (`theme`, `set_theme`);
  - `app/core/usermenu.py` (`build`, `USER_AVATAR_EXTENSION_POINT`);
  - the macro files `_brand.html`, `_search.html` (wrapping today's `quick_search`), `_hint.html` (renders nothing), `_user_menu.html`, `_tiles.html`.
- `Page.context` in `app/core/web/templating.py`: the keys `brand`, `search_scopes`, `hints_on`, `theme_pref`, `user_menu`, `user_photo`, each filled by the stub module's function.
- Wiring lines in module `__init__.py` files:
  - `SEARCH` lists from empty `app/modules/{athletes,groups,profiles,competitions}/search.py`;
  - the avatar contribution from `app/modules/profiles/avatar.py`;
  - `place="user"` on `nav.me`.
- `docs/manual.md`: the glossary rows.
- Empty routers `app/core/web/account.py`, `search.py`, `branding.py`, included in `app/main.py`, so that A, B and C add routes to their own file and none edits `main.py`.
- Tests, owned by the coordinator like the locale files (no task edits them; a correction goes through the coordinator):
  - `tests/unit/test_shell_contract.py`: the names of the contract table below, the shared files, the sizes of section 3;
  - `tests/api/test_shell_smoke.py`: only what no task changes: every kind of page renders with the context keys of the shell, a page with a theme control carries `data-theme-toggle`, the three routers are mounted.
- `tests/api/test_shell_start_{a,b,c,d}.py`: where each task starts (today's layout, the neutral stubs). Each belongs to the task of its letter, which replaces it with its own tests.

**A. Top bar, user menu, theme, «Мої налаштування», help dialog**
- Owns:
  - `core/layout.html`, `core/partials/_user_menu.html`, `core/partials/_help.html`;
  - `core/account_settings.html` (new), `core/password.html`, `core/account_2fa.html`;
  - `app/core/usermenu.py`, `app/core/personal.py`, `app/core/web/account.py` (the empty router of T2.0);
  - `app/core/web/templating.py` after T2.0 (`settings_gear` removed, `build_nav` skips `place="user"`);
  - `static/js/theme.js`, `theme-init.js`, `menu.js`; `static/src/shell.css`;
  - `app/modules/profiles/avatar.py`; `app/modules/dashboard/tours.py`.
- Tests: `tests/api/test_admin.py` (gear), `test_help.py`, `e2e/test_help.py`, `e2e/test_phone.py`, `e2e/test_storage_cloud.py` (it clicks `[data-theme-toggle]`: the hook stays, see the contract table), the install lines of `test_pwa.py`, `tests/api/test_shell_start_a.py`; new tests for the menu and the settings page.
- Needs: `club_mark`, `app_mark` (C); `search_trigger`, `search_dialog` (B); `hint` and `hints.set_enabled` (D). The stubs are enough to build and test.

**B. Search with its extension point**
- Owns:
  - `app/core/search.py`, `app/core/web/search.py` (the empty router of T2.0), `core/partials/_search.html`, `core/_search_results.html`;
  - `static/js/search.js`, `static/src/search.css`;
  - `app/modules/{athletes,groups,profiles,competitions}/search.py`;
  - the removal of `athletes/quick.py`, its three templates and its `on_startup` line in `athletes/__init__.py`;
  - the name-only matching (F1) in `athletes/queries.py` and `service.py`;
  - one text in `app/modules/dashboard/locale/uk.json`: `dashboard.tour.search.text` gets its text of section 4 together with the search that makes it true (T2.0 keeps the old text; the only locale edit outside T2.0).
- Tests: `tests/api/test_quick_search.py` becomes `test_search.py`; the search lines of `e2e/test_smoke.py`; `tests/api/test_shell_start_b.py`.
- Needs: the `hint` macro (D) for S1; nothing else.

**C. Club logo, standard mark, application icon**
- Owns:
  - `app/core/branding.py`, `app/core/web/branding.py` (the empty router of T2.0), `app/core/storage/images.py` (`logo()`);
  - `core/partials/_brand.html`, `core/admin/options.html`, `core/admin/_logo.html` (new), `core/login.html` and other core templates with the program's mark;
  - `scripts/make_icons.py`, `static/img/*`, `app/core/web/pwa.py`, `static/src/brand.css`;
  - one line in `clubinfo/templates/clubinfo/form.html`.
- Tests: new `tests/api/test_branding.py`, image unit tests, the icon lines of `test_pwa.py`, `tests/api/test_shell_start_c.py`.
- Needs: the `hint` macro (D) for S2.

**D. Home page grid and hints**
- Owns:
  - `app/modules/dashboard/**` except `tours.py`;
  - `core/partials/_hint.html`, `core/partials/_tiles.html`, `app/core/hints.py`, `static/js/hints.js`, `static/src/home.css`;
  - the block templates `app/modules/*/templates/*/_widget*.html`;
  - `app/modules/messages/__init__.py` (the new action);
  - `app/modules/profiles/__init__.py` (removing `home.header`), `profiles/_home_header.html` and its context function.
- Tests: `tests/api/test_home_today.py`, `tests/api/test_shell_start_d.py`; new tests for the grid, the facts rule, hints and the hint-key check.
- Needs: A's settings page to show the switch (A calls `hints.set_enabled`).

**E. Documentation and sweep** (last)
- Manual chapters `20-first-steps`, `30-account`, `40-phone`, `25-home`, `10-my-cabinet`, `90-faq`.
- Pictures `home-admin`, `home-coach`, `home-customize`, `phone-home`, `account`, `login`.
- `docs/architecture.md` (rows `search.entity`, `user.avatar`), `docs/adding-a-module.md` (search entity, hint macro, tile fields, `place="user"`), `docs/interface.md`.
- `CHANGELOG.md`, `README.md`, `STATE.md`.
- A run of the e2e suite at 1280, 820 and 390 px in both themes.

**Contract between the tasks** (names fixed by T2.0)

| Name | Owner | Used by |
|---|---|---|
| `club_mark(size)`, `app_mark(size)`; context `brand` (`name`, `logo_url`, `plate`, `letters`, `color`) | C | A (layout), C (sign-in) |
| `search_trigger("field" \| "icon")`, `search_dialog()`; context `search_scopes` | B | A (layout) |
| `hint(key, about="")`; context `hints_on`; `hints.enabled`, `hints.set_enabled` | D | A, B, C, modules |
| `user_menu()`; context `user_menu`, `user_photo`, `theme_pref`; `personal.theme`, `personal.set_theme`; `POST /account/settings` | A | T2.0 (base), D (switch) |
| `tile_grid(actions)` | D | later: 12.5 |
| `SEARCH_EXTENSION_POINT = "search.entity"`, `SearchEntity`, `SearchPage`, `SearchRow` | B | modules |
| `NavItem.place`, `HomeAction.caption_key`, `HomeAction.count` | T2.0 | A, D |
| `data-*` hooks: `data-topbar-row`, `data-user-menu-open`, `data-user-menu`, `data-user-menu-item`, `data-theme-choice`, `data-quick-search-open`, `data-search-scope`, `data-quick-item`, `data-club-mark`, `data-home-actions`, `data-tile`, `data-hint`, `data-hint-pop` | as above | tests, tours |
| `data-theme-toggle`: every page that has a theme control (the layout of the staff and of the cabinet, the sign-in and setup pages) carries one element with it, wherever the control lives (today the sidebar, after task A the user menu); a click on it, also one made by a script, switches the page between light and dark at once (`static/js/theme.js`) | A | `e2e/test_storage_cloud.py`, `tests/api/test_shell_smoke.py` |

**Order of merging:** T2.0 → A, B, C, D in any order (each rebased on main; they own different files) → E.
- If they are reviewed one after another, take A first: the other three are easier to check in the final bar.
- The only shared test file is `tests/api/test_pwa.py` (A: install entry; C: icon list), in different places.

## 8. Open questions for the coordinator

1. **The word «підказки».** Today it names the guided tours. This spec gives it to the «i» explanations (the owner's wording in 3.3 and 16.2) and renames the tours «огляд сторінки». This changes nine core texts, four dashboard texts and one manual chapter. Recommended: accept. The alternative is to keep «підказки» for tours and call the «i» «пояснення», which contradicts the owner's own words.
2. **Installed application icon.** This spec uses the program's icon with the club's name under it, never the club's logo (reasons in 2.6). Recommended: accept. If the owner expects the club's logo on the phone, it needs a per-club manifest, generated maskable files and a rule for stale icons — a separate task.
3. **Sign-in page.** The club's logo and name are shown to anyone who opens the address when the installation has one club; the logo file is then public. Recommended: yes — a logo is public by nature, and parents recognise the club.
4. **The card «Хто ввійшов» on the home page** (photo, role, the coach's clubs and disciplines, «Додати фото») is removed as a duplicate of the user menu. Recommended: accept. The coach's clubs remain on «Мій профіль».
5. **Facts that repeat a visible block are not shown** (2.7). A default administrator will then see fewer tiles in «Що важливо сьогодні» (schedule, birthdays, new orders). Recommended: accept, as 3.1 asks to remove duplicates.
6. **Search by phone and e-mail without the contacts right (F1)** also affects the athlete list filter `/athletes?q=`. This spec fixes both in task B because they share one function. Confirm, or move the list part to the specification of 3.5.
7. **Theme stored per account** (it follows the user to another device), with «Авто» as the default. The alternative is per device only, as today. Recommended: per account — 16.2 calls it a personal setting.
8. **Fourth tile «Написати оголошення».** The owner names three actions "and other needed ones". Recommended: add it, as it gives one full row of four. Without it the administrator has three tiles and an empty quarter.

## 9. Coordinator's decisions on the open questions (16.12.2026)

1. Accepted: «підказки» are the short "i" explanations (the owner's own word in 3.3 and
   16.2); the guided tours become «огляд сторінки», the home one stays «Знайомство з
   програмою».
2. Accepted for this stage: the installed application and the browser tab carry the
   program's icon with the club's name under it. Whether the owner wants the club's logo
   as the installed icon is asked as a question in `STATE.md`; it would be a separate task.
3. Yes: with exactly one club in the installation the sign-in page shows its logo and name.
4. Accepted: the card «Хто ввійшов» leaves the home page; the coach's clubs stay on «Мій
   профіль».
5. Accepted: a fact that repeats a visible block is not shown.
6. Confirmed: phone and e-mail are matched only with the right to read contacts, in the
   search and in the filter of the athlete list alike (task B).
7. Per account, default «Авто».
8. Accepted: the fourth tile «Написати оголошення».

Order of work: T2.0 first, alone. A, B, C and D start when T2.0 is merged, each in its own
worktree with the files of section 7 and nothing else; a change outside one's own files
goes through the coordinator. E is last. Stage 1 is still being merged while T2.0 is
written (club clock sweep, freeze periods, savepoints): T2.0 is rebased on them by the
coordinator before its merge.
