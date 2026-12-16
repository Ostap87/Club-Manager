# Memberships: trainings counted and freeze periods (2.1, 2.2) — screen specification

Scope: `app/modules/membership` screens, the attendance sheet hint, one club switch.
Word family (use only these): «заморожування» (the feature and one period), «заморозити» (action), «заморожений / заморожено» (state). «Пауза» is no longer used. Other fixed words: «абонемент», «тариф», «тренування» (never «заняття» / «візит»), «вичерпаний» (used up), «понад абонемент» (over the limit).
Example used below: 8 trainings, term 01.03–20.03.2026, freeze 05.03–18.03 (14 days), so valid until 03.04.2026.

## 1. Scenarios per role

**Administrator**
- Sets «Тренувань» in a tariff; issues a membership; may change «Кількість тренувань» or «Використано раніше» for that one membership.
- Sees total / used / left in the list, on the membership page and on the athlete profile; opens «Вичерпані» to see who must renew.
- Adds, corrects, ends or removes freeze periods on the membership page; sees both end dates.
- Switches «Заморожування абонементів» off on «Параметри клубу».

**Coach with write rights**
- Same as the administrator on memberships, without the club switch and without deleting memberships.
- On the attendance sheet sees a chip next to an athlete with 1–2 trainings left, a used-up or a frozen membership; marks presence anyway.

**Coach with read only**
- Sees states, numbers, both end dates and the freeze history. No buttons, no forms, rows do not expand.
- Sees the same chips on the attendance sheet.

**Coach with propose**
- Sees the same forms with the line «Зміну буде надіслано адміністратору на погодження.»
- After saving: flash «Зміну надіслано адміністратору на погодження.»; numbers and dates do not change until approval.

**Athlete / parent (cabinet)**
- Card «Абонемент»: state, «Діє» (with the freeze), «Залишилось 3 з 8», «Заморожено до … включно» while frozen, «До сплати».
- No links, no actions.

## 2. Screen by screen

`has_sessions` = the club has at least one tariff or membership with a number of trainings. When false, the new tab, list column and widget row are not rendered.

### 2.1 Membership list — `list.html`
- **Tabs** (`nav.tabs`): add «Вичерпані» (`used_up`) after «Прострочені»; hideable like the other tabs. «Активні» = active + expiring + frozen (as today), without used up. «Закінчуються» = 7 days or fewer by the date with the freeze, or 1–2 trainings left. `.tabs` already wraps, so at 390 px it takes two or three rows.
- **Column «Діє до»**: the date with the freeze; when extended, a second line `block text-xs text-ink-500`: «+14 днів заморожування». Rows sort by this date.
- **New column «Залишилось тренувань»** between «Діє до» and «Стан»: `tabular-nums` «3 з 8»; 1–2 left: `font-semibold text-amber-700 dark:text-amber-300`; 0: `text-rose-600 dark:text-rose-400`; over the limit: second line `text-xs text-rose-600` «Понад абонемент: 2 тренування»; by time only: `<span class="text-ink-400">—</span>`.
- 390 px: unchanged, the table scrolls inside `card overflow-x-auto`.

### 2.2 Membership page — `detail.html`
- **Summary card `#sum-h`**
  - Stat «Діє до»: the date with the freeze; when extended, under it `text-xs text-ink-500`: «без заморожування — до 20.03.2026».
  - While frozen: one line under the stats grid, `text-sm`, `icon("clock")`: «Заморожено до 18.03.2026 включно».
  - Only with a number of trainings, a block `mt-4 border-t border-black/5 pt-4 dark:border-white/8`:
    - `stat-label` «Тренування», then the line «8 тренувань: використано 5, залишилось 3»;
    - the thin bar from `summary.html` (line 11; `aria-hidden`): `bg-brand`, amber at 1–2 left, rose at 0;
    - over the limit: `text-sm text-rose-600` with `icon("alert")`: «Понад абонемент: 2 тренування»;
    - `<details>` «Використані тренування»: `ul divide-y text-sm`, one row per counted training (date, group; a link to `/attendance/sessions/{id}` if the viewer may read attendance); over-limit rows get `badge badge-danger` «понад абонемент»; the first row is «Використано раніше, до початку обліку: 2» when set; empty: «Жодного тренування ще не використано.»
  - Layout: stats stay 4 columns wide / 2 columns at 390 px; the trainings block is full width.
- **New card «Заморожування»** (`section.card.p-5`, `aria-labelledby="freeze-h"`, `icon("clock")`) between `#sum-h` and the payments card `#pay-h`. Pattern: `restrictions/_section.html`.
  - `ul divide-y`; each period is `<details class="group">`. Summary: «05.03.2026 — 18.03.2026 · 14 днів · Травма коліна», or «з 05.03.2026, без дати завершення · 5 днів»; chip `chip-sky` «Триває» or `chip-muted` «Заплановано»; past periods have no chip.
  - Opened row: form on `rounded-xl bg-black/[0.02] p-4`, fields «Від», «До (включно)» (`grid grid-cols-2 gap-3`), «Причина» (full width), then `common.save` (`btn btn-primary btn-sm ml-auto`) and `common.delete` (`btn btn-ghost btn-sm text-rose-600`).
  - Under a running period that started before today: «Завершити заморожування» (`btn btn-secondary btn-sm`, `icon("check")`).
  - Below the list: `<details>` with `summary.btn.btn-secondary.btn-sm` «Заморозити» and the same form; «Від» is prefilled with today.
  - Footer `text-sm text-ink-500`: «Усього заморожено: 14 днів. Діє до 20.03.2026, з урахуванням заморожування — до 03.04.2026.»
  - Read only: plain rows without `<details>`. Propose: forms plus `field-hint` «Зміну буде надіслано адміністратору на погодження.»
  - Club switch off: no «Заморозити», rows do not expand; a note `field-hint` «Заморожування в клубі вимкнено. Внесені періоди й далі подовжують абонемент.»; the card is hidden when there are no periods. «Завершити заморожування» stays for a running period (see section 7, point 1).
  - 390 px: the summary line wraps; buttons keep `btn-sm`; the two dates stay side by side.
- **Edit card `#edit-h`**: see 2.3. Danger zone and «Продовжити» are unchanged.

### 2.3 Add / edit form — `form.html`, `_fields.html`
- Remove the «Заморожений» switch (the `flex items-end` block). A new membership is frozen from its page after saving.
- In its place, before «Нотатка»: «Кількість тренувань» (`input tabular-nums`, number, 1–500, hint «Порожнє поле — кількість із тарифу.») and «Використано раніше» (number, from 0, hint below in the table).
- Both are shown only when the chosen tariff has «Тренувань» or the membership already has a number (`x-show` driven by the tariff `<select>`; without JavaScript always shown).
- «Діє до» on a membership with freeze periods gets a second hint: «Дата без заморожування. З урахуванням заморожування — до 03.04.2026.»
- Focus order: Тариф → Початок → Діє до → Вартість → Кількість тренувань → Використано раніше → Нотатка → Зберегти.
- «Продовжити» prefills the number from the tariff, with 0 used and no freeze periods.

### 2.4 Tariffs — `plans.html`
- `plan_fields`: `field-hint` under «Тренувань»: «Порожнє поле — без обліку тренувань.»
- The page hint gains a second sentence (changed text in section 4). No layout change.

### 2.5 Block on the athlete profile — `_profile.html`
Inside the `a.card-hover` `<dl>`:
- «Період»: the end is the date with the freeze; when extended, add `text-xs text-ink-500` «+14 днів заморожування».
- New `div.col-span-2` «Тренування» with the full line and the over-limit line.
- While frozen: `div.col-span-2` «Заморожено до 18.03.2026 включно».
- No new actions: the card already links to the membership page.

### 2.6 Cabinet card — `_portal.html`
- Header as today (tariff and badge). While frozen: `<p class="mt-2 text-sm">` with `icon("clock")` «Заморожено до 18.03.2026 включно», or «Заморожено, дата завершення не визначена».
- `<dl>`: «Діє» = start – date with the freeze, with `text-xs text-ink-500` «з урахуванням заморожування» when extended; new «Тренування»: «Залишилось 3 з 8», plus «Понад абонемент: 2 тренування» when over; «До сплати» as today.
- Wide: two columns, the third item wraps. 390 px: one column. No buttons, no links.

### 2.7 Dashboard widget — `_widget.html`
- New `<li>` after «Прострочені»: `dot dot-rose`, «Вичерпані», count `badge-danger` (or `badge-muted` at 0), link `/membership?tab=used_up`.
- The text «Закінчуються за 7 днів» becomes «Закінчуються», because it now also counts 1–2 trainings left.

### 2.8 Attendance sheet hint — `attendance/_sheet.html`
No template change. The membership module supplies chips through the existing athlete-flags mechanism (`flags.get(a.id)` renders `chip chip-{color}` with `icon("alert")`), for the sheet's date, visible with read rights on memberships.

| Case (as saved) | Chip | Text | `title` |
|---|---|---|---|
| 1–2 left | `chip-amber` | «Залишилось 2 тренування» | «Використано 6 з 8.» |
| 0 left | `chip-red` | «Абонемент вичерпано» | «Використано 8 з 8. Наступне тренування буде понад абонемент.» |
| this saved mark is over the limit | `chip-red` | «Понад абонемент» | «Використано 9 з 8.» |
| the date is inside a freeze | `chip-sky` | «Абонемент заморожено» | «Тренування в дні заморожування не зменшують залишок.» |

Chips show the saved state and refresh when the sheet is swapped after saving. At 390 px they wrap under the name (existing `flex-wrap`).

### 2.9 Club switch — page «Параметри клубу»
A row in the pattern of `plans.html` lines 48–51: `label.flex.items-center.gap-2.text-sm` with `span.switch`, and `p.field-hint` under it. On by default.
- Label: «Заморожування абонементів»
- Explanation: «Стосується тих, хто веде абонементи (адміністратор і тренери): коли вимкнено, заморозити абонемент не можна; уже внесені періоди лишаються в історії й подовжують абонемент.»

## 3. States and their look

**State badge** — one per membership, first match wins:

| # | State | Text | Class | Rule |
|---|---|---|---|---|
| 1 | expired | «Прострочений» | `badge-danger` | the date with the freeze is before today |
| 2 | used_up | «Вичерпаний» | `badge-danger` | left = 0 |
| 3 | frozen | «Заморожений» | `badge-muted` | today is inside a freeze period |
| 4 | expiring | «Закінчується» | `badge-warning` | 7 days or fewer, or 1–2 trainings left |
| 5 | active | «Активний» | `badge-success` | otherwise |

**Empty states**: no periods — `text-sm text-ink-500` «Абонемент не заморожували.»; no used trainings — «Жодного тренування ще не використано.»; tab «Вичерпані» — the existing «Абонементів за цими умовами немає.»

**Validation** — `field-error` under the field; the `<details>` with the failed form is rendered open:

| Rule | Field | Text |
|---|---|---|
| start missing | Від | «Вкажіть дату початку заморожування.» |
| end before start | До | «Дата «до» не може бути раніше дати «від».» |
| overlaps another period (an open one included) | Від | «Цей період перетинається з іншим заморожуванням.» |
| start outside the term | Від | «Заморожування має починатися в межах дії абонемента.» |
| freezing switched off | form | «Заморожування абонементів у клубі вимкнено.» |
| membership dates changed so that a period falls outside | Початок / Діє до | «Період заморожування виходить за нові дати абонемента. Спершу виправте заморожування.» |
| number of trainings outside 1–500 | Кількість тренувань | existing «Від 1 до 500 тренувань.» |
| number below the used number | Кількість тренувань | «Кількість тренувань не може бути меншою, ніж уже використано.» |
| «Використано раніше» is not a whole number from 0 | Використано раніше | «Вкажіть ціле число від 0.» |
| «Використано раніше» above the number | Використано раніше | «Використано раніше не може перевищувати кількість тренувань.» |
| «Використано раніше» without a number | Використано раніше | «Спершу вкажіть кількість тренувань.» |
| reason too long (300) | Причина | existing «Задовге значення.» |

**Confirmations** (`data-confirm`):
- End: «Завершити заморожування? Останній заморожений день — учора, від сьогодні абонемент знову діє.»
- Remove: «Видалити цей період заморожування? Абонемент більше не буде подовжено на ці дні.» Add the standard sentence about the trash only if the period really goes there.

**Flash**: «Заморожування збережено.» / «Заморожування завершено.» / «Період заморожування видалено.»; propose — the existing `membership.flash.proposed`.

## 4. New interface texts

Plural keys follow the existing `.one / .few / .many` scheme (`ngettext`). `{n}` is the counted number.

| Key | Ukrainian | Where |
|---|---|---|
| `membership.status.used_up` | Вичерпаний | state badge everywhere |
| `membership.tab.used_up` | Вичерпані | list tab |
| `membership.report.state.used_up` | Вичерпаний | report filter «Абонемент» |
| `membership.widget.used_up` | Вичерпані | widget row |
| `membership.widget.expiring` (changed) | Закінчуються | widget row |
| `membership.field.sessions` | Тренування | label on page, profile, cabinet |
| `membership.field.sessions_left` | Залишилось тренувань | list column |
| `membership.field.sessions_total` | Кількість тренувань | form field |
| `membership.field.sessions_before` | Використано раніше | form field |
| `membership.form.sessions_hint` | Порожнє поле — кількість із тарифу. | form hint |
| `membership.form.sessions_before_hint` | Якщо абонемент почали вести не з першого тренування: скільки вже використано. | form hint |
| `membership.form.end_freeze_hint` | Дата без заморожування. З урахуванням заморожування — до {date}. | form, under «Діє до» |
| `membership.sessions.line.one` | {n} тренування: використано {used}, залишилось {left} | page, profile |
| `membership.sessions.line.few` | {n} тренування: використано {used}, залишилось {left} | page, profile |
| `membership.sessions.line.many` | {n} тренувань: використано {used}, залишилось {left} | page, profile |
| `membership.sessions.short` | {left} з {total} | list column |
| `membership.sessions.over.one` | Понад абонемент: {n} тренування | list, page, profile, cabinet |
| `membership.sessions.over.few` | Понад абонемент: {n} тренування | same |
| `membership.sessions.over.many` | Понад абонемент: {n} тренувань | same |
| `membership.sessions.used_list` | Використані тренування | page, `<details>` summary |
| `membership.sessions.before` | Використано раніше, до початку обліку: {n} | page, first row of the list |
| `membership.sessions.over_badge` | понад абонемент | page, badge in the list |
| `membership.sessions.none_used` | Жодного тренування ще не використано. | page, empty list |
| `membership.portal.left` | Залишилось {left} з {total} | cabinet card |
| `membership.portal.with_freeze` | з урахуванням заморожування | cabinet card, under «Діє» |
| `membership.plans.sessions_hint` | Порожнє поле — без обліку тренувань. | tariffs, under «Тренувань» |
| `membership.plans.hint` (changed) | Тарифи абонементів: ціна й тривалість у місяцях або кількість тренувань. Зміна кількості тренувань у тарифі діє лише на нові абонементи. | tariffs, page hint |
| `membership.freeze.title` | Заморожування | page, card title |
| `membership.freeze.add` | Заморозити | page, button |
| `membership.freeze.end` | Завершити заморожування | page, button |
| `membership.freeze.field.start` | Від | freeze form |
| `membership.freeze.field.end` | До (включно) | freeze form |
| `membership.freeze.field.reason` | Причина | freeze form |
| `membership.freeze.end_hint` | Порожнє поле — заморожено, доки ви не завершите період. | freeze form |
| `membership.freeze.reason_placeholder` | Наприклад: травма, хвороба, від'їзд | freeze form |
| `membership.freeze.period` | {start} — {end} | history row |
| `membership.freeze.period_open` | з {start}, без дати завершення | history row |
| `membership.freeze.days.one` | {n} день | history row, footer |
| `membership.freeze.days.few` | {n} дні | same |
| `membership.freeze.days.many` | {n} днів | same |
| `membership.freeze.extended.one` | +{n} день заморожування | list, profile |
| `membership.freeze.extended.few` | +{n} дні заморожування | same |
| `membership.freeze.extended.many` | +{n} днів заморожування | same |
| `membership.freeze.state.current` | Триває | history chip |
| `membership.freeze.state.planned` | Заплановано | history chip |
| `membership.freeze.total` | Усього заморожено: {days}. | page, card footer |
| `membership.freeze.summary` | Діє до {entered}, з урахуванням заморожування — до {effective}. | page, card footer |
| `membership.freeze.entered` | без заморожування — до {date} | page, under stat «Діє до» |
| `membership.freeze.now_until` | Заморожено до {date} включно | page, profile, cabinet |
| `membership.freeze.now_open` | Заморожено, дата завершення не визначена | page, profile, cabinet |
| `membership.freeze.none` | Абонемент не заморожували. | page, empty history |
| `membership.freeze.off_note` | Заморожування в клубі вимкнено. Внесені періоди й далі подовжують абонемент. | page, card note |
| `membership.freeze.end_confirm` | Завершити заморожування? Останній заморожений день — учора, від сьогодні абонемент знову діє. | confirmation |
| `membership.freeze.delete_confirm` | Видалити цей період заморожування? Абонемент більше не буде подовжено на ці дні. | confirmation |
| `membership.flag.left.one` | Залишилось {n} тренування | attendance sheet chip |
| `membership.flag.left.few` | Залишилось {n} тренування | same |
| `membership.flag.left.many` | Залишилось {n} тренувань | same |
| `membership.flag.used_up` | Абонемент вичерпано | attendance sheet chip |
| `membership.flag.over` | Понад абонемент | attendance sheet chip |
| `membership.flag.frozen` | Абонемент заморожено | attendance sheet chip |
| `membership.flag.used_title` | Використано {used} з {total}. | chip `title` |
| `membership.flag.used_up_title` | Використано {used} з {total}. Наступне тренування буде понад абонемент. | chip `title` |
| `membership.flag.frozen_title` | Тренування в дні заморожування не зменшують залишок. | chip `title` |
| `membership.club.freeze` | Заморожування абонементів | «Параметри клубу», switch label |
| `membership.club.freeze_hint` | Стосується тих, хто веде абонементи (адміністратор і тренери): коли вимкнено, заморозити абонемент не можна; уже внесені періоди лишаються в історії й подовжують абонемент. | «Параметри клубу», explanation |
| `membership.flash.freeze_saved` | Заморожування збережено. | flash |
| `membership.flash.freeze_ended` | Заморожування завершено. | flash |
| `membership.flash.freeze_deleted` | Період заморожування видалено. | flash |
| `membership.error.freeze_start` | Вкажіть дату початку заморожування. | freeze form |
| `membership.error.freeze_order` | Дата «до» не може бути раніше дати «від». | freeze form |
| `membership.error.freeze_overlap` | Цей період перетинається з іншим заморожуванням. | freeze form |
| `membership.error.freeze_outside` | Заморожування має починатися в межах дії абонемента. | freeze form |
| `membership.error.freeze_off` | Заморожування абонементів у клубі вимкнено. | freeze form |
| `membership.error.freeze_dates` | Період заморожування виходить за нові дати абонемента. Спершу виправте заморожування. | membership form |
| `membership.error.sessions_below_used` | Кількість тренувань не може бути меншою, ніж уже використано. | membership form |
| `membership.error.sessions_before` | Вкажіть ціле число від 0. | membership form |
| `membership.error.sessions_before_over` | Використано раніше не може перевищувати кількість тренувань. | membership form |
| `membership.error.sessions_before_no_total` | Спершу вкажіть кількість тренувань. | membership form |
| `entity.membership_freeze` | Заморожування абонемента | change requests |

No longer used: `membership.field.frozen`. Existing texts reused as they are: `membership.form.will_propose`, `membership.flash.proposed`, `membership.error.sessions`, `membership.error.too_long`, `common.save`, `common.delete`.

The manual chapter `help/uk/40-membership.md` must follow: the tabs table (new «Вичерпані», the wider meaning of «Закінчуються»), and the section «Як поставити абонемент на паузу», to be renamed «Як заморозити абонемент».

## 5. Accessibility and phone notes

- A state is always text plus colour. «Прострочений» and «Вичерпаний» share `badge-danger` and differ by the word. The amber and rose numbers in the list are never the only signal: the badge says the same.
- The progress bar is decorative (`aria-hidden`); the line of text above it carries the numbers.
- Sheet chips sit inside the athlete's `<label>`, so a screen reader reads them with the name. `title` is not reachable by touch or keyboard, so the chip text must be enough on its own.
- Freeze forms: each `<details>` summary is reachable by Tab and toggles with Enter or Space. Order inside: Від → До (включно) → Причина → Зберегти → Видалити. After a failed save the same `<details>` is open, with `aria-invalid` and `aria-describedby` on the field.
- «Заморозити» and «Завершити заморожування» are text buttons, not icon-only.
- 390 px: only the list table scrolls horizontally, inside its card; the page does not. Date inputs keep the existing 2.75 rem minimum height.
- Dates always use `fmt_date` (dd.mm.yyyy) with `tabular-nums`.

## 6. Acceptance criteria

1. A membership issued from a tariff with 8 trainings shows «8 тренувань: використано 0, залишилось 8» on its page and on the athlete profile, «8 з 8» in the list and «Залишилось 8 з 8» in the cabinet.
2. Saving a «Присутній» mark inside the term raises "used" by one on all those screens. Changing it to absent or excused, or deleting the training, lowers it by one. Saving the same sheet again changes nothing.
3. A mark outside the term or inside a freeze period is not counted.
4. With 1–2 trainings left the state is «Закінчується»; the membership is in the tab «Закінчуються» and in the widget count; the sheet shows the amber chip.
5. With 0 left the state is «Вичерпаний»; the membership is in «Вичерпані», not in «Активні»; the widget row counts it.
6. One more «Присутній» is saved without an error. It is shown as «Понад абонемент: 1 тренування» in the list, on the page (with the badge in «Використані тренування»), on the profile and in the cabinet, and as the chip «Понад абонемент» on that sheet.
7. With two overlapping memberships that have trainings, the one ending earlier is used first.
8. «Використано раніше» is included in "used". A number of trainings below the used number is refused with the text from section 3.
9. A membership by time only looks as before on every screen. A club without any tariff or membership with trainings sees no new tab, column or widget row.
10. There is no «Заморожений» switch in any form.
11. Adding the freeze 05.03–18.03 to a membership valid until 20.03 gives: state «Заморожений» on those days; 03.04.2026 as the end date in the list, on the profile and in the cabinet; both dates on the membership page.
12. An open-ended period moves the end date by one day each day. «Завершити заморожування» fixes it, with yesterday as the last frozen day.
13. Every rule in the validation table shows its text under the right field, and nothing is saved.
14. Correcting or removing a period recalculates the end date. Saving a period unchanged does not move it.
15. A coach with propose rights creates a change request and nothing changes until approval. A read-only coach has no freeze or edit controls. The cabinet has none.
16. With the club switch off there is no «Заморозити», and no correcting or removing; the history stays visible and the end date is still extended.
17. «Продовжити» creates a membership with the tariff's number of trainings, 0 used and no freeze periods.
18. At 390 px no page scrolls sideways; the list table scrolls inside its card; all new controls work by keyboard.

## 7. Open questions for the coordinator

1. **Challenge to decision B, "no freeze actions when the switch is off".** A period without an end date could then never be ended, and the membership would be extended forever. Proposal: «Завершити заморожування» stays available for a running period; everything else is hidden.
2. **"End today"**: this spec makes yesterday the last frozen day, so a training on the day the athlete returns is counted. If the literal "today is the last frozen day" is wanted, the button and confirmation texts change.
3. **"Inside the membership"**: this spec requires only the start of a period to be inside the term; the end may pass the entered end date, because the term moves with it. Otherwise a freeze starting five days before the end could last at most five days.
4. **Scope of the switch**: one switch for the whole installation (assumed), or one per member club (branch)?
5. **Existing memberships marked «Заморожений»** have no dates. Assumed: they become a period without an end date that starts on the day of the update, so the end date is not extended for the past. Confirm.

## 8. Coordinator's decisions on the open questions (15.12.2026)

1. Accepted: with the club switch off, «Завершити заморожування» stays available for a running
   period; every other freeze action is hidden and refused by the server.
2. Accepted: "end" makes yesterday the last frozen day; the day the athlete returns counts.
3. Accepted: only the start of a period must be inside the term (the term as extended by the
   earlier periods); the end may pass the entered end date.
4. One switch for the whole club of the installation (the tenant), not per member club.
5. Accepted: a membership marked «Заморожений» today becomes a period without an end date that
   starts on the day of the update; nothing is extended for the past.

Order of work: T2.1 builds the trainings count and leaves the «Заморожений» flag as it is.
The flag has no dates, so it excludes no training from the count: marks made while it is
set are counted like any other. T2.2 replaces the flag by periods, which do exclude the
frozen days, and adds the club switch (option `membership.freeze`, default on).

## 9. Notes from the implementation of T2.2 (15.12.2026)

Where the code differs from the sections above, the code is right:

- **«Завершити заморожування»** is shown under every period that covers today, also one
  that started today and one with an end date that is still to come (section 2.2 says
  "started before today"). Ending a freeze that has frozen no day yet takes the period
  away (it goes to the trash) instead of storing an end before its start; for such a
  period the button asks «Скасувати заморожування? Воно почалося сьогодні, тож жодного
  дня не буде заморожено.» (`membership.freeze.cancel_confirm`).
- **«Видалити»** is for administrators only (section 1 lists it for a coach with write
  rights): deletes are administrators' everywhere. The confirmation ends with the
  sentence about the trash, where the period goes.
- **The cabinet** adds since when the membership is frozen: «Заморожено до 18.03.2026
  включно · з 05.03.2026» (`membership.portal.frozen_since`).
- **The attendance sheet** shows «Абонемент заморожено» only when no other membership
  of the athlete is valid that day (see section 10, point 3).
- **The reminder** "membership expiring" around a freeze: see section 10, point 4 (the
  first version skipped every membership that was frozen on the day of sending).
- `membership.field.frozen` stays in the locale: change requests and audit entries made
  before the periods still name the field.
- New texts: `membership.error.freeze_old_request`, `membership.trash.freeze`.

## 10. After the review of T2.2 (16.12.2026)

Decisions of the coordinator and the reviewer, and what the code does now:

1. **A later period that fits the term only because of an earlier one** (it starts in
   the days the earlier one added): the earlier one cannot be ended, made shorter or
   removed until the later one is corrected or removed. The refusal names the later
   period («Тоді заморожування 12.04.2026 — 14.04.2026 почнеться вже після закінчення
   абонемента. Спершу виправте або видаліть цей період.») and is shown where the user
   acted: in the form of the period being saved or removed, or under «Завершити
   заморожування». An overlap names the period it runs into, under «Від» as before.
   The API adds `period` to the 422 answer. With the club switch off the later period
   cannot be corrected or removed, so the refusal to end the earlier one says instead
   that freezing is switched off and that an administrator can switch it on in
   «Параметри клубу» (`membership.error.freeze_leaves_outside_off`; second review).
2. **Change requests from before the periods** carry the old flag. A proposed new
   membership with `frozen: false` (every one of them had it) is approved as usual.
   With `frozen: true` it is issued with a period without an end date from the day of
   the approval (what decision 8.5 made of the flag), or refused with
   `membership.error.freeze_off` while freezing is switched off. `false` on an existing
   membership ends the period that runs; `true` on an existing one is refused with
   `membership.error.freeze_old_request`.
3. **"The" membership of an athlete** is the one whose last day is the latest, counting
   only the periods that have an end date (as the trainings count does). An open period
   nobody ended on an old membership no longer overtakes the next membership. The sheet
   chip «Абонемент заморожено» is not shown when another membership of the athlete is
   valid that day.
4. **Reminders "membership expiring"** (staff, cabinets, the daily event): when every
   period has an end date the end is certain, so the reminder goes out on its day by the
   date with the freeze, also on a frozen day, and adds «Заморожено до 18.03.2026
   включно». A period without an end date, running or planned, makes it silent. Once the
   latest freeze is over, if fewer days are left than the rule asks for, the reminder is
   sent then, however long ago the freeze ended (second review: a return recorded late
   must not lose it); once per membership, rule and end date, and never for a term that
   is over.
5. **«Вичерпаний» is told also while a freeze runs** (the state says so); "running low"
   is not. Trainings given back by a freeze entered later can be used up again, and
   that is told again.
6. **«Завершити заморожування» is for a period that runs.** A planned period has no
   such button and the server refuses it (`membership.error.freeze_not_started`): taking
   it away is a delete. A period that started today is still taken away by it (section 9).
7. **«Продовжити» with an open period on the old membership** shows a warning
   (`alert alert-warning`, `membership.form.renew_open_freeze`) with a link back to the
   membership; the form works as usual.
8. **Buttons of the card**: in a period's form «Зберегти» comes before «Видалити». Once
   the membership has a period, «Заморозити» becomes «Додати період»
   (`membership.freeze.add_more`, `btn btn-ghost btn-sm`), so that it does not compete
   with «Завершити заморожування».

Unchanged on purpose: only administrators delete a period; the trainings count uses the
periods with an end date only, so ending an open period can change which of two
memberships is charged first (the manual says so, chapter «Абонемент на тренування»).
