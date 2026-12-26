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
the role, hidden from the person (Settings → Система → «Що бачать тренери»), or when none of its menu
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

1. Відкрийте **«Тренування» → «Відвідуваність»**.
2. ...
```

| Header line | Meaning |
|-------------|---------|
| `title`     | The chapter's name, as short as a menu entry. Required. |
| `summary`   | One sentence under the title and in the table of contents. |
| `section`   | Where it stands in the contents: `start`, `athletes`, `competitions`, `comms`, `club`, `data`, `admin`, `cabinet`. Required. |
| `order`     | Position inside the section (default 100). |
| `audience`  | Who reads it: `all`, `staff` (coaches and administrators; the default), `admin`, `cabinet` (athletes and parents; the staff see these too). |
| `paths`     | Pages the chapter explains, comma separated (`/attendance, /attendance/sessions`). The help button of those pages opens the chapter; the chapter gets an "open this page" button for the first one. `*` is one part of an address: `/athletes/*/family`. |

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
  **«Тренування» → «Відвідуваність»**.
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
there, with a comment, and every rule carries one text it must catch and one it must let
through. The test knows the phrases that mean the banned thing and nothing else; where a
word is also an ordinary word or the right name of another thing («план» of a week,
«сайт» of the club, «поштовий сервіс», «відвідування» as one visit, «параметри» of one
Telegram post), the writer and the reviewer keep to the table.

| Concept | Term to use | Not to use | Note |
|---------|-------------|------------|------|
| Backup | «Резервна копія», plural «Резервні копії» | «бекап» | After the full name was used, a plain «копія» is fine («Створити копію»). «Хмарні копії» are the copies of files in Google Drive; their tab in the settings is «Копії в хмарі». |
| E-mail | «Електронна пошта» as a field label or a heading; «електронна пошта» or «пошта» in a sentence | «e-mail», «E-mail», «Email», «імейл», «мейл» | An address somebody types (`name@example.com`) and the technical words SMTP / IMAP stay. «Електронна пошта» is also the section with mailboxes (ordinary letters), «Автоматичні листи» the settings page of the address the application itself sends from (password recovery, reminders), «скринька» a connected mailbox, «лист» one message of the mail. |
| The application itself | «програма» | «застосунок», «додаток», «система», «сервіс», «сайт», «платформа» | The manual already said «програма» (about 160 times against 30 «застосунок» in the locale files), so the locale files follow it. «Застосунок» stays for the «застосунок-автентифікатор» on the phone. «Система» stays as the author of automatic entries in the change log and as the name of a group of tabs in the settings; «система оцінювання» and the like are ordinary words. |
| Password a mail service gives to programs | «пароль додатка» («Пароль додатка від пошти») | «пароль застосунку», «пароль програми» | Google's own name, so that the person recognises the thing: in a Google account it is found as «Паролі додатків». Not the password of the mailbox and not the password of this application. |
| Names inside Google | as Google's Ukrainian interface writes them: «Паролі додатків», «двохетапна перевірка» | our own words for them | Only where a text tells the person what to find in a Google account. |
| Sign-in name | «Логін» | «ім'я користувача» (next to the password), «юзернейм» | |
| Account | «обліковий запис» | «акаунт» | «Профіль» is something else: the coach's page about themselves and the athlete's card. |
| Sign-in on one device | «сеанс» | «сесія» | |
| Second step of the sign-in | «Двоетапний вхід» | «Двофакторна автентифікація», «2FA», «двофакторний вхід», «аутентифікація» | Google's «двохетапна перевірка» is used only about a Google account. «2FAS» is the name of an authenticator app and stays. |
| The first administrator | «головний адміністратор» | | The owner's requirements call the role «суперадміністратор»; the test does not ban it, and the names of the roles are decided when the role model is rebuilt. A chapter for administrators or coaches never names this account and never hints that it exists: where only it can help, write «зверніться до того, хто обслуговує програму». |
| Default | «типово», «типовий» («Типово вимкнено») | «за замовчуванням», «по замовчуванню», «за умовчанням» | |
| Settings | «Налаштування» (the club's settings, reached by «Налаштування клубу» in the user menu, and anything one sets up) | «адміністрування»; «параметри», «опції» as a name of the section | «Відновити: Налаштування → Резервні копії та дані → Видалені записи.» A tab of the settings has the same name in the tab, in the heading and in the browser title. The page of the club's options is «Загальні налаштування». «Параметри» of one Telegram post (silent, pinned) are not settings. |
| Club | «клуб»: a club of the installation that athletes and coaches belong to (in the code: member club) | «філія», «клуб членства» | The organisation that runs the installation is called by its own name, the one on the club page («У „Гарди“ два клуби»). |
| Athlete | «спортсмен» | «атлет», «учень», «вихованець» | «Дитина» only where the text speaks to a parent. «Атлетика» is an ordinary word. |
| Training session | «тренування» | «заняття» | «Пробне заняття» is the owner's name for a trial visit and is allowed. «Урок» is a video lesson («Відеоуроки»). |
| Change of one training | «зміна тренування»; its kinds «скасовано», «перенесено», «заміна тренера»; the person is «тренер на заміну» | «зміна заняття», «відміна», «замінник» | One date only; the weekly timetable stays. Taking it back is «Прибрати зміну». |
| Training of a coach with one or several athletes outside the groups | «приватне тренування», plural «Приватні тренування» | «індивідуальне заняття», «персональне тренування» | Its statuses: «Заплановано», «Проведено», «Скасовано». |
| Attendance | «Відвідуваність»: the section and the statistics | «присутність», «відвідування» as a name of the section or of the statistics | «Відвідування» is one visit («останнє відвідування»). The mark of one athlete is «Присутній» / «Відсутній» / «Поважна причина»; «присутність на турнірі» is an ordinary phrase. |
| Membership (paid pass) | «Абонемент» | «членство», «підписка» | «Членство у федерації» and «членство в клубі» are different things and keep their names; «підписка на канал» is a subscription in Telegram. |
| Membership plan | «Тариф» («Тариф абонемента») | «план», «тарифний план» | «План» is what a group trains («План тижня») or the route of a team's trip. |
| Club expense | «Витрата» (one record), «Витрати» (the section) | «видаток», «розхід» | What the club paid. «Доходи» in the summary are the payments received; «Різниця» is income minus expenses, not «прибуток»: the program does not see every income of the club. |
| Equipment | «Спорядження»: the club's own things given to athletes; one of them is «річ», giving it is «видача», the way back «повернення» | «інвентар», «екіпірування» for the section | «Інвентарний номер» is the number written on the thing. What the club sells is «товар» of the shop. |
| Discount on a membership | «Знижка», «правило знижки»; the price before it is «Вартість до знижки» | «акція», «бонус» for it | Athletes joined by hand for a discount are an «об'єднання»: «Родина» or «Група». This «група» is not a training group. |
| Notice | «сповіщення»: what the bell shows and what goes to Telegram or by mail | «нотифікація», «оповіщення» | Written by the application, not by a person: «Тестове сповіщення». |
| Reminder | «нагадування»: a notice a rule sends on a schedule | | «Правила нагадувань», «Власне нагадування». |
| Message | «повідомлення»: a text a person wrote | | The cabinet's «Повідомлення», a message in Telegram. The coaches' section with the conversations is «Чати зі спортсменами й батьками». An «оголошення» is a message for many cabinets. |
| Broadcast | «Розсилка», the section «Розсилки» | «масове повідомлення», «бродкаст» | One message to many people over the channel each of them has (the cabinet, Telegram, e-mail). An «оголошення» is only shown in the cabinets. |
| Poll | «опитування»; the ready-made kind is «Підтвердження участі» | «голосування», «анкета» | One question with ready options, sent with a broadcast. A person gives an «відповідь»; «голос» is said only of an anonymous poll. |
| Deleted records | «Видалені записи» (the tab of the settings), «Видалені» (the button above a list) | «кошик», «корзина», «смітник» | «Кошик» stays only as a folder of the mail and of Google Drive. |
| Delete | «Видалити»: the record goes away (to «Видалені записи» where there is one) | «вилучити» | «Прибрати» takes something out of a list, a group or the timetable and the thing itself stays. «Зняти» clears a mark or withdraws something from the cabinets or from sale. |
| The user manual | «Довідка» as the name of the section; «довідка про програму» in a sentence | «посібник», «мануал» for it | A bare «довідка» in a sentence is read as a medical certificate («Як надрукувати довідку про програму»). «Інструкція користувача» is only the title on the cover of the printed manual. The manual is not a «підказка» (the short explanation next to an element) and not an «огляд сторінки» (the guided tour of a page): see the rows below. |
| Medical certificate | «Медична довідка» | | Written in full in headings and names; in a sentence about an athlete's documents «довідка» is enough. |
| The list of things to act on | «Потребує уваги» (the page and the block of the home page); one thing on it is a «пункт»; its buttons «Відкласти» and «Вирішено», the tabs «Активні», «Відкладені», «Вирішені» | «завдання», «задача», «сповіщення» for a «пункт» | A «сповіщення» is a message that was sent; a «пункт» is computed from the records and goes away with its cause. |
| Block of the home page | «блок» | «віджет» | |
| Block of the athlete's profile | «блок»: one titled card of a tab («Документи та згоди», «Федерації») | «віджет» for it | A block can be folded; folded, it shows a one-line summary. «Вкладка» is the row of tabs above the blocks. |
| Names of the built-in disciplines | «MMA», «Греплінг», «Греплінг Gi», «Греплінг No-Gi», «BJJ Gi», «BJJ No-Gi», «Панкратіон» | «грепплінг», «Grappling (No-Gi)», «Pankration» | The official name of a federation stays as the federation registered it, in whatever spelling. |
| Variant of a discipline | «варіант дисципліни» («Варіант дисципліни «Греплінг»») | «піддисципліна» | «Греплінг Gi» and «Греплінг No-Gi» are variants of «Греплінг»; a filter by the general discipline finds the athletes of its variants too. |
| Status of a document | «Наявний», «Відсутній», «Прострочений», «Не підтверджено» | | The first three agree with the document: «Наявна» / «Відсутня» / «Прострочена» for «згода» or «довідка». «Не підтверджено» is a change that waits for approval. |
| Federation | «федерація»; its fee «членський внесок федерації» | «Федерація / асоціація», «асоціація» for it | A federation runs competitions and has its own disciplines, categories and levels. The «асоціація» of the club and its «річний внесок асоціації» are a different thing and keep their names. |
| Belts and sport ranks of an athlete | «Пояси та розряди» (the block of the profile and the module) | «Спортивний рівень» for it | Belts with stripes and sport ranks; titles and other achievements are «Досягнення». |
| Achievement | «Досягнення» (the block and one record of it), kinds «Титул» and «Інше» | «Звання та нагороди» for the block | «Спортивні звання та розряди» stays the name of a scale of ranks. |
| Athletes chosen for a CSV file | «Вибрані для експорту»; «Додати до вибраних», «Прибрати з вибраних» | «Добірка CSV», «кошик» | Personal to the user and kept until cleared. Not «Видалені»: those are deleted records. |
| Athletes chosen in the list | «вибрані спортсмени», «Вибрано: 5», the button «Дії» | «виділені», «масові дії», «пакет» | The same choice serves the actions over many athletes and the CSV file. |
| Tag of an athlete | «мітка» | «тег», «ярлик» | A short word of the club on an athlete. «Відмітка» is a mark of attendance. |
| Hint | «підказка»: one or two sentences about one element, opened with the «i» button next to it | | Never a guided tour and never the manual. The personal switch is «Показувати підказки біля елементів». |
| Guided tour of a page | «огляд сторінки» («Огляд цієї сторінки:»); the one of the home page keeps its name «Знайомство з програмою» | «підказки» for it | Several steps that show where things are; it starts by itself on the first visit and again from the «?» button. |
| The «?» dialog | «Допомога на цій сторінці» | «Підказки» | The button in the top bar and the title of its dialog: the tours of the page and the chapter of the manual about it. |
| Personal settings | «Мої налаштування» | «профіль» for it | The page of the user's own choices (theme, hints, password and security). «Мій профіль» is the page about the user. |
| A switchable part of the program | «розділ» (the page «Розділи програми» of the settings) | «модуль», «плагін» | In the code it is a module; the person switches a part of the program on and off for the club, for the coaches and for the cabinets. |
| Hiding parts from coaches | «Що бачать тренери» | «Інтерфейс» as a page name | The page of the settings where menu items, blocks, filters and tabs are hidden from all coaches or from one. |
| Sections of the settings | «Користувачі й права», «Довідники», «Зв'язок», «Система», «Резервні копії та дані» | «вкладка» for a page of the settings in a chapter | A path names the section, then the page: «Налаштування» → «Система» → «Загальні налаштування». A page that is folded has «Додатково» between them. |
| Whom a setting touches | «Діє на: …» with the fixed audience words | other wordings («стосується», «впливає на») | The line under a page heading of the settings and under a club option (`admin.affects.*`). |
| The cabinet audience | «спортсмени й батьки» | «клієнти», «користувачі кабінету» | Those who sign in to the cabinet: the athletes and their parents. |
| Administrator's settings, as a menu item | «Налаштування клубу» | | Only the entry of the user menu; the heading of the page stays «Налаштування». |
| Uploaded picture of the club | «логотип клубу» | «лого», «емблема» | Of the club that runs the installation; the clubs inside it keep their coloured dots. |
| Generated mark shown without a logo | «стандартний значок» | «аватар» | The first letters of the club's name on a coloured square. |
| Icon of the program | «значок програми» | «іконка», «значок застосунку» | What the browser's tab and the installed application carry: the program's own, not the club's. |
| Theme | «Тема»: «Світла», «Темна», «Авто» (in full «Авто — як на пристрої») | «Як у системі» | «Система» for the device would trip the rule about the name of the application. |
| Interface style | «Стиль інтерфейсу»: «Класичний», «Мінімал», «Діловий», «Контрастний»; the personal «Як у клубі» | «тема» for it, «скін», «оформлення» as its name | The club's choice in «Загальні налаштування», a staff member's own in «Мої налаштування»; every style has a light and a dark theme. The cabinets always use the club's style. |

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
