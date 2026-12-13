# Athlete progress history: design

Approved by the owner on 2026-12-13 (option A).

## Intent

For every athlete, show in one place how they progressed: weight over time, belts and
sport ranks, and achievements (competition results, medals). It is available on the
profile and in a dialog opened without leaving the page. Every block collapses.

## Approaches

- **A, chosen: a new extension point `athlete.progress`.** The athletes module draws the
  weight block and the timeline itself. Regalia contributes the rank ladder and
  competitions contributes the achievements, each as a `ProgressBlock` with a template and
  a context. Modules stay independent of each other, and the existing `_visible()` filter
  hides a block when its module is off, hidden for the user or not permitted.
- B, rejected: build everything from `athlete.timeline`. Timeline entries are text only,
  so the medal counts and the weight chart would have to be guessed from strings.
- C, rejected: a separate `progress` module that reads regalia and competitions directly.
  It ties optional modules together.

## Decisions

- No new tables or migrations; data comes from the weigh-ins, rank awards, titles and
  results that already exist.
- Route `GET /athletes/{id}/progress` returns a page, or the dialog fragment when the
  request comes from HTMX (`HX-Request: true`).
- On the profile the "Історія прогресу" card replaces the timeline card; the timeline is
  the last block in it. The weight card with its form stays.
- Opened in a dialog from the profile sidebar and from a column in the roster table
  (the card view has no button: the whole card is a link).
- Blocks are `<details>` elements; `static/js/app.js` remembers each one's state in
  `localStorage` (`scm-progress:<key>`).
- Empty state: a block without data shows its own message (`empty_key`); when nothing is
  visible at all the profile hides the card and the dialog shows one message.
- Permissions: the history needs `athlete.core` read; each block needs read on its
  source (`athlete.weight`, `athlete.regalia`, `athlete.results`). Without weight
  permission weigh-ins also leave the timeline. Coach club scope comes from the
  athletes repository (a foreign athlete gives 404). No new resources in the matrix.
