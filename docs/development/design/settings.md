# Settings («Налаштування») (16.1–16.3; settings part of 3.1) — screen specification

Scope: the structure and navigation of the settings, the settings home page, the «Діє на» line, the pages «Загальні налаштування», «Функції програми», «Що бачать тренери», «Права тренерів», «Журнал змін», and the common skeleton of the data pages.
Not in scope: users, roles, invitations, password reset (stage 3); the content of reference lists; the functions of backups, storage and the trash (stage 10); the pages behind `/account…` (shell specification).
Built after: the shell specification (`shell-and-home.md`: `hint()`, the user menu, the logo card on `/admin/options`) and the audit tasks T1 (sizes) and T2 (confirm dialog with `data-confirm-label`, submit lock, loading bar).

Nothing here was run in a browser or in tests. Every text was checked by hand against the rules of `tests/unit/test_terms.py`; the test itself was not run on them. Statements marked **(V)** were written from templates and locale files only: the developer checks them against the code before merging and reports a mismatch to the coordinator.

**Fixed words (use only these):**

| Thing | Word | Not |
|---|---|---|
| The area | «Налаштування» (menu item «Налаштування клубу», shell spec) | «адміністрування», «параметри» |
| A part of the settings | «розділ налаштувань» | «група», «вкладка» |
| A switchable part of the program (code: module) | «функція»; the page is «Функції програми» | «модуль», «плагін», «розширення» |
| Hiding parts from coaches (code: interface) | «Що бачать тренери» | «Інтерфейс» |
| Club options page | «Загальні налаштування»; one row is «налаштування» | «Параметри клубу», «опції» |
| Storage monitor page | «Місце на диску» | «Сховище», «Моніторинг сховища» |
| Cloud page | «Хмарні копії» (glossary) | «Хмара» |
| Audit log | «Журнал змін» (owner's word, 16.3) | «Хто що змінив», «аудит» |
| Trash | «Кошик» (glossary, 17.3) | «Видалені» |
| The first administrator | «головний адміністратор» | «суперадміністратор» in the interface |
| Cabinet accounts as an audience | «спортсмени й батьки» | «клієнти» |
| Second step of sign-in | «Двофакторна автентифікація» (glossary) | «2FA» as a page name, «двоетапний вхід» |
| Author of automatic log entries | «Система» (glossary) | «Програма», «Робот» |

W-16 is followed except where the glossary or the owner's own word decides otherwise («Журнал змін», «Хмарні копії», «Кошик»).

**What the code does today that this spec relies on:**
- F1. Settings navigation is a registry: `CORE_ADMIN_TABS`, `SUPERADMIN_TABS`, `ADMIN_GROUPS`, `group_admin_tabs`, `build_admin_tabs` in `app/core/web/templating.py`; `AdminTab(key, label_key, href, icon, order, group)` in `app/core/modules/registry.py`. A module's tab is listed only while the module is on for the actor. An unknown `group` silently falls into `reference`. Keep the mechanism.
- F2. Head administrator only today: `/admin/backups` and its API (`SuperAdminActor`, 403), `/setup/storage`, the block «Резервні копії в хмарі» on `/admin/cloud`, the backup links on `/admin/storage`, the home block of the last backup. Only the head administrator may change the head administrator's account; another administrator resets two-factor authentication only for non-administrators.
- F3. `/admin/audit` is open to every administrator (`AuditQueryService`). It also lists rows with `club_id IS NULL`. `summary` is never displayed. The service can filter by `actor_id`; the form cannot. The form's action list is hard-coded (19 actions); about 30 more are recorded.
- F4. Every `BusinessModel` is audited field by field. `__audit_exclude__` keeps passwords, tokens, secrets and message bodies out. `medical_certificate` (`issuer`, `note`, `file_key`), `restriction` (`title`, `note`) and `insurance_policy` (`notes`) have no exclusions, so their values are in the log now. `ChangeRequestService` copies proposed values into `changes` through `record()`. The table is append-only (database triggers), so values already stored cannot be removed.
- F5. `Page.fmt_dt` formats in `settings.timezone` (the installation's zone), not the club's option. `exchange/admin.html` prints `created_at.strftime(...)` with no zone conversion.
- F6. Function switches: `ModuleToggleService.ROLES = ("*", "coach", "athlete")`. Every toggleable module gets all three switches. The server stores any role for any module, and a role switch while the club switch is off. `depends_on` is an installation dependency and is not consulted. A switched-off module answers 404 (`module_guard`); its club options are not listed and answer 404. Jobs check the switch per club in `notifications`, `cloud`, `mail`, `storage_monitor`, `telegram_hub`. No `is_enabled` call exists in the `membership`, `medical` or `shop` packages.
- F7. «Інтерфейс» (`app/core/ui.py`): a club default and per-coach exceptions; administrators and cabinet accounts are never affected; hidden paths answer 404; hiding every menu entry of a module makes it behave as off for that coach (`module_hidden`). `ui_sections` lists modules that are on for the club even when they are off for coaches, so those switches do nothing.
- F8. Permissions: each cell saves at once over HTMX with the toast «Права оновлено.» and returns on error; presets replace all levels of one coach. Keep. `.matrix` forbids wrapping and the sticky column is `bg-inherit` (transparent).
- F9. One club option exists on main: `core.timezone`. "Whom it affects" is a sentence inside `hint_key`. The select has 19 nearby zones and about 410 others, as raw names.
- F10. Two other places read the log: the home block «Останні зміни» and «Історія» on the athlete profile (administrators; raw field names; link to `/admin/audit`).
- F11. One role, `athlete`, serves the cabinets of athletes and of parents.

---

## 1. Scenarios per role

**Head administrator**
- Opens «Налаштування клубу» from the user menu and lands on the settings home page: five sections with all their pages.
- Switches a function off for the club, for coaches or for cabinets; reads what happens to the data before confirming.
- Sets one coach's rights on a phone: chooses the coach, then a level per row.
- Opens «Журнал змін», filters by person and period, opens an entry and reads «Телефон: було … → стало …».
- Creates and downloads a backup.

**Another administrator**
- Same, without «Резервні копії» and «Журнал змін». Neither is in the navigation; a direct address answers 403 with an explanation.

**Coach**
- Never opens a settings page: no menu item, and every `/admin…` and `/api/v1/admin…` address answers 403.
- Feels the settings only through their effect: a hidden function is absent and its address answers 404.

**Athlete / parent (cabinet)**
- No settings of the club. A function switched off for cabinets disappears from the cabinet.

---

## 2. Structure and navigation

### 2.1 Sections and pages

Order is final. `order` is the value of `AdminTab.order`.

| Section (key) | # | Page | Address (unchanged) | Declared by | `order` |
|---|---|---|---|---|---|
| **«Користувачі й права»** (`people`) | 1 | «Користувачі» | `/admin/users`, `/admin/users/{id}` | core | 10 |
| | 2 | «Двофакторна автентифікація» | `/admin/2fa` | core | 15 |
| | 3 | «Права тренерів» | `/admin/permissions` | core | 20 |
| | 4 | «Призначення тренерів» | `/admin/coaches` | `profiles` | 25 |
| **«Довідники»** (`reference`) | 5 | «Клуби» | `/admin/member-clubs` | `athletes` | 45 |
| | 6 | «Дисципліни» | `/admin/disciplines` | `athletes` | 50 |
| | 7 | «Вікові групи» | `/admin/age-groups` | `athletes` | 51 |
| | 8 | «Тарифи абонементів» | `/admin/membership-plans` | `membership` | 52 |
| | | «Знижки на абонементи» (1.3.0) | `/admin/membership-discounts` | `membership` | 53 |
| | 9 | «Федерації» | `/admin/federations` | `sport` | 55 |
| | 10 | «Пояси та розряди» | `/admin/ranks` | `sport` | 56 |
| | 11 | «Вагові категорії» | `/admin/weight-categories` | `sport` | 57 |
| **«Зв'язок»** (`comms`) | 12 | «Сповіщення» | `/admin/notifications` | `notifications` | 65 |
| | 13 | «Автоматичні листи» | `/admin/club-mail` | `notifications` | 66 |
| | 14 | «Telegram» | `/admin/telegram` | `telegram_hub` | 67 |
| **«Система»** (`system`) | 15 | «Загальні налаштування» | `/admin/options` | core | 70 |
| | | «Реквізити для оплати» | `/admin/payment-details` | `membership` | 71 |
| | 16 | «Функції програми» | `/admin/modules` | core | 72 |
| | 17 | «Що бачать тренери» | `/admin/interface` | core | 74 |
| | 18 | «Журнал змін» (head administrator) | `/admin/audit` | core | 78 |
| **«Резервні копії та дані»** (`data`, new) | 19 | «Резервні копії» (head administrator) | `/admin/backups` | core | 80 |
| | 20 | «Хмарні копії» | `/admin/cloud` | `cloud` | 82 |
| | 21 | «Місце на диску» | `/admin/storage` | `storage_monitor` | 84 |
| | 22 | «Обмін даними» | `/admin/exchange` | `exchange` | 86 |
| | 23 | «Кошик» | `/admin/trash` | core | 88 |

- The owner's seven things map as: users and rights → section 1; reference lists → 2; communication → 3, with notices, club mail and Telegram as three pages; system → 4; backups and data exchange → 5.
- The owner's «повідомлення» in 16.1 is the page «Сповіщення»: the glossary keeps «повідомлення» for texts a person wrote.
- Stage 3 gets `order` 12 («Запрошення») and 18 («Ролі») in `people`. Stage 10 adds nothing to the navigation: its screens are the existing pages 19–23.
- A section with no visible page is not rendered (existing behaviour, keep).

### 2.2 What moves

| Today | New place | Why |
|---|---|---|
| «Система» with eight pages | «Система» (4) and «Резервні копії та дані» (5) | R161-1: backups and exchange were the 3rd and 7th of eight sub-tabs |
| «Модулі» in «Система» | stays, renamed «Функції програми», second in the section | W-16; the owner's own words are «додаткові функції» |
| «Інтерфейс» in «Користувачі й права» | «Система», right after «Функції програми», renamed «Що бачать тренери» | R161-7: two halves of one question, now adjacent |
| «Параметри клубу» | «Система», first, renamed «Загальні налаштування» | Glossary: «параметри» is not a name of a settings section; avoids «Налаштування клубу» (menu) next to «Параметри клубу» (page) |
| «Запити на зміни» in «Користувачі й права» | leaves the settings; the page and address stay, reached from the sidebar item with its counter | It is an inbox, not a setting (D11); the shell already treats `/admin/changes` as outside the settings |
| «Тренери» (`profiles`) | same section, renamed «Призначення тренерів» | The sidebar already has «Тренери» for another page (W-22) |
| «2FA» | same place, «Двофакторна автентифікація» | Glossary, W-9 |
| «Тарифи» | same place, «Тарифи абонементів» | A tab without context; glossary «Тариф абонемента» |
| «Сховище», «Хмара», «Обмін даними», «Кошик», «Резервні копії» | section 5 | R161-1 |
| `/admin` redirects to `/admin/users` | `/admin` is the settings home page (2.7) | One place that shows the whole map; needed most on a phone |

### 2.3 Addresses

- No address changes and no redirect is added.
- One behaviour changes: `GET /admin` answers 200 with the home page instead of a redirect.
- New addresses: `GET /admin/go?to=<key>` (redirect used by the phone select without scripts), `GET /admin/audit/export`, `GET /admin/options/zones?area=<key>`.
- `/admin/changes` no longer renders the settings navigation; `core/changes/list.html` drops `admin_area`.

### 2.4 How a page is declared (core never imports a module)

`AdminTab` in `app/core/modules/registry.py`:

| Field | Status | Meaning |
|---|---|---|
| `group` | exists | Section key: `people`, `reference`, `comms`, `system`, `data`. An unknown key is an error at start-up (today: silently `reference`). Default stays `reference`. |
| `order` | exists | Position inside the section; the table above. |
| `lead_key` | new, required | One or two sentences under the heading. |
| `affects` | new, required | Tuple of audience keys (section 3). |
| `affects_note_key` | new | Optional sentence after the audience. |
| `head_only` | new, default `False` | Listed only for the head administrator. Replaces `SUPERADMIN_TABS`. The route keeps its own check. |
| `title_key` | new | The `h1` when it must differ from the tab label. Not used by any page of this spec. |

- A module declares its pages in `ModuleSpec.admin_tabs`, as today.
- Core's own pages are in `CORE_ADMIN_TABS`, moved with `ADMIN_GROUPS` to a new `app/core/settings_nav.py`.
- A start-up check refuses a tab without `lead_key` or `affects`, a duplicate `key`, and a duplicate `(group, order)`.

### 2.5 Navigation at three widths

Decision: **keep** the two rows of tabs from 768 px (`core/admin/_tabs.html`, components `.tabs` and `.subtabs`), each on one line; under 768 px one select replaces both.

A left list of pages was considered and refused. With the 280 px sidebar it leaves about 700 px of content at 1280, and `/admin/trash` (783) and `/admin/notifications` (939) would start to scroll sideways on a computer. The settings home page (2.7) gives the whole map instead.

| | ≥1024 (1280) | 768–1023 (~820) | <768 (390) |
|---|---|---|---|
| Sections | `nav.tabs`, one line, `flex-nowrap overflow-x-auto` | same | not rendered |
| Pages of the section | `nav.subtabs`, one line, `flex-nowrap overflow-x-auto` | same | not rendered |
| Page select | not rendered | not rendered | one `select.input w-full` |
| Height of the navigation | 36 + 12 + 36 px | 44 + 12 + 44 px on touch | 44 px (was 204) |

**Rows (≥768)**
- Links, not ARIA tabs: `nav[aria-label="Розділи налаштувань"]` and `nav[aria-label="Сторінки розділу «{section}»"]`.
- Keep the hooks `data-admin-groups`, `data-admin-group`, `data-admin-tabs`, `data-guide="admin-tabs"`.
- A row never wraps. When it is wider than the page it scrolls sideways with `scroll-snap-type: x proximity`, and a 24 px fade (`mask-image`) on the side where more is hidden.
- On load the current item is scrolled into view (`static/js/settings.js`). Without scripts the row still scrolls.
- A section link leads to the section's first page the user may open (existing `AdminTabGroup.href`).
- Icons stay (`size-4`). `.tab` and `.subtab` are 36 px high (44 px on `pointer: coarse`); `.subtab` loses its extra 2 px (audit section 1).
- Active: section `tab-active` + `aria-current="true"`; page `subtab-active` + `aria-current="page"`. A sub-page (`/admin/users/{id}`) keeps its parent page active.

**Select (<768)**
- `<label class="sr-only" for="settings-page">Сторінка налаштувань</label>`.
- `<select id="settings-page" class="input w-full font-semibold" data-settings-select data-guide="admin-tabs">` with one `<optgroup label="{section}">` per section and one `<option value="{key}">` per page; the current page is selected.
- Change → `settings.js` goes to the page's address.
- Without scripts: the select is inside `<form method="get" action="/admin/go">` with `name="to"` and a `<noscript>` button «Перейти». `/admin/go` redirects to the page of a known key and answers 404 for an unknown one.
- Height 44 px, text 16 px (no zoom in Safari).

**Keyboard**
- Tab order: breadcrumb → skip link → section links → page links → content.
- The skip link «Перейти до вмісту сторінки» (`.skip-link`, visible on focus) is the first element of the navigation and targets `#settings-content` (`tabindex="-1"`).
- No arrow-key roving: these are ordinary links. Focus ring: the global 2 px `accent-500` outline.

### 2.6 Page header (R161-5, W-22)

All settings pages extend one new template `core/admin/layout.html`. It extends `core/layout.html`, overrides `block header`, and takes everything from the page's `AdminTab`.

Order in the DOM and on the screen:

1. Breadcrumb `nav.breadcrumb` (`aria-label="Ви тут"`):
   - «Налаштування» → `/admin`, always;
   - `chevron-right` + the section name, plain text, only under 768 px (`md:hidden`);
   - on a sub-page: `chevron-right` + the parent page as a link, at every width (e.g. «Користувачі» → `/admin/users`).
2. Navigation (2.5).
3. Row `flex flex-wrap items-end justify-between gap-4`:
   - `h1` = the label of the page (`title_key` or `label_key`), 28 px / 600 as everywhere;
   - under 768 px the `h1` is `sr-only`, because the select directly above shows the same words;
   - on a sub-page the `h1` is the sub-page's own name (the user's name) and is visible at every width;
   - `block actions` on the right.
4. Lead `p.max-w-3xl.text-sm.text-ink-600.dark:text-ink-400` from `lead_key`.
5. The «Діє на» line (section 3).
6. `<div id="settings-content" tabindex="-1">` with `block content`.

**Rule for names:** the tab, the option of the select, the `h1` and the first part of the browser title are the same string.
**Browser title:** «{page} · Налаштування · {club}» (the club is appended by `core/base.html`). Home page: «Налаштування · {club}».
**Relation to the shell specification:** the area is still called «Налаштування» (breadcrumb, title, home page); only the `h1` of an inner page becomes the page's name.

Pages drop their own `{% include "core/admin/_tabs.html" %}`, `block heading` and intro paragraph.

### 2.7 Settings home page — `GET /admin`, `core/admin/index.html`

- `h1` «Налаштування».
- Lead: «Тут ви налаштовуєте програму для всього клубу.»
- Under it, `text-sm`: «Тему й підказки кожен обирає для себе: відкрийте меню користувача → «Мої налаштування».» — «Мої налаштування» is a link to `/account/settings`.
- No tab rows and no select on this page: the cards are the navigation.
- Grid `grid gap-4 md:grid-cols-2 2xl:grid-cols-3`. One `section.card.p-0` per section:
  - `.card-header` with the section icon (`size-5`) and `h2.card-title`;
  - `ul.divide-y`, one row per page: `a.flex.items-center.gap-3.px-5.py-3.min-h-11` with icon `size-5`, the name (`text-sm font-medium`), the first sentence of the lead (`text-xs text-ink-500`, `line-clamp-2`) and `chevron-right size-4`;
  - a `head_only` page (shown only to the head administrator) carries `badge badge-muted` «Лише головний адміністратор».
- Row states: hover `bg-accent-50/40 dark:bg-white/3`; focus-visible outline `-outline-offset-2`.
- 390 px: one column; rows at least 56 px.
- `data-settings-home`, `data-settings-section="<key>"`, `data-settings-page="<key>"`.

#### «Додатково» (1.5.1)

29 pages are too many to look through, so the ones opened seldom are folded, inside their own section (a person who knows the section still finds the page there).

- Folded (`AdminTab.rare`): in «Довідники» the lists filled in once — «Клуби», «Дисципліни», «Вікові групи», «Федерації», «Пояси та розряди», «Вагові категорії», «Пристрої на вході»; in «Резервні копії та дані» — «Копії в хмарі», «Місце на диску», «Перенесення даних (файл)», «Особисті дані».
- In sight: «Тарифи абонементів», «Знижки на абонементи», «Мітки», «Резервні копії», «Видалені записи» (the way to undo a deletion) and every page of the other three sections. «Журнал змін» alone would be folded in «Система»: a fold of one page saves nothing.
- Home page: the last row of the card, «Додатково», with the names of all folded pages under it (`core/partials/_fold.html`, id `settings-more-<section>`). It works without scripts.
- Rows from 768 px: the everyday pages, then the link «Додатково» to that row of the home page. On a folded page the whole section is in the row, the current page marked.
- Select under 768 px: the everyday pages of every section, then the groups «Додатково: Довідники» and «Додатково: Резервні копії та дані».
- A page with something broken or waiting (cloud failure, little space, warnings about personal cards) is never folded and has the badge «Потребує уваги» on the home page. If the question fails, the page is shown.

### 2.8 Who sees what

| | Head administrator | Another administrator | Coach | Cabinet |
|---|---|---|---|---|
| «Налаштування клубу» in the user menu | yes | yes | no | no |
| Pages 1–17, 20–23 | yes | yes | 403 | 403 |
| «Резервні копії» (19), `/setup/storage` | yes | not listed; 403 | 403 | 403 |
| «Журнал змін» (18), its export and API | yes | not listed; 403 | 403 | 403 |
| «Резервні копії в хмарі» on «Хмарні копії» | yes | block not rendered (keep) | — | — |
| Changing the head administrator's account | yes | refused (keep `admin.users.error.superadmin`) | — | — |

The 403 page for a head-only address shows, instead of the general hint: «Ця сторінка доступна лише головному адміністратору.» and «Якщо вам потрібні ці відомості, зверніться до головного адміністратора клубу.»

---

## 3. «Діє на: …» (16.1, R161-2)

**Rule**
1. Every settings page has one line directly under its lead.
2. On a page whose controls have different audiences, every control has its own line too. Today that is «Загальні налаштування».
3. Where a page shows the audiences as columns («Функції програми») or every control has the page's audience («Що бачать тренери», «Права тренерів»), the page line is enough.
4. The sentence about the audience is removed from hint texts; a hint says only what the setting does.

**Component** — macro `affects(audiences, note_key=None)` in `core/admin/_parts.html`:

```
<p class="affects" data-affects="coaches cabinet">
  {{ icon("users", "size-4") }}
  <span class="font-medium">Діє на:</span> тренерів, спортсменів і батьків. {note}
</p>
```

- `.affects`: `mt-1.5 flex items-start gap-1.5 text-xs text-ink-600 dark:text-ink-400` (in a card: `text-ink-500`); the icon is `aria-hidden`, `mt-0.5 shrink-0`.
- Plain text, not badges: the Ukrainian case forms read as a sentence, badges in this design system mean a state, and a badge under each option would be noise.
- No colour carries meaning.

**Fixed vocabulary** (the registry holds keys; the macro picks the phrase):

| Audience keys | Phrase after «Діє на:» |
|---|---|
| `all` | «усіх користувачів клубу» |
| `admins` | «адміністраторів» |
| `coaches` | «тренерів» |
| `cabinet` | «спортсменів і батьків» |
| `admins`, `coaches` | «адміністраторів і тренерів» |
| `coaches`, `cabinet` | «тренерів, спортсменів і батьків» |
| `admins`, `cabinet` | «адміністраторів, спортсменів і батьків» |
| `self` | «лише вас» (only on «Мої налаштування»; in the vocabulary so that both areas use one word) |

`all` is never combined. Any other combination is a start-up error.
`ClubOption` gets a required field `affects` with the same keys; an option without it is refused in `declared()`.

**Text for every page**

| Page | Audience | Note after it |
|---|---|---|
| Користувачі | `admins`, `coaches` | «Кабінети спортсменів і батьків створюються на сторінці спортсмена.» (V) |
| Двофакторна автентифікація | `all` | «Скинути її адміністраторові може лише головний адміністратор.» |
| Права тренерів | `coaches` | «Адміністратори завжди мають повний доступ.» |
| Призначення тренерів | `all` | «Призначення видно в профілі тренера.» (V) |
| Клуби | `coaches` | «Тренер бачить лише спортсменів своїх клубів.» |
| Дисципліни | `all` | «Назви видно у формах, фільтрах і звітах.» (V) |
| Вікові групи | `admins`, `coaches` | «Групи видно у фільтрі спортсменів, на профілі, у звітах і в доборі до команд.» |
| Тарифи абонементів | `all` | «Зміна тарифу діє лише на нові абонементи.» (V) |
| Федерації | `admins`, `coaches` | — (V) |
| Пояси та розряди | `all` | «Спортсмени й батьки бачать свої пояси та розряди в кабінеті.» (V) |
| Вагові категорії | `admins`, `coaches` | — (V) |
| Сповіщення | `all` | «Сповіщення отримують ті, кого вони стосуються.» (V) |
| Автоматичні листи | `all` | «З цієї адреси програма надсилає листи кожному користувачеві.» |
| Telegram | `all` | — (V) |
| Загальні налаштування | `all` | «Точніше написано під кожним налаштуванням.» |
| Функції програми | `all` | «Для кожної функції видно, кому її ввімкнено.» |
| Що бачать тренери | `coaches` | «Адміністратори бачать усе; на кабінети спортсменів і батьків це не діє.» |
| Журнал змін | `all` | «Записуються дії кожного. Переглядати журнал може лише головний адміністратор.» |
| Резервні копії | `all` | «Копія містить усі дані програми. Створювати й завантажувати копії може лише головний адміністратор.» |
| Хмарні копії | `admins`, `coaches` | «Спортсмени й батьки хмарних копій не бачать.» (V) |
| Місце на диску | `admins` | «Коли місця замало, програма не приймає нових файлів від жодного користувача.» |
| Обмін даними | `admins`, `coaches` | «Тренерам потрібне окреме право.» (V) |
| Кошик | `admins` | «Відновлений запис знову бачать усі, хто мав до нього доступ.» |

**Text for every option**

| Option | Audience | Hint (what it does) |
|---|---|---|
| `core.timezone` «Часовий пояс клубу» | `all` | «За ним програма визначає сьогоднішню дату на головній сторінці та час нагадувань і тихих годин.» (the last sentence of today's text is removed) |
| `membership.freeze` «Заморожування абонементів» (membership specification 2.9; not on main yet) | `admins`, `coaches` | «Коли вимкнено, заморозити абонемент не можна; уже внесені періоди лишаються в історії й подовжують абонемент.» |
| Card «Логотип клубу» (shell specification 2.5) | `all` | The sentence «Діє на всіх користувачів клубу.» leaves `branding.logo.lead`; the card gets the component under its lead. |

---

## 4. Pages

### 4.1 «Загальні налаштування» — `core/admin/options.html`, `_option.html`, `app/core/admin/options.py`

Keep: one row per option, a switch saves when flipped, other kinds have «Зберегти», the answer replaces the row and returns focus, «типово» badge or «Скинути».

Changes:
- Page `max-w-3xl`. Group card `section.card` with `h2.card-title` (was `text-base`).
- Under each `p.field-hint`: `affects(opt.affects)` with `id="{cid}-affects"`; the control's `aria-describedby` names the hint and this line.
- `OptionOut` (API) gets `affects: list[str]`.
- A hint «i» next to the first «типово» badge on the page, text H6 (section 6.3).
- The logo card of the shell specification stays the first card.

**Time zone (R161-6)** — the pattern "short list + «Інший…»":

- `ClubOption` gets `more_choices` (a function returning the long list). `core.timezone` keeps `choices` = the installation's zone plus `timezones.NEARBY` (19 names, keep) and gets `more_choices` = all other zones.
- Short list labels: «{city} (UTC{offset})», e.g. «Київ (UTC+2)». The offset is the zone's offset now, so in summer the same row reads «Київ (UTC+3)». City names are locale keys (section 6).
- The installation's zone, if it is not one of the 19, is the first option, labelled with its place name and offset.
- A stored zone outside the short list is shown as an extra first option, selected, so the select never shows a value that is not saved.
- Last option: «Інший…» (value `__other__`).
- Choosing «Інший…» reveals, in the same row under the select (Alpine `x-show`; `aria-live` not needed, focus moves to the first new field):
  - «Частина світу» `select.input`: «Європа», «Азія», «Америка», «Африка», «Австралія», «Тихий океан», «Атлантика», «Індійський океан», «Антарктида», «Арктика»;
  - «Місто» `select.input`, filled by `hx-get="/admin/options/zones?area=…"` when the first changes: the zones of that area as «{place} (UTC{offset})», where `{place}` is the part of the name after the slash with underscores as spaces («New York»).
- «Зберегти» stores the city's zone when «Інший…» is chosen.
- Without scripts all three controls are visible; the server takes `value`, or `value_city` when `value` is `__other__`.
- Refused: a name that is not a zone → 422, `field-error` «Оберіть значення зі списку.» (existing); «Інший…» without a city → 422 «Оберіть місто.»
- 390 px: the three selects stack, each `w-full`.

### 4.2 «Функції програми» — `core/admin/modules.html`, `app/core/admin/functions.py` (address `/admin/modules`)

**What a function is.** One installed module. Its name is `module.<name>` (existing keys; renaming a function's own label belongs to the specification of that function, except the one in the text table). Its description is a new key `module.<name>.about` in the module's locale file: one sentence, at most 120 characters, what the function is for.

**Registry fields** (`ModuleSpec`):

| Field | Meaning |
|---|---|
| `toggleable` (exists) | `False`: a base function, always on. `athletes` becomes `False` (question 3). |
| `audiences` (new) | Which audience switches the function has: a subset of `("coach", "athlete")`. |
| `requires` (new) | Functions that must be on for this one to work. Not `depends_on`, which stays an installation dependency. |
| `area` (new, optional) | Group on the page: `athletes`, `competitions`, `comms`, `data`, `club`, `service`. Empty: the `group` of the module's first `NavItem`, else `service`. |
| `about_key` (new) | Default `module.<name>.about`. |

A unit test compares `audiences` with the registrations: `athlete` requires `athlete_paths`, a `NavItem` with `roles` containing `athlete`, or a cabinet card (`athlete.portal_card`); `coach` requires a resource that is not `admin_only` or a `NavItem` open to coaches.

**Levels of a switch**
- «Клуб»: the function exists in the club. Off: nobody has it, administrators included (existing).
- «Тренери»: all coaches at once. Administrators are not affected (existing).
- «Спортсмени й батьки»: the cabinets. One switch for both, because the code has one role (F11); see question 2.
- Default of every switch: on (no stored row).

**Matrix function × audience** (derived from the registrations read for this spec; (V) for every row)

| Function | Клуб | Тренери | Спортсмени й батьки | Needs |
|---|---|---|---|---|
| Спортсмени | завжди | завжди | не стосується | — |
| Головна панель | завжди | завжди | не стосується | — |
| Відвідуваність | switch | switch | switch | — |
| Групи та розклад | switch | switch | switch | — |
| Абонементи | switch | switch | switch | — |
| Медичні довідки | switch | switch | switch | — |
| Страхування | switch | switch | switch | — |
| Травми та обмеження | switch | switch | switch | — |
| Регалії | switch | switch | switch | Федерації та довідники |
| Федерації та довідники | switch | switch | не стосується | — |
| Змагання та результати | switch | switch | switch | Федерації та довідники |
| Команди на змагання | switch | switch | не стосується | Змагання та результати |
| Профілі та тренери | switch | switch | не стосується | — |
| Особистий кабінет | switch | switch | switch (the cabinet itself) | — |
| Повідомлення кабінету | switch | switch | switch | — |
| Відеоуроки | switch | switch | switch | — |
| Магазин | switch | switch | switch | — |
| Сповіщення та нагадування | switch | switch | switch | — |
| Telegram | switch | switch | не стосується | Сповіщення та нагадування |
| Пошта | switch | switch | не стосується | — |
| Контакти | switch | switch | не стосується | — |
| Про клуб | switch | switch | switch | — |
| Звіти | switch | switch | не стосується | — |
| Обмін даними між установками | switch | switch | не стосується | — |
| Хмарні копії | switch | switch | не стосується | — |
| Місце на диску | switch | не стосується | не стосується | — |

- «Не стосується»: no switch; the function has nothing for that audience, and for it the function simply follows the club switch (today's behaviour without a stored row).
- The cabinet switch of every function also needs «Особистий кабінет» on for the club and for cabinets.

**Dependencies.** `ModuleAccess.is_enabled(module, role)` becomes the one place that knows them: a function works only when its own switches are on and every function in `requires` is on for the club.
- Switching off a function that others need: the confirmation names them («Разом із нею перестануть працювати: «Команди на змагання».»). Their own switches are not changed and return to work when the function is switched on again.
- A function whose need is off shows `badge badge-warning` «Не працює: потрібна функція «{name}»»; its switches are disabled. Switching them on the server answers 422.

**What switching off does to data** — said on the page, always visible, `div.alert.alert-info` above the list:
«Вимкнення нічого не видаляє. Функція зникає з меню й сторінок, її нагадування та автоматичні дії зупиняються, а дані зберігаються: коли ви ввімкнете функцію знову, усе буде на місці.»

**Personal settings** — one sentence under the alert, `text-sm`:
«Тему й підказки кожен користувач обирає сам: меню користувача → «Мої налаштування».» («Мої налаштування» links to `/account/settings`.)

**Layout ≥1024**
- `div.card.p-0`, a table `table` with `thead` sticky (`table-sticky`):
  - «Функція» (`w-auto`), «Клуб», «Тренери», «Спортсмени й батьки» (each `w-40 text-center`);
  - hints «i» next to «Тренери» (H2) and «Спортсмени й батьки» (H3).
- Group rows by `area`, in this order: «Основа» (base functions), «Спортсмени», «Змагання», «Зв'язок», «Звіти й обмін», «Клуб», «Службові». Group row = `tr.matrix-group` with `th[colspan=4][scope="rowgroup"]`.
- Function cell: name `text-sm font-medium`; description `text-xs text-ink-500 dark:text-ink-400`; state notes under it (warning badge, see below).
- Switch cell: the switch, and under it its state as text `text-xs`: «Увімкнено» (`text-ink-700 dark:text-ink-200`) or «Вимкнено» (`text-ink-500`).
- A cell without a switch: `text-xs text-ink-500` «Завжди ввімкнено» with `icon("lock", "size-3.5")`, or «Не стосується».
- Under a coach switch that is on: link `text-xs` «Що саме бачать тренери» → `/admin/interface#ui-<module>` when the function has hideable parts.
- When every menu entry of the function is hidden from all coaches on «Що бачать тренери»: instead of the link, `text-xs text-amber-700 dark:text-amber-300` «Усі пункти меню приховано в «Що бачать тренери»».

**Layout 768–1023:** the same table; the function column gets the remaining width; the three switch columns are `w-28`; the page does not scroll sideways (3 × 112 + text).

**Layout <768:** no table. One `section.card` per function (group headings as `h2.section-title`):
- name, description, state notes;
- `dl` of up to three rows `flex items-center justify-between min-h-11`: «Для клубу», «Для тренерів», «Для спортсменів і батьків» — label left, switch with state text right;
- a row «Не стосується» is not rendered on a phone; «Завжди ввімкнено» is rendered as text.

**The switch**
- `form[method=post][action="/admin/modules"]` with `csrf()`, `module`, `role`, `enabled`.
- The control is `button[type=submit][role="switch"][aria-checked]` styled as the existing switch (44 × 24). `aria-label`: «{function}: для клубу / для тренерів / для спортсменів і батьків».
- A form that switches **off** carries `data-confirm`, `data-confirm-title`, `data-confirm-label`. Switching on asks nothing.
- After the answer the page reloads (the menu and the settings navigation may change) with a toast; focus returns to the same switch (`?focus=<module>:<role>#fn-<module>`).
- No HTMX partial swap here: one switch can change several rows.

| Switch | Confirmation title | Text | Button |
|---|---|---|---|
| Клуб → off | «Вимкнути функцію «{name}»?» | «Вона зникне з меню й сторінок у всіх користувачів клубу, а її нагадування та автоматичні дії зупиняться. Дані збережуться.» + when others need it: «Разом із нею перестануть працювати: {list}.» | «Вимкнути» |
| Тренери → off | «Вимкнути «{name}» для тренерів?» | «Тренери не бачитимуть цієї функції й не зможуть відкрити її сторінки. Для адміністраторів нічого не зміниться.» | «Вимкнути для тренерів» |
| Спортсмени й батьки → off | «Вимкнути «{name}» для спортсменів і батьків?» | «Вони не бачитимуть цього у своєму кабінеті. Для адміністраторів і тренерів нічого не зміниться.» | «Вимкнути для кабінетів» |

Result messages (toast): «Функцію «{name}» вимкнено для клубу.» / «…увімкнено для клубу.» / «…вимкнено для тренерів.» / «…увімкнено для тренерів.» / «…вимкнено для спортсменів і батьків.» / «…увімкнено для спортсменів і батьків.»

**States of a row**

| Situation | Клуб | Audience switches | Note in the function cell |
|---|---|---|---|
| On | on | as stored | — |
| Off for the club | off | disabled, keep their stored look at 40 % opacity, text «Вимкнено для клубу» | `badge badge-muted` «Вимкнено» |
| A needed function is off | disabled | disabled | `badge badge-warning` «Не працює: потрібна функція «{name}»» |
| Cabinet is off (club or cabinets) | — | the cabinet switch disabled, text «Кабінет вимкнено» | — |
| Base function | «Завжди ввімкнено» | by the matrix | — |

**What the server refuses** (each is a test)

| Request | Answer |
|---|---|
| `POST /admin/modules` or `PUT /api/v1/admin/modules` by a coach or a cabinet account | 403 |
| unknown function, or a base function | 422 |
| an audience the function does not have («не стосується») | 422, «Для цієї функції такого перемикача немає.» |
| an audience switch while the club switch is off | 422, «Спершу ввімкніть функцію для клубу.» |
| switching on (any level) while a needed function is off | 422, «Спершу ввімкніть функцію «{name}».» |
| the cabinet switch of another function while «Особистий кабінет» is off for cabinets | 422, «Спершу ввімкніть «Особистий кабінет» для спортсменів і батьків.» |

And for a function that is off (for the club; for coaches as a coach; for cabinets as a cabinet account; or because a needed function is off):
- its pages and its API answer 404 (keep `module_guard`);
- its menu entries, home blocks, tiles, facts, search scope (403, shell criterion 17), cabinet cards and profile sections are not rendered;
- club level only: its settings pages are not listed and answer 404; its club options are not listed and `PUT` answers 404 (keep); its rows leave «Права тренерів» (stored levels are kept); its kinds leave «Кошик»;
- club level only: no background job creates a notice, sends anything or changes data for that club. The developer adds the check to `membership.daily_check`, `medical.daily_check` and `shop.import_cleanup` if it is missing (F6).

### 4.3 «Що бачать тренери» — `core/admin/interface.html`, `app/core/admin/interface.py`

Decision: two pages, not one. «Функції програми» answers "does the club use this, and which audience has it"; this page tidies what coaches see inside functions they have, and holds exceptions for one coach. A merged page would put about 25 functions, their parts and a coach selector on one screen.

**No duplicate switches:**
- A function that is off for coaches (or for the club) has no switches here. Its card shows only: «Функцію вимкнено для тренерів. Увімкнути її можна на сторінці «Функції програми».» (link). Today its switches are live and do nothing (F7).
- When every menu entry of a function is hidden for all coaches, the card shows `alert alert-warning`: «Усі пункти меню цієї функції приховано: для тренерів вона не працює.» The same fact is shown on «Функції програми» (4.2).
- Whole functions are never switched here for all coaches by one control.

Other changes (the rest is kept):
- Target select «Налаштування для»: «Усі тренери (типово)» and each coach — keep.
- Card title `h2.card-title` (was 16 px). Card `id="ui-<module>"`.
- Each row: the name, the kind (`text-xs`: «меню», «блок», «частина сторінки»), and the control.
  - All coaches: switch + state text «Показано» / «Приховано» (`text-xs`); the struck-through name stays as a second sign.
  - One coach: `select.input.input-sm.w-56` «Як типово (показано / приховано)», «Показати», «Приховати» — keep.
- Saves at once (HTMX, existing) with the toast «Збережено.»; the request shows the row at `opacity-60` with `aria-busy`.
- «Скинути винятки цього тренера» becomes `btn btn-secondary btn-sm` with `data-confirm`: «Скинути всі винятки для тренера {name}? Він бачитиме те саме, що й усі тренери.», button «Скинути винятки».
- Hint H5 next to the target select when a coach is chosen.
- 390 px: one column of cards; in the one-coach mode the select goes under the name (`w-full`).

**What the server refuses:** a coach or cabinet account → 403; an unknown element → 422; a user who is not a coach of this club → 404 (keep); an element of a function that is off for the club or for coaches → 422 «Функцію вимкнено для тренерів.» (new). A hidden element: its addresses answer 404 for that coach and 200 for an administrator (keep).

### 4.4 «Права тренерів» — `core/admin/permissions.html`, `_level_select.html`, `app/core/admin/permissions.py` (R161-4, M-3)

**Two views of the same data**

| View | Address | Shown |
|---|---|---|
| «Усі тренери» (table) | `/admin/permissions` at ≥1024; `?view=all` at ≥768 | resources in rows, coaches in columns |
| «Один тренер» (list) | `/admin/permissions?coach=<id>`; the default under 1024; the only view under 768 | one coach: resource → level |

- Without parameters the server renders both blocks; CSS shows the table from 1024 px and the list of the first coach below it.
- View switch `.segmented` («Усі тренери» · «Один тренер»), links with `aria-current`; not rendered under 768 px.

**Control: the coloured select, at every width** (`_level_select.html`, keep).
- A four-step segmented control was refused: four Ukrainian labels need about 400 px and do not fit a 358 px phone row. One component at all widths is simpler to learn and to test.
- Text plus colour: the option text is the level name; the tone is the existing `level-none / read / propose / write`.
- Size: `.input-sm` (32 px; 44 px on touch), radius as `.input`. Focus: the global outline (A13).
- Options: «Немає доступу», «Перегляд», «Пропозиція» (absent where `supports_propose` is false), «Редагування»; a resource's own `level_labels` are kept.
- `aria-label`: «{resource}: рівень доступу для {coach}».

**Legend** — `section.card` «Рівні доступу», above both views:
- `dl`: four items (dot `level-dot`, name, explanation = existing `level.*.hint`); four columns at ≥1024, two at 768–1023.
- Under 768 px it is `<details>` closed, summary «Що означають рівні доступу».
- Hint «i» next to «Пропозиція» (H1).
- Under the list, always visible, `p.text-sm` with `icon("lock", "size-4")`:
  «Тренер не може видаляти записи за жодного рівня: видалення доступне лише адміністраторам. Кожну зміну прав записано в журналі змін.»

**"A coach can never delete" inside the matrix:** the last row of both views is fixed and not editable: «Видалення записів» — in each cell `badge badge-muted` with `icon("lock", "size-3.5")` «Лише адміністратори» (table cells show the icon with the text as `sr-only`; the first cell holds the text once).

**Table (≥1024, and 768–1023 with `?view=all`)**
- `div.card.p-0.overflow-x-auto` with `table.table.matrix.table-sticky`.
- First column: sticky left, `min-w-44 max-w-64`, text wraps (remove `whitespace-nowrap` for row headers), opaque background `bg-white dark:bg-surface-900`, a 1 px right border and a soft shadow while the table is scrolled sideways. At 768–1023: `max-w-[40%]`.
- Coach columns: `w-36`; header = the coach's name as a link to `?coach=<id>` (`aria-label` «Відкрити права тренера {name}»), `max-w-36 truncate`, `title` = full name.
- Header row sticky at the top of the card.
- Group rows: the function's name (`matrix-group`), sticky left.
- A right-edge fade shows that more columns exist.
- Presets card above the table: keep as it is (coach, set, «Застосувати набір», «Що дає кожен набір»). Confirmation button: «Замінити права».

**List («Один тренер»)**
- Row 1: label «Тренер» + `select.input` of coaches (`hx-get`, `hx-push-url`; `noscript` button «Показати») and the link «Що бачить цей тренер» → `/admin/interface?user=<id>`.
- Card «Готовий набір прав для {name}»: the set select + «Застосувати набір»; no coach select.
- One `section.card.p-0` per function: `.card-header` with the function's name; rows `grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 px-5 py-2.5`: the resource name (wraps) and the level select `w-44` (`w-40` under 400 px).
- Last card: the fixed row «Видалення записів».
- 390 px: no sideways scroll anywhere on the page.

**Bulk actions:** per coach — the presets (keep). Per group of resources — none: the code has no such action, each cell is audited one by one, and stage 3 rebuilds rights (view, edit, export, delete).

**Saving:** at once per change (keep).
- During the request: the select is disabled, `opacity-60`, `aria-busy="true"`.
- Success: the select returns with the new tone and takes focus back; toast «Права оновлено.»
- Refused (422) or no connection: the select returns to the previous value; toast with the reason («Для цього розділу режим пропозицій недоступний.», «Права налаштовуються лише для тренерів.», «Немає зв'язку із сервером.»).
- Every change is an entry of the change log (existing).

**Empty states:** no coaches — «Тренерів ще немає.» with `btn btn-primary` «Створити користувача» → `/admin/users`; no resources — «Немає ввімкнених функцій, для яких налаштовуються права.» with `btn btn-secondary` «Відкрити «Функції програми»».

### 4.5 «Журнал змін» — `core/admin/audit.html`, `app/core/admin/audit.py`, `app/core/audit/`

**Who may open it.** Only the head administrator: the page, the export, `GET /api/v1/admin/audit`. Everyone else gets 403 (2.8).
- Reason: 16.3 names the super-administrator; the log holds sign-in times, addresses of devices and old values of personal data; it is also the record of what administrators themselves did. This narrows today's access (F3) — question 1.
- The two short histories outside the settings stay for every administrator: the home block «Останні зміни» and «Історія» on the athlete profile. They show who, when and what kind, with field labels and no values. Their link to the full log is rendered only for the head administrator (context flag `can_open_audit`).

**Never recorded, never shown**

| Kind | Fields | In the entry |
|---|---|---|
| Passwords, tokens, codes, secrets (keep `__audit_exclude__`) | `user`: `password_hash`, `totp_secret`, `totp_last_step`; `invitation.token_hash`; `club_mail.password_sealed`; `mailbox.password_blob` and the rest of its list; `notification_pref`: `telegram_chat_id`, `link_code`, `link_code_expires_at`. Sessions, recovery codes, password resets, cloud and Telegram tables are not audited at all | nothing: the field does not exist for the log. The action itself is an entry («Зміна пароля», «Скидання пароля») without values |
| Message texts (keep) | `cabinet_message.body`; `helper` personal fields; mail content | nothing |
| **Medical details** (new: `__audit_private__`) | `medical_certificate`: `issuer`, `note`, `file_key`; `restriction`: `title`, `note` | the entry says that the field changed, with no value before or after |
| **Free-text notes about a person** (new: `__audit_private__`), because they are where health details end up | `athlete.notes`, `athlete_weight.note`, `insurance_policy.notes` | same |
| Still recorded with values | `medical_certificate`: `issued_on`, `valid_until`; `restriction`: `level`, `since`, `until`, `closed_on` (the minimum status of 9.2); `insurance_policy`: `provider`, `policy_number`, dates; identity documents and weight | — |

Rules:
- `__audit_private__` is a class attribute on the model, next to `__audit_exclude__`. The hook records a private field as changed, without values: `changes["_private"] = ["title", "note"]`.
- `record()` applies the same set by `entity_type` (found through the mapper registry, no module import), so proposals, approvals and rejections of change requests carry no medical value either.
- Old rows cannot be rewritten (F4). The page, the API and the export therefore mask the same fields **when reading** as well, whatever is stored. A reader can no longer get them through the program; they remain in the database file and in backups (question 4).
- A file field (`*_key`) never shows the storage key: «файл додано», «файл замінено», «файл видалено».
- What the entry shows instead:
  - in the list: «Змінено медичні дані (без значень)» for `medical_certificate` and `restriction`; for other entities the private fields are named after the visible ones: «Змінено: Телефон; без значень: Нотатки»;
  - in the detail: `p.text-sm` with `icon("eye-off", "size-4")`: «Без значень: {labels}. Журнал не зберігає медичні подробиці й особисті нотатки.» and hint H4.

**How an entry gets its words** — extension point `audit.entity` (`app/core/audit/labels.py`); a module contributes `AuditEntity` objects, core never imports a module:

| Field of `AuditEntity` | Meaning |
|---|---|
| `table` | `entity_type` (table name) |
| `label_key` | existing `entity.<table>` keys |
| `fields` | column → label key; reuse the keys of the forms (`athletes.field.phone`), no new texts where one exists |
| `values` | column → formatter: enum labels, a linked record's title, money |
| `title(session, id)` | which record it is («Шевченко Тарас»); works for deleted rows |
| `url(id)` | address of the record while it exists |
| `module` | for the «Розділ» filter; core's own entities belong to «Користувачі й доступ» |

- Common columns get labels in core: `is_active` «Активний», `sort_order` «Порядок у списку», `name` «Назва», `note` / `notes` «Примітка», `athlete_id` «Спортсмен», `member_club_id` «Клуб», `user_id` «Користувач», `color` «Колір».
- `deleted_at` is never a row: it is the action itself («Видалення», «Відновлення»).
- A unit test walks every audited model: each recorded column has a label and each recorded action a key `audit.action.<action>`. The raw name in `code` style is only a fallback that the test keeps from appearing.

**Formatting of values (W-21)**

| Value | Shown as |
|---|---|
| date | `16.12.2026` |
| date and time | `16.12.2026 14:36` in the club's zone (`fmt_dt`, which must use the club's option — F5) |
| true / false | «Так» / «Ні» |
| empty | «—» (`text-ink-500`, not `text-ink-400`: A2) |
| enum | its label («Активний») |
| `*_id` | the record's title; «(запис видалено)» when it is gone |
| list | labels joined by commas |
| long text | first 200 characters and «Показати повністю» (`<details>`) |
| number with a unit, money | as the forms show it, with a comma (W-20) |

**List**

- Above the list: `p.text-sm` «{n} записів · Журнал лише доповнюється і не редагується.» (existing keys).
- `ul.card.p-0.divide-y[data-audit-list]`; one `li[data-audit-row]` per entry.
- ≥1024: each `li` is a grid `grid-cols-[9.5rem_12rem_11rem_minmax(0,1fr)]` with a header row above the list («Час», «Хто», «Дія», «Що»; `aria-hidden`, the cells carry `sr-only` labels).
- Line 1:
  - time `<time datetime="…">` `tabular-nums text-xs text-ink-600`;
  - who: `actor_name`; «Система» for automatic entries; «Невідомий користувач» for a failed sign-in with an unknown login;
  - action: `span.badge` with the action's text. Tones: create, restore → `badge-success`; update, approve, propose → `badge-accent`; delete, purge, reject → `badge-danger`; sign-in, password, two-factor, sessions, rights → `badge-warning`; everything else → `badge-muted`;
  - what: the entity label and the title, e.g. «Спортсмен · Шевченко Тарас». The title is a link while the record exists; otherwise plain text with «(видалено)».
- Line 2: `<details>` over the full width; its `summary` is the summary of the change with a chevron:
  - update: «Змінено: Телефон, Адреса» (up to three labels, then «і ще {n}»);
  - create: «Додано запис»; delete: «Переміщено до кошика»; restore: «Відновлено з кошика»; purge: «Видалено остаточно»;
  - explicit entries, from `summary` through a formatter: «Набір прав: Тренер», «Завершено всі сеанси: 3», «Створено копію scm-2026-12-16.zip», «Завантажено копію …», «Файл athletes.csv, рядків: 120», a link «Запит на зміну» to `/changes/{id}`;
  - no formatter: «Докладно».
- <1024: the same `li` stacked: time · who (`text-xs`); badge and object; then the summary. No sideways scroll.
- Raw identifiers are not shown in the list.

**Detail** (the opened `<details>`)
- A `dl` of facts: «Точний час» (with seconds), «Хто» with the role at that time when known, «З якого пристрою» (the IP address), «Ідентифікатор запису» (`font-mono text-xs`), and the unformatted `summary` as «Технічна примітка» when no formatter exists.
- ≥768: `table.table.table-compact` «Поле» · «Було» · «Стало» (`diff-old`, `diff-new`).
- <768: a list; each field is its label, then «Було: …» and «Стало: …» on separate lines.
- Create: only «Стало»; empty fields are left out; more than eight fields → the first eight and «Показати всі поля ({n})».
- Purge: only «Було».
- The line about private fields (above).
- Actions: `btn btn-secondary btn-sm` «Відкрити запис» (while it exists) and «Уся історія цього запису» (sets the object filter).

**Filters** — the shared bar of every list (`core/partials/_filter_bar.html`, docs/interface.md), with the quick periods as pills in it; the history of one record is a filter of its own, `record=<kind>:<id>` (the old `entity_type` + `entity_id` opens it too).

| Filter | Control | Parameter |
|---|---|---|
| «Період» | two date fields «З дати», «По дату»; quick links `pill`: «Сьогодні», «7 днів», «30 днів» | `date_from`, `date_to` (keep) |
| «Хто» | select: «Усі»; administrators and coaches of the club (deleted ones marked «(видалений)»); «Система»; «Спортсмени й батьки» | `actor` = user id, `system` or `cabinet` |
| «Вид дії» | select with groups; each group starts with «Усі дії групи» | `action` = an action or `g:<group>` |
| «Розділ» | select with one group per function plus «Користувачі й доступ»; options are entity labels; each group starts with «Усе з розділу» | `entity_type` or `section` |
| «Запис» | not a field. Set by «Уся історія цього запису» or by a link from a profile; shown as a chip «Запис: Спортсмен · Шевченко Тарас» with ✕ | `entity_type` + `entity_id` (keep: the profile already links this way) |

- Groups of «Вид дії»: «Дані» (create, update, delete, restore, purge); «Вхід і безпека» (sign-ins, sign-out, passwords, two-factor, sessions, invitations); «Права й налаштування» (preset, rights, functions, what coaches see, general settings); «Запити на зміни»; «Експорт та імпорт»; «Резервні й хмарні копії»; «Зв'язок» (mail, Telegram).
- The field «ID об'єкта» is removed.
- Active filters are repeated under the form as chips (`pill` with ✕, `aria-label` «Прибрати фільтр: {name}»).
- The date fields validate: «По дату» earlier than «З дати» → `field-error` «Дата «по» не може бути раніше дати «з».»

**Export**
- `block actions`: `a.btn.btn-secondary` «Експортувати список (CSV)» → `/admin/audit/export` with the current filters. Not rendered with 0 rows.
- Columns: «Час», «Хто», «Дія», «Розділ», «Запис», «Що змінено» (labels only). No values before or after, no IP address: the values stay in the program (9.2).
- At most 10 000 rows, newest first. More: nothing is downloaded; flash «Забагато записів для одного файлу: {n}. Звузьте період або додайте фільтр.»
- The export is itself an entry: action «Експорт», entity «Журнал змін», summary «Рядків: {n}» and the filters used.

**Paging:** 50 per page (keep); «Назад» / «Далі» as `btn btn-secondary btn-sm`, «Сторінка {page} з {pages}»; the filters are kept in the links.

**Empty states** (`empty-state`, page variant, icon `history` 32 px)
- No entries: «У журналі ще немає записів.»
- Nothing for the filters: «За цими умовами записів немає.» + `btn btn-secondary` «Скинути фільтри» (ST-5).

**API:** `GET /api/v1/admin/audit` — the same access rule and the same masking; it gains `actor`, `section`, `summary`.

### 4.6 Data pages: one skeleton — `backups`, `cloud`, `storage`, `exchange`, `trash`

Their functions are stage 10 (17.1–17.3) and stage 9 (13). Now only this is aligned:

**Skeleton, top to bottom**
1. Header from the registry: `h1`, lead, «Діє на» (2.6, section 3).
2. State card, when the page has a state (backup health, cloud account, disk): `section.card`, `h2.card-title` with icon `size-5`, a `badge` with text for the state.
3. Primary action: one `btn btn-primary` in `block actions`, or inside the state card when it belongs to that state.
4. List: `div.card.p-0` with `.card-header` (20 / 20 / 12) and `table.table` inside `overflow-x-auto`; dates through `fmt_dt`.
5. Empty state: the in-card `empty-state` (24 px padding, icon 32 px, one sentence, the next action as a button where one exists).
6. Notes for the person who installed the program: one `p.field-hint` at the bottom.

**Per page**

| Page | Primary action | Empty state | To align now |
|---|---|---|---|
| Резервні копії | «Створити копію зараз» (moves to `block actions`; confirmation not needed) | icon `download`, «Резервних копій ще немає.» + the same button | Card paddings `p-5` → `.card` default; icons in card titles 16 → 20; the empty state gets an icon and a button (ST-5); the restore note with a server command stays the last `field-hint` until 17.1 |
| Хмарні копії | «Підключити Google Диск» (existing, in the account card) | existing texts as `empty-state` | Raw 13 px checkboxes → `.checkbox`; `py-1` fields → `.input-sm`; tab label «Хмара» → «Хмарні копії» |
| Місце на диску | none (read-only) | «Файлів ще немає.» (V: existing `storage_monitor.areas.empty`) as `empty-state` | Tab «Сховище» → «Місце на диску»; the function's label «Моніторинг сховища» → «Місце на диску»; the name of an environment variable leaves the visible text (`storage_monitor.free_hint`) |
| Обмін даними | none on this page | «Імпортів ще не було.» as `empty-state` with icon `package` (ST-6) | `r.created_at.strftime(...)` → `fmt_dt` (F5); `th` get `scope="col"` |
| Кошик | none; row action «Відновити» (keep) | keep «Кошик порожній: видалених записів немає.», icon `trash` | Kind pills 34 → 32 px (44 on touch) in one scrolling row under 768 px; the table has 5 columns: under 768 px each row is stacked (kind and record, then «Видалено … · {who}», then the button) |

- No destructive action exists on these pages today. Stage 10 adds them (permanent delete, «Очистити кошик», restore from a backup); each uses the confirm dialog with the action named on its button (A14): «Видалити назавжди», «Очистити кошик», «Відновити з копії».
- The link «Де зберігаються дані та друга копія» (`/setup/storage`) stays on «Резервні копії» and «Місце на диску» for the head administrator; stage 10 decides its final place.

### 4.7 The other pages

«Користувачі», «Двофакторна автентифікація», «Призначення тренерів», the seven reference lists and the three pages of «Зв'язок» change only as follows: the new header (2.6), the lead and «Діє на» from the registry, card titles as `h2.card-title`, and the confirm buttons below.

| Page | Existing confirmation | Button text |
|---|---|---|
| Користувачі: delete a user | keep the text | «Видалити користувача» |
| Користувачі: end sessions | keep | «Завершити сеанси» |
| Двофакторна автентифікація: reset | keep | «Скинути» |
| Призначення тренерів: close / delete | keep | «Завершити» / «Видалити призначення» |
| Reference lists: delete an item | keep | «Видалити» |

---

## 5. States and their look

**Sizes** (design-system units; fine pointer / `pointer: coarse`)

| Thing | Size |
|---|---|
| `.tab`, `.subtab` | 36 px / 44 px; icon `size-4` |
| Page select, `.input` | 40 px / 44 px, 16 px text on touch |
| `.input-sm` (level select, interface select) | 32 px / 44 px |
| Switch | 44 × 24 px; hit area 44 px on touch |
| `.btn` / `.btn-sm` | 36 / 32 px; 44 px on touch |
| `.badge` | 22 px, icon 14 px |
| `.pill` (trash kinds, quick periods, filter chips) | 32 px / 44 px |
| Card | radius 20, padding 20 (`p-5`); table cards `p-0` + `.card-header` |
| Gaps | 16 px inside a grid, 24 px between page parts |
| `h1` | 28 px / 600; `h2` = `.card-title` 14 px / 600 |
| Empty state | page 48 px padding, in-card 24 px; icon 32 px |
| Text column | `max-w-3xl` |

**Interactive states**

| Element | Default | Hover | Focus-visible | Active / chosen | Disabled | Loading | Error | Empty |
|---|---|---|---|---|---|---|---|---|
| Section / page link | `.tab` / `.subtab` | text `ink-900` / `ink-100` | 2 px `accent-500` outline, offset 2 | `tab-active` / `subtab-active` + `aria-current` | — | page load | — | section not rendered |
| Page select | `.input` | — | outline | the current page selected | — | page load | unknown key: 404 | — |
| Home page row | — | `bg-accent-50/40 dark:bg-white/3` | outline, offset −2 | `scale-[0.99]` | — | — | — | section not rendered |
| Function switch | track `ink-300`, text «Вимкнено» | — | ring of the switch (existing) | track `accent-600`, text «Увімкнено», `aria-checked="true"` | 40 % opacity + a text reason | button disabled after the click (T2) | toast with the reason; nothing changes | «Немає функцій, які можна вимикати.» |
| Interface switch / select | as above | — | as above | as above | not rendered for a function that is off | row `opacity-60`, `aria-busy` | toast; the control returns | «Немає елементів, які можна приховати.» |
| Level select | tone of the level | — | outline | — | fixed row: a badge, no control | disabled, `opacity-60`, `aria-busy` | toast; previous value returns | two empty states (4.4) |
| Option row | — | — | outline / switch ring | — | — | «Зберегти» disabled after the click | `field-error` under the control, `aria-invalid`, focus in the control | no options: the group is not rendered |
| Time-zone «Місто» | — | — | outline | — | until a part of the world is chosen | select `aria-busy`, option «Завантаження…» | `alert alert-error` «Не вдалося завантажити список. Спробуйте ще раз.» | — |
| Log entry | — | summary `bg-surface-50 dark:bg-surface-800/50` | outline on the summary | open: chevron turned 90° | — | — | — | two empty states (4.5) |
| Filter form | — | — | field outline | chips under the form | — | button disabled after the click | `field-error` for the dates | — |
| Export | `btn-secondary` | existing | outline | — | not rendered at 0 rows | browser download | flash «Забагато записів…» | — |

**Both themes:** only existing pairs are used. Sticky cells and the sticky table header: `bg-white` ↔ `dark:bg-surface-900` (opaque). Secondary text on the page background: `text-ink-600` ↔ `dark:text-ink-400`; on cards `text-ink-500` ↔ `dark:text-ink-400`. `text-ink-400` is not used for content (A2). Level tones, `diff-old`, `diff-new` and badges already have dark variants.

**Confirm dialog (A14):** every confirmation of this spec sets `data-confirm` (text), `data-confirm-title` and `data-confirm-label`; focus starts on «Скасувати». Until T2 is merged the button reads «Підтвердити».

## 6. Interface texts

Plural keys follow `.one / .few / .many`. Keys keep the existing prefixes (`admin.modules.*` stays the prefix of the page now called «Функції програми»).

### 6.1 Core — `locale/uk.json`

**Navigation and header**

| Key | Ukrainian | Note |
|---|---|---|
| `admin.group.data` | Резервні копії та дані | new |
| `admin.tabs.2fa` | Двофакторна автентифікація | was «2FA» |
| `admin.tabs.modules` | Функції програми | was «Модулі» |
| `admin.tabs.options` | Загальні налаштування | was «Параметри клубу» |
| `admin.tabs.interface` | Що бачать тренери | was «Інтерфейс» |
| `admin.nav.sections` | Розділи налаштувань | `aria-label` |
| `admin.nav.pages` | Сторінки розділу «{section}» | `aria-label` |
| `admin.nav.select` | Сторінка налаштувань | label of the select |
| `admin.nav.go` | Перейти | `noscript` |
| `admin.nav.skip` | Перейти до вмісту сторінки | skip link |
| `admin.nav.here` | Ви тут | breadcrumb `aria-label` |
| `admin.page_title` | {page} · Налаштування | browser title |
| `admin.home.lead` | Тут ви налаштовуєте програму для всього клубу. | |
| `admin.home.personal` | Тему й підказки кожен обирає для себе: відкрийте меню користувача → «{link}». | `{link}` is «Мої налаштування» as a link |
| `admin.head_only` | Лише головний адміністратор | badge |
| `admin.head_only.denied` | Ця сторінка доступна лише головному адміністратору. | 403 |
| `admin.head_only.denied_hint` | Якщо вам потрібні ці відомості, зверніться до головного адміністратора клубу. | 403 |
| `admin.affects.label` | Діє на: | |
| `admin.affects.all` | усіх користувачів клубу | |
| `admin.affects.admins` | адміністраторів | |
| `admin.affects.coaches` | тренерів | |
| `admin.affects.cabinet` | спортсменів і батьків | |
| `admin.affects.admins_coaches` | адміністраторів і тренерів | |
| `admin.affects.coaches_cabinet` | тренерів, спортсменів і батьків | |
| `admin.affects.admins_cabinet` | адміністраторів, спортсменів і батьків | || `admin.affects.self` | лише вас | used by «Мої налаштування» |

**Leads and notes of the core pages** (the notes are the third column of the table in section 3; keys `admin.<page>.affects_note`, `backup.affects_note`, `trash.affects_note`)

| Key | Ukrainian | Note |
|---|---|---|
| `admin.users.lead` | Облікові записи адміністраторів і тренерів: створення, роль, тимчасовий пароль, закриття доступу. | (V) |
| `admin.2fa.lead` | Хто з користувачів увімкнув двофакторну автентифікацію. Тут її можна скинути, якщо людина втратила телефон. | (V) |
| `admin.permissions.lead` | Що кожен тренер може бачити й змінювати в кожному розділі. Зміна зберігається одразу. | |
| `admin.options.lead` | Налаштування, спільні для всього клубу. Під кожним написано, на кого воно діє. | replaces `admin.options.hint` |
| `admin.modules.lead` | Увімкніть функції, якими клуб користується, і вимкніть зайві: окремо для клубу, для тренерів і для кабінетів спортсменів та батьків. | replaces `admin.modules.hint` |
| `admin.interface.lead` | Сховайте від тренерів те, чим вони не користуються: пункти меню, блоки головної сторінки, фільтри та вкладки. Сховане не відкривається й за прямим посиланням. | replaces `admin.interface.hint` |
| `admin.audit.lead` | Хто, коли і що змінив у програмі. | |
| `backup.lead` | Резервна копія — це файл з усіма даними програми. З неї дані можна відновити після поломки чи помилки. | |
| `trash.lead` | Сюди потрапляє все, що видалили адміністратори. Запис можна повернути на місце з усіма даними. | replaces `trash.hint` |

**«Загальні налаштування» and the time zone**

| Key | Ukrainian | Note |
|---|---|---|
| `admin.options.core.timezone.hint` | За ним програма визначає сьогоднішню дату на головній сторінці та час нагадувань і тихих годин. | last sentence removed |
| `admin.options.timezone.choice` | {city} (UTC{offset}) | short list and «Місто» |
| `admin.options.timezone.other` | Інший… | last option |
| `admin.options.timezone.area` | Частина світу | label |
| `admin.options.timezone.city` | Місто | label |
| `admin.options.timezone.loading` | Завантаження… | |
| `admin.options.timezone.failed` | Не вдалося завантажити список. Спробуйте ще раз. | |
| `admin.options.error.city` | Оберіть місто. | 422 |
| `timezone.city.europe_kyiv` … `timezone.city.utc` | Київ · Варшава · Кишинів · Бухарест · Братислава · Будапешт · Прага · Вільнюс · Рига · Таллінн · Берлін · Відень · Рим · Париж · Мадрид · Лісабон · Лондон · Стамбул · UTC — всесвітній час | 19 keys, one per name of `timezones.NEARBY` |
| `timezone.area.europe` … `timezone.area.arctic` | Європа · Азія · Америка · Африка · Австралія · Тихий океан · Атлантика · Індійський океан · Антарктида · Арктика | 10 keys |
| `admin.options.timezone.nearby`, `admin.options.timezone.all` | — | removed |

**«Функції програми»**

| Key | Ukrainian | Note |
|---|---|---|
| `admin.modules.keep_data` | Вимкнення нічого не видаляє. Функція зникає з меню й сторінок, її нагадування та автоматичні дії зупиняються, а дані зберігаються: коли ви ввімкнете функцію знову, усе буде на місці. | alert |
| `admin.modules.personal` | Тему й підказки кожен користувач обирає сам: меню користувача → «Мої налаштування». | the name is a link |
| `admin.modules.module` | Функція | was «Модуль» |
| `admin.modules.all_roles` | Клуб | was «Увесь клуб» |
| `admin.modules.col.coaches` | Тренери | |
| `admin.modules.col.cabinet` | Спортсмени й батьки | |
| `admin.modules.for.club` | Для клубу | phone row, `aria-label` part |
| `admin.modules.for.coaches` | Для тренерів | |
| `admin.modules.for.cabinet` | Для спортсменів і батьків | |
| `admin.modules.switch` | {name}: {audience} | `aria-label`; audience lower-cased |
| `admin.modules.on` | Увімкнено | |
| `admin.modules.off` | Вимкнено | |
| `admin.modules.always` | Завжди ввімкнено | |
| `admin.modules.na` | Не стосується | |
| `admin.modules.club_off` | Вимкнено для клубу | |
| `admin.modules.cabinet_off` | Кабінет вимкнено | |
| `admin.modules.needs.one` | Не працює: потрібна функція «{name}» | |
| `admin.modules.needs.many` | Не працює: потрібні функції {names} | names in «…», comma-separated |
| `admin.modules.details` | Що саме бачать тренери | link |
| `admin.modules.all_hidden` | Усі пункти меню приховано в «Що бачать тренери» | |
| `admin.modules.area.base` | Основа | group |
| `admin.modules.area.service` | Службові | group; the other groups reuse `nav.group.*` |
| `admin.modules.confirm.club.title` | Вимкнути функцію «{name}»? | |
| `admin.modules.confirm.club` | Вона зникне з меню й сторінок у всіх користувачів клубу, а її нагадування та автоматичні дії зупиняться. Дані збережуться. | |
| `admin.modules.confirm.dependents` | Разом із нею перестануть працювати: {list}. | appended |
| `admin.modules.confirm.club.button` | Вимкнути | |
| `admin.modules.confirm.coaches.title` | Вимкнути «{name}» для тренерів? | |
| `admin.modules.confirm.coaches` | Тренери не бачитимуть цієї функції й не зможуть відкрити її сторінки. Для адміністраторів нічого не зміниться. | |
| `admin.modules.confirm.coaches.button` | Вимкнути для тренерів | |
| `admin.modules.confirm.cabinet.title` | Вимкнути «{name}» для спортсменів і батьків? | |
| `admin.modules.confirm.cabinet` | Вони не бачитимуть цього у своєму кабінеті. Для адміністраторів і тренерів нічого не зміниться. | |
| `admin.modules.confirm.cabinet.button` | Вимкнути для кабінетів | |
| `admin.modules.flash.club.off` / `.on` | Функцію «{name}» вимкнено для клубу. / Функцію «{name}» увімкнено для клубу. | |
| `admin.modules.flash.coaches.off` / `.on` | Функцію «{name}» вимкнено для тренерів. / …увімкнено для тренерів. | |
| `admin.modules.flash.cabinet.off` / `.on` | Функцію «{name}» вимкнено для спортсменів і батьків. / …увімкнено для спортсменів і батьків. | |
| `admin.modules.error.na` | Для цієї функції такого перемикача немає. | 422 |
| `admin.modules.error.club_off` | Спершу ввімкніть функцію для клубу. | 422 |
| `admin.modules.error.needs` | Спершу ввімкніть функцію «{name}». | 422 |
| `admin.modules.error.cabinet_off` | Спершу ввімкніть «Особистий кабінет» для спортсменів і батьків. | 422 |
| `admin.modules.empty` | Немає функцій, які можна вимикати. | was «…модулів…» |
| `entity.module_setting` | Увімкнення функції | was «Налаштування модуля» |

**«Що бачать тренери»**

| Key | Ukrainian | Note |
|---|---|---|
| `admin.interface.shown` | Показано | state text |
| `admin.interface.hidden` | Приховано | |
| `admin.interface.off_for_coaches` | Функцію вимкнено для тренерів. Увімкнути її можна на сторінці «Функції програми». | the name is a link |
| `admin.interface.all_hidden` | Усі пункти меню цієї функції приховано: для тренерів вона не працює. | |
| `admin.interface.reset` | Скинути винятки цього тренера | keep |
| `admin.interface.reset_confirm` | Скинути всі винятки для тренера {name}? Він бачитиме те саме, що й усі тренери. | |
| `admin.interface.reset_button` | Скинути винятки | |
| `admin.interface.error.off` | Функцію вимкнено для тренерів. | 422 |
| `entity.ui_setting` | Що бачать тренери | (V: add if missing) |

**«Права тренерів»**

| Key | Ukrainian | Note |
|---|---|---|
| `admin.permissions.view.all` | Усі тренери | segment |
| `admin.permissions.view.one` | Один тренер | segment |
| `admin.permissions.view` | Як показати права | `aria-label` of the segmented control |
| `admin.permissions.coach` | Тренер | select label |
| `admin.permissions.legend` | Рівні доступу | card title |
| `admin.permissions.legend.summary` | Що означають рівні доступу | phone |
| `admin.permissions.never_delete` | Тренер не може видаляти записи за жодного рівня: видалення доступне лише адміністраторам. Кожну зміну прав записано в журналі змін. | changed |
| `admin.permissions.delete_row` | Видалення записів | fixed row |
| `admin.permissions.admins_only` | Лише адміністратори | badge |
| `admin.permissions.level_for` | {resource}: рівень доступу для {coach} | `aria-label` |
| `admin.permissions.open_coach` | Відкрити права тренера {name} | `aria-label` |
| `admin.permissions.see_interface` | Що бачить цей тренер | link |
| `admin.permissions.no_coaches` | Тренерів ще немає. | changed; the button carries the action |
| `admin.permissions.create_user` | Створити користувача | button |
| `admin.permissions.no_resources` | Немає ввімкнених функцій, для яких налаштовуються права. | changed |
| `admin.permissions.open_functions` | Відкрити «Функції програми» | button |
| `admin.presets.title.one` | Готовий набір прав для {name} | list view |
| `admin.presets.confirm_button` | Замінити права | |

**«Журнал змін»**

| Key | Ukrainian | Note |
|---|---|---|
| `admin.audit.col.time` | Час | |
| `admin.audit.col.who` | Хто | |
| `admin.audit.col.what` | Що | `admin.audit.action` «Дія» is kept |
| `admin.audit.unknown_user` | Невідомий користувач | |
| `admin.audit.gone` | (видалено) | after a title |
| `admin.audit.record_gone` | (запис видалено) | value of a link field |
| `admin.audit.sum.update` | Змінено: {fields} | |
| `admin.audit.sum.more` | і ще {n} | |
| `admin.audit.sum.private` | без значень: {fields} | after «;» |
| `admin.audit.sum.medical` | Змінено медичні дані (без значень) | |
| `admin.audit.sum.create` | Додано запис | |
| `admin.audit.sum.delete` | Переміщено до кошика | |
| `admin.audit.sum.restore` | Відновлено з кошика | |
| `admin.audit.sum.purge` | Видалено остаточно | |
| `admin.audit.sum.preset` | Набір прав: {name} | |
| `admin.audit.sum.sessions_all` | Завершено всі сеанси: {n} | |
| `admin.audit.sum.sessions_others` | Завершено інші сеанси: {n} | |
| `admin.audit.sum.sessions_one` | Завершено один сеанс | |
| `admin.audit.sum.backup_created` | Створено копію {file} | |
| `admin.audit.sum.backup_downloaded` | Завантажено копію {file} | |
| `admin.audit.sum.rows` | Файл {file}, рядків: {n} | |
| `admin.audit.sum.request` | Запит на зміну | link |
| `admin.audit.sum.server` | З командного рядка сервера | |
| `admin.audit.sum.login` | Логін: {login} | |
| `admin.audit.details` | Докладно | summary without a text |
| `admin.audit.exact_time` | Точний час | |
| `admin.audit.device` | З якого пристрою | |
| `admin.audit.record_id` | Ідентифікатор запису | |
| `admin.audit.tech_note` | Технічна примітка | |
| `admin.audit.private` | Без значень: {fields}. Журнал не зберігає медичні подробиці й особисті нотатки. | |
| `admin.audit.file.added` / `.replaced` / `.removed` | файл додано / файл замінено / файл видалено | |
| `admin.audit.show_full` | Показати повністю | |
| `admin.audit.all_fields` | Показати всі поля ({n}) | |
| `admin.audit.open` | Відкрити запис | |
| `admin.audit.history` | Уся історія цього запису | |
| `admin.audit.f.period` | Період | |
| `admin.audit.f.today` / `.week` / `.month` | Сьогодні / 7 днів / 30 днів | |
| `admin.audit.f.who` | Хто | |
| `admin.audit.f.who.cabinet` | Спортсмени й батьки | |
| `admin.audit.f.deleted_user` | {name} (видалений) | |
| `admin.audit.f.kind` | Вид дії | |
| `admin.audit.f.kind.all` | Усі дії групи | |
| `admin.audit.f.group.data` | Дані | |
| `admin.audit.f.group.security` | Вхід і безпека | |
| `admin.audit.f.group.access` | Права й налаштування | |
| `admin.audit.f.group.requests` | Запити на зміни | |
| `admin.audit.f.group.transfer` | Експорт та імпорт | |
| `admin.audit.f.group.copies` | Резервні й хмарні копії | |
| `admin.audit.f.group.comms` | Зв'язок | |
| `admin.audit.f.section` | Розділ | |
| `admin.audit.f.section.all` | Усе з розділу | |
| `admin.audit.f.section.core` | Користувачі й доступ | |
| `admin.audit.f.record` | Запис: {title} | chip |
| `common.apply` | Застосувати | (V: add if missing; W-17) |
| `common.reset_filters` | Скинути фільтри | (V: add if missing) |
| `admin.audit.export` | Експортувати список (CSV) | |
| `admin.audit.export.too_many` | Забагато записів для одного файлу: {n}. Звузьте період або додайте фільтр. | |
| `admin.audit.export.summary` | Рядків: {n} | log entry |
| `admin.audit.export.changed` | Що змінено | CSV column |
| `admin.audit.empty` | За цими умовами записів немає. | changed |
| `admin.audit.empty_all` | У журналі ще немає записів. | |
| `entity.audit_log` | Журнал змін | |
| `audit.action.password_reset_requested` | Запит на відновлення пароля | added |
| `audit.action.password_reset_by_link` | Пароль відновлено за посиланням | added (the action was `password_reset_by_email` before Telegram became a second channel; the old label stays for old entries) |
| `audit.action.invitation_accepted` | Запрошення прийнято | missing today |
| `field.common.is_active` | Активний | |
| `field.common.sort_order` | Порядок у списку | |
| `field.common.name` | Назва | |
| `field.common.note` | Примітка | also `notes` |
| `field.common.athlete_id` | Спортсмен | |
| `field.common.member_club_id` | Клуб | |
| `field.common.user_id` | Користувач | |
| `field.common.color` | Колір | |

**Confirm buttons (4.7) and data pages**

| Key | Ukrainian | Note |
|---|---|---|
| `admin.users.delete_button` | Видалити користувача | |
| `admin.users.sessions_button` | Завершити сеанси | |
| `admin.2fa.reset_button` | Скинути | |
| `backup.create.button` | Створити копію зараз | keep |
| `backup.list.empty` | Резервних копій ще немає. | keep |

### 6.2 Module locale files — `app/modules/<m>/locale/uk.json`

| Module | Key | Ukrainian | Note |
|---|---|---|---|
| `profiles` | `profiles.admin.tab` | Призначення тренерів | was «Тренери»; the lead is the existing `profiles.admin.hint` |
| `profiles` | `profiles.admin.close_button` / `.delete_button` | Завершити / Видалити призначення | confirm buttons |
| `membership` | `membership.plans.title` | Тарифи абонементів | was «Тарифи»; lead = existing `membership.plans.hint` |
| `athletes`, `sport` | — | — | leads = existing `…​.hint` keys of the six reference pages |
| `notifications` | `notifications.admin.lead` | Куди програма надсилає сповіщення клубу: групи, канали та адреси. Тут видно, чи налаштовано канали зв'язку. | (V) |
| `notifications` | `notifications.mail.lead` | Адреса, з якої програма надсилає листи: посилання для відновлення пароля і нагадування поштою. | from `notifications.mail.intro` |
| `telegram_hub` | `telegram_hub.admin.lead` | Бот клубу в Telegram: стан підключення та загальні налаштування. | (V) |
| `cloud` | `cloud.tab` | Хмарні копії | was «Хмара» |
| `cloud` | `cloud.admin.lead` | Додаткова копія файлів клубу на Google Диску. Файли на сервері залишаються основними. | |
| `storage_monitor` | `storage_monitor.tab`, `module.storage_monitor` | Місце на диску | were «Сховище», «Моніторинг сховища» |
| `storage_monitor` | `storage_monitor.admin.lead` | Скільки місця на диску займають дані програми та скільки ще вільно. | |
| `storage_monitor` | `storage_monitor.free_hint` | Щоб звільнити місце, зменште кількість збережених резервних копій або перенесіть старі копії на інший диск. Як це зробити, знає той, хто встановлював програму. | the variable name leaves the text |
| `exchange` | `exchange.admin.lead` | Перенесення даних спортсменів між установками програми та історія імпорту. | |
| each module with a settings page | `<module>.admin.affects_note` (two keys in `notifications`, per page) | third column of the table in section 3 | only where a note exists |

**Descriptions of the functions** — `module.<name>.about` (all (V): written from names and registrations)

| Function | Ukrainian |
|---|---|
| `athletes` | Картки спортсменів: дані, контакти, документи, вага, нотатки. |
| `dashboard` | Головна сторінка з блоками та швидкими діями. |
| `attendance` | Відмітки про тренування та статистика відвідуваності. |
| `groups` | Групи, розклад тренувань і плани тижня. |
| `membership` | Абонементи, тарифи, оплати й нагадування про закінчення. |
| `medical` | Строки дії медичних довідок і нагадування про їх закінчення. |
| `insurance` | Страхові поліси спортсменів та їхні строки. |
| `restrictions` | Обмеження на тренування й змагання та строки їх дії. |
| `regalia` | Пояси, розряди та звання спортсменів, готовність до атестації. |
| `sport` | Федерації, шкали поясів і розрядів, вагові категорії. |
| `competitions` | Турніри, заявки та результати спортсменів. |
| `teams` | Склад команди на турнір, супровід і поїздка. |
| `profiles` | Профілі тренерів та їх призначення. |
| `portal` | Кабінет спортсмена та батьків: власні дані, абонемент, розклад. |
| `messages` | Листування з кабінетами спортсменів і батьків та оголошення. |
| `lessons` | Бібліотека відеоуроків для тренерів і кабінетів. |
| `shop` | Каталог товарів клубу та замовлення. |
| `notifications` | Сповіщення у дзвіночку, нагадування за правилами, надсилання в Telegram і поштою. |
| `telegram_hub` | Розмови, канали й групи клубу, публікації та розсилки в Telegram. |
| `mail` | Поштові скриньки клубу: читання й надсилання листів. |
| `helpers` | Довідник контактів клубу поза списком спортсменів. |
| `clubinfo` | Сторінка з адресою, телефонами та контактними особами клубу. |
| `reports` | Конструктор звітів з експортом у CSV. |
| `exchange` | Перенесення даних спортсменів між установками програми файлом. |
| `cloud` | Додаткова копія файлів і резервних копій на Google Диску. |
| `storage_monitor` | Скільки місця зайнято на диску, і попередження, коли його мало. |

### 6.3 Hints (`hint(key, about=…)`, shell specification 2.8; each at most 200 characters)

| # | Where | Key | Text |
|---|---|---|---|
| H1 | «Права тренерів», legend, next to «Пропозиція» | `admin.permissions.hints.propose` | «Тренер заповнює форму як звичайно, але зміна не зберігається одразу: вона потрапляє в «Запити на зміни», і її схвалює адміністратор.» |
| H2 | «Функції програми», column «Тренери» | `admin.modules.hints.coaches` | «Вимикає функцію для всіх тренерів одразу. Щоб сховати її від одного тренера або сховати лише частину, відкрийте «Що бачать тренери».» |
| H3 | «Функції програми», column «Спортсмени й батьки» | `admin.modules.hints.cabinet` | «Те, що бачать у своєму кабінеті спортсмени та їхні батьки. Вимкнути щось окремо для батьків поки не можна.» |
| H4 | «Журнал змін», the line about fields without values | `admin.audit.hints.private` | «Для паролів, кодів, медичних подробиць та особистих нотаток журнал зберігає лише те, що їх змінили, хто і коли. Самих значень у ньому немає.» |
| H5 | «Що бачать тренери», next to the target select when a coach is chosen | `admin.interface.hints.exception` | «Виняток діє лише для обраного тренера й має перевагу над налаштуванням для всіх тренерів.» |
| H6 | «Загальні налаштування», next to the first «типово» | `admin.options.hints.default` | «Типове значення діє, доки ви не оберете інше. Кнопка «Скинути» повертає його.» |

No hint repeats a lead or a tour step.

### 6.4 Glossary rows to add to `docs/manual.md`

| Concept | Term to use | Not to use |
|---|---|---|
| A switchable part of the program | «функція» («Функції програми») | «модуль», «плагін» |
| Hiding parts from coaches | «Що бачать тренери» | «Інтерфейс» as a page name |
| Whom a setting touches | «Діє на: …» with the fixed audience words | other wordings («стосується», «впливає на») |
| The cabinet audience | «спортсмени й батьки» | «клієнти», «користувачі кабінету» |

The row "Settings" gets the note: the page of club options is «Загальні налаштування».

---

## 7. Accessibility and phone notes

- **Landmarks:** breadcrumb `nav`, two navigation `nav` elements with their own `aria-label`, then `#settings-content`. One `h1` per page; it is `sr-only` under 768 px only where the select above shows the same words.
- **Navigation is links.** No `role="tablist"`: each item loads a page. The current items carry `aria-current`, not only a look.
- **Select on a phone** is a native control with groups: the operating system's own picker, 44 px, 16 px text.
- **Switches** are `button[role="switch"]` with `aria-checked` and a text name that includes the function and the audience. The state is also written under the switch, so it never depends on colour.
- **Disabled switches** always have a text reason next to them («Вимкнено для клубу», «Кабінет вимкнено», «Не працює: потрібна функція …»).
- **Level select:** text and tone; name «{resource}: рівень доступу для {coach}». After saving, focus is on the same select and the toast (`role="status"`) announces the result.
- **Tables:** `th[scope]` everywhere; the sticky column and header are opaque in both themes; a table that scrolls sideways is inside a focusable region (`tabindex="0"`, `role="region"`, `aria-label` = the card title) and shows an edge fade.
- **Change log:** each entry is a list item with hidden labels for its parts; the detail is a native `<details>` and works without scripts; a link is never inside a `summary`.
- **Confirm dialog:** labelled by its title, described by its text, focus on «Скасувати», Escape cancels, focus returns to the switch or button (A14).
- **Errors:** `field-error` with `role="alert"`, `aria-invalid`, `aria-describedby`; a refused switch or level returns to its previous state and says why.
- **Loading:** `aria-busy` on the control or row; the submit lock of T2 prevents a second request.
- **Contrast:** ≥ 4.5:1 for text, ≥ 3:1 for control edges and icons, both themes. No `text-ink-400` for content. «Вимкнено» is `text-ink-500` on a card (not lighter).
- **Touch targets** ≥ 44 px on `pointer: coarse`: tabs, the select, switches (hit area), level selects, pills, chips, home page rows, summaries of log entries.
- **390 px:**
  - no page scrolls sideways; only a table inside its card may;
  - the navigation is 44 px high;
  - «Функції програми» is cards, «Права тренерів» is the one-coach list, the log and the trash are stacked rows;
  - the three time-zone selects stack;
  - hint popovers stay 12 px inside the window.
- **~820 px:** two tab rows on one line each; the function table fits; the matrix opens as the one-coach list.
- **Reduced motion:** the existing global rule covers the new transitions and the scroll into view (`behavior: auto`).
- **CSP:** all behaviour is in `static/js/settings.js`, HTMX and Alpine attributes; no inline script or `on*` handler.

---

## 8. Acceptance criteria

**Structure and navigation**
1. For the head administrator with every function on, the settings show five sections in this order: «Користувачі й права», «Довідники», «Зв'язок», «Система», «Резервні копії та дані», with the 23 pages in the order of 2.1.
2. The words «Модулі», «Інтерфейс», «Параметри клубу», «Сховище», «Хмара» and a page name «2FA» appear nowhere in the settings navigation, headings or browser titles.
3. `GET /admin` answers 200 with the home page: one card per section, one row per page with its name and first lead sentence; it shows no tab rows. It contains the sentence about «Мої налаштування» with a link to `/account/settings`.
4. On every settings page the active page link, the `h1` and the first part of `<title>` are the same string; `<title>` is «{page} · Налаштування · {club}». Only the home page has the `h1` «Налаштування».
5. `/admin/users/{id}` has the user's name as `h1`, «Користувачі» active in the navigation, and the breadcrumb «Налаштування › Користувачі» with a working link.
6. «Запити на зміни» is not in the settings navigation, the home page or the select. `/admin/changes` opens with its own `h1`, without settings navigation, with the sidebar item active and its counter unchanged.
7. At 1280 and 820 px each of the two rows is on one line (row height 36 px, 44 px with touch); nothing wraps; a row wider than the page scrolls and the current item is in view after load.
8. At 390 px no tab row exists. One select lists every page the user may open, grouped by section, with the current page selected. From the top of the breadcrumb to the bottom of the select is at most 80 px (was 204 px of tabs).
9. Choosing a page in the select opens it. With scripts off, the button «Перейти» does the same; `/admin/go?to=nonsense` answers 404.
10. Keyboard: after the breadcrumb, the first Tab stop is «Перейти до вмісту сторінки»; activating it moves focus to the content. Every link shows the 2 px focus outline. The current section has `aria-current="true"`, the current page `aria-current="page"`.
11. A test module that declares `AdminTab(..., group="data", order=85, …)` appears in «Резервні копії та дані» between «Місце на диску» and «Обмін даними» without any change in core. A tab with an unknown group, without a lead or without `affects` stops the start-up with a clear error.
12. With a function off for the club, its settings pages are absent from the rows, the select and the home page, and their addresses answer 404.
13. No address of 2.1 changed; no redirect was added.

**Access (refused side)**
14. As a coach: `/admin`, each of the 23 page addresses, `/admin/go`, `/admin/audit/export`, `/admin/options/zones` and every `/api/v1/admin/…` address answer 403; no page of a coach contains `href="/admin`.
15. As a cabinet account the same addresses are refused (403, or the cabinet's existing redirect) and never show settings content.
16. As a second administrator: «Резервні копії» and «Журнал змін» are in no row, select or home page card. `/admin/backups`, `/admin/backups/{name}/download`, `/admin/audit`, `/admin/audit/export`, `/api/v1/admin/audit`, `/api/v1/admin/backups` and `/setup/storage` answer 403. The 403 page of these addresses shows «Ця сторінка доступна лише головному адміністратору.»
17. As a second administrator the home block «Останні зміни» and «Історія» on an athlete profile are shown without a link to `/admin/audit`, and list field labels, not raw names.
18. The head administrator opens all 23 pages. A second administrator still cannot change the head administrator's account (existing message).
19. `POST` to any settings form without the CSRF token changes nothing.

**«Діє на»**
20. Every one of the 23 pages has exactly one `[data-affects]` line directly under its lead, with the text of section 3.
21. Every row of «Загальні налаштування» has its own line; `core.timezone` reads «Діє на: усіх користувачів клубу.» and its hint no longer contains that sentence. The logo card has the line and its lead does not repeat it.
22. An option declared without `affects`, or with an unknown audience, stops the start-up. `GET /api/v1/admin/options` returns `affects` for each option.
23. The line is text with an icon, not a badge; it wraps at 390 px without overflow.

**«Загальні налаштування»**
24. The time-zone select has at most 21 options: the short list with Ukrainian city names and the current offset, an extra first option when the stored or the installation's zone is outside the list, and «Інший…» last. It contains no raw name such as «Africa/Abidjan».
25. Choosing «Інший…» shows «Частина світу» and «Місто»; choosing «Америка» fills «Місто»; saving «New York» stores `America/New_York`, and after a reload the select shows it as the first, selected option.
26. «Інший…» without a city answers 422 with «Оберіть місто.» under the control; a name that is not a zone, sent by hand, answers 422 and stores nothing.
27. With scripts off the three controls are visible and saving works.
28. Saving, the «типово» badge, «Скинути», focus return and the 422 behaviour of the other option kinds work as before.

**«Функції програми»**
29. The page lists every installed function under its group, with a name, a one-sentence description and up to three switches by the matrix of 4.2. Each switch has a visible text state.
30. «Спортсмени» and «Головна панель» show «Завжди ввімкнено» and have no switch; a request to switch them answers 422.
31. A cell «Не стосується» has no switch; a request for it answers 422 with «Для цієї функції такого перемикача немає.» and stores no row.
32. The alert about data and the sentence about «Мої налаштування» are on the page. The page has no theme or hints control.
33. Switching off asks for confirmation with the function's name in the title and the action on the button («Вимкнути», «Вимкнути для тренерів», «Вимкнути для кабінетів»); «Скасувати» has the focus and changes nothing. Switching on asks nothing.
34. After a switch the page reloads with the matching toast and focus on the same switch.
35. Club switch off: both audience switches are disabled with «Вимкнено для клубу»; a direct request to change them answers 422. Switching the club on restores the audience switches as they were.
36. Switching off «Змагання та результати» names «Команди на змагання» in the confirmation. Afterwards «Команди на змагання» shows «Не працює: потрібна функція «Змагання та результати»», its switches are disabled, its pages answer 404 for everyone, and its stored switches are unchanged. Switching «Змагання та результати» on brings it back. The same holds for «Регалії» and «Змагання та результати» with «Федерації та довідники», and for «Telegram» with «Сповіщення та нагадування».
37. With «Особистий кабінет» off for cabinets, every other cabinet switch is disabled with «Кабінет вимкнено», and switching one on answers 422.
38. A function off for the club: its pages and API answer 404 for an administrator, a coach and a cabinet account; its menu entry, home blocks, tiles and search scope are gone; its club options are not listed and `PUT /api/v1/admin/options` for them answers 404; its rows are absent from «Права тренерів» and return with their levels when it is switched on.
39. A function off for coaches: 404 for a coach on its pages and API, 200 for an administrator. Off for cabinets: its card and pages are gone from the cabinet (404), unchanged for staff.
40. For a club where a function is off, running each of its background jobs by hand (`membership.daily_check`, `medical.daily_check`, `notifications.*`, `telegram_hub.send`, `mail.sync`, `cloud.sync`, `shop.import_cleanup`, `storage_monitor.check`) creates no notice, sends nothing and changes no row of that club; for a second club with the function on the job still works.
41. No record is deleted by switching: the count of rows in the function's tables is the same before and after.
42. At 390 px the page is cards with labelled rows; at 820 px the table fits without sideways scroll.
43. A unit test fails when a module's `audiences` contradict its registrations, or a function has no `module.<name>.about`.

**«Що бачать тренери»**
44. A function that is off for coaches or for the club shows no switch here, only the sentence with a link to «Функції програми»; a request to hide one of its elements answers 422.
45. Hiding every menu entry of a function for all coaches shows the warning on its card here and «Усі пункти меню приховано в «Що бачать тренери»» on «Функції програми».
46. Per-coach exceptions, the reset (now with a confirmation and the button «Скинути винятки») and the 404 of hidden paths for that coach work as before; an administrator still sees everything.
47. No control on this page switches a whole function for all coaches at once.

**«Права тренерів»**
48. At 1280 px the table is shown: the first column stays in place while scrolling sideways, is at most 256 px wide, wraps long names and is opaque in both themes (no select is visible under it); the header with coach names stays at the top.
49. At 390 px the page shows one coach: a coach select, the presets card for that coach, and one card per function with rows resource → level. Nothing scrolls sideways. The view switch is absent.
50. At 820 px the one-coach list is the default; `?view=all` shows the table with the first column at most 40 % wide.
51. `?coach=<id>` of a user who is not a coach of this club answers 404.
52. Changing a level saves at once, shows «Права оновлено.», keeps focus on the select and creates one entry in the change log. During the request the select is disabled.
53. «Пропозиція» is not offered for a resource without it; sending it by hand answers 422, the toast gives the reason and the select returns to the previous level. With the server stopped the select returns and the toast says «Немає зв'язку із сервером.»
54. The legend names the four levels with their explanations (collapsed under 768 px) and the sentence that a coach can never delete. Both views end with the fixed row «Видалення записів» — «Лише адміністратори», which has no control; a coach with «Редагування» on a resource still gets 403 on its delete action.
55. Applying a preset asks for confirmation with the button «Замінити права» and behaves as before.
56. Both empty states have a button that leads to the next action.

**«Журнал змін»**
57. Only the head administrator opens the page (criterion 16).
58. Each entry shows the time in the club's zone as `dd.mm.yyyy hh:mm`, who, the action as a badge with text, and the object as label and title; the title links to the record while it exists and reads «(видалено)» after it is deleted.
59. After changing the club's time zone the same entry shows the new local time.
60. The detail of an athlete update lists changed fields by their form labels («Телефон», «Дата народження») with «Було» and «Стало». No text matching `[a-z]+_[a-z_]+` and no ISO timestamp (`\d{4}-\d{2}-\d{2}T`) appears in a visible field name or value. `deleted_at` is never a row.
61. Creating a restriction titled «Травма коліна» with a note, then changing both: no entry — in the page, in `GET /api/v1/admin/audit`, in the export — contains the title or the note, before or after. The list reads «Змінено медичні дані (без значень)» and the detail names the fields under «Без значень: …» while showing `level` and the dates with values.
62. The same holds for `medical_certificate.issuer`, `note`, `file_key`, and for `athlete.notes`, `athlete_weight.note`, `insurance_policy.notes`; `valid_until` of a certificate is shown with values.
63. A coach's proposal to change a medical certificate, and its approval, produce entries without the hidden values.
64. An entry stored before this change with a medical value in `changes` is shown, returned by the API and exported without that value.
65. No entry of any kind contains a password, a password hash, a token, a one-time code or a secret; changing a password produces «Зміна пароля» with no field rows.
66. Filters: period (with the three quick links), who (a user, «Система», «Спортсмени й батьки»), kind of action (a single action or a whole group), section (an entity or a whole function), and the record chip set by «Уся історія цього запису» or by the link from an athlete profile. Each narrows the list; chips show the active filters and remove them one by one; the form has no identifier field.
67. «По дату» earlier than «З дати» shows the field error and no list change.
68. The export downloads a CSV with the six columns for the current filters, without values and without addresses of devices; it adds an entry «Експорт · Журнал змін» with the number of rows. With more than 10 000 rows nothing is downloaded and the message is shown. With 0 rows the button is absent.
69. 50 entries per page; the paging links keep the filters. Filters with no result show «За цими умовами записів немає.» and «Скинути фільтри».
70. At 390 px entries are stacked, the detail is a list (no table), nothing scrolls sideways.
71. A unit test fails when a recorded column of an audited model has no label, or a recorded action has no `audit.action.*` key.

**Data pages and the rest**
72. «Резервні копії», «Хмарні копії», «Місце на диску», «Обмін даними», «Кошик» follow the skeleton of 4.6: lead, «Діє на», state card where there is a state, one primary action, list card with `.card-header`, in-card empty state with a 32 px icon.
73. The import history on «Обмін даними» shows times in the club's zone. The visible text of «Місце на диску» contains no name of an environment variable.
74. The empty «Резервні копії» has an icon and the button «Створити копію зараз»; «Імпортів ще не було.» is an `empty-state`.
75. Under 768 px «Кошик» shows stacked rows and its kind pills in one scrolling row; restore works as before.
76. Every confirmation on the settings pages names its action on the button (4.2, 4.3, 4.4, 4.7); none says «Підтвердити» once T2 is merged.

**General**
77. All criteria hold in the light and the dark theme at 1280, 820 and 390 px. No settings page scrolls sideways at 390 px.
78. Contrast of all new text is ≥ 4.5:1 and of control edges ≥ 3:1 in both themes; no new template uses `text-ink-400` for content.
79. Interactive targets are ≥ 44 px on a touch device.
80. `tests/unit/test_terms.py`, the hint-key test of the shell specification and the i18n tests pass with the new texts; no template contains a literal Ukrainian string.
81. No inline script or `on*` attribute is added; the pages work under the existing Content-Security-Policy.
82. A double click on any switch, «Зберегти» or «Застосувати набір» sends one request.

---

## 9. Development tasks

One preparatory task, then five tasks that share no file, then documentation.

**T16.0 Foundation** (first; the user sees only the new names and header)
- Locale: every key of section 6 in `locale/uk.json` and the module locale files; removed keys once unused. After T16.0 nobody else edits locale files; a correction goes through the coordinator.
- `app/core/modules/registry.py`: `AdminTab.lead_key`, `affects`, `affects_note_key`, `head_only`, `title_key`; `ModuleSpec.audiences`, `requires`, `area`, `about_key`. Behaviour of `ModuleAccess` unchanged here.
- `app/core/options.py`: `ClubOption.affects` (required, checked in `declared()`), `ClubOption.more_choices` (declared, unused); `core.timezone` gets `affects=("all",)`.
- `app/core/settings_nav.py` (new): `CORE_ADMIN_TABS` with the new groups, orders, leads and audiences; `ADMIN_GROUPS` with `data`; `build`, `group`, the start-up checks. `app/core/web/templating.py` only calls it.
- Split without change of behaviour: `app/core/admin/router.py` and `service.py` → `permissions.py`, `functions.py`, `interface.py`, `audit.py` (routes and service of each page); users stay in `router.py`.
- Templates: `core/admin/layout.html` (header of 2.6 with today's two rows, not yet scrolling), `core/admin/_parts.html` (`affects`, `list_card`, `empty`), and the mechanical change of all 25 templates that include `core/admin/_tabs.html`: extend the new layout, drop the include, `block heading` and the intro paragraph. `core/changes/list.html` drops `admin_area`.
- Module `__init__.py` files: `AdminTab` registrations with group, order, lead, audience; `audiences`, `requires`, `area` per module; one wiring line for `audit.entity` pointing to an empty `app/modules/<m>/audit.py`.
- `static/src/app.css`: `@import` of `settings-nav.css`, `functions.css`, `matrix.css`, `audit.css` (the `.matrix` and `.level-*` rules move to `matrix.css` unchanged; the others are created empty). Script tag for `static/js/settings.js` (empty) in `core/base.html`.
- Stubs with final names: `app/core/audit/labels.py` (`AuditEntity`, `AUDIT_ENTITY_EXTENSION_POINT = "audit.entity"`, `describe(row)` returning today's raw view), context flag `can_open_audit`, `Page.fmt_dt` in the club's zone if stage 1 has not done it (F5).
- `docs/manual.md`: the glossary rows of 6.4.
- Existing tests that name the old labels, the `/admin` redirect or `SUPERADMIN_TABS` are updated here.

**A. Navigation and home page**
- Owns: `core/admin/layout.html`, `core/admin/_nav.html` (replaces `_tabs.html`), `core/admin/index.html`, `app/core/settings_nav.py` after T16.0, the routes `/admin` and `/admin/go` in `app/core/admin/router.py`, `static/js/settings.js`, `static/src/settings-nav.css`, the head-only 403 text in `core/error.html`.
- Tests: new `tests/api/test_settings_nav.py`, e2e for the three widths.
- Criteria: 1–19, 20, 23.

**B. «Функції програми» and «Що бачать тренери»**
- Owns: `core/admin/modules.html`, `core/admin/interface.html`, `app/core/admin/functions.py`, `app/core/admin/interface.py`, `ModuleAccess` and `ModuleToggleService` (dependencies, audiences, refusals), `app/core/ui.py`, `static/src/functions.css`; the missing job checks in `app/modules/{membership,medical,shop}` (one guard each).
- Tests: new `tests/api/test_functions.py`, `tests/unit/test_module_audiences.py`.
- Criteria: 29–47.

**C. «Права тренерів»**
- Owns: `core/admin/permissions.html`, `core/admin/_level_select.html`, `core/admin/_permissions_coach.html` (new), `app/core/admin/permissions.py`, `static/src/matrix.css`.
- Tests: new `tests/api/test_permissions_views.py`, e2e at 390 px.
- Criteria: 48–56.

**D. «Журнал змін»**
- Owns: `core/admin/audit.html`, `app/core/admin/audit.py`, `app/core/audit/service.py`, `app/core/audit/labels.py`, `static/src/audit.css`; `__audit_private__` in `app/modules/{medical,restrictions,insurance,athletes}/models.py` (one line each); the files `app/modules/*/audit.py`; the link condition and the label helper in `athletes/profile.html` (the «Історія» block only) and `dashboard/_recent_changes.html`.
- Tests: new `tests/api/test_audit_log.py`, `tests/unit/test_audit_labels.py`.
- Criteria: 57–71.
- If the profile specification (12.1) is being built at the same time, its developer applies D's two-line change to `athletes/profile.html`.

**E. «Загальні налаштування» and the data pages**
- Owns: `core/admin/options.html`, `core/admin/_option.html`, `app/core/admin/options.py`, `app/core/options.py` and `app/core/timezones.py` after T16.0; `core/admin/backups.html`, `core/admin/trash.html`, `exchange/admin.html`, `cloud/admin.html`, `storage_monitor/admin.html` (skeleton only); the confirm-button attributes of 4.7 in `users.html`, `user_edit.html`, `admin_2fa.html`, `profiles/admin_coaches.html` and the reference templates.
- Tests: the existing options tests, new cases for the time zone and the skeleton.
- Criteria: 21, 22, 24–28, 72–76.

**F. Documentation and sweep** (last)
- Manual chapters `10-users`, `20-permissions`, `40-modules-interface` (renamed in text to the new page names), `45-club-options`, `50-audit`, `55-trash`, `60-backups`, `90-faq`; pictures of the home page, the function list, the one-coach list, the log.
- `docs/architecture.md` (settings registry, `requires` and `audiences`, `audit.entity`, `__audit_private__`), `docs/adding-a-module.md` (the `AdminTab` fields, the five groups, the audience of an option, the description of a function), `docs/interface.md`.
- `CHANGELOG.md`, `README.md`, `STATE.md` (16.1–16.3, the open questions).
- The e2e suite at 1280, 820 and 390 px in both themes; criteria 77–82.

**Contract between the tasks** (names fixed by T16.0)

| Name | Owner | Used by |
|---|---|---|
| `core/admin/layout.html` with blocks `actions`, `content`; `#settings-content` | A | B, C, D, E, module pages |
| `affects(audiences, note_key)`, `list_card(title, icon)`, `empty(text, icon, action)` in `core/admin/_parts.html` | T16.0 (fixed) | all |
| `settings_nav.build(db, actor)`; `AdminTab` fields; group keys `people`, `reference`, `comms`, `system`, `data` | T16.0 / A | modules, A |
| `ModuleAccess.is_enabled(module, role)` with `requires` and `audiences`; `ModuleSpec.audiences`, `requires`, `area`, `about_key` | B | every module, A (listing pages), D (section filter) |
| `ui.all_hidden_by_default(db, club_id, module)` | B | B |
| `AUDIT_ENTITY_EXTENSION_POINT`, `AuditEntity`, `labels.describe(row)`, `labels.summary(row)`; `__audit_private__`; context `can_open_audit` | D | modules, the two short histories |
| `ClubOption.affects`, `ClubOption.more_choices`; `GET /admin/options/zones` | E | modules with options |
| `data-*` hooks: `data-admin-groups`, `data-admin-group`, `data-admin-tabs`, `data-settings-select`, `data-settings-home`, `data-settings-section`, `data-settings-page`, `data-affects`, `data-function`, `data-function-switch`, `data-ui-section`, `data-ui-element`, `data-matrix`, `data-coach-list`, `data-level`, `data-audit-list`, `data-audit-row`, `data-option` | as above | tests, tours |

**Order of merging:** T16.0 → A, B, C, D, E in any order (each rebased on main; they own different files) → F.
- If they are reviewed one after another: A first (the others are easier to check inside the final header), then D (the privacy part), then B, C, E.
- The only shared test file is the existing `tests/api/test_admin.py`; T16.0 touches it, the five tasks add new files.

---

## 10. Open questions for the coordinator

1. **Who reads the change log.** This spec gives the page, the export and the API to the head administrator only, as 16.3 says. Today every administrator opens it (`STATE.md` marks 16.3 "done" on that basis), so second administrators lose it. Recommended: accept; stage 3 may add a right «перегляд журналу змін» that the head administrator grants.
2. **The two short histories** (home block «Останні зміни», «Історія» on the athlete profile) stay for every administrator, without values and without a link to the log. Recommended: keep — they answer "who touched this record" without opening sign-ins, addresses of devices or old values. The alternative is to show them to the head administrator only.
3. **Old medical values in `audit_log`.** The table is append-only, so values recorded before this change stay in the database file and in backups; this spec only stops recording them and masks them on every read. Removing them needs a one-time migration that lifts the triggers. Recommended: a separate, reviewed task in stage 3 with 9.2, after the owner agrees.
4. **Free-text notes are recorded without values** (`athlete.notes`, `athlete_weight.note`, `insurance_policy.notes`). This is wider than the literal "medical details". Recommended: accept, because notes are where health details are actually written. The cost: an administrator can no longer read an overwritten note in the log.
5. **One switch for athletes and parents.** The code has one cabinet role (F11, question Q2 of `STATE.md`), so 16.2's "athletes or parents" is one column now. Recommended: accept for this stage; when stage 3 separates the roles, the column splits in two without a change of layout.
6. **«Спортсмени» becomes a base function** (always on for the club and for coaches). Every other function is built on it, and 16.2 speaks of «додаткові функції». Recommended: accept. If a club has it switched off today, the stored row is ignored.
7. **«Параметри клубу» → «Загальні налаштування».** The accepted shell specification (2.5) and the membership specification (2.9) name the page «Параметри клубу». Recommended: accept the new name and correct the two documents and their texts in T16.0.
8. **«Запити на зміни» leaves the settings** and stays in the sidebar with its counter. The audit (D11) proposed to keep the settings tab and drop the phone bar item instead. Recommended: accept this spec's version — one entry, and the page is daily work, not a setting.

---

## 11. Closure of the audit findings

| Finding | Closed by |
|---|---|
| R161-1 Backups and exchange are not sections of their own | 2.1, 2.2: section «Резервні копії та дані» |
| R161-2 System pages do not say whom they affect | Section 3: the line on every settings page and under every option |
| R161-3 204 px of tabs on a phone | 2.5: one 44 px select under 768 px; rows never wrap from 768 px |
| R161-4, M-3 The matrix cannot be used on a phone | 4.4: the one-coach list; the sticky column capped and opaque |
| R161-5, W-22 Every page is «Налаштування» | 2.6: `h1`, tab and title are the page's name |
| R161-6 About 430 raw zone names | 4.1: short list with city names and «Інший…» |
| R161-7 «Інтерфейс» and «Модулі» are apart | 2.2, 4.2, 4.3: adjacent in «Система», with a stated division and no dead switches |
| M-4 (settings part) Tables that do not fit | 4.2, 4.4, 4.5, 4.6: cards or stacked rows under 768 px for functions, rights, the log and the trash. `/admin/notifications`, `/admin/coaches`, `/admin/cloud`, `/admin/weight-categories` keep their inner scroll until their own stages; not closed here |
| W-16 Jargon in «Система» | Fixed words table; «Журнал змін», «Хмарні копії» and «Кошик» keep the owner's and the glossary's words |
| W-21 Raw field names and ISO time | 4.5: labels through `audit.entity`, formatted values; also in the two short histories |
| A14 Confirm dialog | Section 5: title, text and named button on every confirmation; the dialog itself is task T2 of the audit |
| ST-5, ST-6 (settings part) | 4.4, 4.5, 4.6: empty states with an icon and a next action |

---

## 12. Coordinator's decisions (16.12.2026)

1. **Open questions of section 10** are accepted as recommended, with these notes:
   - Q1 (the log for the head administrator only) follows 16.3 literally; a right to read
     the log is a stage-3 item.
   - Q3 (removing old medical values from `audit_log`) is not done in stage 2; it becomes a
     stage-3 task with 9.2 and needs the owner's yes (question Q13 of `STATE.md`).
   - Q7 «Параметри клубу» → «Загальні налаштування»: accepted. The shell spec, the
     membership spec and `design/ui-styles.md` are read with the new name; T16.0 changes the
     texts.
2. **Approved words win.** Where a text of this spec differs from the owner-approved
   replacements W-1…W-24 of `ui-audit-2026-12.md` section 7, the W word is used: «Двоетапний
   вхід» (not «Двофакторна автентифікація», W-9), «Видалені» (not «Кошик», W-2), and the
   others. T16.0 checks every key of section 6 against that table.
3. **Task names and order** in `STATE.md`: T16.0 → **S2.S0**; A–F → **S2.SA … S2.SF**.
   - S2.S0 touches `locale/uk.json`, `static/src/app.css` (four `@import` lines) and
     `core/base.html` (one script tag): it starts after **S2.W**, **S2.T1** and **S2.T2**
     are merged, and after S2.C (it edits `core/admin/options.html`).
   - The rule "after T16.0 nobody else edits locale files" is narrowed to the keys of this
     spec: other stage-2 tasks keep their own key blocks.
   - S2.SA…S2.SE in parallel after S2.S0; S2.SF last, with S2.E.
   - S2.STY1 (the club style option) lands on the page owned by S2.SE: whichever merges
     second rebases and keeps the other's option.
4. The task S2.S of `STATE.md` is replaced by these rows.
