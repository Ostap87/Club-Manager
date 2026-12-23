# Data exchange between installations (`.gce` packages)

The `exchange` module moves athlete data from one SCM installation to another as a
single file. No cloud, server-to-server link or internet connection is involved: the
file travels on a USB stick, a messenger or e-mail, and the receiving side decides
row by row what to take.

Typical use: a federation coach sends the national-team candidates to the team doctor's
installation, or a club that is merging into another hands over its athletes.

Menu: **Обмін даними** (`/exchange`, nav order 90). Admin tab: **Налаштування →
Обмін даними** (`/admin/exchange`: installation id and import history; an administrator
needs the right `admin.options`, as does `GET /api/v1/exchange/imports`).

## Permissions

Resource `exchange` (levels none / read / write; there is no "propose" level because a
package is not a single record):

| Action | Admin | Coach |
|--------|-------|-------|
| Open the pages, see presets | yes | `read` or `write` |
| Export a package | yes | `write` (the resource is exportable) |
| Import a package | yes | `write` |

The exchange permission only opens the door. **What** can be exported and imported is
decided by the ordinary permissions of each data group:

- Export offers only the athletes the user can see (coach: own member clubs) and only the
  columns the user can read (the same list as the report builder and club sharing).
- Import writes each data group through that module's regular service, with the user's
  level for that group: `write` applies, `propose` creates a change request for an
  admin, `none` skips the group. A coach files new athletes only into their own member
  clubs.

## Export

1. Choose athletes (search, member club and discipline filters, "select all").
2. Choose fields. Fields marked **імпорт** can be written by the receiving installation;
   the others (age, attendance, results, fees, ...) travel as formatted reference values
   and are shown on import, but never written.
3. Choose file categories you can read: photos, consent scans, medical and insurance
   scans.
4. Optionally save the selection of fields and files as a personal **preset**.
5. Set a passphrase (at least 10 characters) and download `scm-exchange-<club>-<time>.gce`.

**Encryption is mandatory** when the package contains identity documents, consent,
medical or insurance data, or any scan. Photos and plain fields (name, birth date,
contacts, belts) may be sent unencrypted. Send the passphrase through a different
channel than the file.

API: `GET /api/v1/exchange/fields`, `GET /api/v1/exchange/athletes`,
`POST /api/v1/exchange/export` (JSON body, returns the file), presets under
`/api/v1/exchange/presets`.

Every export is audited (`export`, entity `exchange`): number of athletes and files,
whether it was encrypted and which fields and file categories were included. Values are
never written to the audit log or the application log.

## Import

1. Upload the `.gce` file (and the passphrase if it is encrypted). Nothing is written
   yet: the package is checked and parked on the server for one hour, encrypted with a
   key derived from the app secret and a one-time token.
2. The preview lists every athlete in the package:
   - **Новий**: no match; default action *create*. When the phone or the e-mail is that of
     another athlete, or a deleted athlete matches, the row warns about a possible
     duplicate and its default action is *skip*. Choosing *create* confirms that it is
     another person; the change log says so.
   - **Уже є**: matched to a visible athlete, either through an earlier import of the
     same athlete from the same installation (link table) or by last name + first name +
     birth date; default action *update*. For each data group it shows the current and
     incoming values.
   - **Помилка**: the package has no name or birth date for the row; it can only be
     skipped.
   Data groups the user may not write, or whose module is switched off here, are marked
   and skipped.
3. Choose the member club for new athletes, the fields to update on existing athletes
   (new athletes get every field the user may write), and the action per row.
4. **Імпортувати**. The import is stored row by row: each row is written and committed
   on its own, so a row that fails does not undo the others. The import holds the write
   lock of the database for one row at a time (the photo and scans the row re-encodes
   included), and the next row takes the lock again at once: that alone would let
   nobody else write for the length of a long import. So about once a second
   (`SCM_EXCHANGE_IMPORT_YIELD_EVERY_SECONDS`) the import stands still between two rows
   for 0.12 s (`SCM_EXCHANGE_IMPORT_YIELD_SECONDS`) with nothing open, which is when
   another user's save or a background job gets its turn: it waits for about a second
   and the row in hand, not for the import. Reading a package and importing it are done
   in a worker thread, from the page as from the API, so other requests are answered
   meanwhile. The result shows created / updated / proposed / skipped / errors.
   - A row counts under **errors** when it is refused (the athlete of a *create* does
     not validate; an *update* whose athlete is no longer there, or of which no data
     group could be written and one was refused) or when writing it fails unexpectedly.
     A refused *create* and a row that failed unexpectedly leave nothing behind:
     neither records nor the photo and scans the row had stored. An unexpected failure
     is written to the application log with the row's id in the package and the
     traceback. A database error is logged without the values bound into its statement
     (the engine hides them, see "Audit log" in [architecture.md](architecture.md)); an
     error of another kind is logged with its own message as it is. The import goes on
     with the next row.
   - What follows a change happens per row, once the row is stored: the administrators
     are told about a proposed change, a photo or scan that the row replaced is removed.
   - The import is recorded in the list of the admin tab once per package, with the
     counts of the whole package; the parked package is removed with that record. The
     audit log gets an entry per attempt (`import`, entity `exchange`).
   - **A stopped import.** When the database cannot be written at all (it stays locked
     longer than the wait of 5 seconds, or the connection is gone), trying the rest
     would fail the same way, so the import stops at that row, which counts under
     errors. The rows before it are stored, and the parked package remembers them:
     every stored row (created, updated, proposed) is noted on the package in the row's
     own transaction. The package stays parked until its hour is over.
     - The page shows the package again (after a redirect; the token crosses it in a
       short-lived HttpOnly cookie, never in an address): "Імпорт зупинено…" with the
       number of rows already imported, those rows marked with their outcome and no
       longer a choice, the rest to import. **Скасувати** gives the package up.
     - The API answers `503` with a `Retry-After` header and `{"detail", "code":
       "exchange.import.stopped", "counts", "done": {"<source id>":
       "created|updated|proposed"}}`.
     - **Going on.** The same import can be started again with the same token: the
       same request once more, or **Імпортувати** on the page. Rows noted as done are
       left alone whatever action is sent for them, so nobody is imported twice and a
       proposed change is not proposed twice; the rest is imported. The counts of every
       answer describe the package over all attempts, each row once, and so does the
       one import record: an attempt that stops writes it with the counts so far (in a
       transaction of its own; if the database still cannot be written at that moment,
       the application log says so and the record comes with the next attempt), the
       attempt that finishes completes it.
     - **The same import sent twice at once** (a second click on **Імпортувати**; the
       request sent again while the first still runs) does not import a row twice
       either: the transaction of each row takes the write lock first and then asks
       the parked package itself whether the row is stored, so each row is stored by
       one of the two requests. One of them records the import and removes the package;
       both answer with the counts of the package. On the page the button is switched
       off by the first click.
     - **The same file uploaded anew** is another package with another token and
       nothing noted on it: the athletes created before are found by their links and
       offered as *update* (which changes nothing when the values are the same); a row
       that was only proposed has no athlete yet, so it is offered as new and would be
       proposed a second time.
     - **A process killed in the middle of an import** leaves what a stop leaves, less
       the record: the committed rows stay, each with its own audit entries and noted
       on the parked package, and there is no import record until the import is started
       again with the same token; a new upload shows the created athletes as matches.

Re-importing an updated package from the same installation updates the same athletes
(link table `exchange_link`), even after they were renamed. An unchanged value is not
written twice; a medical certificate or insurance policy with the same expiry date is
not added again; a belt or rank that is already current is skipped.

A package may hold up to `max_package_mb` (200 MB) as uploaded and four times that once
unpacked; the number of athletes without photos and scans is not limited by their size
(text packs well, and a package of text alone is as valid as one with files).

API: `POST /api/v1/exchange/import/preview` (multipart `file` + `passphrase`) returns a
token and the preview; `POST /api/v1/exchange/import/commit` with
`{"token", "actions": {"<source id>": "create|update|skip"}, "columns", "target_member_club_id"}`
answers with the counts of the package. A row of the preview may carry `duplicates` and
`hidden_match` (a match the viewer may not see, without any data), `same_rows` (earlier rows of the
package that look the same) and `confirm_token`. A row that matches an athlete also says whom else
it looks like when it is created all the same (`create_duplicates`, `create_hidden_match`,
`create_same_rows`). A chosen row that looks like somebody
else needs its token in `confirm_duplicates` (or `"confirm_duplicate": true` for all):
otherwise the answer is 409 and nothing is imported.

Every attempt at an import is audited (`import`, entity `exchange`); the import is
listed in the admin tab.

## Package format (version 1)

A `.gce` file is a zip archive, optionally wrapped in an encryption envelope.

```
manifest.json     format "scm-exchange", format_version 1, encrypted flag,
                  source installation {id, name}, exporter, created_at, columns
                  (key + label), file categories, counts, entries {name: sha256}
athletes.json     [{source_id, values: {column: formatted text},
                    data: {handler key: raw values}, files: {handler: {category: path}}}]
files/00001.jpg   photos and scans (JPEG or PDF only)
```

Encrypted envelope: `GCE1` magic, 2-byte header length, a JSON header (scrypt
parameters, salt, nonce) and the zip encrypted with AES-256-GCM; the key is derived
from the passphrase with scrypt (n=2^15, r=8, p=1); the magic and header are
authenticated data, so a modified header or body is rejected.

Checks on import: entry names must match the fixed layout (no paths, no `..`, no
directories; prevents zip-slip), no duplicates, at most 5000 entries, total unpacked
size at most four times `SCM_EXCHANGE_MAX_PACKAGE_MB`, compression ratio at most
200:1 (zip bombs), SHA-256 of every entry against the manifest (tampering), a known
format version, and scrypt parameters within safe bounds (an attacker cannot make the
server spend unbounded memory).

## Installation id

Each database gets a ULID on first use (`exchange_installation`). It is written into
every package and is how the receiving side recognises athletes it imported before. It
is shown in the admin tab. A restored backup keeps the id; a fresh database gets a new
one.

## Settings

| Variable | Default | Meaning |
|----------|---------|---------|
| `SCM_EXCHANGE_MAX_PACKAGE_MB` | `200` | Largest package accepted for import. |
| `SCM_EXCHANGE_IMPORT_YIELD_EVERY_SECONDS` | `1.0` | How often a running import stands still between two rows to let other writers in. |
| `SCM_EXCHANGE_IMPORT_YIELD_SECONDS` | `0.12` | For how long. Somebody who waits for SQLite's write lock looks again every 0.1 s at the longest, so less than that lets nobody in; `0` switches the pause off. |

The import ends with a `DELETE … RETURNING` statement, so SQLite 3.35 (March 2021) or
newer is required; the application refuses to start on an older one. Python 3.12 from
python.org or installed by uv is built with a newer SQLite, and so is the Docker image
(`python:3.12-slim`: SQLite 3.46.1 on Debian 13, checked 16.12.2026).

## For module authors: `exchange.field_handler`

A module makes its data exchangeable by contributing `FieldHandler` objects
(`app/modules/exchange/extensions.py`) to the extension point `exchange.field_handler`:

```python
ModuleSpec(
    ...,
    extensions={"exchange.field_handler": [HANDLER]},
)
```

A handler names the permission resource it reads and writes, the report column keys it
can import, optional file categories, and four callables: `export` (raw values and
files of one athlete), `preview` (current vs incoming rows), `apply` (write through the
module's own service, returning applied / proposed / skipped / error) and `writable`.
Handlers of modules that are switched off for the club, or not installed, are skipped.
Importing `app.modules.exchange.extensions` does not load the exchange module itself,
so a module can ship its handler whether or not `exchange` is installed.

Each handler's writes are atomic per row: `apply` runs in a savepoint of its own. A
handler that returns `error` gives up only what it wrote for that row (files it stored
through `xc.storage` are removed); one that raises is treated the same way, logged by
the exception's type only and counted as `error`. The other handlers of the row keep
their writes, and the row counts as updated when any of them applied. The exception is
the `creates_athlete` handler on a new athlete: its failure gives up the whole row. An
error of the database or the session itself still stops the import.

Handlers shipped: athletes (core fields + photo, contacts, consent + scan, identity
document), regalia (current belt and sport ranks), medical (current certificate + scan)
and insurance (latest policy + scan).
