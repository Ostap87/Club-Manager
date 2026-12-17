# Task STYLES: four selectable interface styles for Sport Club Manager

**Version 1, 16.12.2026.** A handoff for the agent that will build this. Nothing of it is
built yet. This brief is complete on its own; read it to the end before you start.

- **Repository:** https://github.com/Ostap87/Club-Manager (public), branch `main`
  (`269248a` when this was written; rebase on the current `main` before every branch and
  every merge).
- Work in your own git worktree, never in the owner's shared checkout.
- **Application:** Sport Club Manager (SCM, "Garda"), FastAPI + SQLAlchemy 2 + Alembic +
  SQLite, Jinja2 + HTMX + Alpine, Tailwind v4 standalone (`scripts/tailwind.py`), a
  modular monolith (`ModuleSpec`, core never imports a module).
- **Owner:** Oleksandr. Talk to him in Ukrainian, short and plain, in a business tone.
  Give commands in PowerShell. Before anything risky or irreversible (installing,
  deleting, system settings), explain it in one or two lines and wait for his "yes".

---

## 1. What the owner decided (16.12.2026)

The owner looked at nine mock-ups of the coach's home screen and chose four styles:

| Key (code) | Name in the interface | Inspired by | One line |
|---|---|---|---|
| `classic` | **Класичний** | the current Garda look | exactly what exists today; the default |
| `minimal` | **Мінімал** | a phone operating system | flat grey page, white grouped cards, solid blue actions, no gradients |
| `business` | **Діловий** | a payments dashboard | navy text, indigo accent, a skewed gradient band at the top, crisp shadows |
| `contrast` | **Контрастний** | a gym CRM | dark slate-blue top bar and side menu, teal accents, brick-red primary buttons, small radii |

His decisions, binding for this task:

1. **The club sets the default style.** An administrator chooses it for the whole club.
2. **Staff may pick their own style** on top of the club default (the default is "as the
   club"). This follows the pattern the owner already uses for interface settings: club
   default plus a personal override.
3. **Athlete and parent cabinets always show the club's style.** They have no choice of
   their own.
4. **Dark mode exists in all four styles.** The existing light / dark switch stays as it
   is and works in every style.
5. **The four names above are approved.** Names of other products never
   appear in the interface, the manual, the code identifiers or the commit messages. In
   internal docs say "inspired by a phone operating system / a payments dashboard / a gym CRM" if needed.

Not in scope: different page structures per style (for example the round gauges of the
gym CRM mock-up, or a different home page layout). Every style uses the same templates;
only tokens, fonts, radii, shadows and a few decorations change.

The mock-ups are private to the owner; the values you need are in section 5.

---

## 2. Ground rules (they apply to every step)

- **Secrets:** passwords, tokens, keys never go into chat, commits, logs, screenshots or
  the report. Write "ends with …abcd" if you must refer to one.
- **Public repository:** no real names, phones, photos or club texts in code, tests,
  screenshots or pull requests. Use the existing test fixtures.
- **Never** delete or rebuild the owner's shared `.venv` or `bin`.
- `gh` may not be on PATH; if so, open pull requests through the browser the owner
  allows.
- **Follow the programme process** in `docs/development/STATE.md` (sections "Now" and
  "Process"):
  - UI/UX specification first for anything with screens, then a developer in a separate
    worktree, an independent read-only reviewer, then the coordinator (full checks, PR,
    CI, merge).
  - Merge rule: all local checks green and CI green. Nobody merges their own unreviewed
    work.
  - Another AI merges in the same repository: rebase on `main` before every branch and
    every merge.
  - **Add this task to the tables of `STATE.md`** (stage 2, UI/UX) before you start, and
    keep its row current.
- **Conflicts:** stage 2 of the programme (UI/UX and navigation) is running in parallel
  and touches `static/src/app.css` and many templates (requirement 3.1, the athlete list
  spec in `docs/development/design/athlete-list-and-profile.md`, the UI audit in
  `docs/development/design/ui-audit-2026-12.md`). Before each stage, list the open
  branches and PRs that touch the same files and agree the order with the coordinator.
  Stage 0 below touches about a hundred templates: do it in one short-lived branch and
  merge it quickly, or split it by module.
- Language of the interface: Ukrainian, through the locale files (`locale/uk.json` and
  the modules' `locale/uk.json`). Code, comments and docs in `docs/` are in English, as
  everywhere in the repository.
- Local checks (Windows):
  ```powershell
  .\.venv\Scripts\ruff.exe format --check .
  .\.venv\Scripts\ruff.exe check .
  .\.venv\Scripts\mypy.exe
  .\.venv\Scripts\python.exe -m pytest -q -o "addopts=" --ignore=tests/e2e
  .\.venv\Scripts\python.exe -m pytest -m e2e tests/e2e
  .\.venv\Scripts\python.exe scripts\tailwind.py build
  ```
  The full suite takes about 25–30 minutes locally and 16–18 minutes on CI. Run one full
  suite at a time. Known: a few old tests fail when a run crosses midnight UTC; a rerun
  passes.
- Commit trailer and PR trailer: follow the attribution rule of your own environment.

---

## 3. What exists today (read on `main`, 16.12.2026)

Re-check each point before you rely on it.

### 3.1 The design system

- **One stylesheet source:** `static/src/app.css` (673 lines), built by
  `scripts/tailwind.py build` into `static/css/app.css`, which is linked from
  `app/core/templates/core/base.html`.
- **Tokens** in `@theme { … }` (line 34), commented "Re-brand by editing the tokens
  below":
  - `--font-sans` (Inter, self-hosted: `static/fonts/inter-latin.woff2`,
    `inter-cyrillic.woff2`);
  - `--color-accent-50 … 950` (indigo → violet, oklch);
  - `--color-surface-50 … 950` (neutrals: `#f5f5f7` page, white cards; near-black dark);
  - `--color-ink-100 … 900` (text);
  - `--radius-card: 1.25rem`, `--shadow-soft`, `--shadow-lift`, `--shadow-glow`.
- **Utilities:** `bg-brand` (gradient `#3b82f6 → #7c3aed → #ec4899`, used by
  `.btn-primary`) and `text-gradient`.
- **Page background:** `body.app-bg` in `@layer base`: `#f5f5f7` with three radial colour
  spots; `html.dark body.app-bg`: `#0c0c12` with stronger spots.
- **Components** in `@layer components` (line 125): `.glass`, `.btn`, `.btn-primary`,
  `.btn-secondary`, `.btn-ghost`, `.btn-danger`, `.btn-sm`, `.btn-icon`, `.input`, `.tab`,
  `.pill` (its checked look is defined twice: see F4 of the athlete list spec),
  `.segmented`, `.card`, `.card-hover`, `.card-title`, `.badge`, `.badge-accent`, and more.
  `app.css` itself has 142 `dark:` variants.
- **Fonts must stay self-hosted:** the application works offline. No Google Fonts link at
  run time.

### 3.2 Colours outside the tokens (what stage 0 must clean)

Counted over `app/**/*.html` and `static/js`:

| What | Count | Notes |
|---|---|---|
| Classes from the tokens (`accent`, `surface`, `ink`, `bg-brand`, `shadow-soft/lift/glow`, `rounded-card`) | about 1,630 | already follow a style |
| Raw palette classes (`white`, `black`, `zinc`, `gray`, `slate`, colours) | about 660 | see below |
| of which `bg-white` 94, `bg-black` 83, `border-white` 58, `border-black` 47, `text-white` 20 | | mostly alpha layers of the "glass" look (`bg-white/72`, `bg-black/5`, `border-white/70`) |
| of which status colours (`red`, `green`, `emerald`, `amber`, `rose`, `sky`, `blue` …) | about 206 | keep: overdue stays red in every style |
| `dark:` variants in templates | about 1,020 | each style must have a dark set |
| Hex colours written in templates | 49 | to tokens, or justified one by one |

Commands to reproduce the counts (Git Bash):
```bash
grep -rhoE '\b(bg|text|border)-(white|black|zinc|gray|slate|neutral)(-[0-9]+)?(/[0-9]+)?' app --include='*.html' | sort | uniq -c | sort -rn
grep -rnoE '#[0-9a-fA-F]{6}\b' app --include='*.html'
```

### 3.3 Light / dark today

- `static/js/theme-init.js`: loaded synchronously in `<head>`; reads
  `localStorage["scm-theme"]` (else `prefers-color-scheme`), toggles `html.dark`, sets
  `<meta name="theme-color">` from its `data-light` / `data-dark` attributes
  (`#f5f5f7` / `#0c0c12` in `base.html`).
- `static/js/app.js` (around line 62): the `[data-theme-toggle]` button flips the class,
  the meta colour and `localStorage`.
- Toggle buttons: `core/layout.html` (line 90), `core/login.html` (36),
  `core/setup/setup.html` (52). Label `theme.toggle` = «Світла / темна тема».
- The dark choice is per browser, not stored on the server. Keep it that way.
- PWA: `app/core/web/pwa.py` has `THEME_COLOR` (the light page background) for the
  manifest.

### 3.4 Where settings live

- **Club options** (`app/core/options.py`): an option is a declared `ClubOption`
  (`kind=OptionKind.CHOICE`, `label_key`, `hint_key`, `choices`); core options are in
  `CORE_OPTIONS` (example: `core.timezone`). The value is a row of `club_option`, written
  only through `ClubOptions` (so it is audited), read with
  `ClubOptions(session, club_id).get(key)` or `option(key)` in templates
  (`app/core/web/templating.py`, line 450). The admin page is "Параметри клубу".
  **Use this for the club default style.**
- **User preferences** (`app/core/prefs.py`, model `UserPref`): `get_pref` / `set_pref`,
  one JSON value per user, club and key; not audited ("changes only the user's own
  view"). **Use this for the personal style of a staff user.**
- `Club.settings` (JSON) also exists; do not use it for this.
- Roles: `Role.ATHLETE` covers athletes and parents (cabinet users). Paths an athlete may
  reach: `ATHLETE_PATHS` in `app/core/auth/deps.py`. Cabinet pages extend
  `core/layout.html` (for example `app/modules/portal/templates/portal/cabinet.html`).
- The staff user menu is a block at the bottom of the sidebar in `core/layout.html`
  (name, role, theme, password, help, sign out). `STATE.md` requirement 3.6 plans a
  compact menu at the top right: check its state before adding entries there.

---

## 4. Target design

### 4.1 Resolving the style of a request

```
style = "classic"                                  # built-in default
club_default = ClubOptions(...).get("core.ui_style")  # one of the four keys
if user is staff and UserPref("ui.style") in KEYS: style = that pref
elif club_default:                                 style = club_default
```

- Athletes and parents: always the club default, whatever is stored.
- Signed-out pages (login, password reset, invitation, 2FA): the club default when the
  installation has one club or the club is known; else `classic`. Setup (`/setup`):
  `classic`.
- An unknown stored value (for example a style removed later) falls back to the club
  default, then to `classic`. Never raise.
- The resolved key goes into the template context of every page (one helper, used by
  `base.html` and `auth_shell.html`), cached like the other club options (no extra query
  on most requests).

### 4.2 Applying it

- `base.html` renders `<html … data-style="{{ ui_style }}">` on the server, so the first
  paint is already in the right style (no flash, no JavaScript needed for the style).
- `static/src/app.css` keeps the `@theme` tokens as the **classic** values and adds one
  block per style:
  ```css
  [data-style="minimal"] { --color-accent-600: …; --font-sans: …; --radius-card: …; … }
  [data-style="minimal"].dark { … }      /* html carries both data-style and .dark */
  ```
  **Verify first** that Tailwind v4 as configured emits utilities that read the
  variables (for example `.bg-accent-600 { background-color: var(--color-accent-600) }`)
  and does not inline the values. Check the built `static/css/app.css`. If it inlines
  them (`@theme inline`, or a version difference), stop and choose another approach with
  the coordinator.
- Decorations that are not plain tokens (the `business` band, the `contrast` dark
  header and sidebar) are CSS rules under `[data-style="…"]` on existing hooks
  (`body.app-bg`, the top bar, the sidebar). Add a class or a `data-` hook to a template
  only where no hook exists; never fork a template per style.
- `theme-color`: give the meta tag per-style colours (for example `data-light-minimal`)
  or compute them in `theme-init.js` from `data-style`. The PWA manifest keeps the
  classic colour (one manifest per installation).
- Dark mode is unchanged: `html.dark` + `localStorage["scm-theme"]`.

### 4.3 Choosing it

- **Administrator:** "Параметри клубу" gets the option «Стиль інтерфейсу» (key
  `core.ui_style`, choices `classic` / `minimal` / `business` / `contrast`, default
  `classic`). Hint: «Так застосунок виглядає для всіх у клубі, зокрема в кабінетах
  спортсменів. Працівники можуть обрати для себе інший.»
- **Staff user:** a small "Вигляд" choice in the user menu or on the account pages: a
  list of five entries, «Як у клубі (<назва стилю клубу>)» first, then the four styles,
  each with a small swatch preview and the name. Saving stores `UserPref("ui.style")`;
  «Як у клубі» removes it (`set_pref(…, None)`). The page reloads in the new style.
  The UI/UX step decides where exactly it lives; it must be reachable on a phone.
- **Athlete / parent:** no choice anywhere. A direct POST from an athlete to the
  preference endpoint answers 403 (or 404, as the project does for hidden things), and
  is covered by a test.

---

## 5. The four styles: values

The light values come from the approved mock-ups. The dark values are proposals: keep
the hue, check the contrast, adjust. **Every text colour must reach 4.5:1 on its
background (3:1 for text of 24 px and more, and for icons and borders that carry
meaning).** Numbers below are nominal, not measured: measure them in the browser.

Map each value to the existing token names (`--color-surface-*`, `--color-ink-*`,
`--color-accent-*`, the shadows, `--radius-card`) and to the new semantic tokens of stage
0. Where a style needs a full accent scale (50–950), generate it from the anchor colour
in oklch, the way the classic scale is built.

### 5.1 `classic` — Класичний

The current values, unchanged. Stage 0 only moves the stray colours onto tokens; the
screens must look identical afterwards.

### 5.2 `minimal` — Мінімал (inspired by a phone operating system)

| Role | Light | Dark |
|---|---|---|
| Page background | `#F2F2F7`, **no** colour spots | `#000000` |
| Card / grouped list | `#FFFFFF` | `#1C1C1E` |
| Raised surface (menus, dialogs) | `#FFFFFF` | `#2C2C2E` |
| Separator / card border | `#C6C6C8` (hairline, 0.5–1 px) | `#38383A` |
| Text | `#000000` | `#FFFFFF` |
| Secondary text | `#6C6C70` | `#8E8E93` |
| Accent for text and filled buttons | `#0066CC` (the system blue `#007AFF` is only 4.0:1 on white: use it for large icons and fills behind no text) | text and links `#0A84FF`; filled button behind white text `#0066CC` (white on `#0A84FF` is only 3.65:1; on `#0066CC` 5.57:1) |
| Primary button | solid accent, white text, capsule (radius = half the height) | same |
| Status: success / warning / danger | `#248A3D` / `#C93400` / `#D70015` for text; `#34C759` / `#FF9500` / `#FF3B30` for dots and fills | `#30D158` / `#FF9F0A` / `#FF453A` |
| Card radius | 16–22 px (cards 20, list groups 14) | same |
| Shadows | almost none: `0 1px 2px rgb(0 0 0 / 0.04)` | none |
| Glass | top bar and tab bar: `rgb(249 249 249 / 0.94)` + blur | `rgb(22 22 24 / 0.9)` + blur |
| Brand gradient | not used: `bg-brand` becomes the solid accent | same |
| Font | `-apple-system, BlinkMacSystemFont, Inter, system-ui, sans-serif` | same |

Font: the system fonts of that platform are licensed for it only. **Do not bundle them.** The
stack above shows the system font on those devices and the bundled Inter elsewhere.

Look: large bold page titles (34 px / 41 px on a phone), lists as inset grouped rows
with a chevron, coloured square icons (30 px, radius 8) in summary tiles, segmented
controls in place of pills where they already behave like one.

### 5.3 `business` — Діловий (inspired by a payments dashboard)

| Role | Light | Dark |
|---|---|---|
| Page background | `#F6F9FC` | `#0A1929` |
| Card | `#FFFFFF` | `#112B45` |
| Border / divider | `#E3E8EE` | `#1E3A5F` |
| Text | `#0A2540` | `#F6F9FC` |
| Secondary text | `#425466` | `#A3B3C7` |
| Muted (icons, inactive tabs) | `#6B7C93` | `#7F93AB` |
| Accent for text, links and filled buttons | `#5A52F0` (white text on it about 4.9:1) | `#8F88FF` for text; buttons stay `#5A52F0` |
| Primary button | solid accent, white text, pill (radius 22 px at 44 px height) | same |
| Badges | success `#05690D` on `#D7F7C2`; info `#0055BC` on `#CFF5F6`; neutral `#3C4257` on `#EBEEF1`; accent `#3B3687` on `#E8E6FF` | darker fills with light text, same hues |
| Card radius | 12 px | same |
| Shadow, raised card | `0 13px 27px -5px rgb(50 50 93 / 0.22), 0 8px 16px -8px rgb(0 0 0 / 0.25)` | `0 13px 27px -5px rgb(0 0 0 / 0.5)` |
| Shadow, flat card | `0 2px 5px -1px rgb(50 50 93 / 0.18), 0 1px 3px -1px rgb(0 0 0 / 0.2)` | `0 1px 3px rgb(0 0 0 / 0.4)` |
| Numbers | `font-feature-settings: "tnum"` on the body | same |
| Font | Inter (already bundled) | same |

Decoration: a **skewed gradient band** behind the top of the page (page title area):
`linear-gradient(115deg, #4B44D6 0%, #5C54F5 32%, #A960EE 55%, #FF6A88 78%, #FFCB57 100%)`,
`transform: skewY(-9deg)`, about 330 px high starting above the viewport, behind the
content (`z-index` below cards). The page title over it is white (the left part of the
band is dark enough for 4.5:1 with white at 13 px; the mock-up checked
`#4B44D6`). In dark mode keep the band at lower brightness (for example 70 % opacity
over the dark page). The band must not cover form fields or make any text on it fail
contrast; on pages where the title is not over the band, nothing changes.

### 5.4 `contrast` — Контрастний (inspired by a gym CRM)

| Role | Light | Dark |
|---|---|---|
| Page background | `#EEF1F4` | `#17212B` |
| Card | `#FFFFFF` | `#1F2C38` |
| Border / divider | `#E4E9EE` (cards) / `#DDE3E9` (bars) | `#2D3D4D` |
| Text | `#2C3E50` | `#E8EEF3` |
| Secondary text | `#5D6D7E` | `#9FB0C0` |
| Top bar and side menu background | `#2C3E50`, text `#FFFFFF`, secondary `#B8C6D4` | `#0F1720`, same text colours |
| Accent for text and links (teal) | `#1F7A5E` | `#45C29A` |
| Accent for fills, bars, rings (decorative, never behind text) | `#45C29A` | `#45C29A` |
| Primary button | `#B23F2B`, white text, **uppercase**, letter-spacing 0.1em, radius 4 px | `#C0442F` |
| Badges | success white on `#197A5B` (white on `#1F8F6C` is only 4.04:1; on `#197A5B` 5.28:1); warning `#5A3B00` on `#F7D27C`; neutral `#2C3E50` on `#E4E9EE` | same hues, adjusted |
| Card radius | 6 px | same |
| Shadow | `0 1px 3px rgb(44 62 80 / 0.12)` | `0 1px 3px rgb(0 0 0 / 0.4)` |
| Card titles | 13 px, bold, uppercase, letter-spacing 0.08em, with a teal icon | same |
| Brand gradient | not used: `bg-brand` becomes the solid brick red | same |
| Font | **Roboto** (has Cyrillic), self-hosted like Inter: latin + cyrillic `woff2` | same |

Fonts: add the Roboto files under `static/fonts/` with `@font-face` rules and
`unicode-range` like Inter's, and record the font and its licence wherever the
repository records Inter's (see `LICENSE`, which names `static/fonts`). Check the
licence of the exact files you add. If adding a font is not wanted, Inter is an
acceptable fallback; ask the owner.

Uppercase: Ukrainian words in capitals get long. Apply it to buttons and card titles
only, check every button on a 390 px phone for overflow, and never to user-entered text.

---

## 6. Stages

Each stage is one pull request (stage 2 may be three). After each stage: local checks,
review, CI, merge, then the next stage on the new `main`.

### Stage 0 — Tokens everywhere (no visible change)

Goal: every colour, radius and shadow that a style must change is read from a CSS
variable.

1. Add semantic tokens to `@theme` (names are a suggestion; agree them in the UI/UX
   step):
   - `--color-page` (page background), `--color-card`, `--color-card-border`,
     `--color-raised` (menus, dialogs), `--color-divider`;
   - `--color-glass` and `--color-glass-border` (the frosted bars and panels);
   - `--color-overlay` (the dark layer under dialogs);
   - `--color-on-accent` (text on a filled accent button);
   - `--gradient-brand` (used by `bg-brand` and `text-gradient`);
   - `--radius-button`, `--radius-input` next to `--radius-card`;
   - `--page-decoration` hooks for the body background spots.
2. Move `.glass`, `.btn-*`, `.input`, `.card`, `.badge`, `.pill`, `.segmented`, `.tab`,
   the nav classes and `body.app-bg` onto those tokens.
3. Replace raw white / black classes in templates with the token classes. Alpha layers
   used for hover (`hover:bg-black/5`) may stay as they are if they read well on every
   style's surfaces; list the ones you keep in the PR.
4. Replace or justify the 49 hex colours in templates (charts and SVG fills may read
   `currentColor` or a CSS variable).
5. Status colours stay as they are.
6. Add a check that fails on new raw neutral colour classes in `app/**/*.html` outside
   an allow-list (a unit test in `tests/unit/`, in the spirit of
   `tests/unit/test_terms.py`).

Done when:
- the screens look the same as before: compare `scripts/manual_shots.py` output or e2e
  screenshots before and after, light and dark, at 390 px and 1280 px;
- the new check passes and fails on a planted `bg-white`;
- ruff, mypy, the full suite and e2e are green.

### Stage 1 — The mechanism, with `classic` only

1. `core.ui_style` in `CORE_OPTIONS` (choice of the four keys, default `classic`; the
   choice labels come from the locale). Until stage 2 lands, only `classic` may be
   offered: hide the other three behind a constant, or land stages 1 and 2 together.
2. The resolver of section 4.1 (core, no module imports), unit-tested.
3. `data-style` on `<html>` in `base.html` and on the signed-out shells.
4. The staff choice of section 4.3 (route, form, `UserPref("ui.style")`), CSRF like every
   form, the athlete refusal.
5. `theme-color` per style (section 4.2).
6. Locale keys in `locale/uk.json`: the four names, «Як у клубі», «Стиль інтерфейсу»,
   the hint, the page or menu label. Follow `tests/unit/test_terms.py` and the glossary
   in `docs/manual.md`.

Done when:
- an administrator sets the club style and every user without a personal choice gets
  it, cabinets included;
- a staff user's own choice wins for that user only, on every device he signs in from;
- an athlete has no choice, and a forged request is refused;
- the page is in the right style on the first paint (no flash) with JavaScript off;
- tests of section 7 pass.

### Stage 2 — The three styles

One block per style in `app.css`, light and dark, from section 5. Recommended order:
`minimal` (tokens only), `business` (tokens and the band), `contrast` (tokens, the dark
bars, the font, uppercase). Each may be its own PR.

Done when, for each style, light and dark:
- every page in the e2e smoke set renders without overflow at 390 px and 1280 px;
- text contrast passes 4.5:1 (3:1 for large text and meaningful non-text) on: page,
  card, top bar, side menu, buttons (primary, secondary, ghost, danger), badges, inputs
  with placeholder, links, disabled state, focus ring, toasts, dialogs;
- focus outlines stay visible (`:focus-visible` uses the accent);
- the home page, attendance sheet (phone), athlete list and profile, login, cabinet,
  settings and a dialog were looked at in a real browser.

### Stage 3 — Checks, docs, manual

1. Screenshots for the PR: the same six screens in each style, light and dark, at 390 px
   (made with the test data, never real data).
2. Docs:
   - `docs/interface.md`: a section on the style (who chooses, how it resolves, how to
     add a fifth style);
   - the comment in `app.css` above `@theme` (how styles override tokens);
   - `CHANGELOG.md` under `[Unreleased]` → "Added";
   - README if it lists features.
3. Manual (`docs/manual.md` describes how): a short part of the settings chapter
   (`app/core/help/content/uk/`) about «Стиль інтерфейсу» for the administrator and the
   personal choice for staff, with one new picture from `scripts/manual_shots.py`. All
   other manual pictures stay in the classic style.
4. `STATE.md`: the task row marked done with the PR numbers.

---

## 7. Tests to add (at least)

- **Unit:** the resolver (club default, staff override, athlete ignores the override,
  unknown stored value, no club option set, signed-out page).
- **API / web:**
  - the club option is listed, validated (an unknown key is refused) and audited;
  - a staff user saves and clears `ui.style`; the response page carries
    `data-style="…"`;
  - an athlete gets the club style on the cabinet and is refused on the preference
    endpoint;
  - a coach with the club on `business` and his own `minimal` sees `minimal`; another
    coach sees `business`.
- **Unit (stage 0):** the raw-colour check of step 0.6.
- **E2E:** switch the club style as admin and see `data-style` change for a coach; the
  light / dark toggle still works in a non-classic style; one phone-width smoke run per
  style.

---

## 8. Risks and open points

| # | Risk | What to do |
|---|---|---|
| 1 | Tailwind may inline token values | Verify on the built CSS before stage 1 (section 4.2) |
| 2 | Stage 0 collides with stage 2 work of the programme | Agree the order with the coordinator; keep the branch short |
| 3 | A second font adds weight | Roboto latin + cyrillic woff2 is roughly 50–100 KB; it loads only in `contrast` (a `@font-face` file is fetched only when used). Measure and write it in the PR |
| 4 | Uppercase Ukrainian buttons overflow on a phone | Check every button at 390 px; allow wrapping or a smaller letter-spacing |
| 5 | The skewed band hurts readability | Limit it to the title area; measure contrast on its lightest part under any text |
| 6 | Manual pictures and e2e screenshots multiply | Keep the manual in `classic`; style screenshots only in the PR |
| 7 | Requirement 3.6 (user menu at the top right) may move the staff choice | Check its state before placing the control |

Ask the owner (through the coordinator) only if one of these comes up:
- adding Roboto is not acceptable (fallback: Inter in `contrast`);
- a style needs a structural change to look right (out of scope by decision 1.5).

---

## 9. Report to the owner when done

Short, in Ukrainian, business tone:

```
Стилі інтерфейсу — готово / частково.
PR: #… (етап 0), #… (етап 1), #… (етап 2), #… (етап 3) — злиті / чекають.
Як увімкнути: Налаштування → Параметри клубу → «Стиль інтерфейсу».
Працівник змінює свій стиль: … (де саме).
Перевірено: ruff, mypy, повний pytest, e2e — …; контраст — …; телефон 390 px — ….
Не зроблено / відомі обмеження: ….
```


---

## 10. Coordinator's decisions (16.12.2026)

Added to the programme as tasks S2.STY-spec, S2.STY0a–c, S2.STY1, S2.STY2a–c and S2.STY3 of
`STATE.md`. The order fits the stage-2 tasks that own the same files:

1. **S2.STY-spec** (UI/UX step, now): the final names of the semantic tokens of stage 0,
   the place of the staff choice (the user menu of S2.A or «Мої налаштування»), the
   swatches, the band of `business` on each page type. Short: section 5 already gives the
   values.
2. **Stage 0 is split by owner of the files:**
   - **S2.STY0a**: the semantic tokens and the components of `app.css` on them (steps
     0.1, 0.2). Done inside **S2.T1**, which owns `static/src/app.css`; one branch, no
     second owner of the file.
   - **S2.STY0b**: raw white / black classes and hex colours in the **module** templates
     (steps 0.3, 0.4), in groups of modules, right after S2.T1 and before S2.AP0, S2.F and
     S2.X start on those templates.
   - **S2.STY0c**: the same in the **core** templates (`core/layout.html`, home, login,
     setup, admin), after S2.A, S2.C and S2.D, which rewrite them; then the raw-colour
     check (step 0.6) becomes strict.
3. **S2.STY1** (mechanism, `classic` only) after S2.STY0c and S2.A; the club option sits on
   the «Параметри клубу» page as it is, and moves with it when S2.S rebuilds the settings.
4. **S2.STY2a–c** (`minimal`, `business`, `contrast`) after S2.STY1; they touch only
   `app.css` blocks and fonts, so they may run in parallel with S2.F and S2.X.
5. **S2.STY3** (docs, manual, screenshots) together with S2.E.
6. Roboto for `contrast`: accepted as the default (question Q12 of `STATE.md`); Inter is
   the fallback if the owner says no.
7. Section 9's report goes to the coordinator, who reports to the owner.
8. Contrast corrections from the owner's check of section 5 (16.12.2026), applied above:
   dark «Мінімал» fills its primary button behind white text with `#0066CC`, not
   `#0A84FF` (3.65:1 to 5.57:1; `#0A84FF` stays for text and links on the dark page);
   light «Контрастний» fills its success badge with `#197A5B`, not `#1F8F6C` (4.04:1 to
   5.28:1). S2.STY2a and S2.STY2c take these values, and the contrast test of section 7
   covers both pairs.
9. Values and fonts as built (S2.STY2, `static/src/styles.css`, checked by
   `tests/unit/test_style_contrast.py`):
   - **Fonts.** `contrast` uses Roboto, bundled as `static/fonts/roboto-latin.woff2`
     (43 KB) and `roboto-cyrillic.woff2` (24 KB): the variable font (weights 100–900) of
     the fontsource package `@fontsource-variable/roboto` 5.3.1, SIL Open Font License 1.1
     (`static/fonts/OFL-Roboto.txt`). It is declared as the family "Roboto Variable" with
     `font-display: swap`, so a browser downloads it only while `contrast` is in use.
     `minimal` uses the system font of Apple devices (`-apple-system`) and the bundled Inter
     elsewhere, the closest free match to SF Pro; `business` keeps Inter, the closest free
     match to the Stripe sans-serif. No other font is bundled.
   - **Departures from section 5**, each for contrast: dark «Діловий» links are `#A09AFF`
     (`#8F88FF` is 3.9:1 on the accent-soft badge); light «Діловий» accent-soft is
     `#F0EFFF` (link on it 4.74:1); «Контрастний» `accent-600` is `#128263` (white on it
     4.77:1). `tint` and `line-soft` stay translucent in every style, because templates use
     them for dividers too.
   - **QA round** (all for contrast, classic unchanged):
     - The sidebar has its own tokens: `chrome-icon`, `chrome-hover`, `chrome-line-soft`,
       `chrome-focus` and `chrome-active-icon`. In classic they equal `icon`, `tint`,
       `line-soft`, `focus` and the active accent. `.sidebar` takes `chrome-fg` as its text
       colour and maps the general tokens to these inside, so the dark «Контрастний»
       sidebar is readable. Its focus ring is `#45C29A`.
     - In «Контрастний», a status badge on a photo stands on white/90 (dark: near-black/90)
       with dark (light) text, instead of a solid fill.
     - Light `field-line` and `line-strong` and the light status dots are darker, so they
       reach 3:1 on the page and on cards.
     - Dark «Мінімал» and dark «Діловий» get their own `gradient-text` (`#409CFF`;
       `#A09AFF`→`#C9C5FF`).
     - The selected segment is darker in dark «Мінімал» (`#3A3A3C`, `fg-muted` `#AEAEB2`),
       and `fg-muted` is lighter in dark «Контрастний» (`#B0BFCC`), so muted text on it is
       at least 4.5:1.
