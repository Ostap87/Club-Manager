# S2.STY-spec: four interface styles, UI/UX specification

**Version 1, 16.12.2026.** Read-only sources: `design/ui-styles.md` (the brief, with §10 decision 8 binding), `static/src/app.css` (the only CSS file in `static/src`), `design/settings.md`, `design/ui-audit-2026-12.md`. `design/shell-and-home.md` is **not in this checkout**. What this spec says about «Мої налаштування» comes from `settings.md` (§2.7, §3 and §6.1: `/account/settings`, theme and hints, «Діє на: лише вас»). §3 below marks what S2.A must confirm.

How to read this spec:
- Each **FIX** is a value that fails WCAG in the brief, together with its replacement.
- A **derived** value is one the brief does not give. I set it here.
- Contrast ratios are computed with the WCAG 2.x formula from the hex values. Alpha colours are composited over the surface they sit on. The ratios are nominal: the automatic test in §7 re-measures them.

---

## 1. Semantic tokens (stage 0, S2.STY0a inside S2.T1)

**Naming rule.** Colours are `--color-*` in `@theme`, so Tailwind makes utilities from them (`bg-page`, `text-fg-muted`, `border-field-line`). Non-colour values (gradients, transforms, button fills that may be gradients) are plain custom properties that components read with `var()`.
- The existing `--color-accent-50…950`, `--color-surface-*` and `--color-ink-*` scales stay, for the roughly 1,630 template uses. Each style regenerates the accent scale in oklch from its anchor:
  - `minimal`: 600 = `#0066CC`;
  - `business`: 600 = `#5A52F0`;
  - `contrast`: 700 = `#1F7A5E`, 400 = `#45C29A`.
- The existing `--shadow-soft`, `--shadow-lift`, `--shadow-glow`, `--radius-card` and `--font-sans` keep their names.

**Classic values.** The "today" values reproduce the current look. Stage 0 accepts a screenshot difference of at most 2/255 per channel. That tolerance is what lets nearby alphas share one token (for example the sidebar 85 % and the phone header 75 % both become `--color-chrome`). Where S2.T1 changes a value to fix an audit finding, the table gives "→ T1".

### 1.1 The token table (classic)

| Token | Meaning | Classic light | Classic dark | Used by (app.css) |
|---|---|---|---|---|
| `--color-page` | page background | `#f5f5f7` | `#0c0c12` | `body.app-bg`, `theme-color` |
| `--page-decoration` | background image of the page | three radial spots (10/9/6 %) | spots 20/14/10 % | `body.app-bg` |
| `--color-card` | card | `rgb(255 255 255/.8)` | surface-900 @70 % | `.card`, `.alert` (70 %) |
| `--color-card-muted` | empty / drop areas | white @45 % | white @3 % | `.empty-state`, `.dropzone` |
| `--color-raised` | dialogs, menus | white @95 % | surface-900 @95 % | `.modal`, `.dialog`, `.tour-pop`, menus |
| `--color-float` | floating notices | white @90 % | surface-850 @90 % | `.toast`, `.install-card` |
| `--color-glass` | frosted panel | white @72 % | surface-900 @65 % | `.glass` |
| `--color-chrome` | sidebar, phone top bar, S2.A top bar | white @85 % | surface-900 @75 % | `.sidebar`, `layout.html` header |
| `--color-chrome-line` | edge of the chrome | white @70 % | white @8 % | same |
| `--color-chrome-fg` / `-fg-muted` | chrome text: club name / menu entries | ink-900 / ink-600 | ink-100 / ink-400 | `.nav-group-active`, `.nav-link` |
| `--chrome-active-bg` | active menu entry | accent-500@12 → fuchsia-500@8 | accent-400@20 → fuchsia-400@10 | `.nav-link-active` |
| `--color-chrome-active-fg` | its text | accent-700 | accent-200 | `.nav-link-active` |
| `--color-bar` | sticky bars | white @95 % | surface-900 @95 % | `.bottom-nav` (92 %), `.save-bar`, `.table-sticky th` |
| `--color-field` | control fill | white @90 % | white @5 % | `.input`, `.btn-secondary`, `.pill`, `.quick-search-btn` |
| `--color-field-disabled` | disabled field | surface-100 | white @3 % | `.input:disabled` |
| `--color-tint` | neutral translucent fill (tracks, neutral badges, hover) | black @5 % | white @8 % | `.segmented`, `.tabs`, `.badge`, `.badge-muted`, hovers of `.btn-ghost`, `.btn-icon`, `.nav-link`, `.manual code` |
| `--color-selected` | selected thumb | white | white @12 % | `.segmented-item:has(:checked)`, `.segmented-active`, `.tab-active` |
| `--color-overlay` | layer under dialogs | black @30 % | black @30 % | `.modal-backdrop`, `.dialog::backdrop` |
| `--color-fg` | main text | ink-900 | ink-100 | `body`, `.input`, `.btn-secondary`, `.card-title`, `.kv dd`, `.dialog`, `.manual` |
| `--color-fg-soft` | secondary text (labels, neutral badge) | ink-700 | ink-300 | `.label`, `.btn-ghost`, `.badge`, `.manual-toc summary` |
| `--color-fg-muted` | hints, breadcrumbs, table heads | ink-500 → T1 ink-600 (A4) | ink-400 (A5) | `.field-hint`, `.breadcrumb`, `.section-title`, `.stat-label`, `.table th`, `.kv dt`, `.empty-state`, `.bottom-nav-item`, `.subtab`, figcaption |
| `--color-fg-on-tint` | text on `--color-tint` (inactive tab, segmented item, muted badge) | ink-500 → T1 ink-600 | ink-400 | `.tab`, `.segmented-item`, `.badge-muted` |
| `--color-fg-faint` | placeholder | ink-400 → T1 ink-500 (A3) | ink-400 | `.input::placeholder` |
| `--color-icon` | icons that are the only content of a control | ink-400 → T1 ink-500 (FIX C2) | ink-500 → ink-400 | `.btn-icon`, `.copy-btn`, `.pw-reveal-btn`, `.toast-close`, `.input-icon svg`, chevrons |
| `--color-line` | dividers | surface-200 | white @8 % | `.table th/td`, `.manual-table` |
| `--color-line-soft` | hairlines | black @8 % | white @10 % | `.subtabs`, `.nav-children`, `.bottom-nav`, `.save-bar`, `.pick-summary`, `.manual hr` |
| `--color-card-line` | card edge | white @80 % | white @8 % | `.card`, `.glass`, `.modal`, `.dialog`, `.toast`, `.install-card` |
| `--color-field-line` | control edge (needs 3:1) | surface-200 → T1 `#8b8b95` (FIX C1) | white @10 % → T1 white @36 % | `.input`, `.btn-secondary`, `.pill`, `.checkbox`, `.switch-track` (off), `.quick-search-btn`, `.dropzone` |
| `--color-accent` | functional fill | accent-600 | accent-500 | `.pill:checked`, `.switch-track` (on), `.checkbox`, `.skip-link`, `.subtab-active` border |
| `--color-on-accent` | text on that fill | `#fff` | `#fff` | same |
| `--color-link` | accent text | accent-700 | accent-300 | `.manual a`, `.badge-accent`, `.matrix-group th`, `.manual-note-label`, `.bottom-nav-active`, `.tab-active svg` |
| `--color-accent-soft` | tinted accent background | accent-50 | accent-500 @15 % | `.badge-accent`, `.alert-info`, `.pill-active`, `.quick-item:hover`, `.manual-note`, row hover |
| `--color-focus` | focus ring (2 px, offset 2) | accent-500 | accent-500 | `:focus-visible`, `.input:focus-visible` (A13), `.tour-ring`, pill and segmented rings |
| `--gradient-brand` | brand gradient | 120°, `#3b82f6`, `#7c3aed` 48 %, `#ec4899` → T1 `#2563eb`, `#7c3aed`, `#db2777` (A1) | same | `bg-brand`, `.nav-count`, `.nav-link-active::before` |
| `--gradient-text` | gradient text | 120°, `#2563eb`, `#7c3aed`, `#db2777` | same | `text-gradient` |
| `--btn-primary-bg` / `--color-on-primary` / `--btn-primary-shadow` | primary button | `var(--gradient-brand)` / `#fff` / `var(--shadow-glow)` | same | `.btn-primary` |
| `--btn-danger-bg` / `--color-on-danger` / `--btn-danger-line` | danger button | rose-500 → red-600 → T1 rose-600 → red-700 (A7) / `#fff` / transparent | same | `.btn-danger` |
| `--color-{success,warning,danger,info}-fg` | status text | emerald-700, amber-800, rose-700 (A8), sky-700 | emerald-300, amber-300, rose-300, sky-300 | `.field-error`, `.pw-rule-ok`, `.copy-btn-done`, `.diff-*`, alerts |
| `--color-{s}-soft` | status background | emerald-50, amber-50, rose-50, sky-50 | hue-500 @15 % | `.badge-*`, `.alert-*`, `.change-*`, `.audit-*`, `.level-select.*` |
| `--color-{s}-dot` | status dot or fill | hue-500 | hue-500 | `.toast-*::before`, `.level-dot.*` |
| `--color-{s}-badge` / `--color-{s}-on-badge` | badge fill / its text | defaults: `var(--…-soft)` / `var(--…-fg)` | same | `.badge-success`, `-warning`, `-danger` |
| `--radius-card` | card | 1.25rem | same | `.card`, `.empty-state`, `.dropzone`, `.save-bar` |
| `--radius-dialog` | dialog, sidebar | 1.5rem | same | `.modal`, `.dialog`, `.sidebar` (lg) |
| `--radius-control` | inputs, tabs, nav entries | .75rem | same | `.input`, `.tab`, `.segmented`, `.nav-link`, `.quick-search-btn` |
| `--radius-button` / `--radius-button-sm` | buttons | .75rem / .5rem | same | `.btn`, `.btn-icon` / `.btn-sm` |
| `--radius-badge` / `--radius-icon` | badges / summary-tile icon | 9999px / 1rem | same | `.badge`, `.pill` / `.stat-icon` |
| `--shadow-soft`, `--shadow-lift`, `--shadow-glow` | existing shadows | unchanged | unchanged | `.card`, `.card-hover`, `.toast`, `.btn-primary` |
| `--shadow-dialog` | dialog shadow | `0 25px 50px -12px rgb(0 0 0/.25)` | same | `.modal`, `.dialog`, `.tour-pop` |
| `--backdrop-card` / `--backdrop-bar` | blur | `blur(24px) saturate(1.5)` / `blur(40px) saturate(1.5)` | same | cards, `.glass` / `.sidebar`, bars |
| `--font-sans` / `--font-features` | font / its features | Inter stack / `"cv11","ss01"` | same | `html` |
| `--control-h` / `-h-sm` / `-h-field` / `-h-touch` | control heights (from audit §1, set by T1) | 2.25 / 2 / 2.5 / 2.75rem | same | `.btn`, `.btn-sm`, `.input`, the `pointer: coarse` block |
| `--btn-transform` / `--btn-tracking` / `--btn-weight` | button text | none / normal / 500 | same | `.btn` |
| `--card-title-size` / `-weight` / `-transform` / `-tracking` | card titles | .875rem / 600 / none / normal | same | `.card-title` |
| `--page-title-size` / `-leading` / `-weight` | page h1 | 1.75rem / 1.25 / 600 | same | `layout.html` h1 (the h1 gets a class, `.page-title`) |
| `--band-image` / `--band-opacity` | the `business` band | none / 0 | same | `[data-band]::before` (§5) |

Two kinds of colour are **not tokens**: data colours (`.chip-*`, `.dot-*`, `.belt-*`, `.medal-*`) and the roughly 206 raw status classes in templates. Brief step 0.5 keeps them as they are in every style.

### 1.2 Rules for the developer

- **R1. No `dark:` for tokenised properties.** Components lose their `dark:` variants for properties that are now tokens. The dark value lives in the token block.
- **R2. Text on `--color-tint` uses `--color-fg-on-tint`, never `--color-fg-muted`.** This closes A4 in every style.
- **R3. Block layout and selectors.** Style blocks go in `@layer base`, after the `@theme` layer, so they win over `:root`. Every block declares the **full** set of semantic tokens. A token that references another (`var(--color-accent-600)`) resolves where it is declared, and the swatches of §4 re-scope it. The selectors are:
  - `:root, [data-style="classic"]` for classic light;
  - `[data-style="X"]` for the light values of style X;
  - `[data-style="X"].dark, .dark [data-style="X"]` for the dark values;
  - classic dark is `[data-style="classic"].dark, :root:not([data-style]).dark, .dark [data-style="classic"]`.
- **R4. Check the build first.** Before any of the above, confirm that the built `static/css/app.css` emits `var(--color-page)` and does not inline the values (brief risk 1).

**Classic contrast, for the record.** These come from the audit; S2.T1 owns the fixes.
- Text: ink-900 on card ≈17.7; ink-700 ≈10.4; ink-600 ≈7.7 (page ≈7.0); ink-500 on white 4.83.
- Muted text on the page: ink-500 4.43 ✗ (A4) → ink-600 ✓. Dark ink-500 3.81 ✗ (A5) → ink-400 7.0 ✓.
- Placeholder ink-400 2.62 ✗ (A3) → ink-500 4.83 ✓.
- Primary gradient 3.5–3.7 ✗ (A1) → 5.2 / 5.7 / 4.6 ✓. Danger 3.75 ✗ (A7) → rose-600 / red-700 ✓.
- Link accent-700 on white 8.1; accent-600 6.47; dark accent-300 on the dark card 9.1. Focus accent-500: 4.58 on white, 4.0 on the dark card.
- Badge-success emerald-700 on emerald-50: 5.09.
- **FIX C1 (to T1).** The audit proposes surface-400 for control edges, but surface-400 (`#9f9fa9`) on white is only **2.62 ✗**. Use `#8b8b95`: 3.37 on white, 3.10 on the page. In dark, white @36 % gives 3.40 on the dark card.
- **FIX C2 (to T1).** Icons that are a control's only content need 3:1. ink-400 gives 2.62 ✗; use ink-500 (4.83).

---

## 2. The three new styles: values and contrast

Notation: L = light, D = dark. "= brief" means the value is from brief §5; "derived" means this spec sets it. Ratios use 0.5 rounding.

### 2.1 `minimal` «Мінімал»

| Token | L | D |
|---|---|---|
| page / decoration | `#F2F2F7` / none | `#000000` / none |
| card / card-muted | `#FFFFFF` / white @60 % | `#1C1C1E` / `rgb(28 28 30/.6)` |
| raised / float | `#FFFFFF` | `#2C2C2E` |
| glass, chrome, bar | `rgb(249 249 249/.94)` (brief) | `rgb(22 22 24/.9)` (brief) |
| chrome-fg / -muted / active-bg / active-fg | `#000` / `#3A3A3C` / `rgb(0 102 204/.10)` / `#0066CC` | `#FFF` / `#E5E5EA` / `rgb(10 132 255/.18)` / `#5CA9FF` (4.5 on the active entry of the raised user menu) |
| chrome-line, card-line, line | `#C6C6C8` (hairline) | `#38383A` |
| line-soft | `#E5E5EA` | `#2C2C2E` |
| field / field-disabled | `#FFFFFF` / `#F2F2F7` | `#2C2C2E` (derived) / `rgb(118 118 128/.12)` |
| field-line | `#8E8E93` (derived) | `#7C7C80` (derived) |
| tint / selected | `rgb(118 118 128/.12)` / `#FFFFFF` | `rgb(118 118 128/.24)` / `#636366` |
| overlay | `rgb(0 0 0/.4)` | `rgb(0 0 0/.6)` |
| fg / fg-soft | `#000000` / `#3A3A3C` (derived) | `#FFFFFF` / `#E5E5EA` (derived) |
| fg-muted, fg-faint | `#6C6C70` | **`#98989D`** (FIX M2) |
| fg-on-tint / icon | `#636366` / `#7C7C80` (derived) | `#AEAEB2` / `#8E8E93` |
| accent / on-accent | `#0066CC` / `#FFF` | `#0066CC` / `#FFF` |
| link | `#0066CC` | **`#409CFF`** (FIX M3) |
| accent-soft / focus | `rgb(0 102 204/.10)` / `#007AFF` | `rgb(10 132 255/.18)` / `#0A84FF` |
| gradient-brand, gradient-text, btn-primary-bg | solid `#0066CC` | solid `#0066CC` (decision 8) |
| btn-primary-shadow | none | none |
| btn-danger-bg / on-danger | `#D70015` / `#FFF` | `#D70015` / `#FFF` |
| success fg / soft / dot | **`#1F7A34`** (FIX M1) / `rgb(52 199 89/.15)` / `#34C759` | `#30D158` / `rgb(48 209 88/.15)` / `#30D158` |
| warning fg / soft / dot | `#C93400` / `rgb(255 149 0/.15)` / `#FF9500` | `#FF9F0A` / `rgb(255 159 10/.15)` / `#FF9F0A` |
| danger fg / soft / dot | `#D70015` / `rgb(255 59 48/.12)` / `#FF3B30` | **`#FF6961`** (FIX M4) / `rgb(255 69 58/.18)` / `#FF453A` |
| info fg / soft / dot | `#0066CC` / `rgb(0 122 255/.12)` / `#007AFF` | `#409CFF` / `rgb(10 132 255/.18)` / `#0A84FF` |
| radius: card, dialog, control, button(-sm), badge, icon | 1.25rem, 1.25rem, .625rem, 9999px, 9999px, .5rem | same |
| shadow: soft / lift / glow / dialog | `0 1px 2px rgb(0 0 0/.04)` / `0 2px 8px rgb(0 0 0/.06)` / none / `0 10px 30px rgb(0 0 0/.12)` | none / none / none / `0 10px 30px rgb(0 0 0/.5)` |
| backdrop card / bar | none / `blur(20px) saturate(1.8)` | same |
| font | the stack of brief §5.2 exactly (platform system font first, bundled Inter next; nothing new bundled) | same |
| page title | 2.125rem / 2.5625rem / 700 | same |

Contrast, light:
- On white: fg 21; fg-soft 11.4; fg-muted 5.23 (page 4.68); fg-on-tint over the tint-on-page layer 4.69.
- Link and accent `#0066CC`: 5.56 on white, 4.99 on the page. White on the primary button 5.56.
- Status text on white / page: success `#1F7A34` 5.40 / 4.83; warning 5.28 / 4.74; danger 5.38 / 4.83.
- Badges on their soft tint: success 4.79, warning 4.68, danger 4.58, info 4.76.
- Non-text: field-line 3.25; icon 4.15 (page 3.72); focus `#007AFF` 4.02 on white, 3.60 on the page.
- Bars: tab-bar active item 5.28, inactive 4.96.

Contrast, dark:
- fg on card 17.0, on raised 13.9.
- Muted text: `#98989D` gives 5.90 on card and 4.83 on raised.
- fg-on-tint 5.86. Placeholder on the `#2C2C2E` field 4.83.
- Link `#409CFF`: 6.0 on card, 4.92 on raised.
- Status: success 8.4 (raised 6.9); warning 8.3; danger `#FF6961` 4.94 on raised.
- Primary `#0066CC`: white text 5.56; button edge against the card 3.06.
- Non-text: field-line 4.10 (raised 3.36); focus `#0A84FF` 4.67 on card, 3.83 on raised.

FIXes:
- **M1.** Brief light success text `#248A3D` = **4.40 ✗** on white (3.94 on the page). → `#1F7A34`. `#34C759` stays for dots.
- **M2.** Brief dark secondary `#8E8E93` = **4.29 ✗** on raised `#2C2C2E`. → `#98989D`. `#8E8E93` stays for icons.
- **M3.** Brief dark link `#0A84FF` = **3.83 ✗** on raised (it passes on the card, 4.67). → `#409CFF` for text. `#0A84FF` stays for focus and fills.
- **M4.** Dark danger `#FF453A` = **4.09 ✗** on raised as text, and white on it is only 3.41. → text `#FF6961`; `#FF453A` for dots only; the danger button is `#D70015` in both modes.

Status dots (`#34C759` is 2.22 on white) never carry meaning alone; the audit §4.3 rule stays. Disabled controls are exempt from contrast and keep opacity .5.

**Out of scope (structural, decision 1.5):** inset grouped rows with chevrons, segmented controls in place of pills. Only `.stat-icon` takes `--radius-icon` .5rem.

### 2.2 `business` «Діловий»

| Token | L | D |
|---|---|---|
| page / decoration | `#F6F9FC` / none | `#0A1929` / none |
| band | §5 | §5, `--band-opacity: .7` |
| card, raised, float | `#FFFFFF` | `#112B45` (raised = card, derived) |
| card-muted | white @60 % | `rgb(17 43 69/.6)` |
| glass / chrome / bar | white @90 % / `#FFFFFF` / white @95 % | `rgb(17 43 69/.9)` / `#112B45` / `rgb(10 25 41/.95)` |
| chrome-fg / -muted / active-bg / active-fg | `#0A2540` / `#425466` / `rgb(90 82 240/.10)` / `#3B3687` | `#F6F9FC` / `#A3B3C7` / `rgb(143 136 255/.16)` / `#C9C5FF` |
| line, card-line, chrome-line | `#E3E8EE` | `#1E3A5F` |
| line-soft | `#EBEEF1` | `#163250` |
| field / field-disabled | `#FFFFFF` / `#F6F9FC` | `#0A1929` / white @4 % |
| field-line | `#8792A2` (derived) | `#6A819C` (derived) |
| tint / selected / overlay | `#EBEEF1` / `#FFF` / `rgb(10 37 64/.4)` | white @8 % / `#1E3A5F` / `rgb(0 0 0/.6)` |
| fg / fg-soft | `#0A2540` / `#425466` | `#F6F9FC` / `#D5DBE3` (derived) |
| fg-muted, fg-faint | **`#5E6E85`** (FIX B2) | `#A3B3C7` / `#7F93AB` |
| fg-on-tint / icon | `#425466` / `#6B7C93` | `#A3B3C7` / `#7F93AB` |
| accent / on-accent | `#5A52F0` / `#FFF` | `#5A52F0` / `#FFF` |
| link, focus | `#5A52F0` | `#8F88FF` |
| accent-soft | `#E8E6FF` | `rgb(90 82 240/.25)` |
| gradient-brand / gradient-text | solid `#5A52F0` / `#4B44D6 → #5A52F0` | same |
| btn-primary-bg / shadow | `#5A52F0` / flat card shadow | `#5A52F0` / `0 1px 3px rgb(0 0 0/.4)` |
| btn-danger-bg | `#B42318` (derived) | same |
| success fg = on-badge / soft = badge | `#05690D` / `#D7F7C2` | `#A6E9B0` / `rgb(5 105 13/.35)` |
| info | `#0055BC` / `#CFF5F6` | `#9FD8FF` / `rgb(0 85 188/.35)` |
| warning (derived) | `#9A3B00` / `#FFF1C2` | `#FFD88A` / `rgb(154 59 0/.35)` |
| danger (derived) | `#B42318` / `#FEE4E2` | `#FF8A80` / `rgb(180 35 24/.35)` |
| neutral badge (`.badge`: tint + fg-soft) | `#425466` on `#EBEEF1` | `#D5DBE3` on white @8 % |
| accent badge (`.badge-accent`) | `#3B3687` on `#E8E6FF` | `#C9C5FF` on `rgb(90 82 240/.25)` |
| dots | `#2FB344`, `#F5A623`, `#E5484D`, `#0073E6` | same |
| radius: card, dialog, control, button(-sm), badge, icon | .75rem, .75rem, .375rem, 9999px, .375rem, .5rem | same |
| shadow soft (flat) / lift (raised) / dialog | = brief / = brief / = lift | = brief / = brief / = lift |
| backdrop card / bar | none / `blur(12px)` | same |
| font / features | Inter / `"cv11","ss01","tnum"` | same |
| page title | as classic | same |

Contrast, light:
- On white / page: fg 15.5 / 14.7; fg-soft 7.80 / 7.38; fg-muted `#5E6E85` 5.19 / 4.91; fg-on-tint 6.70.
- Accent `#5A52F0`: 5.38 on white, 5.09 on the page; white on it 5.38.
- Badges: success 5.92, info 5.97, neutral 6.70 (brief `#3C4257` 8.55), accent 8.33, warning 6.21, danger 5.45.
- Status text on the page ≥ 6.2. Non-text: field-line 3.15; icon 4.26 (page 4.03).

Contrast, dark:
- On card: fg 13.6; fg-muted 6.75; placeholder 4.58 on card, 5.63 on the field.
- Link `#8F88FF` 4.90; fg-on-tint 5.31; field-line 3.59.
- Badges 7.1–9.1; danger text 6.3.

Notes and FIXes:
- The primary fill against the dark card is 2.68. The text label identifies the button, so 1.4.11 does not apply.
- **B2.** Brief muted `#6B7C93` = **4.26 ✗** on white (4.03 on the page) when used for text such as inactive tabs. → text uses `#5E6E85`. `#6B7C93` stays for icons (3:1 ✓).
- **B1** (the band) is in §5.

### 2.3 `contrast` «Контрастний»

| Token | L | D |
|---|---|---|
| page / decoration | `#EEF1F4` / none | `#17212B` / none |
| card, raised, float, glass | `#FFFFFF` | `#1F2C38` |
| card-muted | white @60 % | `rgb(31 44 56/.6)` |
| chrome (sidebar, top bar, **phone bottom bar**) | `#2C3E50` | `#0F1720` |
| chrome-fg / -muted | `#FFFFFF` / `#B8C6D4` | same |
| chrome active-bg / active-fg | `rgb(69 194 154/.16)` / `#FFF`, with a teal `#45C29A` left mark | same |
| chrome-line | white @10 % | white @8 % |
| bar (save bar, sticky header) | `#FFFFFF`, line `#DDE3E9` | `#1F2C38` |
| line, card-line | `#E4E9EE` | `#2D3D4D` |
| line-soft | `#EEF1F4` | `#2D3D4D` |
| field / disabled | `#FFF` / `#EEF1F4` | `#17212B` / white @4 % |
| field-line | `#8394A6` (derived) | `#6B7F94` (derived) |
| tint / selected / overlay | `#E4E9EE` / `#FFF` / `rgb(23 33 43/.5)` | `#2D3D4D` / `#3A4D60` / `rgb(0 0 0/.6)` |
| fg, fg-soft | `#2C3E50` | `#E8EEF3` |
| fg-muted, fg-faint | `#5D6D7E` | `#9FB0C0` |
| fg-on-tint / icon | `#4A5B6C` / `#7A8A9A` (derived) | `#9FB0C0` / `#7F93A6` |
| accent (functional fills) / on-accent | `#1F7A5E` / `#FFF` | `#45C29A` / `#0F1720` |
| link, focus | `#1F7A5E` | `#45C29A` |
| accent-soft | `#E3F4EE` | `rgb(69 194 154/.16)` |
| decorative fills (bars, rings) | `accent-400` = `#45C29A`, never behind text | same |
| gradient-brand / gradient-text | solid `#B23F2B` / solid `#2C3E50` | `#C0442F` / `#E8EEF3` |
| btn-primary-bg / on-primary / shadow | `#B23F2B` / `#FFF` / `0 1px 2px rgb(44 62 80/.2)` | `#C0442F` / `#FFF` / none |
| btn-danger (outline, derived) | bg `#FFF`, text and line `#A8201A` | bg transparent, text and line `#FF8A80` |
| success fg / badge / on-badge / soft / dot | `#197A5B` / `#197A5B` / `#FFF` / `#E3F4EE` / `#45C29A` | `#45C29A` / `#197A5B` / `#FFF` / `rgb(69 194 154/.16)` / `#45C29A` |
| warning | `#7A4F00` / `#F7D27C` / `#5A3B00` / `#FDF3DA` / `#F0B429` | `#F7D27C` / `#F7D27C` / `#5A3B00` / … |
| danger | `#B42318` / `#A8201A` / `#FFF` / `#FDECEA` / `#D64545` | `#FF8A80` / `#A8201A` / `#FFF` / … |
| info | `#2D6A8F` / `#2D6A8F` / `#FFF` / `#E6F0F7` / `#3A8BC2` | `#7FB8E0` / `#2D6A8F` / `#FFF` / … |
| neutral badge | `#2C3E50` on `#E4E9EE` | `#E8EEF3` on `#2D3D4D` |
| radius: card, dialog, control, button(-sm), badge, icon | .375rem, .5rem, .25rem, .25rem, .25rem, .25rem | same |
| shadow soft / lift / dialog | = brief / `0 4px 12px rgb(44 62 80/.16)` / `0 12px 32px rgb(44 62 80/.24)` | `0 1px 3px rgb(0 0 0/.4)` / same / `0 12px 32px rgb(0 0 0/.5)` |
| backdrop | none | none |
| font / features | `"Roboto", "Inter", system-ui, sans-serif` (self-hosted, latin and cyrillic) / normal | same |
| button transform / tracking / weight | uppercase / .1em (`.btn-sm` .05em) / 500 | same |
| card title | .8125rem / 700 / uppercase / .08em, icon in `--color-link` | same |

Contrast, light:
- On white / page: fg 11.0 / 9.69; fg-muted 5.31 / 4.68; fg-on-tint 5.72.
- Chrome: white on `#2C3E50` 11.0; `#B8C6D4` 6.31; teal mark 4.94; active entry 8.3.
- Teal link 5.24 (page 4.63). Primary `#B23F2B` with white 5.77.
- Badges: success 5.28 (decision 8), warning 7.02, neutral 8.99, danger 7.33, info 5.88.
- Alerts (fg on soft): 4.64 / 6.45 / 5.75 / 5.09. Danger outline 7.33.
- Non-text: field-line 3.11; icon 3.54 (page 3.12).

Contrast, dark:
- On card: fg 12.2; fg-muted 6.40; link 6.39; primary `#C0442F` with white 5.11.
- Chrome: white 18.1, muted 10.4. Neutral badge 9.52; field-line 3.45; placeholder 7.33 on the field.

Notes:
- **Teal `#45C29A` behind white is 2.22 ✗.** It never sits behind text, and it is not the light-mode switch or checkbox fill (those use `#1F7A5E`). In dark it is the fill, with `#0F1720` text: 8.1 ✓.
- **Danger is an outline button in this style.** Primary is already brick-red, so a red-filled danger button would look the same as primary.

---

## 3. Where the choices live

**Staff, personal choice.** The «Мої налаштування» page (`/account/settings`, built by S2.A), card «Вигляд», next to the light / dark theme control. The style does **not** go into the user menu: the menu stays compact (S2.A), and the page is reachable on a phone through the menu entry «Мої налаштування».

| Element | Value |
|---|---|
| Group | `fieldset`, legend «Стиль інтерфейсу» |
| Options (radio cards, §4) | «Як у клубі (Діловий)» (the club's style name is filled in), «Класичний», «Мінімал», «Діловий», «Контрастний» |
| Hint | «Змінює вигляд програми лише для вас, на всіх пристроях, з яких ви входите. Світлу чи темну тему обирають окремо.» |
| «Діє на» line | «Діє на: лише вас.» (`admin.affects.self`) |
| Button | «Зберегти» |
| Message after saving | «Стиль інтерфейсу збережено.» |

How saving works:
- `POST /account/settings/style` with field `style` ∈ {`club`, the four keys}, CSRF as on every form.
- `club` removes the preference: `set_pref("ui.style", None)`.
- The answer is a 303 redirect to `/account/settings#style`. If the request came through HTMX, the answer adds `HX-Refresh: true` so the whole page reloads in the new style.
- An unknown value answers 422 with «Оберіть значення зі списку.»

**Athletes and parents** never see the group. A POST from them answers **404**, the project's convention for hidden things.

**The club option.** On «Загальні налаштування» (`/admin/options`, owned by S2.SE; whichever task merges second rebases and keeps the other's option). A group card «Вигляд» directly after the logo card.
- Option `core.ui_style`, `kind=CHOICE`, rendered as the same radio cards with four entries. Default `classic` («типово» badge / «Скинути» as on every row).
- Hint: «Кольори, шрифт і форма кнопок у всій програмі, зокрема в кабінетах спортсменів і батьків.»
- `affects=("all",)`. The «Діє на» line gets the note: «Працівник, який обрав свій стиль у «Мої налаштування», бачить свій.»
- Saving is audited through `ClubOptions`. This option is the one exception to "the answer replaces the row": the answer sends `HX-Refresh: true` (or a 303 without HTMX), and the page reloads at `#core-ui_style` with «Стиль клубу збережено.»

**Resolution order:**
- Cabinet users (`Role.ATHLETE`): always the club style.
- Staff: personal preference (if it is a known key) → club option (if it is a known key) → `classic`.
- Signed-out pages: the club option when the installation has one club or the club is known, otherwise `classic`.
- `/setup` and `offline.html`: `classic`.
- An unknown value never raises an error.

*S2.A must confirm* that «Мої налаштування» has a card for the theme. If it does not, this spec's card «Вигляд» holds both controls.

---

## 4. Swatches (the chooser)

**What one option shows.** Each option is a `label` card with three parts:
- a visually hidden `input type=radio` (`sr-only peer`);
- a swatch of 64×44 px, with a fixed 8 px radius on the frame and `aria-hidden="true"`;
- the name (`text-sm font-medium`) and a one-line description (`text-xs`, `--color-fg-muted`).

**How the swatch is drawn.** The swatch element carries `data-style="<key>"`, so the real style tokens apply inside it (R3). It follows the page's current light or dark mode. It contains:
- a frame filled with `--color-page` and `--page-decoration`;
- a mini card (40×24, `--color-card`, `--color-card-line`, `--shadow-soft`, radius `calc(var(--radius-card)*.4)`);
- inside the card, two bars: 60 % wide in `--color-fg` and 40 % in `--color-fg-muted`;
- a mini primary button (16×6, `--btn-primary-bg`, `--radius-button`).

Per-style extras:
- `business`: a skewed strip of `--band-image` across the top third of the frame.
- `contrast`: a `--color-chrome` strip, 10 px on the left and 6 px along the top.
- «Як у клубі»: the swatch of the club's current style.

**Layout.** One column at 390 px (rows at least 56 px high, the swatch on the left). Two columns from `sm`, three from `lg`. The whole card is the target (≥44 px).

**Selected state:**
- 2 px `--color-accent` border;
- a check icon in the corner (`aria-hidden`), so the selection does not rely on colour alone;
- the name in `font-semibold`.

**Keyboard:**
- Tab enters the group on the checked radio. Arrow keys move and select (native radio behaviour). Space selects. Tab goes on to «Зберегти».
- Arrow keys do **not** save. Saving is explicit, so moving through the options never reloads the page.
- The focus ring is drawn on the card through `:has(:focus-visible)`: 2 px `--color-focus`, offset 2.

**Screen reader:**
- `fieldset` / `legend` gives the group name.
- Each radio has `aria-describedby` pointing to its description. The fieldset has `aria-describedby` pointing to the hint and the «Діє на» line.
- The checked state is announced natively. Swatches are never read.
- After the reload, the flash toast is announced (existing live region) and focus goes to the checked radio (`static/js/app.js` reads `#style` / `#core-ui_style`).

**Without JavaScript** everything works: plain radio buttons and a plain POST.

---

## 5. The `business` band per page type

| Page type | Band | Why |
|---|---|---|
| Home (`/`) | **yes** | standard header (greeting + date) |
| Lists (athletes, groups, membership, …) | **yes** | standard header; filters start below the band |
| Forms and detail pages with the standard header | **yes** | the same rule |
| Athlete profile | **no** (`{% set band = false %}`) | photo, gradient name and status badges in the header |
| Settings (the pages with the admin tabs, `core/admin/_tabs.html`) | **no** (one opt-out in `layout.html`: no `data-band` while `admin_tab_groups` is set) | breadcrumb, page select, lead and «Діє на» are dense small text, with form controls at the top |
| «Мої налаштування» (`account_settings.html`, `password.html`, `account_2fa.html`) | **no** (`{% set band = false %}`) | tabs and form controls at the top, like the settings pages |
| Sign-in shell (login, reset, invitation, 2FA) | **yes, decorative** | the opaque card overlaps the band; any text outside the card follows the text rule |
| Cabinet (`portal/cabinet.html`) | **yes** if it uses the standard header; otherwise no | same rule |
| Dialogs, print, `/setup`, `offline.html` | **no** | — |

**Hook.**
- `layout.html` puts `data-band` on the wrapper of `block header`, unless the page set `band = false` or is a settings page. A page that overrides `block header` gets no band unless it adds `data-band` itself.
- The band is `[data-style="business"] [data-band]::before`, behind the content (`z-index:-1`). It runs from the top of `main` down to 1 rem below the header at the left edge (0.5 rem clear of the content). `[data-band]` has `z-index: 1`, so a pop-over of the header lies over the cards. `clip-path` gives its lower edge a 9° slope (higher on the right).
- Nothing outside the header lies over it.

**Text rule (FIX B1).** With the brief's gradient, white text is 6.78 on `#4B44D6` and 5.20 on `#5C54F5`, but **3.75** on `#A960EE`, **2.74 ✗** on `#FF6A88` and **1.51 ✗** on `#FFCB57`. A 390 px phone title would cross all five stops. The fix:
1. **Fixed-length stops.** `--band-image: linear-gradient(115deg, #4B44D6 0, #5C54F5 32rem, #A960EE 50rem, #FF6A88 60rem, #FFCB57 76rem)`. A phone shows only indigo to violet; white keeps ≥ 4.5 up to 40rem (4.55 there; the violet stop moved from 44rem, where 40rem gave 4.23). A 1280 px screen shows the warm colours on the right, as in the mock-up.
2. **Text width.** In `business` the header text column is `max-width: 34rem`. h1, breadcrumb and subtitle are white (`--color-on-band: #FFF`): the header text column sets `--color-fg`, `-soft`, `-muted`, `-faint`, `--color-link` and `--color-icon` to it, and header blocks use those tokens, not raw `text-ink-*` / `text-accent-*`. Badges and chips there stand on a `--color-field` plate and keep the page's colours.
3. **Controls on the band get a plate.** Ghost and icon buttons get `--color-field` with `--color-fg-soft` and `--color-field-line`; filled buttons keep their own fill.
4. **Dark mode.** `--band-opacity: .7` over `#0A1929`: violet 6.05, pink 4.78, yellow 2.82. Rules 1–3 still hold.

---

## 6. Attribute and first paint (no inline script)

- `base.html`, and through it `auth_shell.html`, renders `<html … data-style="{{ ui_style }}">` on the server. One context helper resolves it (§3) and is cached like the other club options. The first paint is correct with JavaScript off.
- Dark mode stays as it is: `theme-init.js` (an external file, allowed by `script-src 'self'`) adds `.dark` before paint, and the blocks key on both `data-style` and `.dark`.
- `<meta name="theme-color">` gets `data-light` and `data-dark` from a server table, so `theme-init.js` stays unchanged:
  - classic `#f5f5f7` / `#0c0c12`;
  - minimal `#F2F2F7` / `#000000`;
  - business `#F6F9FC` / `#0A1929`;
  - contrast `#2C3E50` / `#0F1720`.
- The PWA manifest keeps classic.
- Only when the style is `contrast`, the server adds `<link rel="preload" as="font" type="font/woff2" crossorigin>` for the two Roboto files (same origin, so CSP allows it). `font-display: swap` stays.
- No `style=""` attributes. Swatches use `data-style` scoping, not inline colours.
- HTMX swaps never change the attribute. A style changes only on a full load: after saving, or the next navigation after an administrator changes the club style. That is acceptable.

---

## 7. Acceptance criteria

**S2.STY0a (inside S2.T1)**
1. `@theme` and the classic blocks declare every token of §1.1 under these names. The built `static/css/app.css` references them as `var(--…)` and inlines none of them.
2. The components listed in §1.1 read only these tokens for colour, radius, shadow, blur, font and button text. `app.css` keeps no `dark:` variant for a tokenised property (a grep test).
3. Screenshots before and after (`scripts/manual_shots.py`: light and dark, 390 and 1280 px) differ by ≤ 2/255 per channel, except where T1's listed contrast fixes deliberately change pixels (A1–A10c, C1, C2).
4. Setting `data-style="classic"` on any element re-scopes all tokens (shown by a swatch fixture in the unit or e2e test).

**S2.STY0b / S2.STY0c**

5. The module templates (0b) and then the core templates (0c) contain no raw `bg|text|border-(white|black|zinc|gray|slate|neutral)` classes outside the allow-list. Each template hex colour is replaced by a token or listed with a reason in the PR.
6. `tests/unit/test_raw_colours.py` passes, and fails on a `bg-white` planted in a template. It is strict after 0c.
7. Every screen keeps the visual result of criterion 3. ruff, mypy, the full suite and e2e are green.

**S2.STY1**

8. `core.ui_style` is declared with `affects=("all",)`, choices of the four keys and default `classic`. An unknown value answers 422. A change writes one audit row. Until S2.STY2 lands, only `classic` is offered (constant).
9. Unit tests cover the resolver: club only; staff override; athlete with a stored preference still gets the club style; unknown stored value → club → classic; no option set; a signed-out page with one club; `/setup` → classic.
10. Every app HTML response carries `data-style` on `<html>`, and `theme-color` carries the per-style `data-light` / `data-dark`.
11. A staff user saves and clears the preference. The page after the redirect carries the new `data-style` and the message «Стиль інтерфейсу збережено.» The choice follows the user to a second browser session.
12. With the club on `business`, a coach with `minimal` sees `minimal` and another coach sees `business`. The cabinet always shows the club style.
13. An athlete's `/account/settings` has no style group. A forged POST from an athlete answers 404.
14. Saving the club option reloads the page in the new style, with focus on the checked radio.
15. The chooser matches §4: radio semantics, arrow keys do not save, the focus ring is visible, the check icon is present, it works with JavaScript off, every target is ≥ 44 px at 390 px, and axe reports no violations.
16. The locale keys below exist, and `test_terms.py` passes.

**S2.STY2a / b / c (one per style)**

17. The block declares every token of §1.1 with the values of §2.x, light and dark, including the FIX values. The accent scale is generated in oklch from the anchor.
18. `tests/unit/test_style_contrast.py` parses the style blocks of `static/src/styles.css` (with the classic tokens of `static/src/app.css` beneath them), composites alpha tokens over their base, and asserts:
    - text pairs ≥ 4.5: fg, fg-soft, fg-muted, fg-faint, link and status fg on page, card, raised and field; fg-on-tint on tint-over-page; on-primary, on-accent, on-danger and on-badge on their fills; badges; chrome text on chrome;
    - non-text pairs ≥ 3: field-line on page, card and raised, focus on page, card and raised, icon on page, card and raised, line-strong on card, status dots on card, chrome icon and chrome focus on chrome.
    It includes decision 8's pairs (dark minimal white on `#0066CC` ≥ 5.5; light contrast white on `#197A5B` ≥ 5.2).
19. e2e: in each style and mode, the smoke set has no horizontal overflow at 390 and 1280 px. The light / dark toggle works. Focus outlines are visible.
20. Only for 2b: in a screenshot of the band without text, every text node in `[data-band]` has a contrast of ≥ 4.5 (h1 ≥ 3) against the band pixels under its box, at 390, 820 and 1280 px, light and dark. Profile and settings pages have no band.
21. Only for 2c:
    - Roboto latin and cyrillic woff2 are self-hosted, and the licence is recorded where Inter's is;
    - the font file is not requested in the other styles;
    - every button at 390 px shows its full uppercase label (it wraps or shrinks tracking; nothing is clipped);
    - user-entered text is never uppercase.
22. The PR records the six screens of brief stage 2 checked in a real browser.

**Locale keys (`locale/uk.json`, core).** If the existing option-key pattern differs, rename the option keys to match it.

| Key | Ukrainian |
|---|---|
| `style.label` | Стиль інтерфейсу |
| `style.name.classic` / `.minimal` / `.business` / `.contrast` | Класичний / Мінімал / Діловий / Контрастний |
| `style.about.classic` | Напівпрозорі картки й кольоровий градієнт на головних кнопках. |
| `style.about.minimal` | Сірий фон, білі картки, суцільні сині кнопки без градієнтів. |
| `style.about.business` | Темно-сині написи, фіолетові акценти й кольорова смуга вгорі сторінки. |
| `style.about.contrast` | Темне меню, бірюзові акценти, червоні кнопки з написами великими літерами. |
| `style.as_club` | Як у клубі ({style}) |
| `style.as_club_about` | Зміниться разом зі стилем клубу. |
| `style.personal_hint` | Змінює вигляд програми лише для вас, на всіх пристроях, з яких ви входите. Світлу чи темну тему обирають окремо. |
| `style.club_hint` | Кольори, шрифт і форма кнопок у всій програмі, зокрема в кабінетах спортсменів і батьків. |
| `style.club_affects_note` | Працівник, який обрав свій стиль у «Мої налаштування», бачить свій. |
| `style.saved` | Стиль інтерфейсу збережено. |
| `style.club_saved` | Стиль клубу збережено. |
| `admin.options.group.appearance` | Вигляд |
| `account.settings.appearance` (only if S2.A has no such key) | Вигляд |

Two glossary rows go into `docs/manual.md` (S2.STY3):
- «Стиль інтерфейсу»: colours, font and button shapes.
- «Тема»: light or dark only. A style is never called «тема».

---

## 8. Open questions for the owner (with recommended defaults)

1. **Band gradient (FIX B1).** The warm colours appear only to the right of the text column, and a phone shows indigo to violet only. *Default: accept.*
2. **Small corrections to the brief's colours:** M1 `#1F7A34`, M2 `#98989D`, M3 `#409CFF`, M4 `#FF6961`, B2 `#5E6E85`. Each brief value stays for icons and dots. *Default: accept; they are the decision 8 kind of correction.*
3. **Field edges at 3:1 in every style.** The mock-ups' hairlines are too faint for form fields; derived edges: `#8E8E93`, `#8792A2`, `#8394A6`, classic `#8b8b95`. *Default: accept; card hairlines stay as in the brief.*
4. **Danger button in «Контрастний».** An outline, so it differs from the brick-red primary. *Default: outline.*
5. **Phone bottom bar in «Контрастний».** Dark like the side menu. *Default: dark.*
6. **Where staff choose.** «Мої налаштування», not the user menu. *Default: «Мої налаштування».*
7. **The club option as swatch cards** rather than a plain list. *Default: swatches.*
8. **«Мінімал» structural looks** (inset grouped rows with chevrons, segmented instead of pills). *Default: not now (decision 1.5); a later task if wanted.*
9. **Control heights.** The same in all styles (36 / 40 px, 44 on touch), not the 44 px button of the payments mock-up. *Default: the same heights, which avoids layout shifts and overflow.*
10. **Sign-in pages with several clubs:** `classic`. *Default: accept.*

## 9. Coordinator's decisions (16.12.2026)

1. The specification is accepted. Its FIX values (C1, C2, M1–M4, B1, B2) are contrast
   corrections of the same kind as decision 8 of `ui-styles.md` and are binding for the
   tasks; C1 and C2 go to S2.T1.
2. The open questions of section 8 are taken with their recommended defaults. They are
   listed for the owner as question Q14 of `STATE.md`; nothing in S2.T1 or stage 0
   depends on them, so stage 0 starts without waiting, and S2.STY1/STY2 re-read Q14 before
   they start.
