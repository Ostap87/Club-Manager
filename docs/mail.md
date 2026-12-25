# Mail (`app.modules.mail`)

The mail module ("Електронна пошта") connects a work mailbox — Gmail, Outlook / Microsoft 365,
ukr.net, i.ua or any IMAP/SMTP server — to the application. Messages are synced in the
background and shown in a three-pane page (mailboxes and folders, message list, reading
pane). Users reply, forward and write new messages with attachments, including documents
of an athlete they may read. Messages are linked to athletes and helpers by e-mail
address, so the athlete profile shows the correspondence ("Листування").

The module talks to the mail server with the Python standard library (`imaplib`,
`smtplib`); no third-party mail service is involved.

## Connecting a mailbox

"Електронна пошта" → "Підключити скриньку" (`/mail/mailboxes/new`). Choose the provider; the server
names, ports and security are filled in from the preset. Enter the address and the
password, save. The application checks the connection in the background and starts the
first sync at once.

The settings page then shows one status at the top (`mail/_test.html`): after a save
(`?saved=1`, no "saved" toast) "Збережено. Перевіряємо…", then "Збережено. З'єднання
працює" or "Збережено, але перевірка з'єднання не вдалася" with the reason; for Gmail and
an authentication error, "Gmail не прийняв пароль…" with a link to the manual section on
app passwords (`/help/mail#s2`). "Перевірити з'єднання" runs the check again. The check
tests receiving (IMAP) and sending (SMTP) separately, even when one of them fails, and
shows a line for each ("працює", "не перевірялося", or the reason with a hint); the
stored `test_result` is `imap=<code|ok|-> smtp=<code|ok|->` (codes only). When letters
are waiting in the queue, a passed check says they will now be sent. The login
and the server fields are shown only where they are needed: the login for "Інший
сервер", the servers for every provider but Gmail (hidden server fields are disabled, so
they are not sent).

### Gmail: an app password, step by step

Gmail does not accept the normal account password from mail programs. Use an **app
password**:

1. Open your Google Account → **Security**.
2. Turn on **2-Step Verification** if it is off (app passwords exist only with it).
   Without it the App passwords page says "Це налаштування недоступне для вашого
   облікового запису" ("The setting you are looking for is not available for your
   account").
3. Open **App passwords** (Security → 2-Step Verification → App passwords, or search
   "App passwords" in the account settings, or open
   `https://myaccount.google.com/apppasswords`). Google asks you to confirm it is you
   (a prompt on your phone or a passkey) before it shows the page.
4. Enter a name, for example "Sport Club Manager", and create the password.
5. Google shows a 16-character password once. Copy it into the "Пароль додатка від
   пошти" field (spaces do not matter: whitespace is removed) and save. For the Gmail
   preset a password of any other length is refused at the save ("Пароль додатка
   Google має рівно 16 символів…"): it is the normal account password or a typo, which
   Gmail would only refuse at the connection check.

Notes:

- If your Gmail settings still show an IMAP switch (Settings → "Forwarding and
  POP/IMAP"), make sure IMAP is enabled.
- Google Workspace accounts: the administrator of the domain can forbid app passwords
  or IMAP. Then the connection fails with "Невірний логін або пароль".
- Revoking the app password in the Google Account disconnects the application at once
  (status "Невірний логін або пароль"); create a new one and enter it in the mailbox
  settings.
- Gmail saves sent messages in "Sent" itself, so the option "Зберігати копію
  надісланого" is off for this preset.

#### How Gmail looks in the application

Gmail is not a classic IMAP server: a message has labels, and every label is a folder.

- Folders are recognized by their IMAP flags, so they work in any account language
  (tested with Ukrainian names: "[Gmail]/Надіслані", "[Gmail]/Уся пошта", ...).
  "[Gmail]/Важливо" and "[Gmail]/Із зірочкою" are shown as ordinary folders with the
  "[Gmail]/" prefix.
- The same message is listed in every folder whose label it has: a message you send to
  yourself appears in "Вхідні", "Надіслані" and "Архів" (= "All Mail"), and a starred
  one also in "Із зірочкою". These are not duplicates on the server.
- "В архів" removes the Inbox label (the message stays in "Архів"); "У кошик" moves it
  to Gmail's Bin, which also removes it from "Архів". Archiving or marking in Gmail web
  shows up in the application with the next sync, and the other way round.
- Gmail counts in the web interface are larger than in the application after the first
  sync: only the last 90 days are taken (`SCM_MAIL_INITIAL_DAYS`).

### Presets

| Preset | IMAP | SMTP | Copy to "Sent" |
|---|---|---|---|
| Gmail | `imap.gmail.com:993` SSL | `smtp.gmail.com:465` SSL | by Gmail |
| Outlook / Microsoft 365 | `outlook.office365.com:993` SSL | `smtp.office365.com:587` STARTTLS | by Outlook |
| ukr.net | `imap.ukr.net:993` SSL | `smtp.ukr.net:465` SSL | by the application |
| i.ua | `imap.i.ua:993` SSL | `smtp.i.ua:465` SSL | by the application |
| Інший сервер | as entered | as entered | by the application |

The values are pre-filled and can be changed under "Сервери". Provider settings change
over time: if a preset stops working, check the provider's help pages for the current
IMAP/SMTP servers.

- **Outlook / Microsoft 365**: Microsoft disables password ("basic") authentication for
  IMAP and SMTP in favour of OAuth. This module supports only login with a password, so
  it works with a Microsoft account only where password login is still allowed (for
  example, an organisation whose administrator allows it). OAuth is not implemented.
- **ukr.net, i.ua**: the mailbox settings of these services have an option for access
  by mail programs (IMAP) and, on ukr.net, a separate password for external programs.
  Enable access and use that password; see the provider's help for the current steps.

## Privacy

A mailbox belongs to the user who connected it.

- Only the owner sees the mailbox, its messages and attachments. Other coaches, other
  admins and the super-admin do **not** see it — not in the UI, not in the API, not on
  the dashboard. Admin rights do not bypass this.
- The owner shares a mailbox with chosen users of the same club ("Доступ",
  `/mail/mailboxes/{id}/access`):
  - `read` ("лише читання"): read messages and download attachments;
  - `write` ("читання та надсилання"): also reply, forward, write, mark as read or
    flagged, archive and delete.
- Only the owner changes the settings, the password, the shares, or disconnects the
  mailbox. Grantees cannot reshare. Revoking takes effect at once.
- Anything the actor may not see answers **404** (no existence leak); a change by a
  read grantee answers **403**.
- Permission resource `mail` (levels `read` / `write`, no `propose`). Coaches start at
  `none`: the menu item is hidden and every page and API route answers 403. `read`
  lets a user see their own and shared mailboxes; `write` is needed to connect a
  mailbox and to send. Admins have `write`. With the module disabled for the club,
  every route answers 404.

### Passwords

- The password is encrypted with Fernet under a key derived (HKDF) from the
  application secret key, like the 2FA secrets. It is never shown again, never returned
  by the API, never written to the log or to the audit log.
- The secret key is `data/.secret_key` (or `SCM_SECRET_KEY`). After restoring a backup
  **without** that key the stored passwords cannot be decrypted: the mailbox shows
  "Потрібно ввести пароль" and syncs again after the owner enters the password.
- Disconnecting a mailbox deletes its local copy (messages, attachments, links), clears
  the password and revokes the shares. Nothing changes on the mail server. Unsent letters
  and their files go too, for good: the page says how many, and its form names each of
  them. When there is another one by the time of the click, nothing is deleted. The API
  wants them named too, `?letter={id}` for each; otherwise it answers 409
  `mail.error.disconnect_unsent` with the ids of all of them in `letters`. While a letter
  is being sent, the answer is `mail.error.disconnect_sending`; one left like that by a
  program that stopped counts as unsent after 15 minutes.

## Sync

The dashboard shows each accessible mailbox's last successful IMAP sync, a safe
explanation of any connection problem, and the number of outgoing letters still
waiting (queued or sending, not accepted or permanently failed). An unknown sync
time is not replaced with the time of a connection test or retry.

The `mail.sync` job runs every `SCM_MAIL_SYNC_MINUTES` minutes (default 3, 2–30). A
request that needs the server (opening a message, sending, a test, a new mailbox) also
starts the work in the background at once.

Per mailbox and run:

1. Local changes (read, flagged, moved, answered) are written back to the server.
2. Folders are mapped to roles: IMAP SPECIAL-USE flags first, then well-known names
   (English and Ukrainian: "Sent", "Надіслані", "Кошик", ...). One folder per role.
3. Each folder is synced incrementally by UID. A changed `UIDVALIDITY` drops the
   folder's local copy and syncs it again. The first sync takes only the last
   `SCM_MAIL_INITIAL_DAYS` days (90) and at most `SCM_MAIL_INITIAL_MAX` messages (500)
   per folder. Flags of recent messages are refreshed; messages deleted on the server
   disappear.
4. Only headers are downloaded at first. A body is downloaded when the message is
   opened; the newest `SCM_MAIL_PREFETCH_BODIES` (20) inbox messages are prefetched.
   Attachments are downloaded only when requested. Messages larger than
   `SCM_MAIL_MAX_MESSAGE_MB` (25) are not downloaded.
5. Queued messages are sent (see below).

Errors: network timeouts (`SCM_MAIL_TIMEOUT_SECONDS`, 30) and server errors are retried
with backoff (2, 5, 15, 30, 60, 120, 240 minutes). A failing mailbox never blocks the
others. A rejected login stops the mailbox until the owner enters the password again.
The mailbox list and the settings page show the status; only an error code is stored,
never the server's reply. When no letters come to a mailbox that the super-administrator may
open (their own or shared with them, receiving on), the program tells them so (one notice for all such
mailboxes, without an address); a mailbox of somebody else is only its owner's matter.

One folder or one change that the server refuses permanently (a folder deleted in
another mail program, a refused move) is skipped and the rest of the mailbox keeps
working; the refused change is undone locally. Each folder is saved separately, so a
long first sync keeps its progress. Mailboxes of a club with the mail module switched
off, or of a user whose account is no longer active, are not synced.

## Sending

Compose ("Написати"), reply, reply to all and forward. Attachments: uploaded files (up
to 10 per message) and, when writing from an athlete profile, the athlete's documents
that the user may read (consent document, medical certificate, insurance policy, each
through its own permission and module). The mailbox signature is added. The whole
message is limited to `SCM_MAIL_MAX_SEND_MB` (20) MB, at most 100 recipients.

Messages are queued ("у черзі") and sent by the background worker over SMTP. A
temporary error retries with backoff (up to `SCM_MAIL_MAX_ATTEMPTS`); a permanent one
shows "помилка" with a "Повторити" button. After sending, a copy is saved in "Sent"
unless the provider does it itself (Gmail, Outlook), and "Sent" is refreshed.

Each letter in the outbox (the unsent ones, and those sent during the last 24 hours; the
ones that wait for a person come first) shows one of four states, the recipients and what happens next:

- **"У черзі"** — waiting. When the mailbox cannot log in (a rejected IMAP or SMTP login,
  e.g. SMTP 535, or an unreadable stored password), the letter is *held*: it shows the
  reason with a hint, "Програма надішле його автоматично, щойно підключення запрацює"
  and, for the owner, the link "Перевірити підключення скриньки" to the connection check.
  A refused SMTP login does not count as an attempt; the letter goes out by itself, once,
  after the password is fixed. A temporary error shows the time of the next attempt.
- **"Сервер прийняв лист"** — the SMTP server accepted it; this does not prove that it
  reached the recipient's inbox (the page says so).
- **"Помилка"** — not sent automatically any more; "Повторити" puts the same row back in
  the queue (a guarded update: a second click or a concurrent retry is a no-op, no second
  letter). A possibly sent letter (`unconfirmed`) needs a confirmation (the web form asks;
  the API answers 409 `mail.error.retry_unconfirmed` without `?confirm=true`).
- **"На паузі"** (`paused`) — the address, the login or the receiving server of the mailbox
  was changed. The cached copy of the mailbox is dropped then (when only the address
  changed it stays), but the unsent letters exist nowhere else: they are kept with their
  files and never go by themselves. A letter on its way at that moment ends as the old
  account ends it; if it has to be tried again, it is paused too.

The button of a failed or paused letter names the address it goes from, and the click is
good for that address only (`sender`): from a page opened before the change it sends
nothing. The letter form does the same: a letter written before the address changed is
shown again with the new address and its text. The API asks for `?confirm=true` for a paused letter (409
`mail.error.retry_paused`). "Відкрити як новий лист" (`/mail/compose?letter={id}`) fills
the form with the letter and its files; the new letter replaces the old one in the same
transaction. If the old one was queued, sent or replaced meanwhile, the form comes back
with what was written, and sending it makes one more letter. The hidden copy is shown to its author only, and documents of an athlete are
offered only to those who may read them.

Whoever changes the letters of a mailbox together with its settings (a save, a retry, a
new letter, disconnecting, the worker that sends) locks the row of the mailbox first and
reads it again, then the letters (`sync.lock_mailbox`). So a save comes wholly before or
wholly after, and no two of them wait for each other. A refusal gives the lock back at once
(`service._gives_back`), not when the request ends. Nothing is locked while a mail server
is asked: a local change (read, flag, move) is written down as done after the answer, one
letter at a time, and one made meanwhile stays for the next run. What the old settings came to (a
refused login, an error, "works") is not written on the ones saved meanwhile.

What a new password does is said in the mailbox form before it is saved
(`MailService.unsent_letters`): how many letters go by themselves and how many stay. The
rule is `goes_after_login_fix`: the queued ones go; the failed and the paused ones wait
for a click, as the page says beside each of them.

Reasons come from `app/core/mail_errors.py`: a stored code (never server text) maps to a
category with a hint (`mail_error.hint.*`, e.g. SMTP 535 → "Сервер відхилив вхід.
Перевірте адресу та пароль додатка."). Administrators also see the technical code
("SMTP 535", "IMAP AUTHENTICATIONFAILED"); the API's `smtp_code` is likewise filled only
for them. The mailbox status "Налаштовано" (`ok`) and the number of queued letters are
shown in the mailbox list.

A message is never sent twice automatically. If the connection drops while the message
is on its way, or the app is restarted in the middle of a send, the message shows
"помилка" with the note that it may have been sent: check "Sent" before pressing
"Повторити". Line breaks in the subject are replaced with spaces.

"Написати" from an athlete profile fills in the athlete's e-mail (when the user may read
contacts) and links the sent message to the athlete. The helper page has a "Написати"
button for helpers with an e-mail (a Jinja global `mail_compose_link`, installed at
startup and checked with `is defined`, so the helpers module works without mail).

## HTML security

Incoming HTML is untrusted.

- Sanitized with `nh3` (an allow-list): no scripts, event handlers, forms, frames,
  `<style>`/`<link>`, SVG, `javascript:` / `vbscript:` / non-image `data:` URLs, CSS
  `url()` / `expression()` / `@import`. Only absolute `http(s)`, `mailto:` and `tel:`
  links; they open in a new tab with `rel="noopener noreferrer"`.
- Remote images are blocked by default (tracking pixels): a placeholder is shown with
  "Показати зображення". Inline `data:` raster images are shown.
- The message is rendered in a sandboxed `<iframe>` (no `allow-scripts`, no
  `allow-same-origin`) from its own URL `/mail/messages/{id}/body` with a strict CSP:
  `default-src 'none'; img-src data:` (plus `https: http:` only after "Показати
  зображення"), `style-src 'unsafe-inline'`, `frame-ancestors 'self'`, `sandbox`.
- Attachments are served with `Content-Disposition: attachment`, type
  `application/octet-stream`, `X-Content-Type-Options: nosniff` and a sandbox CSP.
- Plain-text messages are escaped; links become clickable.
- Headers in RFC 2047 encodings (UTF-8, KOI8-U, Windows-1251, ...) are decoded; broken
  encodings and malformed MIME do not stop the sync.

Images embedded with `cid:` (inline attachments) are not displayed.

## Links to people

A synced message is linked automatically to athletes and helpers of the club whose
e-mail appears in From / To / Cc. A user with write access can link a message to an
athlete by hand. A link is shown only when the viewer may see that person: the athlete
through the athlete visibility and the `athlete.contacts` permission, the helper through
the helpers privacy rules. A grantee of the mailbox who may not see the athlete sees the
message without the link.

The athlete profile section "Листування" (extension point `athlete.profile_section`,
resource `mail`) lists linked messages from the mailboxes the viewer may read. Messages
linked automatically by address are listed only for viewers with `athlete.contacts`.

## Search and actions

Local search over subject, sender, recipients and text of the current mailbox, safe for
Cyrillic (case-insensitive with `casefold`, done in Python because SQLite `lower()` is
ASCII-only). Filters: unread, flagged. Actions: mark unread, flag, archive, move to trash,
back to inbox; they are applied locally at once and written to the server by the worker.

A letter carries the list it was opened from (`router.ListPlace`: mailbox, folder, search,
filters, offset) through its links and forms, so "До списку" and every action come back to
the same page and row (`#m-<id>`). The state is parsed into known, checked parts and never
used as an address. With "unread" or "flagged" on, the letter just read (or unmarked) stays
in its row (`keep`) and says why it is still there.

## Cache and retention

`mail.cleanup` (daily, 03:40) drops cached bodies and downloaded attachments of messages
older than `SCM_MAIL_CACHE_DAYS` (365; 0 keeps everything). They are downloaded again
when opened. Attachments live in the storage area `mail`. The same job deletes files of
that area that no message refers to any more (messages deleted or moved on the server,
uploads of dropped unsent messages), once they are older than a day.

## Audit

Recorded: mailbox connected, disconnected, settings changed (names of the changed
fields; "password" when it was changed), access shared and revoked, a message queued
(number of recipients, size, number of attachments), a message moved to trash, a manual
retry (`mail_retry`, whether a possibly sent letter was confirmed), an unsent letter of
somebody else replaced by a new one in a shared mailbox (`mail_rewritten`: whose it was) and the result of a
connection test (`mail_test`: the IMAP and SMTP codes only; a background test is
recorded without a user). Never recorded: subjects, addresses, message text,
attachments, passwords, server replies.

## Settings (`SCM_MAIL_*`)

See `.env.example`: `SYNC_MINUTES`, `INITIAL_DAYS`, `INITIAL_MAX`, `BATCH`,
`PREFETCH_BODIES`, `MAX_MESSAGE_MB`, `MAX_SEND_MB`, `CACHE_DAYS`, `TIMEOUT_SECONDS`,
`MAX_ATTEMPTS`, `FAKE_SERVER`.

`SCM_MAIL_FAKE_SERVER=true` (only with `SCM_ENV=dev` or `test`) replaces IMAP/SMTP with
an in-memory server with a few sample messages; any login is accepted. It is used by the
end-to-end test and for trying the module without a mailbox. It is ignored in
production.

## API

`/api/v1/mail/...` — never returns passwords; server settings only to the owner.

| Method | Path | |
|---|---|---|
| GET | `/presets` | provider presets |
| GET, POST | `/mailboxes` | visible mailboxes; connect |
| GET, PATCH, DELETE | `/mailboxes/{id}` | owner: settings, disconnect (`DELETE ?letter={id}` for each unsent letter); `category` of a problem, and for the owner `test_imap` / `test_smtp` of the last check |
| POST | `/mailboxes/{id}/test` | queue a connection test (202) |
| GET | `/mailboxes/{id}/folders` | folders with counters |
| GET | `/mailboxes/{id}/messages?folder=&q=&unread=&offset=&limit=` | message list |
| GET, PATCH | `/messages/{id}` | message with text, attachments, links; `seen`, `flagged` |
| POST | `/messages/{id}/move` | `inbox` / `archive` / `trash` |
| GET | `/attachments/{id}` | the file, or 202 while it is downloaded |
| POST | `/mailboxes/{id}/send` | queue a message (202) |
| GET | `/mailboxes/{id}/outbox`, POST `/outbox/{id}/retry[?confirm=true]` | send queue: `status`, `state` (queued / accepted / error / paused), `to`, `category`, `held_by_mailbox`, `auto_retry`, `next_attempt_at`, `smtp_code` (administrators only) |
| GET, POST | `/mailboxes/{id}/shares`; DELETE `/shares/{id}` | owner: access |
| POST | `/messages/{id}/links`; DELETE `/links/{id}` | manual links |
| GET | `/unread` | unread count in visible inboxes |

The sanitized HTML is served only to the frame (`/mail/messages/{id}/body`).

## Demo data

`seed-demo` adds a mailbox "Клуб (демо)" owned by the admin with about 20 messages in
Inbox, Sent and Archive (one HTML message with a remote image), one linked to the first
demo athlete. It never connects anywhere (sync is off, no password).

## Limitations

- Password login only: no OAuth (Gmail with an app password works; Microsoft accounts
  mostly need OAuth).
- No drafts saved on the server, no rich-text editor (messages are sent as plain text),
  no IMAP IDLE (new mail arrives with the next sync run).
- `cid:` inline images are not shown.
- Search is local: it covers only messages already synced (the initial window).
- Forwarding sends the original text only; the original's attachments are not attached
  again (add them by hand).
- An attachment that was not downloaded yet: the first click shows "готується" and the
  file is downloaded by the next background run; click again a moment later.

## Tested against a real Gmail mailbox (2026-12-13)

Gmail account with 2-Step Verification and an app password, preset "Gmail", Ukrainian
account language. Checked: connect (wrong password → "сервер не прийняв логін або
пароль" in about 3 s, then "З'єднання працює."; first sync about a minute after
connecting); folder roles with Ukrainian names; initial and incremental sync (plain,
HTML with a remote image, Cyrillic subject, Cyrillic attachment name, a 6 MB attachment,
a `Date:` ten years ahead) with counts equal to Gmail's for the 90-day window; reading
(remote image blocked until "Показати зображення", attachment bytes and Cyrillic file
name correct); flags and moves both ways; sending, reply and forward (one copy in
"Надіслані", reply threaded in Gmail, original marked answered, clean headers and MIME);
revoked app password ("Невірний логін або пароль" within a minute, sync stops, a new
password resumes it); server unreachable (status "Помилка зв'язку", the rest of the
application works, a message queued meanwhile is sent once about 3 minutes after the
connection is back); sharing with a coach (404 without access, read-only cannot send or
mark, read and send can); no password in logs, database (sealed `m1:`), API or audit.
Two bugs found there are fixed (see the changelog). The app password works with or
without the spaces Google shows.
