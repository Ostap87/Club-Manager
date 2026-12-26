# Telegram: channels, conversations and broadcasts

The **Telegram** module (`telegram_hub`, menu "Telegram") uses the bot of the
notifications module. It covers three things:

- **posts** to the club's channels and groups;
- **private conversations** with the bot, linked to athletes, guardians, helpers or users;
- **broadcasts** to people whose Telegram is linked to the club.

It needs the bot token from [notifications.md](notifications.md) (`SCM_NOTIFY_TELEGRAM_BOT_TOKEN`).
Without a token, everything is queued and sent once the bot is configured.

## Sections

| Section | What it does |
|---|---|
| Розмови (`/telegram`) | Inbox of private chats with the bot: unread counts, search, reply as the bot, link to a person, received photos and files. |
| Канали та групи (`/telegram/chats`) | Chats the bot is in: pending ones to confirm, rights of the bot (can post, pin, invite), who may post, team, storing group messages, invite link. |
| Публікації (`/telegram/posts`) | History of posts with their status; new post with templates, a photo or document, "silent", "pin" and a scheduled time; edit and delete. |
| Розсилки (`/telegram/broadcasts`) | Personal messages from the bot to a selection of people, with a preview, per-recipient status and cancel. |
| Settings → Telegram | Bot check (`getMe`, webhook), chats and posting rights, who sees unlinked conversations, editable templates, limits. |

The dashboard widget "Нові повідомлення в Telegram" shows unread conversations and
chats waiting for confirmation.

A team page has a Telegram section (`/telegram/teams/<id>`):

- send the roster and logistics to the team's group;
- create an invite link (`createChatInviteLink`).

## Adding a channel or group

1. Add the bot to the chat. In a channel, make it an administrator with the right to post.
   In a group, it can be a member, or an administrator to pin messages and create invite
   links.
2. Within a minute the chat appears in "Канали та групи" as **Чекає підтвердження**.
   An administrator opens it and presses **Підтвердити чат**. Only confirmed chats get posts.
3. Alternatively, an administrator can add a chat by `@username`, a `t.me` link or its
   numeric id. The background job checks the bot's rights with `getChat` and
   `getChatMember`.

In a chat's settings, the administrator chooses:

- **who may post:** administrators always; optionally all coaches and chosen users;
- **the team** the group belongs to;
- **store group messages:** off by default. Turn it on only if the members know the club
  stores them;
- **schedule on request (`/events`):** off, competitions only, or competitions and who is
  going;
- **requests of members (`/ask`):** off by default.

## Groups: schedule and requests

A group can hold many people: the club's members, parents, or coaches of several clubs.
The people of the club who may post to it publish announcements. The members can also ask
the bot themselves:

- **`/events`** — the bot answers with the club's competitions of the next 3 months
  (name, dates, place). `/events 1` shows one month, up to `/events 6`. With the setting
  "competitions and who is going" the answer also names the athletes who are registered
  or in a team of that competition, but only athletes with a consent; the others are
  counted ("та ще 2"). Without the setting the bot does not answer at all.
- **`/ask text`** — a request to the club ("tell us about the trip to …"). The bot
  confirms it in the group. It appears on the chat's page under "Запити учасників" and
  in the dashboard widget, for administrators and the people who may post to that chat.
  "Відповісти" opens a new post that is sent to the group as a reply to the member's
  message; "Закрити без відповіді" closes it. A group accepts up to 30 unanswered
  requests a day.

In a private chat, `/events` gives a person the club knows (a linked conversation) the
list of competitions, never names.

If the bot's privacy mode is on (the default in BotFather), it still receives commands
in groups. In a group with several bots, write `/events@name_of_the_bot`.

Removing the bot from the chat in Telegram marks the chat **Прибрано**. Adding it again
puts the chat back to pending.

## Which club a chat belongs to

A chat the bot is added to, or an unknown person writing to the bot, belongs to:

- the club of whoever added the bot or wrote, if their Telegram is linked in
  notifications;
- otherwise, the only club of the installation.

In an installation with several clubs, an unknown person gets a message asking for a link
code from their club.

One bot serves the whole installation, so a chat can be registered by one club only: the
club that registered it first (a chat waiting for confirmation counts). Another club
gets "Цей чат уже зареєстровано іншим клубом". A chat registered by `@name` that the
club already has under its numeric id is merged into the existing row.

A person linked in several clubs: an ordinary message goes to one inbox only, the club
the person talked to last. `/stop` and `/start` apply in every club.

## Linking conversations

A conversation is linked to a person in one of these ways:

- **Automatically:** a user who linked Telegram in `/me/notifications` (their own
  conversations are visible to administrators only). That link must be made in a private
  chat with the bot; the chat then also receives the user's password reset links
  ([notifications.md](notifications.md#notifications-telegram-and-e-mail-setup)), and the
  account's e-mail address gets a letter about the new link.
- **By code:** on the conversation page, "Пов'язати", or `POST /api/v1/telegram/link-codes`
  gives a link and a code of 16 characters. The person opens the link, or sends
  `/start CODE` to the bot (small letters and hyphens are fine). A code works once, for
  72 hours. Shorter codes made before 1.5.1 work until they expire.
- **By phone:** the person shares their own contact in the chat. It links only when the
  number matches exactly one athlete, guardian (emergency phone or a parent's phone in
  «Батьки / опікуни») or helper.
- **Manually:** a coach searches among the people they may see.

`/stop` in the chat turns broadcasts off for that person; `/start` turns them on again.

## Writing to one athlete or guardian

The athlete profile has a **Telegram** section with the athlete and the guardian:

- **linked:** "Написати" opens the conversation, where a reply is sent by the bot;
- **not linked:** "Код прив'язки" gives a code for the person to send to the bot.

A bot cannot find a person by a phone number and cannot write first: Telegram allows a
bot to write only to people who started it. For that case the phone numbers on the
profile have a **Telegram** link (`https://t.me/+380…`) that opens a chat in the
user's own Telegram, next to the **WhatsApp** and **Viber** icons ([contact-links.md](contact-links.md)). If no account has that number, Telegram says
so itself. E-mail is written from the "Пошта" section of the profile.

## Who sees what

The Telegram dashboard widget shows administrators with `admin.options` the time
of the shared bot's last successful `getUpdates` poll, even if it returned no messages.
This is installation-wide connectivity, not activity in any particular club. A failed
request preserves the previous success; before the first success the time is unknown.

- Resource `telegram` in the permission matrix: `none`, `read` (view) or `write` (post,
  reply, broadcast). There is no "propose" level. Deleting posts and the chat settings
  are for administrators.
- Conversations follow the existing visibility rules:
  - athletes and guardians: only athletes the person may see, with `athlete.contacts` read;
  - helpers: only the lists the person may see;
  - users: administrators only.
- Unlinked conversations are visible to administrators and to users chosen in
  Settings → Telegram.
- A coach sees only the chats they may post to, and only posts, stored group messages
  and requests of those chats. Administrators see every chat.

## Consent

Names, photos and results go into channels and groups only for athletes with **consent**
(`consent_given` on the athlete). There is one consent for the club's records and for
publications; for a minor the guardian signs it. It can be recorded for adults too
(athlete card → "Згода"). The profile prints a form with the athlete filled in ("Бланк
згоди", `/athletes/{id}/consent-form`); its text is a sample to check with a lawyer.
This applies to:

- the "Results" template;
- the team roster and departure templates;
- the choice of an athlete photo.

Before posting, the composer names the athletes it left out.

## Formatting and templates

Posts use Telegram HTML: `<b>`, `<i>`, `<u>`, `<s>`, `<code>`, `<pre>`, `<blockquote>` and
`<a href="https://…">`. Any other tag is shown as text, and unbalanced tags are fixed.
Values put into templates are escaped.

There are five templates:

- training cancelled;
- training moved;
- competition;
- results;
- team departure.

Their texts are in `locale/uk.json` and can be changed in Settings → Telegram.
In a template, `{field}` is replaced; a line whose fields are all empty is dropped.

## Sending, limits and errors

Web requests never call Telegram. The job `telegram_hub.send` runs every minute, and
right after a post, reply or broadcast is saved. It:

- sends scheduled posts at their time, queued posts, edits and deletes (a post more than 24
  hours late is not sent: it gets the status "error" and may be sent again by hand);
- sends replies and broadcasts;
- checks chats and creates invite links;
- downloads received files.

Limits and retries:

- **Rate:** about 25 messages per second overall and 18 per minute to one group or
  channel. A post over the group limit waits for the next run.
- **429:** waits `retry_after`.
- **Temporary errors:** retried after 1, 2, 5, 15, 30, 60 and 120 minutes, up to
  `SCM_TELEGRAM_MAX_ATTEMPTS`.
- **Permanent errors** (400, 403, 404, for example the bot was blocked) are not retried.
  The post shows the error and a "Повторити" button.
- **Never sent twice automatically.** If the connection breaks after the request left
  the server, or the app is restarted in the middle of a send, the post, reply or
  broadcast recipient shows "повідомлення могло бути надіслане": check the chat, then
  press "Повторити" if needed. Each item is taken by one worker only, also with
  several server processes.
- **Cancelling a broadcast** stops it at the next recipient, also while it is being sent.
- A broadcast to a helpers list shows its recipients to the author only; administrators
  see the counts.

Received files:

- They are stored in the storage area `telegram` and downloaded as attachments only, by
  those who may see the conversation.
- Files over `SCM_TELEGRAM_MAX_MEDIA_MB` (default 10 MB) are not downloaded.
- From a chat that is not linked to anybody at most 30 messages in 24 hours are kept (the
  person is told at the last one). Its files are not downloaded: the conversation shows
  that a file was sent, and the job downloads it once the conversation is linked.
- Uploads to posts are limited by `SCM_TELEGRAM_MAX_UPLOAD_MB` (default 20 MB).

Other behaviour:

- **Dry run:** in `dev` and `test`, or with `SCM_NOTIFY_DRY_RUN=true`, nothing is sent and
  messages are marked as sent.
- **Disabled module:** when it is off for the club, the module does nothing: no pages, no
  API, no sending, and incoming updates for the club are ignored.
- **Token:** it is never written to logs or errors. Request URLs in `httpx` logs are
  masked.
- **Audit:** it records actions with counts and hashed chat ids only, never message texts
  or chat ids. The settings of a chat (who may post, the team, what the bot answers), the
  club's own templates and who sees unlinked conversations are recorded before and after.

## Polls

The module `polls` adds a kind of message to the broadcasts. The text goes through the
notifications' queue like any broadcast; the job `polls.tick` (every minute) then sends the
poll to each private chat that has got the text, one message per athlete, and closes it.

- **Named poll:** Telegram's own (`sendPoll`, `is_anonymous: false`). The bot learns the
  answers from the update `poll_answer`; an empty one means that the vote was taken back.
- **Anonymous poll:** a message with buttons (`callback_query`), not Telegram's own. Of an
  anonymous native poll the bot gets totals only, so an athlete who answered in the cabinet
  too would be counted twice. With several choices allowed no poll is sent at all: the
  message leads to the cabinet's form.
- **Whose answer counts:** only that of the person of the private chat the message was sent
  to. A forwarded native poll keeps its identifier, so answers of others are ignored. The
  person must still be one the club writes to about the athlete: an answer from a chat that
  was unlinked or said `/stop`, or of a parent whose access has ended, does not count.
- **One answer per athlete**, whichever parent and whichever channel: the last one counts;
  an anonymous vote is final. `poll_answer` has no time in it, so "last" is the last one
  read: an answer in Telegram read a minute after one in the cabinet replaces it.
- **The deadline:** Telegram closes a native poll itself when the deadline is less than
  about 30 days ahead (`close_date`), otherwise, or when it is closed by hand, the job calls
  `stopPoll`. The application checks the deadline when it reads the answer, once a minute.
  An answer to a poll that Telegram closes itself was given in time, so it counts also when
  it is read later (for a day, as long as Telegram keeps it); in the other cases an answer
  given in the last minute may come too late.
- **Not sent twice:** when the connection breaks after `sendPoll` has left, the poll may be
  in the chat, so it is not sent again; its first answer tells the application which poll it
  is, when only one such poll is in the chat (otherwise the answers do not count, and the
  results say how many chats have not got the poll). A message with buttons is tried up to three times: a
  press names its message.
- **What anonymity means:** `poll_recipient.answered` says that the athlete's vote is used
  (that is how the second one is refused) and `poll_tally` counts the votes; neither has a
  time or an author, the change log has no entry, and the pages, the API and the CSV show
  only how many have voted. The totals appear after the closing, from three votes on; the
  split by channel only when no channel has one or two. Not covered: somebody with access
  to the server who compares copies of the database made before and after a vote.

Limits (the application's in brackets), from the source of Telegram's Bot API server 10.5
(`tdlib/telegram-bot-api`, `tdlib/td`), read on 2026-12-22: a question up to 300 characters
(250, the rest is for the child's name in a parent's chat), an option 1-100 characters,
2-12 options (2-10), `close_date` 5 to 2,628,000 seconds ahead, `callback_data` up to
64 bytes, updates are kept for 24 hours.

## Settings (`SCM_TELEGRAM_*`)

| Variable | Default | Meaning |
|---|---|---|
| `SCM_TELEGRAM_MAX_MEDIA_MB` | 10 | Largest received file that is stored |
| `SCM_TELEGRAM_MAX_UPLOAD_MB` | 20 | Largest file attached to a post |
| `SCM_TELEGRAM_PER_SECOND` | 25 | Messages per second overall |
| `SCM_TELEGRAM_PER_GROUP_MINUTE` | 18 | Messages per minute to one group or channel |
| `SCM_TELEGRAM_BATCH` | 200 | Rows handled per run |
| `SCM_TELEGRAM_MAX_ATTEMPTS` | 6 | Attempts for temporary errors |
| `SCM_TELEGRAM_LINK_CODE_HOURS` | 72 | Lifetime of a link code |
| `SCM_TELEGRAM_TIMEOUT_SECONDS` | 20 | HTTP timeout of a Bot API call |

## API

Everything is under `/api/v1/telegram/`:

- `chats`: GET, POST, PATCH, DELETE, plus `confirm`, `check` and `invite`;
- `chats/{id}/requests` and `requests/{id}/close`; a post with `request_id` answers a
  request;
- `posts`: GET, POST, PATCH, DELETE and `retry`;
- `templates/{key}/fill`;
- `teams/{id}/roster`;
- `conversations`: list, detail, `read`, `messages` and `link`;
- `link-codes`;
- `broadcasts`: `preview`, create, detail and `cancel`;
- `status` and `status/check`;
- `unread`.

The same permissions apply as in the web pages.

## Tested against a real bot (2026-12-13)

Partly, with a throwaway bot, a test channel and a test group. Checked: an incoming
private message arrives through `getUpdates` and shows under "Розмови"; a reply sent
from the application is stored as sent with its message id and appears in Telegram
exactly once; `/chatid` answers; in the channel and in the group: send, edit, pin,
delete and temporary invite links; the secret part of the bot token is not in the
database files and is masked in the HTTP log. No defects were found.

Not yet checked with a real bot (simulated Bot API only): attachments and voice
messages, linking a conversation by code, broadcasts, reminders through Telegram, what a
coach sees, `/events` and `/ask` in groups, and failure cases (bot removed or blocked,
network loss during a send).
