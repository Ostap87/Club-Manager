# The user manual ("Довідка")

The manual is a part of the application: `/help` shows it to whoever is signed in, the
help button ("?") of a page leads to the chapter about that page, and `/help/print` puts
everything the reader may see on one page for paper or "save as PDF". It is written in
Ukrainian, like the interface. This file is for those who write or change it.

## Where the chapters are

| What it is about                         | Where the file goes                         |
|------------------------------------------|---------------------------------------------|
| No module: what the application is, signing in, access rights, settings | `app/core/help/content/uk/` |
| A module                                 | `app/modules/<module>/help/uk/`             |

A module's chapters disappear with the module: when it is switched off for the club or
the role, hidden from the person (Settings → Interface), or when none of its menu
entries is in the person's menu. Nothing has to be registered: a file in the right
directory is a chapter.

Pictures are in `static/manual/uk/` and are made by a script (below), never by hand.

## A chapter

`30-attendance.md` is the chapter `/help/attendance`: the number only sorts the files in
the directory, the rest of the name is the address. Addresses are unique across the
whole manual (lower-case Latin letters, digits and hyphens).

```markdown
---
title: Відвідуваність
summary: Як відмітити тренування за кілька дотиків і подивитися історію.
section: athletes
order: 30
audience: staff
paths: /attendance
---

Перший абзац: що це за розділ і навіщо він, одним-двома реченнями.

## Як відмітити тренування

1. Відкрийте **«Спортсмени» → «Відвідуваність»**.
2. ...
```

| Header line | Meaning |
|-------------|---------|
| `title`     | The chapter's name, as short as a menu entry. Required. |
| `summary`   | One sentence under the title and in the table of contents. |
| `section`   | Where it stands in the contents: `start`, `athletes`, `competitions`, `comms`, `club`, `data`, `admin`, `cabinet`. Required. |
| `order`     | Position inside the section (default 100). |
| `audience`  | Who reads it: `all`, `staff` (coaches and administrators; the default), `admin`, `cabinet` (athletes and parents; the staff see these too). |
| `paths`     | Pages the chapter explains, comma separated (`/attendance, /attendance/sessions`). The help button of those pages opens the chapter; the chapter gets an "open this page" button for the first one. |

The text is Markdown, but only this much of it (`app/core/help/markdown.py`); anything
else is shown as plain text, and HTML is not supported on purpose:

- `## Heading`, `### Heading` (the title is the header's `title`, so no `#`);
- paragraphs, `**bold**`, `*italic*`, `` `code` ``, `[text](/help/other-chapter)`;
- lists `- ` and `1. `; lines indented under an item belong to it;
- a picture on its own line: `![What the picture shows](athletes-list.webp)`;
- notes: lines starting with `>`, optionally named on the first line:
  `> [!TIP]`, `> [!NOTE]`, `> [!WARNING]`, `> [!EXAMPLE]`;
- tables (`| a | b |` with a `|---|---|` line), `---`.

## How to write

The reader is a coach, a club manager or a parent, not a computer person.

- **Start with the purpose**, one or two sentences: what the section is for.
- **Then tasks**, each under a `##` heading that names the task the way the reader would
  ask ("Як додати спортсмена", not "Форма спортсмена"). Steps are a numbered list, one
  action per step, three to seven steps.
- **Name things exactly as the screen does**, in bold with guillemets:
  **«Новий спортсмен»**. The words come from `locale/uk.json` of core and of the module:
  check there, do not translate from memory. A path through the menu is written
  **«Спортсмени» → «Відвідуваність»**.
- **Give an example** where a rule is not obvious (`> [!EXAMPLE]`), with made-up people:
  never a real name, phone number or address.
- **Say who can do it** when it depends on the role or on rights ("Потрібне право
  «Редагування» в розділі «Абонементи»"; "лише адміністратор").
- Address the reader as "ви". Short sentences. No "просто", "легко", "всього лише", no
  exclamation marks, no English words where a Ukrainian one exists.
- Do not describe what is not there. If something is planned or depends on the server's
  setup (HTTPS, a mailbox), say so in one sentence and link to the chapter that explains.
- A chapter is 200 to 500 words. Longer: split it. One to three pictures.
- Link related chapters at the end under `## Дивіться також`.
- Nothing about installation, Docker or environment variables: that is `docs/` in
  English. The manual may say "зверніться до того, хто встановлював програму".

## Glossary of interface terms

One thing has one Ukrainian name: in the locale files (`locale/uk.json`,
`app/core/setup/locale/uk.json`, `app/modules/*/locale/uk.json`) and in the chapters of the
manual. A new text uses the term of this table; a new concept gets a row here first.
`tests/unit/test_terms.py` fails when a variant of the "not to use" column appears in a
locale value or in a chapter; a legitimate exception is added to the rule's allow-list
there, with a comment. The test knows the variants that mean nothing else in the
interface; where a word is also the right name of another thing («план» of a week,
«сайт» of the club, «поштовий сервіс»), the writer and the reviewer keep to the table.

| Concept | Term to use | Not to use | Note |
|---------|-------------|------------|------|
| Backup | «Резервна копія», plural «Резервні копії» | «бекап» | After the full name was used, a plain «копія» is fine («Створити копію»). «Хмарні копії» are the copies of files in Google Drive. |
| E-mail | «Електронна пошта» as a field label or a heading; «електронна пошта» or «пошта» in a sentence | «e-mail», «E-mail», «Email», «імейл», «мейл» | An address somebody types (`name@example.com`) and the technical words SMTP / IMAP stay. «Пошта» is also the section with mailboxes, «Пошта клубу» the address the application sends from, «скринька» a connected mailbox, «лист» one message of the mail. |
| The application itself | «програма» | «застосунок», «додаток», «система», «сервіс», «сайт», «платформа» | The manual already said «програма» (about 160 times against 30 «застосунок» in the locale files), so the locale files follow it. «Застосунок» stays for two things that are not this application: «застосунок-автентифікатор» on the phone and «пароль застосунку» of a mail service. «Система» stays as the author of automatic entries in the change log and as the name of a group of tabs in the settings. |
| Password a mail service gives to programs | «пароль застосунку» | «пароль додатка», «пароль програми» | Not the password of the mailbox and not the password of this application. |
| Sign-in name | «Логін» | «ім'я користувача», «юзернейм» | |
| Account | «обліковий запис» | «акаунт» | «Профіль» is something else: the coach's page about themselves and the athlete's card. |
| Sign-in on one device | «сеанс» | «сесія» | |
| Second step of the sign-in | «Двофакторна автентифікація», short «2FA» | «двофакторний вхід» | «Двоетапна перевірка» is what Google calls its own; it is used only about a Google account. |
| The first administrator | «головний адміністратор» | «суперадміністратор» | |
| Default | «типово», «типовий» («Типовий клуб») | «за замовчуванням», «за умовчанням» | |
| Settings | «Налаштування» (the section behind the gear and anything one sets up) | «параметри», «опції», «адміністрування» | «з кошика в налаштуваннях». |
| Athlete | «спортсмен» | «атлет», «учень», «вихованець» | «Дитина» only where the text speaks to a parent. |
| Training session | «тренування» | «заняття» | «Урок» is a video lesson («Відеоуроки»). |
| Attendance | «Відвідуваність»: the section and the record of who was present | «присутність», «відвідування» | The mark of one athlete is «Присутній» / «Відсутній» / «Поважна причина». |
| Membership (paid pass) | «Абонемент» | «членство», «підписка» | «Членство у федерації» and «членство в клубі» are different things and keep their names. |
| Membership plan | «Тариф» («Тариф абонемента») | «план», «тарифний план» | «План» is what a group trains («План тижня») or the route of a team's trip. |
| Notice | «сповіщення»: what the bell shows and what goes to Telegram or by mail | «нотифікація», «оповіщення» | Written by the application, not by a person: «Тестове сповіщення». |
| Reminder | «нагадування»: a notice a rule sends on a schedule | | «Правила нагадувань», «Власне нагадування». |
| Message | «повідомлення»: a text a person wrote | | The cabinet's «Повідомлення», a message in Telegram. An «оголошення» is a message for many cabinets. |
| Trash | «Кошик» | «корзина», «смітник» | |
| Delete | «Видалити»: the record goes away (to the trash where there is one) | «вилучити» | «Прибрати» takes something out of a list, a group or the timetable and the thing itself stays. «Зняти» clears a mark or withdraws something from the cabinets or from sale. |
| The user manual | «Довідка» | «посібник», «мануал» | «Інструкція користувача» is only the title on the cover of the printed manual. «Підказки» are the short tours of a page. |
| Medical certificate | «Медична довідка» | | Written in full wherever the reader could think of the manual; inside the section itself «довідка» is enough. |
| Block of the home page | «блок» | «віджет» | |

## Pictures

`python scripts/manual_shots.py` starts a temporary copy of the application with demo
data (its own data directory and database; the `SCM_` variables of your shell are not
passed on, and it refuses a database that already has a club), signs in and takes every
picture listed in `scripts/manual_shots.py` (`SHOTS`):
name, page, who is signed in, the size of the window, and what to click or which part of
the page to cut out. It writes WebP files into `static/manual/uk/`. Run it after a
change of the interface and commit what changed.

A picture named in a chapter but missing from `static/manual/uk/` is left out of the page
(the text stands without it); the tests fail on it, so that it is noticed.

`python scripts/manual_shots.py --pdf manual.pdf` also saves the whole manual, as an
administrator sees it, into a PDF file.

## Checks

`tests/unit/test_manual.py` reads every chapter: the header is complete, the address is
unique, links between chapters lead to chapters that exist, pictures exist, `paths` point
to real pages, and the text has no raw HTML. `tests/unit/test_terms.py` keeps the words of
the chapters and of the locale files to the glossary above. `tests/api/test_help.py` covers
who sees what.

## Another language

Chapters of another language go next to `uk/` (`help/en/`), pictures into
`static/manual/en/`. A chapter (by its address) or a picture (by its file name) that the
language does not have yet is taken from Ukrainian, so a translation can grow chapter by
chapter.
