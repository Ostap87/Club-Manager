# Notifications: Telegram and e-mail setup

The notifications module sends reminders (birthdays, tournaments, expiring medical
certificates, insurance and memberships, membership debts, team departures, equipment to
return, custom dates,
medal congratulations) to:

- **in-app**: the `/notifications` page of each user. It always works and needs no setup.
- **Telegram**: club groups and channels, and the personal chats of users who linked
  their Telegram account.
- **e-mail**: club addresses, extra addresses in a rule, and users who chose e-mail.

Telegram needs a server setting: the bot token is an environment variable only
(`SCM_NOTIFY_*`, in `.env` or the container environment), never stored in the database,
shown in the UI or written to the logs. E-mail is set up either by the super-administrator on
Settings -> "Зв'язок" -> "Автоматичні листи" (`/admin/club-mail`; the password is stored
encrypted with a key derived from the application secret and is never shown again) or
with `SCM_NOTIFY_SMTP_*` in the environment, which then wins and makes the page
read-only. The same mail sends the core's own letters (password reset, through the
`core.mailer` extension point). The module also registers the core's
`core.reset_channel`: a person with a linked private Telegram chat gets the same
single-use password reset link (and the "password changed" notice) there as well, next to
the letter. A chat id that is not a private chat (groups and channels have negative ids)
never receives it. A link code is given only for the account's current password (a
borrowed session must not add a recovery channel). Linking a chat with `/start CODE`
works in a private chat only (in a group the code stops working) and is reported by a
letter to the account's address, if it has one. Unlinking, linking another chat or
`/stop` from a cabinet's chat cancels the reset links already sent. Which chats
and addresses receive what is club data, set up in the UI by an admin.

## How sending works

Nothing is sent from a web request. Background jobs do the work in the app process, and
`python -m app.cli jobs list` shows them:

| Job                            | Schedule        | What it does                                              |
|--------------------------------|-----------------|-----------------------------------------------------------|
| `notifications.daily_scan`     | every 15 min    | Queues the reminders of enabled rules whose time has come.  |
| `notifications.dispatch`       | every 2 min     | Sends queued deliveries and retries failed ones.           |
| `notifications.telegram_poll`  | every minute    | Reads bot messages: `/start CODE` (linking), `/chatid`, `/stop`. |

**One update loop for the bot.** `notifications.telegram_poll` is the only reader of
`getUpdates`; other modules do not poll. Each update goes to every handler registered
at the extension point `telegram.update_handler`, in their `order`:

- notifications (order 10): `/start CODE`, `/chatid`, and `/stop` from the chat of a
  personal cabinet (see [Personal cabinets](#personal-cabinets));
- the Telegram module (order 50): chats the bot was added to (`my_chat_member`), private
  conversations and group messages; see [telegram.md](telegram.md).

The poll asks Telegram for the update types the handlers need (`allowed_updates`). An
update that fails in one handler still reaches the others, and the offset still moves on.

A module that knows whether a person has blocked the bot says so at `telegram.chat_closed`
(`(session, chat_id) -> bool`); «Це не я» does not link such a chat again.
A `/start CODE` that no handler takes gets one and the same answer, whether the code is
unknown, used or expired. After 5 of them in an hour the chat is told so once, and for an
hour its codes are neither looked up nor answered; ordinary messages still arrive. The
count is kept in the memory of the process (a restart forgets it). A handler
that answered a command marks the update as handled (`update.handled`), so that the poll
loop does not answer it a second time.

- **Once only.** Each reminder has a de-duplication key (rule, item, date, channel,
  recipient), so it is sent once even though the scan runs many times a day.
- **The club's clock.** A rule's send time and "today" are counted in the club's own
  time zone: the club option "Часовий пояс клубу" (Settings -> Система -> Загальні
  налаштування); `SCM_TIMEZONE` is only the zone of a club that did not choose one. Changing
  the zone in the middle of a day sends nothing twice (the key above). Moving the club
  east can send the next day's reminders earlier than usual (the new day has already
  begun there). A day whose send time had not come before the move and is over after it
  is not lost: the scan remembers the latest day it did for each rule
  (`reminder_rule.scanned_on`) and, when the day before today is missing, sends that
  day's reminders at once ("1 день тому"; the date is in the text). Only
  that one day is caught up: after the module, a rule or the server was off for longer,
  old reminders are not sent. Notices of the cabinets that already wait for the end of
  the quiet hours keep the wake-up time counted in the old zone.
- **A last day.** What reminds of an event has `notification_delivery.last_day`, the last day
  (the club's) it still says something: a tournament, a team's departure, a birthday, a
  reminder of the club's own with its date, equipment before its day of return, the answer
  about a tournament (its end), a test message (the next day). After it the delivery is
  cancelled ("No longer relevant") and not sent. A notice of a changed training is not sent
  once the training is over. Everything else has no last day: a debt, a certificate, an
  insurance or a membership that ends or has ended, equipment not returned, answers and
  messages of the club, the notice before deleted records go for good. What goes out a day
  or more after it was written says of which day it is; the reminder of a rule does not need
  it, its words are made again (below).
- **Retries.** A failed delivery is retried after 1, 5, 30, 120 and 720 minutes, up to
  `SCM_NOTIFY_MAX_ATTEMPTS` (default 5).
- **Permanent errors are not retried:** Telegram 400 / 403 (bad chat id, bot blocked or
  removed) and an e-mail address the server refuses.
- **"Retry" button.** The delivery log in Settings -> Зв'язок -> Сповіщення has it to try
  again after you fix the cause.
- **Run a job by hand:** `python -m app.cli jobs run notifications.dispatch`.
- **Access is re-checked when sending.** A rule saved by a coach keeps working only while
  that coach is an active member of the club with the `notification` permission, may read
  what the reminder kind shows (e.g. `medical` for expiring certificates), and still coaches
  the rule's member club and every chosen group/channel. Otherwise the scan skips the rule
  (with a warning in the server log), and its already-queued deliveries get the status
  "Скасовано" (`cancelled`, "Access revoked") instead of being sent. The same happens when
  a rule is disabled or deleted after queueing, or a user recipient left the club or lost
  access. A rule saved by an admin is not affected; an admin who edits a coach's rule
  becomes its author. The rules page says it next to a rule that is silent for this reason.
  A coach from whom the tab "Боржники" is hidden (the interface settings) hears of no debts,
  cannot make a rule about them, and one he made before is silent, also for its groups.
- **A debt is worked out again when sending.** A reminder of a debt may wait: a retry, the
  quiet hours, a long queue. Right before each attempt its text is made again from what the
  person owes at that moment, in every currency. Nothing is owed: it is cancelled
  (`Nothing is owed any more`). The membership it is about is paid, deleted or begins on
  another day, but something is still owed: it is cancelled only when that debt was told, or
  another reminder tells it, now or on a day ahead (`The debt has a reminder of its own`);
  otherwise it becomes the reminder of the latest unpaid membership whose day has come, with
  the actual sum. A membership whose day is still ahead does not hide an older debt. The rule is not about the
  athlete any more, or the module of the memberships is off: `No longer relevant`. A coach
  who does not work with the athlete any more does not get the sum (`Access revoked`). A
  cancelled reminder of a debt gives its de-duplication key back, so a debt that returns, or
  a rule switched on again the same day, is not lost; a reminder that was sent is not
  repeated, also when the days of the rule are changed. A membership that was told and whose
  first day is then moved later by no more than the days of the rule is not told again; moved
  further, it is told once more on its new day. The exception is a deleted or
  switched-off member club (below).
- **So is every other reminder of a rule.** Right before each attempt the same queries as
  the scan's say what there is now (`rules.items_now`), for the staff, groups and addresses
  and for the cabinets, on every channel (`delivery.reminder_now`):
  - it is still so: the words are made again, with today's number of days, name, place;
    "2 дні тому" when the day went by meanwhile;
  - it is gone: cancelled with the reason, e.g. `The certificate is replaced or deleted`,
    `The thing is returned`, `The departure is cancelled or over`; the athlete left or the
    rule is not about them any more: `No longer relevant`;
  - it has another day, and the rule's day to tell it is ahead: cancelled (`It has another
    day now and a reminder of its own`), the scan tells it then;
  - it has another day, and the rule's day to tell it has come or is over (a tournament
    brought forward, a new certificate that ends soon too): the scan might never tell it, so
    this reminder does, with the de-duplication key of the new day. Whoever comes second is
    cancelled, so nothing is told twice.

  Whoever is not a recipient of the rule any more does not get what waited: `Not a recipient
  of this reminder any more`. That is an address, a user or a group taken out of the rule, a
  destination switched off, a user who unticked the kind or the channel or has another
  address now. It is compared as the scan does it, by the channel and the address, with the
  list of recipients read once for a run of the queue. Added again, they are told if the scan
  still finds it due. The cabinets are asked for their own settings instead.

  A cancelled reminder gives its key back here too, with the same exception. A
  congratulation on a medal is compared with the result: corrected, it names the present
  place; deleted or no medal any more, it is not sent. What was sent already is not taken back
  or corrected. Letters of a broadcast, answers and announcements are not reminders of a rule
  and keep their words.
- **From which day a rule about debts reminds.** A debt is told on its reminder day (N days
  after the membership begins) and up to 31 days after it, when it was found late. A rule
  that is created enabled, switched on, restored from the deleted ones or changed to this
  kind takes only the debts whose reminder day is that day or later
  (`reminder_rule.effective_from`). The reminder day decides, not the day of the entry: a
  membership entered late or a corrected price is told when its reminder day is not
  earlier; one entered with an old start, whose reminder day was before, counts as missed.
  "Нагадати й про пропущені борги" on the form (`include_missed` in the API) also takes
  the missed ones of the last 31 days: first the number of people and reminders is shown
  (in the API: 409 `missed_debts`), saving again or `confirm: true` accepts it. The
  numbers are "at least": accounts the person may not see are not counted. Another number
  of days in a rule that is on moves the first day by as much, so the same memberships stay
  new; the other changes do not move it. A debt whose new reminder day is then more than 31
  days ago is not told (the days lowered from 60 to 5, a membership from 50 days ago): look
  at the tab "Боржники" after such a change. A rule that was on before 1.5.1 has no such day
  and works as before until it is switched off and on. Two limits: when the whole module
  (or the member club) was off and is on again, the rules stayed on, so the debts of up to
  31 days are still told; a downgrade to a version before 1.5.1 drops the first day, and
  the rules take the debts of the last 31 days again.
- **A deleted or switched-off member club is silent.** A member club (a branch) that
  lies in the trash or has "Активний" unticked produces no scheduled reminders:
  - a rule limited to it queues nothing, for staff recipients and for cabinets alike;
  - a group, channel or address that belongs to it receives nothing, from any rule;
  - a rule for all clubs does not report on the athletes and teams of a switched-off
    club. The athletes of a deleted club count as athletes without a club, as everywhere
    else, and such a rule still reports on them to the staff: to administrators and to
    the rule's general groups and addresses, not to the coaches of the deleted club;
  - the personal cabinets hear nothing on behalf of a deleted or a switched-off club:
    a rule for all clubs with the cabinets switch on does not remind the parents and
    athletes of a club that is in the trash, although administrators still get the
    report;
  - a club that is both switched off and deleted counts as deleted. Deleting a
    switched-off club therefore brings its athletes back into the administrators'
    reports of a rule for all clubs (as athletes without a club); the cabinets stay
    silent, and so do the club's own rules and destinations. Restored, it is switched
    off again until "Активний" is ticked;
  - the congratulation on a medal follows the same rule as the staff's reports.

  What was queued before is checked again right before sending. If the rule's member
  club, the member club of the destination or, for a cabinet's reminder, the member club
  of the athlete was deleted or switched off meanwhile, the delivery gets the status
  "Скасовано" with the reason `Member club deleted` or `Member club switched off` in the
  delivery log; it is not sent and not retried. The notice of an announcement addressed
  to such a club is cancelled with the same reason. Restoring the club from the trash or
  switching it on makes its rules work again from the next scan: what is due that day
  and was not queued is queued, what was cancelled is not sent again. The rules page,
  the rule form and Settings -> Зв'язок -> Сповіщення show "Клуб вимкнено: нагадування не
  надсилаються" (or "Клуб видалено: …") next to such a rule or destination (on the rules
  page also under a rule for all clubs that sends to a group or address of such a
  club), and the form keeps the club selected. Not scheduled reminders, so not affected:
  the test message of a destination, the notice about a message from a cabinet or a
  waiting change request, the club's answer and a decision on a change request. The
  decision is one helper, `app/modules/notifications/clubs.py`; the rest of the
  application keeps its own meaning of a switched-off club (its athletes and coaches
  stay).

  **Limit.** A delivery that a rule for all clubs has already queued for a staff
  recipient (a user, a general group or an address) is not checked again against the
  member club of the athlete it is about: the delivery does not record that club. If
  the club is switched off after the scan, such a reminder still goes out, normally at
  the next dispatch (within about 2 minutes), but also later: while it is being retried
  after a failed attempt (the retries of one delivery span up to about 2.6 hours with
  the default 5 attempts) or when the notifications module is switched on again after
  it was off for the club (queued deliveries wait while it is off). The same holds for
  the items of a team departure and for congratulations on a medal. Cabinet reminders
  are not affected: they record the athlete and are re-checked.
- **Bell.** The bell in the top right corner (in the header on narrow screens) shows the
  number of unread in-app notifications and opens the inbox. It disappears when the
  module is turned off.

**Dry run.** When `SCM_ENV` is `dev` or `test`, Telegram and e-mail deliveries are not
sent by default: the server log records "Dry run: delivery …" with ids only. Set
`SCM_NOTIFY_DRY_RUN=false` to send for real in dev, or `true` to keep a production
server quiet. In-app notifications are always created.

## Telegram

### 1. Create the bot

1. In Telegram, open **@BotFather** and send `/newbot`.
2. Enter a display name (for example `My Sport Club`) and a username that ends with `bot`
   (for example `scm_club_bot`).
3. BotFather replies with a token like `123456789:AA...`. Keep it secret: anyone with
   the token controls the bot. If it leaks, send `/revoke` to BotFather and set the new
   token.
4. Set the variables and restart the app:

```env
SCM_NOTIFY_TELEGRAM_BOT_TOKEN=123456789:AA...
SCM_NOTIFY_TELEGRAM_BOT_USERNAME=scm_club_bot
```

Settings -> Зв'язок -> Сповіщення should now show "Telegram bot is configured".

The app reads bot messages with `getUpdates` (polling). It needs only outgoing HTTPS to
`api.telegram.org`, with no public address and no webhook. Do **not** set a webhook for
this bot: while a webhook is set, Telegram rejects `getUpdates` (HTTP 409). Run only one
installation per bot token, otherwise the installations take each other's updates.

### 2. Club group or channel (chat id)

**Group.**
1. Add the bot to the group.
2. Send `/chatid` in the group. The bot answers with the chat id, for example
   `-1001234567890`. This works within a minute, when the polling job runs.
3. In Settings -> Зв'язок -> Сповіщення, add an entry: channel "Telegram group or
   channel", address = that id.

**Channel.**
1. Add the bot as an **administrator** with the right to post messages.
2. For a **public** channel the address can be `@channelname`.
3. For a **private** channel, post `/chatid` in the channel to get its numeric id
   (it starts with `-100`).

Use **Send test message** (the paper-plane button) next to the entry. The message is
queued and sent within about 2 minutes. The delivery log shows the result.

**Member club.** If you set a member club on the entry, coaches of that club can use it
in their own rules. Entries with no member club are for admins only.

### 3. Personal Telegram of a user

1. The user opens **My profile -> Notifications** (`/me/notifications`) and presses
   **Connect Telegram**.
2. They send the shown command `/start CODE` to the bot. When
   `SCM_NOTIFY_TELEGRAM_BOT_USERNAME` is set, the "Open the bot" button fills it in. A
   typed code may be in small letters, with or without hyphens.
3. The code is valid for 15 minutes. The connection appears within a minute.
4. **Disconnect** removes the chat id.

A bot can only write to people who started it, so this step is required for personal
messages.

## E-mail (SMTP)

The simplest way: Settings -> "Зв'язок" -> "Автоматичні листи". Choose the provider (Gmail
fills `smtp.gmail.com`, port 587, STARTTLS), type the club's address, the app password
and a sender name, save, then "Надіслати пробний лист" (it goes to your own account
address, set on "Пароль і безпека"). In dry run the page says so and writes to the log.
After the test the page shows a result card (`?test=<result>&code=<code>`, rebuilt from
the stored code only): the recipient address, the subject to search for in the mailbox,
and the result — "Сервер прийняв пробний лист" with the note that this does not prove the
letter reached the inbox, or the error with a hint and the technical code (e.g. SMTP 535
→ "Сервер відхилив вхід. Перевірте адресу та пароль додатка."; never the server's reply).
This test covers only the automatic letters: if your own mailbox in "Електронна пошта"
cannot log in, the card says so on a separate line. A real send is audited as
`mail_club_test` (result and category only). The API `POST
/api/v1/notifications/club-mail/test` returns `result` (sent, dry_run, auth, tls, failed,
not_configured, no_address — unchanged), `recipient`, `subject`, `category` and `code`.
For Gmail the whitespace of a pasted app password is removed and anything that is not
16 characters is refused at the save (the normal account password would only fail at the
first letter). The password is never shown again; leave the field empty to keep it. After a restore
without the original `data/.secret_key` the stored password cannot be read: type it
again.

The environment variables below do the same for the whole server and win over the page:

```env
SCM_NOTIFY_SMTP_HOST=smtp.example.org
SCM_NOTIFY_SMTP_PORT=587
SCM_NOTIFY_SMTP_USER=club@example.org
SCM_NOTIFY_SMTP_PASSWORD=...
SCM_NOTIFY_SMTP_FROM=Sport Club <club@example.org>
SCM_NOTIFY_SMTP_TLS=starttls      # starttls (587) | ssl (465) | none
```

`SMTP_USER` may be empty for a relay that does not need a login. `SMTP_TLS=none` sends
in plain text: use it only for a relay on the same host or LAN.

### Gmail / Google Workspace

```env
SCM_NOTIFY_SMTP_HOST=smtp.gmail.com
SCM_NOTIFY_SMTP_PORT=587
SCM_NOTIFY_SMTP_TLS=starttls
SCM_NOTIFY_SMTP_USER=yourclub@gmail.com
SCM_NOTIFY_SMTP_PASSWORD=<16-character app password>
SCM_NOTIFY_SMTP_FROM=Sport Club <yourclub@gmail.com>
```

- **App password.** Gmail does not accept the normal account password here. Turn on
  2-Step Verification for the account, then create an **App password** (Google
  Account -> Security) and use it as `SMTP_PASSWORD`.
- **From address.** `SMTP_FROM` must be the account address or an alias configured in
  Gmail.
- **Tested** with a Gmail account and an app password on 2026-12-13 (port 587,
  STARTTLS): the test message and a custom reminder arrived once each, with the
  configured From and readable Cyrillic; running the scan again sent nothing more.
- **Sending limits.** Gmail limits how many messages a consumer account can send per day.
  For larger clubs, use Google Workspace or a transactional mail service. Check Google's
  current limits.

### ukr.net

```env
SCM_NOTIFY_SMTP_HOST=smtp.ukr.net
SCM_NOTIFY_SMTP_PORT=465
SCM_NOTIFY_SMTP_TLS=ssl
SCM_NOTIFY_SMTP_USER=yourclub@ukr.net
SCM_NOTIFY_SMTP_PASSWORD=...
SCM_NOTIFY_SMTP_FROM=Sport Club <yourclub@ukr.net>
```

ukr.net may require you to allow access for external mail programs in the mailbox
settings, and may issue a separate password for them. Check the current ukr.net help
before you go live. **These values were not tested against a real ukr.net mailbox.**

### Own mail server or relay

```env
SCM_NOTIFY_SMTP_HOST=mail.example.org
SCM_NOTIFY_SMTP_PORT=587
SCM_NOTIFY_SMTP_TLS=starttls
SCM_NOTIFY_SMTP_USER=scm
SCM_NOTIFY_SMTP_PASSWORD=...
SCM_NOTIFY_SMTP_FROM=Sport Club <noreply@example.org>
```

Configure SPF / DKIM / DMARC for the sender domain, or messages may land in spam.

## Links in messages

Set `SCM_NOTIFY_PUBLIC_URL=https://club.example.org` (the address users open). Telegram
and e-mail messages then end with an "Open in the app" link to the athlete, tournament or
coach page. Without it, messages are sent without links. In-app notifications always
link inside the app.

## Equipment to return

The kind `equipment_return` reports the open issues of the module `equipment`: on the
rule's day before the day of return, and once more when that day has passed and the thing
is not back. The overdue notice does not wait for the rule's day; it is told once per issue
and day of return, by whichever rule of the kind is checked first, and again if the return
is put off and missed again. An athlete who left the club is reported too.

People who saved their settings before the module existed get the kind with the upgrade
(`equipment_0002`) if they had every kind ticked; a partial choice stays as it is. The
settings pages and the form of a rule do not offer the kinds of a module that is off; what
the person had chosen about them is kept.

## Personal cabinets

Athletes and parents with a personal cabinet (`/my`) get reminders about their own
athletes only, on the page **Сповіщення** (`/my/notifications`) and, if they switch it
on themselves, in Telegram and by e-mail.

- **Rules.** A rule about memberships (expiring, debt), medical certificates, insurance, equipment to return,
  tournaments (the athletes entered; a withdrawn entry does not count) or a custom date
  has the switch **Також нагадувати спортсменові та батькам**. The form offers it only
  for these kinds and only while the cabinets are on; saving a rule while they are off
  keeps the stored switch. The form of a saved rule shows how many cabinet accounts get
  the reminder today (**Сьогодні отримають**), not counting those who unticked the kind.
  Such a rule needs no staff recipient. Birthdays, medals and team departures are not
  sent to cabinets. A rule limited to a member club reports on nobody while that club
  is deleted or switched off, and a rule for all clubs does not remind the cabinets of
  the athletes of a deleted or switched-off club (for the staff the athletes of a
  deleted club count as athletes without a club and are still reported).
- **Events.** The club answers in the cabinet's messages (one notice per thread in a
  ten-minute window, without the text), a new announcement for the athlete's club, group
  or everybody, a decision on the account's own change request, a changed training of the
  athlete's group (only after the coach confirmed the text; the notice is cancelled when
  the change was edited or withdrawn before it was sent). Who an announcement is
  for is decided by the condition the cabinet itself uses to show it; an athlete of a
  deleted member club gets no announcement addressed to that club. An announcement
  addressed to a switched-off member club stays on the pages of its athletes and sends
  no notice; one that was queued before the club was deleted or switched off is
  cancelled with the club's reason. The other events do not depend on the state of the
  member club.
- **Who.** Only accounts with a live link to the athlete (a parent only while the child is
  under 18). A membership debt goes to parents, not to an athlete's own account under 18.
  A parent of several children gets one notice per child, named by first name.
- **Kinds.** All kinds are on until the person saves a choice on the page. After that
  exactly the ticked kinds arrive: with every box unticked nothing arrives, in the
  application either (for the staff an empty choice means "all"; for the cabinets it
  means "none"). In the API (`PUT /api/v1/my/notifications/settings`) `kinds: []` is
  none, and `kinds` left out keeps what is stored.
- **Channels.** In the application always; Telegram after linking on the page (or `/start
  <code>` in the bot) and choosing it; e-mail to the account's own address. Unlinking
  Telegram keeps the chosen kinds. Texts link only to the cabinet (`/my...`).
- **`/stop`.** `/stop` in the bot switches the Telegram channel off for every cabinet
  account linked to that chat and keeps the link; a staff account linked to the same chat
  (a coach who is also a parent) keeps its own settings. The person is always answered
  with the cabinet's own text, which says where to switch Telegram on again (the page; a
  bare `/start` does not do it). When the Telegram module is on for the club it also
  answers for its own mailings ("no broadcasts"), so such a chat gets two short answers.
- **Limits.** Telegram and e-mail wait between `SCM_NOTIFY_QUIET_FROM` (default 21:00)
  and `SCM_NOTIFY_QUIET_UNTIL` (default 08:00) by the club's own clock (the club option
  "Часовий пояс клубу"; `SCM_TIMEZONE` only while the club has not chosen a zone):
  a notice queued at 21:30 or at 00:30 goes out at 08:00. Equal values switch the quiet
  hours off. At most `SCM_NOTIFY_CABINET_DAILY_CAP` (default 10) a day (the club's day) per
  account and channel, the rest stay in the application. The page shows the configured
  hours and cap. E-mails carry a line on how to stop them.
- **Checked again before sending.** A link that ended, an 18th birthday, a deactivated
  account, a kind unticked, a channel switched off, an announcement taken down or
  deleted, a rule switched off, a member club deleted or switched off (the rule's own
  or the athlete's) or the module off for the role cancel what is still queued (status
  "Скасовано"). This holds for Telegram and e-mail notices that wait for the end of the
  quiet hours as well: a club that dies overnight cancels them in the morning.
- **Off.** With the portal or the notifications module off for the role "Спортсмен або
  батьки", nothing is queued, what is queued is cancelled, and the page answers 404.
- **Installation.** The module needs the `portal` module: an `SCM_MODULES` list with
  notifications and without portal does not start.

## Broadcasts

The module `broadcast` (**Зв'язок → Розсилки**, `/broadcasts`) writes one message to many
people. It has no queue of its own: a delivery is a row of `notification_delivery` of the
kind `my.broadcast` (an account of a cabinet) or `broadcast` (a contact of the card).

- **One message per person and channel.** The key of a delivery is the recipient and the
  channel. The first channel the person has is used; the next one is tried when a delivery
  failed for good or twice in a row.
- **Never twice.** A broadcast is started by a conditional UPDATE and its deliveries are
  written in the same transaction. A delivery cut off while it was being sent (the server
  stopped, or Telegram or the mail server took the message and did not answer) is not repeated by the queue: the recipient is "Не підтверджено" until the
  sender decides.
- **The schedule** is the club's own clock. The job `broadcast.run` looks every minute; a
  broadcast more than 24 hours late is cancelled, not sent. The same holds for the messages
  of one that had begun ("Not sent in time"): the sender may send them again.
- **Checked again** at the start and before each message: the sender's account and rights,
  the age rules, the person's address. The quiet hours hold for Telegram and e-mail.
- **Opening the window from another module.** `/broadcasts/new?group=<id>` (also
  `tournament=<id>`, `segment=all|debtors|medical`); for athletes a form that posts
  `athletes` (repeated) to `/broadcasts/start`, so that no person's id is in an address;
  from code `app.modules.broadcast.service.start_draft`.
- **Other kinds of messages** are added under the extension point `broadcast.message_type`.

## Troubleshooting

All problems show up in **Settings -> Зв'язок -> Сповіщення -> Delivery log**, in the
"Error" column. The texts never contain the token or the password.

| Error / symptom | Cause and fix |
|---|---|
| `Telegram bot token is not configured` | `SCM_NOTIFY_TELEGRAM_BOT_TOKEN` is not set in the app's environment. Set it and restart the app. |
| `SMTP is not configured` | Set `SCM_NOTIFY_SMTP_HOST` and `SCM_NOTIFY_SMTP_FROM`. |
| Deliveries are "Sent" but nothing arrives | Dry run is on (dev/test, or `SCM_NOTIFY_DRY_RUN=true`). The admin page shows a notice. |
| `Telegram 400: Bad Request: chat not found` | Wrong chat id, or the bot is not in that group or channel. Use `/chatid` and add the bot again. |
| `Telegram 403: Forbidden: bot was blocked by the user` / `bot was kicked` | The user blocked the bot or removed it from the group. They need to unblock it, or re-add the bot. Not retried. |
| `Telegram 403: ... not enough rights` | In a channel the bot must be an administrator allowed to post. |
| `Telegram 429` | Too many messages. Retried automatically with backoff. |
| `Telegram is unreachable (ConnectError)` | No outgoing HTTPS from the server to `api.telegram.org` (firewall, proxy, DNS). |
| `/start CODE` does nothing | The polling job is not running (app stopped, or `SCM_ENV=test`), a webhook is set for the bot (delete it with the Bot API `deleteWebhook` method), or another installation uses the same token. If the bot answers "code is invalid", generate a new code (it expires after 15 minutes). |
| `SMTP authentication failed (535)` | Wrong user or password. For Gmail use an app password. The test letter on "Автоматичні листи" shows the same as "Сервер відхилив вхід. Перевірте адресу та пароль додатка." with the code SMTP 535. |
| `SMTP server is unreachable (...)` | Wrong host or port, or port 587/465 blocked by the hosting provider. Check `SMTP_TLS` (465 needs `ssl`, 587 needs `starttls`). |
| `SMTP: recipient refused` | The server rejected the address. Fix the address. Not retried. |
| Reminders do not appear at all | The rule is disabled, its time has not come yet (the scan runs every 15 min), the source module (e.g. Medical) is off for the club, the recipient switched this kind off in their settings, or the member club of the rule, of its group or of the athlete is switched off or deleted (the rules page and Settings -> Зв'язок -> Сповіщення say so next to the rule or the destination). |
| `Member club deleted` / `Member club switched off` (status "Скасовано") | The member club was deleted or switched off after the reminder was queued. Restore the club from the trash or tick "Активний" on Settings -> "Клуби"; the next occasions are sent as usual. |

Reading the server log is safe: notification log lines contain only ids, no names,
addresses or message texts.
