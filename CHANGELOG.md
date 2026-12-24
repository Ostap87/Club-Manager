# Changelog

All notable changes to Sport Club Manager. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.4.0] - 2026-12-24

**Перед оновленням (насамперед для Docker; установки на Windows без Docker стосується лише пункт про опис API).** Повна таблиця, рядок за рядком: [docs/deployment.md](docs/deployment.md), «Before you update». Коротко:

- **Новий `docker-compose.yml` закриває програму для інших пристроїв.** Якщо програму відкривають з телефона чи іншого комп'ютера за адресою `http://<адреса>:8000`, спершу додайте в `.env` рядки `APP_PORT=0.0.0.0:8000` і `FORWARDED_ALLOW_IPS=127.0.0.1`.
- **Проксі на іншому комп'ютері.** Додайте `FORWARDED_ALLOW_IPS=<адреса проксі>`. Це потрібно вже з новим образом, навіть зі старим `docker-compose.yml`. Рядок `FORWARDED_ALLOW_IPS=*` приберіть.
- **Опис API (`/api/docs`, `/api/v1/openapi.json`) вимкнено в робочому режимі** вже з новим образом. Якщо він потрібен, додайте `SCM_API_DOCS_ENABLED=true`.
- **`PUID=0` більше не підходить** з новим `docker-compose.yml`: вкажіть у `PUID` і `PGID` звичайного користувача та зробіть його власником теки `./data`, інакше програма не зможе записувати дані.
- **Caddy.** Щоб камера сканера працювала, візьміть також новий `deploy/Caddyfile` і створіть контейнер заново: `docker compose --profile https up -d --force-recreate caddy`.

### Added

- QR-код для входу завжди під рукою: у кабінеті спортсмена й батьків біля знака клубу вгорі є значок QR, на кожній сторінці. Дотик відкриває код на весь екран телефона. Щойно його відскановано на вході або телефоном тренера, з'являється «Відмічено» з назвою тренування, і код закривається сам. Якщо відмітити не вдалося або треба підійти до тренера, повідомлення лишається, доки його не закриють. Кілька дітей в одному кабінеті — вкладки з іменами. Поки код відкрито, екран не гасне, якщо браузер це підтримує.
- Нова роль «Адміністратор залу»: людина на рецепції сканує QR-коди відвідувачів своїм телефоном і бачить розклад, але не бачить складу груп, контактів, нотаток, оплат і довідок.
- Нова сторінка «Сканер» і значок сканера вгорі кожної сторінки: камера вмикається сама й читає код за кодом. У журналі змін видно, хто сканував.
- Нове право «Сканувати відвідувачів на вході». Його одразу мають адміністратори й ті, хто може відмічати відвідуваність, навіть якщо клуб приховав «Відвідуваність» у меню.
- QR-коди тепер читаються камерою і в браузерах без вбудованого зчитувача, також на пристрої на вході та в «Сьогодні».
- Під вибором ролі написано, що вона дозволяє.
- «Не прийду» в кабінеті: спортсмен чи батьки попереджають про одне тренування або кілька днів і вказують причину; тренер бачить це на сторінці «Хто не прийде» й отримує сповіщення.
- Фото нової медичної довідки з кабінету; довідка починає діяти після перевірки клубом.
- «Найближчі турніри» в кабінеті та вибір клубів, за турнірами яких стежити.
- «Хочу взяти участь» біля турніру в кабінеті: спортсмен чи батьки надсилають заявку з коментарем, доки на неї не відповіли — можуть відкликати. Тренер бачить її в «Потребує уваги» й на сторінці турніру: додає спортсмена до списку клубу або відхиляє з поясненням. Родина отримує сповіщення. Організатору змагань заявку, як і раніше, подає клуб.
- Фото нового страхового поліса з кабінету; поліс зараховується після перевірки клубом.
- У турнірі можна вказати клуб і не показувати його в кабінетах.
- Реквізити для оплати: у налаштуваннях вказують IBAN, картку, посилання чи примітку, а батьки копіюють їх у кабінеті разом із готовим призначенням платежу. Клуб може мати власний рахунок. Змінює їх лише той, кому дали це право. Адміністраторові його дає той, хто обслуговує програму, тренерові чи помічникові — адміністратор, який сам його має; вони змінюють реквізити лише своїх клубів. Про кожну зміну дізнаються адміністратори; журнал змін зберігає, що було й що стало.
- Дотик до імені у відвідуваності відкриває вікно з телефонами спортсмена й батьків, кнопками «Написати» і «Відкрити картку» — за правами того, хто дивиться.
- Біля імені у списку тренування видно «Повідомив(ла)» з причиною, якщо спортсмен чи батьки попередили, що не прийдуть.
- Журнал змін записує все: також особисті налаштування, права й шаблони Telegram, налаштування хмари, склад виїздів команди, зв'язки листів із людьми та відкриття документів (згоди, довідки, страховки, чеки, вкладення).
- Записи журналу змін зберігаються обмежений час: звичайні — 90 днів, важливі (гроші, права, входи, згоди, медичні документи, видалення назавжди, експорт, копії) — 365. Строки змінює суперадміністратор у «Загальних налаштуваннях».
- Перед першим прибиранням журналу, після зміни строку, відновлення з копії чи довгої перерви в роботі програма чекає 7 днів і показує, скільки записів і якого дня буде прибрано.
- «Як з вами зручно зв'язатися?»: у профілі, у кабінеті та в картці спортсмена можна вибрати до трьох способів у порядку зручності — дзвінок, Viber, WhatsApp, Telegram, пошта чи повідомлення в програмі. Біля телефонів видно значки з номерами 1, 2, 3; дотик відкриває дзвінок, чат або лист.
- Батьки й дорослі спортсмени бачать у кабінеті телефон тренера своєї групи чи приватного тренування, якщо тренер на це погодився. Після оновлення не показується жоден номер: кожен тренер спершу читає у своєму профілі, що саме побачать сім'ї, і вирішує сам. Програма нагадає йому про це.
- «Призначення тренерів» показує адміністратору, хто з тренерів ще не погодився показувати номер або не має телефону.
- Після прийняття запрошення відкривається сторінка з контактами: її можна заповнити одразу або натиснути «Пізніше».
- Резервні копії можна шифрувати: програма дає ключ відновлення і вмикає шифрування лише після того, як ви підтвердите, що зберегли його. Старі копії відкриваються, як і раніше.
- Нові команди: перевірити копію та розшифрувати її у звичайний zip.
- Нова сторінка «Особисті дані»: попередження, коли з одного облікового запису відкрили або вивантажили незвично багато карток. Програма нічого не блокує і не записує, чиї це картки.
- Там само — записи, старші за строк: спортсмени, які вибули, прострочені довідки й поліси, давні запити на пробне. Самі вони не зникають; вибране переходить у «Видалені записи». Картки з оплатами, замовленнями, річчю клубу чи новим пробним лишаються.
- Двоетапний вхід став обов'язковим для адміністраторів: після оновлення є 14 днів на налаштування, програма нагадує про дату.
- Новий параметр клубу «Обов'язковий другий крок для працівників» (спочатку вимкнений).
- Двоетапний вхід можна перенести на новий телефон: старий діє, доки не введено правильний код із нового. Резервні коди можна роздрукувати.
- Програма повідомляє про вхід із нового пристрою; кнопка «Це не я» завершує сеанси, повертає пошту, двоетапний вхід і Telegram, якщо їх змінили з того пристрою, і встановлює новий пароль. За посиланням із листа двоетапний вхід і резервні коди не змінюються.
- Якщо код двоетапного входу не підходить через неточний годинник, програма каже, на скільки хвилин він помиляється.

### Changed

- Сторінка «Журнал змін» стала коротшою: фільтри згорнуто, на сторінці 12 записів, посилання видно.
- Журнал змін більше не зберігає значень із профілів тренерів і адміністраторів (телефон, пошта, Telegram, дата народження, розповідь про себе, хобі): видно лише, що поле змінено. У давніших записах ці значення приховано.
- «Зручний спосіб зв'язку» в профілі замінено на вибір до трьох способів; те, що ви вказали раніше, стало першим.
- Особистий кабінет розбито на короткі сторінки: «Тренування», «Оплата», «Документи», «Результати», «Особисті дані». На першій — найближче тренування з кнопкою «Не прийду» й лише те, що потребує уваги.
- Обрана дитина зберігається на всіх сторінках кабінету й у QR-коді; позначка на вкладці показує, для кого є щось важливе.
- Сповіщення кабінету ведуть одразу на потрібну сторінку. Після входу відкривається саме та сторінка й дитина, на яку вело посилання.
- Телефони в кабінеті відкривають дзвінок.
- Склад групи, черга й нотатка групи видимі лише тим, хто має доступ до спортсменів чи відвідуваності або змінює групи. Контакти відповідального видно лише з правом на контакти.
- Турніри, внесені до цього оновлення, родинам не видно. Щоб показати, натисніть «Показати родинам» на сторінці «Турніри».
- Картку «Турніри та результати» поділено на «Найближчі турніри» й «Результати змагань».
- «Потребує уваги»: спершу види справ із кількістю, потім справи одного виду, термінові вгорі; інші справи тієї ж людини показано поруч.
- «Звіти» починаються з готових звітів простими словами; зайві фільтри й колонки згорнуто. Збережені шаблони й старі посилання працюють.
- Список спортсменів типово не показує тих, хто вибув; їх видно за посиланням «Показати тих, хто вибув».
- Неповнолітнього позначено один раз: «до 18».
- Головна: найпотрібніші дії вгорі, «Перші кроки» в одному рядку, на телефоні чотири блоки й кнопка «Показати ще блоки».
- Налаштування й довідники стали коротшими: рядок відкривається натисканням, форма додавання згорнута.
- У меню з'явилася група «Тренування»: розклад, відвідуваність, відеоуроки, приватні тренування.
- Картка «Страхування» в кабінеті показує й поліс, куплений на окреме змагання.
- Перенесення даних: групи полів згорнуто, видно, скільки полів вибрано.
- «Витрати» перенесено в меню з групи «Звіти й обмін» до групи «Клуб».
- «Відвідуваність» і «Сьогодні» тепер один розділ із вкладками «Сьогодні», «Інший день» і «Журнал». Старі адреси працюють.
- Відмітка зберігається одразу, для будь-якого дня. Ніхто не стає присутнім чи відсутнім сам: невідмічений спортсмен не рахується ніде. Щоб зняти відмітку, натисніть ту саму кнопку ще раз.
- «Решта присутні» не чіпає тих, кому зараз не можна тренуватися, і тих, хто попередив, що не прийде. «Решта відсутні» ставить тим, кому не можна тренуватися, «Поважна причина».
- Якщо відмітку щойно змінив хтось інший, дотик на застарілому екрані її не перезаписує, а показує нову.
- Помічник тренера в нових клубах бачить групи й розклад без права змінювати. У клубах, де помічники вже є, нічого не змінюється: «Потребує уваги» запропонує адміністратору надати це право.
- Телефони спортсменів і батьків у картці, звітах і списках — посилання: дотик пропонує подзвонити.
- Абонементи, страхування, замовлення, атестація та результати на телефоні — короткі рядки: ім'я й головне, решта та дії відкриваються дотиком.
- В абонементах і страхуванні першими стоять ті, з ким треба щось зробити; довгі списки поділено на сторінки, є «Показати всі».
- Розклад на телефоні відкриває сьогоднішній день, інші дні — за один дотик; посилання на тренування відкриває його день.
- Каталог магазину і список спортсменів на телефоні стали компактними.
- Перенесення даних: два кроки — кого передати і що передати; типово лише ім'я та дата народження. Рядок «Що передати» завжди показує вибране, разом із файлами.
- «Що бачать тренери»: розділи зібрано за групами меню.
- Звіти на телефоні — перелік рядків, що розгортаються, замість таблиці з прокручуванням убік.
- Вкладку «Боржники» й такий самий вибір у фільтрі «Абонемент» бачить той, хто має доступ до оплат.
- Журнал змін: записується друк згоди, а для результатів опитування — кількість людей.
- Програма не приймає паролів, які легко вгадати. Перевірка відбувається без інтернету.
- Перед зміною прав і реквізитів для оплати, вивантаженням списків, завантаженням резервних копій, налаштуванням хмари й пошти клубу та іншими важливими діями програма просить підтвердити, що це ви.
- Неправильний пароль, введений у вже відкритому сеансі, враховується в обмеженні спроб входу, зокрема під час підключення Telegram. Чужі спроби входу не заважають підтвердити дію у вже відкритому сеансі.
- «Це не я» повертає і Telegram, який був підключений раніше. Якщо повернути його не можна, про це сказано на сторінці.
- Про зміну або повернення пошти облікового запису програма пише і на стару, і на нову адресу.
- Новий телефон для двоетапного входу потрібно підтвердити за 30 хвилин; неправильні коди враховуються в обмеженні спроб.
- «Журнал» відвідуваності поділено на сторінки по 20 записів; вибрані фільтри зберігаються.
- Довідка на телефоні починається зі списку розділів: торкніться назви, щоб відкрити розділ.
- Форма спортсмена стала короткою: ім'я, дата народження, клуб і контакти вгорі, решта — у рядках, що відкриваються. Рядок показує, чи є в ньому дані, і відкривається сам, якщо там помилка або обов'язкове поле.
- Склад команди, контроль ваги, результати турніру, призначення тренерів, вагові категорії, сповіщення, хмара та двоетапний вхід на телефоні — рядки, що відкриваються, замість таблиць із прокручуванням убік.
- Форма «Додати турнір» згорнута під списком; кнопка вгорі відкриває її.
- «Пробні заняття» на телефоні: фільтри й статистика згорнуті, видно, чи вибрано фільтр.
- «Сканер»: після коду, введеного вручну, сторінка сама показує результат, а поле готове до наступного коду.
- Страховка, строк якої добігає кінця, тепер має позначку «Закінчується», як довідки й абонементи.

### Fixed

- Після відновлення з резервної копії, перерви в роботі понад тиждень чи збою годинника «Видалені записи» не зникають назавжди одразу: програма попереджає знову й чекає 7 днів. Після оновлення такі 7 днів почнуться один раз у кожному клубі.
- Якщо годинник сервера якийсь час поспішав, автоматичне видалення більше не зупиняється, щоденна резервна копія, підсумок місяця й сповіщення не пропускаються, нові повідомлення не вважаються прочитаними, а вхід і надсилання заявок не лишаються заблокованими.
- Кількість вибраних спортсменів під час додавання до команди тепер правильна й після кнопки браузера «Назад» та після зміни пошуку.
- Якщо тренер виправив відмітку після сканування в «Сьогодні», повторне сканування на вході її не змінює.
- Назви турнірів у списку на телефоні більше не обрізаються.
- У складі команди позначки «Їде» й «Житло» спрацьовують від дотику до будь-якого місця клітинки.
- Позначки в налаштуваннях сповіщень більше не стискаються біля довгих назв на телефоні.
- Довгі імена й адреси пошти в картці спортсмена більше не обрізаються.
- Назви змагань у кабінеті на телефоні більше не обрізаються.
- Прізвища у відвідуваності на телефоні більше не розриваються посередині слова.
- Тренування, з якого зняли всі відмітки, більше не рахується проведеним: його можна скасувати чи перенести.
- Порожній список більше не надсилається на погодження, а неправильний час не створює другого запису того самого тренування.
- Якщо помилка в полі згорнутого рядка, рядок відкривається сам і показує її.
- Однакові за датою чи назвою записи більше не переходять зі сторінки на сторінку в довгих списках.
- Сканер QR-кодів отримує доступ до камери і тоді, коли програма працює за Caddy.
- Перевірка резервної копії більше не розпаковує всі файли.
- API пояснює помилку, якщо замість тексту надіслано файл.
- На телефоні назви команд, травм, полісів, досягнень і довгі імена видно повністю, а кнопка «Відкрити» у сповіщенні більше не звужує його текст.
- Телефони, пошту й посилання на сторінках «Про клуб», «Контакти» та в кабінеті легше натиснути.
- Пробне заняття зі станом «Купив абонемент» більше не можна випадково повернути до «Заявка» кнопкою «Змінити».
- Програма більше не показує посилань і пунктів меню, які для цієї людини відповідають «немає доступу».

### Security

- Контейнер Docker працює з меншими правами: файли програми лише для читання, порт типово відкритий тільки на цьому комп'ютері.
- Адресу відвідувача програма бере лише від проксі, яким довіряє, а не від будь-кого.
- Сторінки більше не містять вбудованих стилів, тому правила безпеки для браузера суворіші.
- Права доступу до всіх адрес програми перевіряються автоматично перед кожним оновленням.
- Щотижня програма й образ Docker перевіряються на відомі вразливості; випуск публікується лише після повної перевірки.
- Нова пам'ятка [«Що робити після інциденту»](docs/security/incident.md): доступ, комп'ютер, резервна копія або бот у чужих руках і навчальне відновлення з копії.

## [1.3.0] - 2026-12-23

Перед оновленням зробіть копію всієї теки з даними. Під час першого запуску програма сама виконає 12 нових міграцій; окремих дій не потрібно. Повернення на 1.2.1 перевірено на тестових даних: стара версія відновлює резервну копію, зроблену до оновлення. Те, що ви введете вже у версії 1.3.0, до цієї копії не потрапить.

Після оновлення перевірте права тренерів на нові розділи («Налаштування» → «Користувачі й права» → «Права тренерів») і скриньку на сторінці «Автоматичні листи»: найкраще, коли доступ до неї має лише той, хто обслуговує програму.

### Added

**Тренування**

- Зміна одного тренування: його можна скасувати, перенести або провести з іншим тренером, не змінюючи тижневий розклад. Натисніть олівець біля тренування на вкладці «Розклад» або в блоці «Найближчі тренування» на сторінці групи. Зміну видно в розкладі, у відвідуваності та в кабінетах спортсменів і батьків. За скасоване тренування нічого не списується, перенесене відмічають і списують за новою датою. Групу сповіщає сам тренер: перевіряє готовий текст у блоці «Сповістити групу» і натискає «Надіслати». Сповіщення приходить у кабінет, а в Telegram і на пошту — якщо людина це ввімкнула.
- «Приватні тренування» (меню «Спортсмени»): облік тренувань поза групами з одним або кількома спортсменами, зі станами «Заплановано», «Проведено» і «Скасовано». Проведене тренування списує одне тренування з абонемента, якщо в тарифі позначено «Рахується для приватних»; коли списати немає з чого, програма вказує причину. Тренування видно також у профілі спортсмена, у його кабінеті та на сторінці «Сьогодні». Тренер бачить лише свої тренування; щоб додавати їх, йому потрібне право «Редагування».
- «Сьогодні»: сторінка тренера для телефона з тренуваннями дня. Дотик до імені відмічає спортсмена присутнім, ще один — відсутнім; «Решта присутні» і «Решта відсутні» відмічають тих, хто ще без відмітки. Біля імені видно, що немає дійсної довідки, є борг, абонемент вичерпано, діє обмеження або сьогодні день народження, — лише те, на що тренер має право. Є швидкі дії «Сканувати QR», «Додати пробного» і «Написати групі».

**Спортсмени**

- Попередження «Можливий дублікат»: програма порівнює телефон, пошту та прізвище, ім'я й дату народження з іншими спортсменами клубу, зокрема видаленими. Це діє під час додавання й редагування, імпорту CSV, перенесення даних файлом, запису на пробне заняття та схвалення запитів на зміни. Можна відкрити наявного спортсмена або підтвердити, що це інша людина; підтвердження видно на сторінці «Журнал змін». Відновити видаленого може лише адміністратор.
- Дії для кількох спортсменів у списку «Усі спортсмени»: «Змінити групу», «Змінити статус», «Додати мітку», «Написати» та «Експорт», до 500 спортсменів за раз. Перед зміною групи, статусу чи мітки видно, що зміниться, у кого і кого буде пропущено; виконується все або нічого. Якщо зміни тренера потребують схвалення, адміністратор отримує один запит і схвалює або відхиляє його цілком.
- «Мітки»: власні короткі позначки клубу для спортсменів із фільтром у списку. Перелік веде адміністратор: «Налаштування» → «Довідники» → «Мітки».
- Значки Telegram, WhatsApp і Viber біля мобільних номерів спортсменів, батьків, тренерів, команд, груп, пробних занять, на сторінках «Контакти» і «Про клуб». Кнопка «Зберегти в телефон» передає контакт спортсмена, батьків, тренера або запису з розділу «Контакти» QR-кодом чи файлом .vcf; кожне збереження записується в «Журнал змін».

**Справи та зв'язок**

- «Потребує уваги» (меню та блок на головній сторінці): один список справ, що чекають на дію. У ньому борги й строки абонементів, медичні довідки, страхування, неповернуте спорядження, звернення без відповіді, листи й сповіщення з помилками та збої Telegram і хмарного сховища. Кожен бачить лише те, до чого має доступ. Кнопки «Відкласти» і «Вирішено» діють тільки для того, хто їх натиснув. Скільки годин звернення може чекати на відповідь, задає поле «Звернення без відповіді, годин» на сторінці «Загальні налаштування» (типово 72).
- «Розсилки» (меню «Зв'язок»): одне вікно, щоб написати групам, вибраним спортсменам, учасникам турніру, боржникам, тим, у кого закінчується довідка, або всім. Канали — Telegram, електронна пошта й кабінет, з основним і запасними; надсилання одразу або за розкладом. Перед надсиланням видно, скільки людей отримає повідомлення і в кого немає жодного каналу. В історії є стан для кожного одержувача і кнопка «Повторити недоставлені». Для розсилок є окреме право.
- Опитування в розсилках: власне питання з 2–10 варіантами, іменне або анонімне, чи готове «Підтвердження участі» в тренуванні, турнірі або зборі. Відповідають у Telegram або в кабінеті на сторінці «Опитування»; від одного спортсмена рахується одна відповідь. Результати, перелік тих, хто не відповів, і файл CSV відкриваються зі сторінки розсилки. В анонімному опитуванні ніхто не бачить, хто що обрав.

**Клуб і фінанси**

- «Спорядження»: перелік речей клубу (тип, розмір, інвентарний номер, стан), видача спортсменам до певної дати, застава й повернення. Одну річ не можна видати двічі. Видане показано в профілі та кабінеті спортсмена; для нагадувань є тип правила «Повернення спорядження». Поки спортсмен не повернув річ, його не можна видалити назавжди. Тренер типово не бачить, кому що видано: це право надає адміністратор.
- «Витрати» (меню «Звіти й обмін»): дата, категорія, сума, примітка й чек, порівняння з попереднім місяцем та експорт CSV. Категорії можна додавати, перейменовувати й вимикати. Якщо за цей або попередній місяць є витрати, на сторінці «Підсумок місяця» з'являється блок «Доходи й витрати». Типово витрати бачать лише адміністратори; тренер із наданим правом бачить витрати, але не доходи й різницю.
- «Знижки на абонементи» («Налаштування» → «Довідники»): сімейні та групові правила у відсотках або сумою, для певних тарифів і періоду. Під час оформлення абонемента програма показує розрахунок, і від знижки можна відмовитися. У родині рахуються всі спортсмени клубу, крім тих, хто вибув, тому пропозицію отримує і перша дитина. Зміна правила не змінює вже оформлені абонементи.
- Посилання для скидання пароля від адміністратора: на сторінці користувача натисніть «Надіслати посилання», і людина сама задасть новий пароль. Посилання приходить їй на пошту та в підключений Telegram; адміністратор бачить лише, куди його надіслано. Тимчасовий пароль залишається запасним способом.

**API**

- Нові адреси в `/api/v1`: `/today`, `/private-trainings`, `/groups/{id}/changes`, `/athletes/bulk`, `/tags`, `/attention`, `/broadcasts`, `/polls`, `/equipment`, `/expenses`, `/membership/discounts`, `/admin/users/{id}/reset-link`.
- Створення та зміна спортсмена і запис нової людини на пробне заняття можуть повернути 409 зі списком схожих спортсменів; щоб зберегти, повторіть запит із `confirm_duplicate=true`. В імпорті CSV і в обміні такі рядки пропускаються, доки їх не підтверджено. Надання прав адміністратора потребує `confirmed_email`, якщо в обліковому записі є пошта.

### Changed

- Для тренера, який бачить розклад груп або проводить приватні тренування, першою відкривається сторінка «Сьогодні»; «Головна» лишається в меню. Змінити це для всіх або для одного тренера можна в «Налаштування» → «Система» → «Що бачать тренери», рядок ««Сьогодні» відкривається першою».
- Під час імпорту CSV і перенесення даних файлом можливі дублікати типово пропускаються, доки ви не вкажете, що це інша людина.
- Публічна форма пробного заняття позначає для працівників також збіг за ім'ям і датою народження та збіг із видаленим спортсменом.
- Вибирати спортсменів у списку можна і на картках, і в таблиці; право на експорт для цього більше не потрібне.
- Якщо у спортсмена два абонементи закінчуються одного дня, групове тренування спершу списується з того, що не рахується для приватних.
- Блок на головній сторінці про незаповнені картки тепер називається «Неповні дані спортсменів».
- Стан Telegram-бота оновлюється сам приблизно кожні 15 хвилин.

### Fixed

- Кілька повідомлень, написаних у чаті майже одночасно, більше не дають двох сповіщень замість одного.
- Сповіщення, яке остаточно не вдалося надіслати, більше не надсилається повторно, а збій одного сповіщення не зупиняє решту.
- Номери виду `+380 (0) 67…` правильно набираються й копіюються, а посилання Viber на сторінці «Про клуб» працює і для номерів, записаних без `+380`.
- «Журнал змін» називає спортсменів на ім'я в записах про відвідуваність.
- Якщо рішення щодо запиту на зміни вже ухвалено в іншій вкладці, відкривається сторінка запиту з поясненням, а не помилка.
- На телефоні довгі прізвища не розсувають сторінку, імена учасників турніру не стискаються, а слова в нижньому меню не розриваються.
- З розділу довідки «Часті запитання» прибрано зайві службові рядки, а розділи довідки більше не посилаються на сторінки, яких читач не має.

### Security

- Пароль, пошту, двоетапний вхід, сеанси й активність облікового запису адміністратора змінює лише він сам або той, хто обслуговує програму. Це діє для адміністратора будь-якого клубу.
- Людина, яка стає адміністратором, починає з нового пароля, а під час призначення потрібно підтвердити, що вказана пошта належить саме їй. Чинних адміністраторів це не стосується.
- Налаштування на сторінці «Автоматичні листи» змінює лише той, хто обслуговує програму. Адміністратор із правом на загальні налаштування бачить їх і може надіслати пробний лист.
- У запитах на пробне заняття посилання на схожого спортсмена, зокрема через API, отримує лише той, хто може відкрити його картку.
- Лист із підсумком місяця перед надсиланням перевіряється ще раз: якщо одержувач уже не має права на якусь із сум, лист не надсилається.

### Відомі обмеження

- Тренер на заміну не отримує сповіщення про своє тренування, а про накладання тренувань у часі програма не попереджає.
- Якщо групу перенесли на день, де є запис відвідуваності на іншу годину, змінити або прибрати перенесення можна лише після видалення цього запису. Те саме можливе із записом без години, якщо інше тренування того дня згодом скасували.
- Якщо перенесене тренування відмічено на іншу годину, його можна відмітити ще раз у його власний час, і з абонемента спишеться два тренування. Це рідкісний випадок: на сторінці відмітки поля для години немає.
- Коли надсилання в Telegram або поштою повторюється після збою, зрідка може надійти друге таке саме сповіщення.
- У копії старої розсилки лічильник може показати більше спортсменів, ніж позначено, якщо хтось відтоді вибув. Повідомлення вони не отримають.
- Борг за попереднім абонементом після оформлення наступного зникає з «Потребує уваги», як і з вкладки «Боржники». Спершу внесіть оплату.
- Перед випуском не перевірялися: робота зі справжніми Telegram-ботом і поштою, сканування камерою та збереження контакту на справжніх телефонах, програма читання з екрана і сервер PostgreSQL.

## [1.2.1] - 2026-12-22

Before upgrading, keep a copy of the entire data directory. Migration `cloud_0002` clears the old Drive scheduler timestamp, not files. The next successful file operation sets the new sync time.

### Added

- Dashboard: mailbox problems and queue counts, last successful mail sync, Telegram poll and Drive sync. The super-admin can see the last successful local backup, size, location and warnings.
- The sidebar, API and new archives share the project version. Asset URLs change across upgrades even if the file timestamps and sizes match.
- A copy icon next to codes, e-mail addresses, phones, links and similar values (athlete card and documents, 2FA codes with «Копіювати все» and the key, Telegram codes and links, invite links, group, club, coach and helper contacts, insurance policy, cabinet). It shows «Скопійовано.» and works on plain HTTP in the local network too. One click on such a value selects all of it. Nothing hidden before is shown now.

### Changed

- One place for everyday contact: the «Зв'язок» menu opens with «Чати зі спортсменами й батьками» (cabinet messages, formerly «Чат»), «Електронна пошта» (formerly «Пошта») and Telegram; «Написати адміністратору» and the coaches' inbox moved there from «Клуб». Long menu names wrap instead of being cut. Addresses, rights and history are unchanged.
- «Пошта клубу» in the settings is now «Автоматичні листи», with a line saying these are the letters the program sends itself (password reset, reminders). It and «Електронна пошта» link to each other for those who may open both, and say that each is set up and checked on its own.
- What happened to a letter is visible: a mailbox shows «Налаштовано», a letter «У черзі», «Сервер прийняв лист» (with a note that this does not yet prove it reached «Вхідні») or «Помилка». A letter held by a refused login says so next to it, to whom it is addressed, that it goes out by itself once the connection works, and links «Перевірити підключення скриньки».
- The mailbox check reports IMAP (receiving) and SMTP (sending) separately and names the one that failed. Typical refusals get a plain hint (e.g. SMTP 535 «Сервер відхилив вхід. Перевірте адресу та пароль додатка»); administrators also see a short technical code. Passwords, tokens and raw server replies are never shown or logged.
- The test letter on «Автоматичні листи» shows the recipient, the subject to search for and the result, and warns when your own connected mailbox has a connection error.

### Fixed

- The cabinet QR hint wraps on small screens. Copy controls cover narrow athlete rows, emergency contacts, usernames, Telegram handles and mail recipients. Copied phone numbers use compact international form for Ukrainian numbers.
- Contact addresses use the account e-mail validator. Saving mailbox settings runs both connection checks. A test-letter receipt comes from the actual attempt, not the URL. Uncertain sends require explicit confirmation even without JavaScript.
- A refused SMTP login no longer marks a letter as failed for good: it is held and sent exactly once after the password or the server settings are fixed. A manual retry works on the same queued letter and never creates a second one; a letter that may already have gone out asks for confirmation first.

## [1.2.0] - 2026-12-21

### Added

- Separate roles (owner's decision Q2): head coach, coach, assistant, parent and athlete next to the administrator. Each staff role has default rights the administrator changes for the whole club in the permission matrix, and a person's own levels still override them. Existing coaches get the role of their last preset with the same rights; cabinet accounts linked only as a parent become «Батьки». New API: `GET /api/v1/admin/roles`, `PUT`/`DELETE /api/v1/admin/roles/{role}/permissions`, `DELETE /api/v1/admin/permissions/{user_id}/{resource}`, `POST /api/v1/admin/permissions/{user_id}/reset`; users and invitations return the role and its `tier`, and `/api/v1/auth/me` adds `club_role`. The presets API is deprecated.
- Administrators' rights (owner's decision Q8): the super-administrator sets, for each administrator, the level of eight sections of the admin area (staff accounts, coaches' rights, what coaches see, sections of the program, club settings, deleted records, deleting for good, audit log) on the new tab «Права адміністраторів», and can give a coach or an assistant the administrator's powers in one club from their user page. An administrator acts only in the clubs he belongs to. New API: `GET`/`PUT /api/v1/admin/admin-rights`, `DELETE /api/v1/admin/admin-rights/{user_id}/{right}`, `PUT /api/v1/admin/admin-rights/people/{user_id}`; every change is audited. Only the super-administrator changes the levels of a coach with the administrator's powers; such a coach cannot raise his own levels or the defaults of his own role, and his `admin.*` levels go when his role leaves the coach tier. `GET /api/v1/notifications/status` needs `admin.options` like its page.
- Club switcher (owner's decision Q8-5): the super-administrator moves his session to any club of the installation from the «Клуб» menu in the top bar and acts there as an administrator, whatever his row in that club; each switch is audited, and the cookies that carry another club's token are dropped. Nobody else sees the menu, and an installation with one club does not show it. API: `GET`/`POST /api/v1/account/club`.
- «Моя команда» (owner's decision Q2-6): a head coach invites coaches and assistants, a coach assistants, with the usual invitation link; the appointee gets his role's defaults, never wider than the appointer's own levels, and the coach may narrow them per section or take the person out of the club. Levels set by the administrator stay his, and lowering a coach lowers his appointees too. The administrator switches this off per person or role with the new matrix row «Моя команда» (`staff.appoint`). Wider powers come only from the super-administrator. API `/api/v1/my-team`; migration `core_0014` records who appointed whom.
- «Моя команда», follow-ups (owner's decisions, roles.md §9.1): a user an administrator creates directly records him as appointer (never shown to other administrators when it is the super-administrator; a coach acting with the administrator's powers records nobody). A coach may have at most 10 pending invitations at once (422 `invite.error.too_many_active`); administrators are not limited. When a coach is switched off, deleted, demoted or taken out by his head coach, his helpers stay active and the administrators of each of his clubs get one in-app notice listing that club's helpers. An administrator demoted below administrator takes nobody along: the people he appointed lose the link to him, their levels unchanged, and the change is audited.
- Minor athletes get a small amber "<18" badge on their profile photo and on list avatars, so coaches see at a glance who is under 18. It shows only to users who can already see the athlete's age.
- The parent (emergency) contact can be marked as verified after the coach calls or meets the parents: a "Confirm" button for users with direct write access to contacts, a "Confirmed on {date}, {who}" status, and API `POST`/`DELETE /api/v1/athletes/{id}/emergency-contact/verify`. The mark clears itself whenever the phone or name changes, and every change is audited.
- Club setting «Стиль інтерфейсу» and a personal style choice for staff on the account page; the athlete and parent cabinet always uses the club's style, and the style is applied on the first paint.
- A «Батьки / опікуни» block in the athlete's contacts: up to two parents or guardians, each with name, relation (mother / father / guardian / other), phone, e-mail and Telegram. It shows in the profile, the edit form, the personal cabinet (the athlete or a parent fills it in, through the usual approval), the print sheet, reports, CSV import and exchange, and the API (`parents` in `AthleteIn` / `AthleteOut` and the cabinet's own-data request). A minor needs at least one parent phone; when there are no entries, the emergency contact becomes the first entry. A phone-linked guardian Telegram chat is unlinked when its number no longer belongs to any entry or the emergency contact. The emergency contact itself stays as it is.
- Each parent's contact can be marked as verified after the coach calls or meets the parents: a "Confirm" button for users with direct write access to contacts, a "Confirmed on {date}, {who}" status, and API `POST`/`DELETE /api/v1/athletes/{id}/parents/{parent_id}/verify`. No form, API body or cabinet request can set the mark; it clears itself whenever the entry's name or phone changes, and every change is audited. Migration `athletes_0009` moves existing emergency contacts that are a parent's (confirmed, of a minor, or with a parent's relationship) into the first entry together with their mark.

### Changed

- «Написати адміністратору» (#171 and its follow-up): a coach, assistant or head coach writes to the administrator of the program from the application, without his address. The message is stored, never emailed (a copy in the club's mailbox would show it to the club), and the administrator of the program gets one in-app notice per message and reads it on «Повідомлення від тренерів». At most five messages an hour per person. API `POST /api/v1/contact-admin`.
- Groups (#172): a group needs a coach or a responsible person; «Лише мої групи» also lists the groups where the user is the responsible person, and the group page shows the responsible person's email and phone to the club's staff.
- Change log CSV (#173): «Експортувати список (CSV)» downloads the filtered log with six columns (time, who, action, section, record, changed fields without values), at most 10 000 rows; the export is itself recorded.
- «Журнал змін» (S2.SD, settings.md §4.5): the page and its API are open to the head administrator only; others get the neutral refusal. Every entry and every changed field is named in words, in the log, the athlete's «Історія» and the home page; medical values are never recorded. Quick periods follow the club's clock, and a filter date outside 2000–2999 is explained instead of ignored.
- Forms returned with errors keep what was typed and chosen: the athlete form keeps the chosen photo and consent scan (held for two hours, for the same user and club only, and checked again on saving), and a refused payment reopens its dialog with the typed values and the errors. The edit forms on the membership and medical pages show an error summary, the member club is starred when required, and the freeze start date is kept.
- Settings, foundation (settings.md §9): every settings page uses one layout with its title, a short lead and, where it matters, «Діє на» (whom the setting affects); the pages are grouped as in the new settings structure, and «Видалені записи» now sits under «Налаштування» → «Резервні копії та дані» in the interface and the manual. Texts that other administrators read never name the head administrator. The addresses and the API stay the same.
- Settings, navigation and home page (settings.md §16.1): «Налаштування» (`/admin`) opens a home page with one card per section and one row per page this administrator may open, each with a short description and a «Лише власник програми» badge where it applies, plus a link to the personal settings. From 768 px the settings show two one-line rows of links (sections, then the pages of the current section) that scroll sideways when they do not fit; on narrower screens one page select grouped by section replaces them, with a «Перейти» button when scripts are off. A skip link leads past the navigation. A page only the head administrator may open tells other administrators so without naming anyone.
- Settings, «Функції програми» and «Що бачать тренери» (settings.md §16.2): every function has its own switches for the club, the coaches and the athletes' cabinet, and the functions it needs are listed. A function cannot be switched on while a function it needs is off; switching off a function others need asks for confirmation; a switch that is on can always be turned off. When the program refuses a switch, the page says why and focus returns to the switch. The interface page shows the functions that are off, warns when everything would be hidden, and asks before a reset. The daily checks (medical, membership, notifications, Telegram) skip a club that has the function off, and keep working for the other clubs. API: a refused switch answers 422 with `message`.
- Settings, «Права тренерів» (audit R161-4): the coaches' rights open as the whole table or as one coach's list (`?coach=`). Without a choice, wide screens show the table and narrower ones the list of the first coach; the legend folds away on a phone. The coach columns are narrower, so many coaches no longer make the table several screens wide. Deleted or hidden coaches are left out of rights changes, and focus stays on a right after it is changed.
- Settings, «Загальні налаштування» and the data pages (audit R161-6): every option says «Діє на»; the time zone is chosen from a short list, with «Інший…» for the part of the world and the city, and an over-long city is refused in its row. The backup, cloud, storage, data-exchange and «Видалені записи» pages share one layout, and wide tables scroll inside their card. On «Видалені записи», only administrators with the right to delete for good see that button, and another administrator never sees the program's owner named as the one who deleted a record. Confirm dialogs on these pages name their buttons.
- Settings, manual (settings.md §16, task F): the help chapters use the new page names and paths of the settings; the new chapter «Налаштування клубу» (`/help/club-options`) explains how to find a setting and what «Загальні налаштування» hold, including the options modules add there. Where a club administrator may not have a page by default, the help says whom to ask. No chapter and no refusal to change the hidden account names the program's owner any more. The architecture, module and interface guides describe the settings map: the five sections, the `AdminTab` fields, a function's audiences and dependencies, `audit.entity` and `__audit_private__`. The pictures of the manual are retaken later.
- Administrators' rights, follow-ups (roles.md §10.7): other administrators no longer see the super-administrator anywhere (users list and API, search, two-step sign-in, home team widget, Telegram settings, the pickers of helpers, teams, coach assignments and notification rules, staff birthdays); his pages answer 404 to them, and saving a form keeps his hidden settings. Restoring a record from a module's page needs the right «Кошик» (`admin.trash`, 403 otherwise). The athlete's change history and the home widget of recent changes need «Журнал змін» (`admin.audit`). At the level «Перегляд» the admin pages show the values as text instead of forms. A staff broadcast from Telegram sent by another administrator no longer reaches the super-administrator.
- `PATCH /api/v1/admin/users/{id}`: `role` is optional, and a value equal to the person's current access tier (`admin`, `coach`, `athlete`, as clients sent before the separate roles) keeps their role, so an old client no longer turns a head coach or an assistant into a plain coach and drops their own levels. The new optional `club_role` sets the exact role and wins over `role`.
- Only the super-administrator creates, invites, promotes, demotes, deactivates, deletes or restores an administrator and renews an administrator's invitation; any other administrator gets 403 (`message`: `admin.users.error.superadmin_only`) and the forms no longer offer it. An invitation's `preset` is accepted only with the plain coach role.
- The super-administrator is left out of `GET /api/v1/admin/users` and of the audit entries about their club membership for everyone else, and `is_superadmin` is returned to the super-administrator only.
- The super-administrator's role is no longer shown anywhere (user menu, profile page, the users list), as the owner decided; every other account still shows its role.
- Interface and manual: the belts are named «BJJ» everywhere («Пояси BJJ»), as the disciplines are, instead of «БЖЖ» in some places.
- An account that is both an athlete and a parent of another athlete is now labelled simply «Спортсмен» (was «Спортсмен і батьки спортсмена»).
- Core templates use the colour tokens of `static/src/app.css` instead of raw white, black and grey classes (styles stage 0, no visible change in the classic style).
- Templates of the modules cloud, competitions, membership, messages, notifications, shop, storage monitor, teams and Telegram use the colour tokens too (styles stage 0, no visible change).
- The colour and type values of the styles «Мінімал», «Діловий» and «Контрастний» (light and dark) are in `static/src/styles.css`, with the Inter and Roboto fonts and their licences; they show once a style can be chosen (styles stage 1). The classic style does not change. Two pairs are darker than the mock-up so that text keeps 4.5:1: the dark «Мінімал» primary button `#0066CC` and the light «Контрастний» success badge `#197A5B`.
- Templates of the athlete, club, home, exchange, helpers, insurance, lessons, medical, portal, profiles, belts, restrictions and sport modules use the colour tokens too (styles stage 0, no visible change).
- Password reset: the link also goes to Telegram when the account has linked a private chat (one link, valid once, to every channel). E-mail is now required for the first administrator, new administrators and invitations; an administrator's e-mail can be replaced but not removed. The account page says plainly when an account has neither an e-mail nor Telegram and so cannot reset its password by itself.
- Linking Telegram asks for the current password, works only in a private chat with the bot and is announced by a letter; unlinking or changing the chat cancels reset links already sent. «Пароль змінено» also arrives in Telegram.
- `python -m app.cli create-admin` needs `--email` (or an explicit `--no-email` for tests and demos).
- Administrators get much narrower rights by default (owner's decision Q8): club staff accounts and invitations, reading the coaches' rights, and restoring deleted records. The coaches' rights matrix (changing it), what coaches see, sections of the program, club settings and the logo, the club's cloud storage, Telegram bot, club mail, notification destinations and attendance scanners, deleting records for good and the audit log now need a right the super-administrator gives per administrator; backups, the administrators' rights and making administrators stay his alone. A refused section answers 403 with `message` `admin.rights.error.denied`, and its tab is hidden. Administrators already in place keep everything they had (migration `core_0013`). Only the super-administrator changes the password, e-mail or sessions of an administrator.
- Tournaments, results, teams, reports and data exchange work on a phone: the key column stays visible and wide tables scroll inside their own frame; empty lists lead to the next step; filters can be reset everywhere; the weigh-in difference wraps instead of being cut off; each registration status names its athlete for screen readers.
- The club can choose one of four interface styles, «Класичний», «Мінімал», «Діловий» and «Контрастний», each in a light and a dark theme, and staff can pick their own in «Мої налаштування»; the manual describes both.
- Medical certificates, insurance and the belt grading list work on a phone: the key columns (name and status) stay, the rest moves under the name; an empty list leads to the next step («Додати спортсмена» when there are no athletes yet); the certificate date is the one visible link into it; invalid grading thresholds name their own error.
- Attendance, groups, memberships and the lessons library work on a phone: the session list and the membership list keep the name and the key figure, plan, status and debt fold under the name, the debt is named in words and not only by colour, a paid running row opens its membership by a named link; a read-only coach sees no «Відмітити» button; empty lists say what to do next; the neutral colours of these pages follow the interface style.
- Messages, Telegram, notifications, helpers, the shop and coach profiles work on a phone: hidden columns fold under the first cell, wide tables scroll inside their own frame, and the main actions (for example revoking a helper's access) stay reachable; unread items carry the word «Нове» and a correctly inflected screen-reader count; empty lists lead to the next step for those who may take it.
- Forms of athletes, memberships, medical certificates and insurance mark required fields with ?*? the same way, list their errors in one summary at the top with links to the fields, and keep fields one height. The athlete form's ?????????? bar is no longer hidden behind the phone's bottom menu. The payment dialog of a membership is a real dialog: the page behind it can't be used, Escape closes it and the focus goes back to ????????.
- Sign-in, password, invitation, two-step and first-run pages share one frame with the club mark; every error is listed at the top and linked to its field; on a phone the cabinet shows the photo beside the chips, its cards have 44 px targets and empty states that say what to do next; the cabinet edit summary names the parents' fields.
- The forms for teams, contacts, lessons (one by one and in bulk), shop items, notification rules, Telegram posts and broadcasts, and data sharing list every mistake at the top with a link to its field, mark the field itself, mark required fields for screen readers, share one field size, and keep the save button in reach on a phone.
- On a phone or tablet the closed side menu is out of the way of the keyboard and screen readers: Tab no longer walks through its hidden links. The open menu takes the focus to its close button, keeps the page behind it out of reach and gives the focus back to the menu button when it closes (the button, a tap beside it or Escape).
- Secondary text, the search box and its dialog follow the colours of the chosen style and theme (`.text-muted` and the colour tokens), and the shop's filter button without JavaScript has the normal size, next to its checkbox.
- The manual's pictures are taken again from the current pages (settings sections, «Журнал змін», the top bar and the user menu), with dates in the Ukrainian format.

- The mail pages follow the chosen interface style and the dark theme like the rest of the program; only the frame of a received letter stays white, because the sender wrote it for a white page.

### Developers

- `scripts/manual_shots.py` starts Chromium with `--lang=uk-UA`, so date fields in the pictures read «дд.мм.рррр»; `docs/architecture.md` describes the built shell (user menu, search, personal settings, interface styles, menu pins).
- `tests/unit/test_raw_colours.py` rejects raw white / black / grey colour classes and hex colours in templates outside a short allow-list with reasons; every template is checked, the mail pages and «Видалені записи» included.
- Every route of the admin area must name the administrator's right that opens it (`app/core/rbac/admin_rights.py::route_right`); an unnamed one is the super-administrator's alone, and `tests/api/test_admin_rights.py` lists any it finds. Module resource keys must not start with `admin.`.
- The trash-retention tests count days back and forward on the club's calendar, as the retention job does, so a run held in the last hour of a winter day in Kyiv no longer lands a day off and fails.

## [1.1.0] - 2026-12-17

### Added

- Athlete list: a chip for each chosen filter with its own remove link, plus «Скинути все»; filters open as a sheet on phones; a membership filter for users with that right.
- Athletes can be added to «Вибрані для експорту» with checkboxes in the table, one row or a whole page at a time; athletes no longer reachable are skipped with a note.
- Choosing a discipline also finds its variants, in the list, the CSV export and the API.
- Federation memberships record a discipline and a weight category; the lists follow the chosen federation, and the server rejects combinations that don't fit.
- Federations list the rank scales they award; rank awards offer only those ranks and that federation's disciplines.
- Athlete profile: one «Документи та згоди» block with tiles for the identity document, sport passport and consent; each tile shows its status (Наявний / Відсутній / Прострочений / Не підтверджено), dates, how soon it ends, the requirement for minors and a pending change.
- Hints «i» next to elements; each user can switch them off in «Мої налаштування».
- «Греплінг Gi» and «Греплінг No-Gi» are variants of «Греплінг»; the disciplines page shows «Варіант дисципліни …».
- New page «Мої налаштування» (`/account/settings`) with tabs: the theme, the «i» hints
  switch and the page-tour switch and reset; the password page shows «Відновлення пароля» as
  its own card.
- Search from any page (the search button in the top bar, or Ctrl+K): it looks for one
  kind of thing at a time (athletes, groups, coaches, competitions, clubs, users, manual
  chapters), shows only what the user may open, and opens the result with Enter.

- Freeze periods of a membership (requirement 2.2) instead of the "Заморожений" flag. A
  freeze is a period with a first and a last day, entered on the membership's page; a
  period without a last day runs until somebody ends it. The membership is valid as
  many days longer; the entered end date, the price and the payments do not change.
  - Frozen days are not charged: a present mark on a frozen day uses no training, not
    even as one over the limit. The attendance sheet shows "Абонемент заморожено"
    unless another membership of the athlete is valid that day.
  - Card "Заморожування" with the history of all periods: add, correct, end
    ("Завершити заморожування": yesterday becomes the last frozen day; a period that
    started today is taken away), delete (administrators; restored from the trash). A
    period that has not started is not ended: it is corrected or deleted. A period that
    a later one depends on (the later one starts in the days it added) cannot be ended,
    made shorter or deleted until the later one is corrected or removed; the refusal
    names that period.
  - Every screen, the state, the lists, the reports and the reminders go by the end
    date with the frozen days. Which membership of an athlete is the current one goes
    by the periods that have a last day, so a freeze nobody ended on an old membership
    does not overtake the next one.
  - The reminder "Абонемент закінчується" (staff and cabinets) and the daily
    `MembershipExpiring` event: when every period has a last day they go out on their
    day, also when that day is frozen, and say until when the membership is frozen;
    while the membership has a period without a last day, running or planned, they are
    silent; once the freeze is over with fewer days left than asked for, they go out
    then, however late the return was recorded, once per membership and last day and
    never for a term that is over. "Вичерпаний" is told also while a freeze runs, and
    again when trainings given back by a freeze entered later are used up again.
  - "Продовжити" on a membership whose freeze has no last day warns that the proposed
    start moves every day until the freeze is ended.
  - Club option `membership.freeze` ("Заморожування абонементів", on by default): when
    off nobody adds, corrects, deletes or restores a period; the periods that exist
    stay in force and a running one can still be ended, unless a later period depends
    on it: the refusal then says that an administrator can switch freezing on in
    "Параметри клубу" to correct that period.
  - Rights: a coach who may change memberships adds, corrects and ends periods; a coach
    who may only propose sends change requests; only administrators delete a period.
  - API: a membership has `effective_end_date`, `frozen_days`, `frozen` (computed),
    `frozen_until` and `freezes`; `GET` / `POST /api/v1/membership/{id}/freezes`,
    `PATCH` / `DELETE /api/v1/membership/freezes/{id}`,
    `POST /api/v1/membership/freezes/{id}/end`. A refusal caused by another period
    answers 422 with `errors` and `period` (`start_date`, `end_date`). **Breaking:**
    `frozen` is no longer accepted on input.
  - Upgrade: migration `membership_0003` turns the flag into a period without a last
    day that starts on the day of the upgrade (nothing is extended for the past) and
    adds `membership.expiring_told`. Change requests pending at the upgrade stay
    approvable: a proposed new membership is issued (asked for frozen: with a period
    from the day of the approval), a request to unfreeze ends the running period; only
    a request to freeze an existing membership must be rejected and done on its page.
  - The daily membership check runs by each club's own day and publishes
    `MembershipExpiring` once per membership and last day.
- Memberships for a number of trainings (requirement 2.1). A membership takes the
  number from its plan when issued (a snapshot, like the price); the number can be
  corrected on the membership, together with "Використано раніше". What is used is
  counted from the attendance marks every time, so a corrected mark, a deleted or
  restored training and a changed term show at once and nothing is charged twice.
  - New state "Вичерпаний" with its own list tab and dashboard row; "Закінчується" also
    means one or two trainings left (once something has been used). A present mark
    beyond the number is never refused: it is shown as "Понад абонемент" on the
    latest-ending membership valid that day, so after a renewal the excess is on the
    current one.
  - Trainings left are shown in the list, on the membership page (with the list of
    trainings used, for those who may read attendance), on the athlete profile, in the
    cabinet and as chips on the attendance sheet. Reports get total / used / left
    columns and a "Вичерпаний" filter value.
  - "Продовжити" for a membership used up before its last day starts the next one at
    the first training over the limit (which is then charged to it), or today.
  - The reminder "Абонемент закінчується" also tells, once per membership and number of
    trainings, that two or fewer are left and that it is used up, and only within three
    days of the training that did it: a sheet filled in late does not repeat the notice
    and a recipient added later is not told old news.
  - A count reads only the attendance of the terms asked about and of those overlapping
    them; the rules of one reminder scan share one count.
  - API: a membership has `sessions_total`, `sessions_before`, `sessions_used`,
    `sessions_left`, `sessions_over` and the state `used_up`; `POST` / `PATCH
    /api/v1/membership` accept `sessions_total` and `sessions_before`. New extension
    point `athlete.training_visits`; `FlagProvider.training_only`.
  - Upgrade: migration `membership_0002` adds two columns and gives existing
    memberships the number of their plan with nothing used before. The count for them
    starts from the attendance marks already recorded inside their term, so some may
    show as used up or over the limit right after the upgrade; no reminders are sent
    about what happened more than three days before.
- Club options (requirements 2.4, 16.1, 16.2): "Налаштування → Система → Параметри
  клубу" gathers the settings of the whole club, each with a line that says whom it
  affects. Modules declare their own through the new extension point `club.option`;
  every change is in the audit log, and an application with a duplicate option key does
  not start. A switch is saved when it is flipped; lists, numbers and texts have a
  "Зберегти" button. API: `GET`/`PUT /api/v1/admin/options` (`value` is required),
  `DELETE /api/v1/admin/options/{key}`. New migration `core_0010`.
- The club's time zone (requirement 2.4, first part): the first club option. The club's
  clock, not the server's, decides the date on the home page, when reminders are sent
  and when the quiet hours are. `SCM_TIMEZONE` is now the zone of a club that did not
  choose one ("типово": the club follows it; choosing a zone, even the same one, pins
  it), and of the schedule of background jobs and backups. The other sections follow in
  the next step.
  - For developers: `ctx.today()` / `ctx.local_now()` on `ClubContext`,
    `club_today(session, club_id)` / `club_local_now(session, club_id)` for jobs,
    `page.today()` and `option("key")` for templates. `local_now()` is for display and
    the time of day only, never stored or compared with a column (`utcnow()` is).
    `app.core.db.savepoint(session)` is a savepoint that is safe on SQLite.
- Reminders for the personal cabinets: page "Сповіщення" (`/my/notifications`) with the
  account's own notices and settings; a rule switch "Також нагадувати спортсменові та
  батькам" with today's reach; notices on the club's answers, announcements and change
  decisions; Telegram (linking, `/stop`) and e-mail by the person's own choice; quiet hours
  and a daily cap; everything checked again before sending.
  - Kinds: until a person saves a choice every kind arrives; after that exactly the
    ticked ones, so with nothing ticked nothing arrives. `PUT
    /api/v1/my/notifications/settings`: `kinds: []` means none, `kinds` left out keeps
    the stored choice. A kind unticked while a notice waits cancels it; unlinking
    Telegram on an account without stored settings keeps every kind.
  - `/stop` switches off every cabinet account linked to the chat (a coach who is also a
    parent keeps the staff settings) and is always answered with where to switch the
    notices on again, also when the Telegram module is off for the club.
  - A tournament reminder skips withdrawn entries; an announcement closed or deleted
    during the quiet hours is not announced in the morning; a rule limited to a deleted
    member club reminds nobody.
  - The rule form offers the cabinets switch only for the kinds that support it, and
    saving a rule while the cabinets are off keeps it; "Сьогодні отримають" does not
    count accounts that switched the kind off.
  - The page shows the configured quiet hours and daily cap (`SCM_NOTIFY_QUIET_FROM` /
    `_UNTIL`, `SCM_NOTIFY_CABINET_DAILY_CAP`). An announcement to 300 cabinets is queued
    in about 0.4 s.
  - The notifications module now depends on `portal`: an `SCM_MODULES` list with
    `app.modules.notifications` and without `app.modules.portal` no longer starts. Add
    portal to the list; it can stay switched off for the club.
  - Manual: chapter "Сповіщення в кабінеті" (`/help/my-notifications`) and the cabinets
    switch in "Сповіщення й нагадування".
- The shop in the personal cabinet: "Магазин" (`/my/shop`) shows the active catalogue to
  athletes and parents; "Залишити запит" files an ordinary order with the status "new"
  for one of the account's own athletes (size, quantity 1–5, a note; name and price
  copied), "Ваші замовлення" lists the account's requests and lets it cancel one that is
  still new. At most 10 open requests per account; the same item, size and athlete twice
  while new is refused. Closed when the shop is off for the role or the cabinets are
  off. The shop module now depends on `portal`. API under `/api/v1/my/shop/...`.
  - The limit of 10 open requests counts only the requests the account can see (not
    those for an athlete whose link ended or who turned 18); at most 20 requests per
    account in 24 hours, cancelled ones included. Cancelling a request cannot overwrite a
    change the staff made at the same moment.
  - A request can be made only for an athlete who trains now (the staff's own rule). The
    staff's order list and API (`from_cabinet`) say which account asked; the staff
    cannot change the note of a request made from a cabinet (it is the account's own
    text, shown to it).
  - Manual: chapter "Магазин" for the cabinets (`/help/my-shop`); the shop chapter
    describes the "Код" field, requests from the cabinets and how to switch the cabinet
    shop off.
- Shop catalogue import: "Магазин" → "Імпорт" (`/shop/import`) loads the catalogue
  from a CSV (`code; name; category; price; currency; sizes; availability; description;
  photo; active`, `;` or `,`, with or without a BOM) and a zip of photos, with a preview
  (new / changed field by field / unchanged / refused with the reason) before
  "Застосувати". Items are matched by the club's own `code` (new column
  `shop_item.code`, unique per club, also on the item form), so a second import updates
  instead of creating twins; nothing is deleted. Photos go through the usual square
  re-encoding; a hostile zip is refused whole. The same from a terminal:
  `python -m app.modules.shop import <file.csv> --photos <dir> --club <slug> [--dry-run]`;
  API `POST /api/v1/shop/import`. Migration `shop_0002`.
  - Limits: the photo archive is at most 20 MB, 500 photos and 100 MB unpacked, so it
    passes the 25 MB request limit of the shipped Caddy configuration; the number of
    entries is checked before the archive's table of contents is read.
  - The import runs in the thread pool and does not block the application; each photo
    file is read and decoded once per request however many rows name it (also on
    "Застосувати"); the archive is read from disk. A damaged zip entry or a picture over
    the pixel limit is an error of its rows, not a server error.
  - What macOS and Windows add by themselves (`__MACOSX/`, `._*`, `.DS_Store`,
    `Thumbs.db`, `desktop.ini`) is skipped; photo names are matched without case and
    after Unicode normalisation (also cp866 names of an older Windows).
  - An empty `currency`, `availability` or `active` cell leaves an existing item as it is
    (defaults apply to new items only). A UTF-8 file with damaged bytes is refused
    instead of being read as Windows-1251 with garbled names.
  - The archive kept between the preview and "Застосувати": one per user and club,
    under the free-space guard, removed by "Скасувати", by a new upload, after the
    import, and two hours after its upload (new job `shop.import_cleanup`, every 30
    minutes, and whenever the import page is opened). A failed apply (a full disk, for
    example) leaves neither rows nor photo files.
  - `python -m app.modules.shop import` prints its report as UTF-8, so a redirected
    output on Windows no longer fails after the import was committed.
  - Manual: chapter "Імпорт каталогу" (`/help/shop-import`).
- Video lessons (module `lessons`): links to videos on YouTube or Google Drive, in
  sections, for all cabinets, a member club or a training group (`/lessons`). Only https
  links to an exact list of YouTube and Google hosts are accepted and kept in a canonical
  form; they open in a new tab, nothing is embedded and the Content Security Policy is
  unchanged. "Додати кілька" adds many lessons from lines `Назва | посилання | розділ`
  after a preview. The cabinet page `/my/lessons` and a card on `/my` show the lessons of
  the chosen athlete; a person marks a lesson as watched (per account and athlete), the
  staff sees the count only. New permission resource `lesson` (read / write), tables
  `lesson`, `lesson_section`, `lesson_view`, API `/api/v1/lessons/...`,
  `/api/v1/lesson-sections` and `/api/v1/my/athletes/{id}/lessons`.
  - A coach renames, reorders or takes off a section only while every lesson in it is
    one the coach may change (an empty section too); other sections are the
    administrator's (`can_manage` in the answers of `/api/v1/lesson-sections`).
  - A Google Drive or Docs link keeps its `resourcekey` (without it files shared before
    Google's 2021 update answer "request access" to athletes);
    `youtube.com/embed/videoseries?list=...` is kept as the playlist; Google links with
    the account number inside the path (`drive/u/1/folders/...`) are accepted.
  - A deleted member club counts as none, so its lessons leave the cabinets until the
    club is restored from the trash. A club or a group that is only switched off keeps
    its lessons and is not offered for a new one; its coach can still change them or
    take them off, and the edit form can be saved with such an audience.
  - The library names a member club or a group only to those who work with it; for the
    rest it says "Клуб" or "Група". The library and `GET /api/v1/lessons` read the
    audiences once, not per lesson.
  - "Додати кілька" refuses a text over 100 000 characters and shortens what it shows
    back of a refused line.
  - Deleted lessons and sections are in the administrator's trash (kinds `lesson` and
    `lesson_section`): a lesson comes back with its "Переглянуто" marks; a section comes
    back empty and is not restored while a live section has its name. Deleting a section
    records the change of each of its lessons in the audit log.
  - Manual chapters "Відеоуроки" (staff, `/help/lessons`) and "Відеоуроки від тренера"
    (personal cabinet, `/help/my-lessons`).
- Trash for administrators ("Налаштування → Система → Кошик", `/admin/trash`): the
  deleted records of the modules in one list (what it is, when and by whom it was
  deleted) with a "Відновити" button, a filter by kind and the number of records of every
  kind. Athletes, member clubs, trainings, tournaments, registrations, results, teams
  with their members, staff and trip legs, belts and titles, medical certificates,
  insurance policies, restrictions, memberships with payments and plans, federation
  memberships, weight categories and coach assignments are there. A record that belongs
  to another deleted record (a result of a deleted athlete) waits for that one; a
  record that was made again after the delete (the athlete is in the team again, is
  registered for the tournament again, the training is marked again) is not restored
  twice. Modules contribute
  their kinds through the new extension point `trash.kind` (`TrashKind` in
  `app/core/trash.py`); records of a switched-off module are not shown. Nothing is
  purged from the trash. API: `GET /api/v1/admin/trash`,
  `POST /api/v1/admin/trash/{kind}/{id}/restore`. New chapter "Кошик" in the manual.
- User manual in Ukrainian inside the application ("Довідка", `/help`): what the program
  is and how to start, a chapter with steps, examples and pictures for every section
  (51 chapters), a search, and the whole manual on one page for printing or saving as PDF
  (`/help/print`). Readers get the chapters of their role (administrator, coach, athlete
  or parent) and of the sections they can use; the "?" button of a page opens the chapter
  about that page. Chapters are Markdown files next to the code
  (`app/core/help/content/uk/`, `app/modules/<module>/help/uk/`), rendered by a small
  renderer that escapes everything and supports no HTML; pictures are made by
  `scripts/manual_shots.py` from demo data. API `/api/v1/help`. See `docs/manual.md`.
- The application on a phone (PWA): a web manifest (`/manifest.webmanifest`), icons and
  a service worker (`/sw.js`) let Android and iOS put the club on the home screen and
  open it full screen. The worker keeps only the files of the interface on the device
  and shows a "no connection" page (`/offline`) when the server cannot be reached; pages
  and data are never stored. The layout offers the installation once on a phone
  ("Встановити", or how to do it in Safari) and keeps it in the menu. New setting
  `SCM_APP_NAME` (the name under the icon; by default the club's name).
- Pages are no longer copied into the browser's storage by htmx (`historyCacheSize: 0`):
  the copies of filtered lists stayed on the device after signing out. "Back" asks the
  server for the page again.
- Phone layout: a bar at the bottom of a narrow screen with the first entries of the
  menu (it follows the role and the pinned entries) and the menu button; finger-sized
  buttons, fields and menu rows on touch screens (16 px text in fields, so iOS does not
  zoom); the filters of the athlete list fold into one line with the number of active
  filters (it and "reset" now follow the filters without a reload); the athlete profile starts with a compact photo and the main actions; export,
  import and printing are left to the desktop.
- Password reset by e-mail: "Забули пароль?" on the sign-in page sends a one-time link
  (30 minutes, single use, a newer request cancels the older one; at most 3 requests
  per account and 10 per network address in an hour) to the account's address; the
  same neutral answer whether an account matched or not. A reset signs the account out
  everywhere, clears the login lockout, keeps 2FA on and is audited. Accounts get an
  e-mail address (`user.email`, core migration `core_0009`, table `password_reset`),
  set by the person (with the current password), by an administrator or when an
  invitation is accepted. The club's outgoing mail is entered once in Settings ->
  "Пошта клубу" (`/admin/club-mail`, table `club_mail`, migration
  `notifications_0002`; the app password is write-only and encrypted); reminders use
  it too, `SCM_NOTIFY_SMTP_*` still wins. New extension point `core.mailer`, new
  settings `SCM_PASSWORD_RESET_MINUTES`, `SCM_PASSWORD_RESET_PER_ACCOUNT`,
  `SCM_PASSWORD_RESET_PER_IP`; the feature needs `SCM_PUBLIC_URL`. CLI
  `reset-password --username NAME`. API `POST /api/v1/auth/password/forgot|reset`,
  `PUT /api/v1/auth/email`, `GET|PUT /api/v1/notifications/club-mail`.
- Attendance from a phone: the marking page lists the trainings of the day by the
  schedule as one-tap shortcuts (with the count once marked); on a narrow screen the
  choice folds into one line, rows are large with full names, long lists get a search
  box, and the save bar with the count stays at the bottom. Unsaved marks are flagged
  until the server confirms the save, and browsers that support it ask before the page
  is left. `RosterSource.trainings` (extension
  point `attendance.roster_source`) lets a module name the trainings of a day.
- Messages (module `messages`): a thread between the club and each personal cabinet and
  announcements. The athlete or a parent writes from the cabinet (`/my/messages`); the
  administrators and the coaches of that athlete read and answer in "Зв'язок" → "Чат"
  (`/messages`), also from the athlete's profile. Announcements
  (`/messages/announcements`) go to all cabinets (administrators), a member club or a
  training group; the cabinet shows them as a card. Unread messages are counted in the
  menu per person. New permission resource `message` (read / write). The staff who may
  read a thread are notified of a message from the cabinet ("Повідомлення з кабінету"),
  without its text. No attachments; a cabinet sends at most 30 messages an hour; only
  an administrator removes messages. API `/api/v1/messages/...` and
  `/api/v1/my/athletes/{id}/messages|announcements`.
- `NavItem.count`: a number next to a menu entry (unread messages); a group shows the
  sum of its entries while it is closed.
- Own data in the personal cabinet: "Змінити дані" (`/my/edit`) lets an athlete or a
  parent ask to change the name, phone, e-mail, address and emergency contact. The edit
  becomes change requests (one per group of fields) and changes nothing until it is
  approved. The cabinet shows the requests that wait and the latest decisions; a waiting
  request can be taken back, the same values sent again change nothing, other values
  replace the request (at most 20 requests a day per account), and waiting requests are
  closed with the access. API
  `/api/v1/my/athletes/{id}/changes`, `/api/v1/my/changes/{id}`.
- A coach can decide change requests: those that name a permission the coach holds
  (`change_request.decide_permission`, migration `core_0008`) about records the handler
  lets that coach decide (`ChangeHandler.decidable`). For edits from the cabinet it means
  "Редагування" on the fields and an athlete of the coach's member clubs. Such a coach
  sees "Запити на зміни" in the menu with a counter; `/changes` lists the own proposals
  and the requests to decide.
- Everybody who may decide a change request (administrators, and coaches as above) gets
  a notification "Запит на зміну даних" on their chosen channels, also for proposals of
  coaches.
- A pending change request can be taken back by its author (`POST
  /api/v1/changes/{id}/withdraw`, status `withdrawn`).
- Personal cabinet (module `portal`): an athlete from 15, or a parent of an athlete
  under 18, gets an account by a one-time invitation created on the athlete's page
  ("Зв'язок" → "Особистий кабінет" → "Доступ до кабінету", `/athletes/{id}/account`).
  Under 15 only a parent can have the account; a parent's access ends by itself when
  the athlete turns 18. The cabinet (`/my`) shows a large photo, the personal data and
  read-only cards of the enabled modules: restrictions in force, groups with the hours
  and the plan of the week, attendance, membership and debt, belts and titles,
  tournaments and results, medical certificate, insurance; a parent of several children
  switches between them with one account (the staff adds the next child to the existing
  account, no second invitation). The page of the staff lists who has access and the
  waiting invitations; access is closed, not deleted. A waiting link dies by itself when
  it cannot be honoured (athlete removed or grown up, module off, the inviter lost the
  right). New permission resource `athlete.account`
  (read: see who has access; write: invite and close access for athletes of the coach's
  member clubs). API `/api/v1/my/athletes`, `/api/v1/athletes/{id}/account` and below.
- Accounts of the role "Спортсмен або батьки" can open only the paths the modules name
  in `ModuleSpec.athlete_paths` (the cabinet, the club page) and their own password and
  two-step sign-in; every other page and API route answers 403 for the role in one
  place, before the route runs. Their home page is the cabinet (`home.page` extension
  point), their menu has its own entries (`NavItem.roles`, `TopbarItem.roles`).
- Extension points `athlete.portal_card` (a module's read-only card in the cabinet) and
  `home.page` (another home page for a role).
- Shop (module `shop`): "Магазин" (`/shop`) is a catalogue of gear and club merchandise
  with categories, prices, sizes, availability and photos; an item is taken off the
  catalogue instead of being deleted. A request to order an item is left on its page for
  an athlete or a named person; "Замовлення" (`/shop/orders`) follows the requests from
  new to handed over, with a "paid" mark. No payments and no stock counting. New
  permission resources `shop.item` and `shop.order` (none / read / write); a coach sees
  the orders of their athletes and their own. API `/api/v1/shop/items` and
  `/api/v1/shop/orders`. The home page counts new requests; the event `OrderRequested`
  is published for each one.
- Hints for new users: short guided tours of the home page (one for administrators, one
  for coaches), the athletes, the tournaments, attendance, the schedule and the users
  page. A tour starts by itself the first time its page is opened, can be skipped at any
  step and is offered again by the new "?" button in the top bar, where a user can also
  switch the automatic start off or show all tours again. `SCM_TOURS_AUTO=false`
  switches the automatic start off for the installation. Modules declare tours in
  `ModuleSpec.tours`.
- Empty lists say what to do next: the athletes list offers adding and importing, the
  tournaments, the training history, memberships and medical certificates offer their
  first record, insurance and results say where records are entered.
- Training plans: "План тижня" (`/schedule/plans`) holds what each group works on in a
  week, a theme and the details. The theme shows in the cells of the schedule and the
  plan on the group's page; an empty week can be continued from the group's latest
  earlier plan. New permission resource `training.plan` (none / read / write; coaches
  start at none); API
  `/api/v1/plans`, `/api/v1/groups/{id}/plan`.
- Groups and a weekly schedule (module `groups`): training groups with a member club, an
  optional discipline, the coach who leads them, a colour, their athletes and weekly
  hours (day, start, end, place, first day). "Розклад" (`/schedule`) shows the week with every
  training, the place, the coach and the size of the group; "Відмітити" opens the
  attendance sheet with the athletes of that group only and records the session with the
  group's discipline and start time, after which the schedule shows how many were
  present. A coach can limit the week to their own groups, the home page lists today's
  trainings and the athlete profile lists the athlete's groups. Nothing is deleted: an
  athlete leaves a group, a training is taken off the schedule from today on, a group is
  switched off. New permission resource `training.group` (none / read / write); API
  `/api/v1/groups`, `/api/v1/groups/{id}/members`, `/api/v1/groups/{id}/slots`,
  `/api/v1/schedule`.
- Attendance: a session remembers whose list it was (`source`, for example
  `group:<id>`) and the marking sheet keeps the start time, so two trainings of one
  member club at the same hour are separate sessions. `POST /api/v1/attendance/sessions`
  and `GET /api/v1/attendance/roster` take `source`; the extension point
  `attendance.roster_source` lets a module supply such a list.
- The home page is "Сьогодні": the date, a compact header with the user's photo, role,
  member clubs and disciplines (from the profile), shortcuts ("Відмітити відвідуваність",
  "Додати спортсмена", "Новий абонемент") and a row of what matters today: trainings
  recorded, injuries and restrictions, birthdays, tournaments within 7 days, athletes
  above their weight class, with names and links. A coach sees only what their levels
  and member clubs allow; a fact that is zero is not shown. Modules contribute through
  `ModuleSpec.home_actions`, `ModuleSpec.home_facts` and the extension point
  `home.header`.
- "Де зберігаються дані" (`/setup/storage`): the first-run wizard goes on to this page
  after the first sign-in, and it stays reachable from Settings → Сховище and the backups
  page (installation owner only). It shows the data folder with its free space, takes a
  place for a second copy of backups (another disk, a network share, a folder synced by a
  desktop cloud client) and leads to the Google Drive copy. In the chosen place the
  application creates `<club> — Sport Club Manager/backups`, copies the existing backups
  and then every new one, with the local retention. It warns when the place is on the
  same disk as the data and reports a place that went away without failing the backup.
  "Перші кроки" on the dashboard has a step for it. API: `GET` /
  `PUT /api/v1/admin/storage-location`, `POST /api/v1/admin/storage-location/copy`.
- Invitation by a one-time link (Settings → Users → "Запросити"). The administrator
  chooses the role, a permission preset for a coach and the member clubs the coach works
  with, and gets a link to send. The invited person opens it, chooses their own username
  and password (with the password checklist) and is signed in; the preset and the clubs
  are applied at that moment. A link works once and for 72 hours (`SCM_INVITE_HOURS`);
  only its hash is stored, so it is shown only right after it is made, and a new link can
  be issued or the invitation cancelled from the list of waiting invitations. The token
  is masked in the access log, and an invitation stops working when the administrator
  who issued it is removed, switched off or demoted. `SCM_PUBLIC_URL` sets
  the address used in links; a link made on `localhost` carries a warning. API:
  `GET` / `POST /api/v1/admin/invitations`, `POST .../{id}/renew`, `DELETE .../{id}`,
  `GET /api/v1/invitations/{token}`, `POST /api/v1/invitations/accept`. Migration
  `core_0007` (table `invitation`). Modules add their own choices to an invitation
  through the extension point `invitation.option` (athletes: member clubs).
- Grading readiness ("Атестація", `/grading`): every active athlete with a belt, their
  next step (the next stripe or the next belt) and how far along they are, in time and
  in attended trainings; those who are ready come first. The coach sets the thresholds
  on the page: months and trainings since the last promotion for a stripe, months and
  trainings with the current belt for the next belt, with an optional rule of its own
  for a belt. Whoever has write access to regalia may change them. The athlete's profile
  shows the same next step under the current belt, and the page lists BJJ athletes who
  have no belt on record. It is a hint: nothing is awarded automatically, and the highest
  belt of a scale is not followed. Hiding the menu entry from a user hides the list only;
  belts stay on the profile (`NavItem.section=False`). Trainings come
  from the attendance module through the new extension point `athlete.training_count`;
  without access to attendance only the time counts. API: `GET /api/v1/grading`,
  `GET` / `PUT /api/v1/grading/rules`. Migration `regalia_0002` (table `grading_rule`).
- Weight control before a tournament. The tournament page has a "Контроль ваги" card
  until the tournament starts: each entered athlete's latest weigh-in against the limit
  of their weight class, how much is above the limit (or left to it), the days left, and
  a field to record today's weight on the spot. The limit is read from the class
  ("-77", "до 77 кг", "70-77", "+94") or taken from the club's weight category table when
  the class is one of its names ("Light"). Weigh-ins older than 14 days are marked. The
  dashboard widget "Вага перед змаганнями" lists the athletes above their limit at
  tournaments of the next 30 days, and the athlete's profile shows a badge next to such
  an entry. Needs read access to weights (`athlete.weight`); recording follows the same
  none / read / propose / write level. The weight class fields suggest the names of the
  weight category table. API: `GET /api/v1/tournaments/{id}/weight-control`.
- Monthly payments summary ("Оплати за місяць", `/membership/summary`): how much came in
  during the month (by payment method, member club and plan, compared with the month
  before), how much is owed today and who has not paid, and the list of the month's
  payments. Needs read access to memberships and to payments; a coach sees the summary of
  their own member clubs, without the list of names when the "debtors" tab is hidden from
  them. Administrators download the month's payments as CSV. API:
  `GET /api/v1/membership/summary?month=YYYY-MM`.
- Injuries and restrictions ("Травми та обмеження", module `restrictions`): a record on
  the athlete profile with what happened, whether the athlete trains ("тренується з
  обмеженнями" / "не тренується"), the dates and what is limited; "Повернувся до
  тренувань" ends it. While it is active a warning appears in the profile header, next to
  the name on the attendance sheet and in the team picker and roster, and a dashboard
  block lists everyone restricted now. Permission `athlete.restriction` (none / read /
  propose / write). API: `/api/v1/athletes/{id}/restrictions`,
  `/api/v1/restrictions/active`. Other modules can add such warnings through the new
  extension point `athlete.flags`.
- Quick athlete search from any page: a search box in the top bar or Ctrl+K opens a
  dialog; typing part of a name, nickname or phone lists the first eight matches with
  photo, age and member club; arrows and Enter open the profile. It shows only athletes
  the user may see and disappears with the athletes section.
- Ready-made permission sets for coaches on the permission matrix page: "Без доступу",
  "Лише перегляд", "Помічник тренера", "Тренер", "Старший тренер". Applying one replaces
  all levels of the chosen coach; single levels can still be changed by hand afterwards.
  API: `GET /api/v1/admin/permissions/presets`, `POST /api/v1/admin/permissions/preset`.
- "Де ви увійшли" on the "Пароль і безпека" page: the devices the user is signed in on
  (browser, system, IP address, last activity), ending one session or all other ones. An
  administrator can sign a user out everywhere from the user's page. API:
  `GET /api/v1/auth/sessions`, `DELETE /api/v1/auth/sessions/{id}`,
  `POST /api/v1/auth/sessions/revoke-others`,
  `POST /api/v1/admin/users/{id}/revoke-sessions`.
- Club page "Про клуб" (`/club`, module `clubinfo`): description, history, address,
  phones, e-mail, site, Telegram, Viber, Instagram, Facebook, YouTube and the people to
  contact. Every user of the club reads it; an administrator edits it and can rename the
  club there. API: `GET` / `PUT /api/v1/club`.

### Changed

- Athlete progress history: the competition block is called «Результати змагань» instead of «Досягнення», so it is no longer confused with the achievements of the sport tab.
- The manual chapters on athletes, the athlete profile, reference lists, grading and competitions describe the new list and profile, with new pictures.
- For developers: architecture, adding-a-module and interface docs cover profile block fields and summaries, the list filter flag, pending counts, status badges and filter chips.
- The athlete profile is a header card plus tabs of collapsible blocks; each block shows a short summary and badges and remembers whether it is open on this device.
- Pending changes are marked on the block and on the changed field; a block counts only the proposals the viewer is allowed to see.
- Competitions get their own profile tab with separate registrations and results blocks; the registrations summary skips withdrawn entries and deleted tournaments.
- The profile header keeps a single edit button; print and CSV move into a print-and-export menu, and warnings show as badges.
- The profile shows the three document tiles; the federation, belts-and-ranks and achievements blocks show pending marks.
- README and the manual style guide describe the top bar user menu instead of the removed settings gear; the notification rule hint no longer mentions the gear.
- For developers: removed the unused `POST /tours/auto` endpoint (tours are switched on «Мої налаштування») and locale keys no page uses any more.
- New athlete cards with photo, status and flag badges; checked filter pills have one look (solid accent colour).
- The profile splits «Пояси та розряди» and «Досягнення» into separate blocks, with summaries for them and for federations.
- A saved weight category, discipline or rank stays valid on edit and approval after it is deleted from the reference lists.
- Demo data adds AJP weight categories.
- Document numbers moved to a closed «Реквізити документів» section; tiles never show them, and actions follow the permissions.
- Home page: a greeting with the club's date, tiles of one size (including «Написати оголошення»), a fact shown only when its block is off, and empty states («Перші кроки», no access, a quiet day); the day's facts stay visible next to the no-athletes card.
- For developers: the unused home header extension point is removed.
- Migration athletes_0007 turns the old «Grappling (No-Gi)» into a variant, keeps club edits, adopts a club's own row with the same name instead of adding a duplicate, and can be downgraded.
- Import and exchange still recognise «Grappling (No-Gi)» and «Pankration».
- Built-in «Pankration» is renamed «Панкратіон».
- Athlete profile: the tabs are «Огляд», «Тренування», «Здоров'я», «Спорт», «Змагання»,
  «Контакти», «Історія»; membership moved to «Тренування» (an old `?tab=payments` link opens
  it). Terms of the athlete pages added to the glossary.
- For developers: athletes `router.py` split into `views.py`, `list_routes.py` and
  `profile_routes.py` (same URLs and names); block contracts `BlockStatus` / `BlockSummary` in
  `athletes/extensions.py`; `ReportFilter.list_filter`; stubs for the athlete-pages tasks.
- The top bar is the same at every width: search, notifications, «Допомога на цій сторінці»
  and a user menu under your photo or initials.
- The user menu holds «Мій профіль», «Мої налаштування», «Налаштування клубу»
  (administrators), the theme (Світла / Темна / Авто, saved with the account), «Довідка» and
  «Вийти». The gear and the sidebar user block are gone.
- One word per thing across the program: menus, page headings and window titles now
  match, and the 24 approved replacements are used everywhere (labels, messages, manual).
  Numbers use a decimal comma, the weigh-in count has the right plural form, the change
  log shows field names and ordinary dates, and date ranges are written with « – ». The
  sidebar and the home header name the role of the account: «Головний адміністратор»,
  «Спортсмен» or «Батьки спортсмена».
- For developers: extension point `core.actor_role_label` (a module names the role of
  its own accounts) and the `num` template filter (`app/core/numbers.py`) for numbers
  with a decimal comma.
- For developers: extension point `search.entity` (one provider per entity of the global
  search); the athlete pickers match names only; the old `/athletes/quick` search is
  removed.

- Easier to read and to hit: muted text, placeholders, icons, field edges, status labels,
  the brand gradient and the delete button have stronger contrast; every kind of control
  (button, field, tab, badge) has one size; on a touch screen small links, tabs and pills
  have a 44 px target; a field in focus shows a clear outline.
- For developers: semantic colour tokens for light and dark in `static/src/app.css`, the
  ground for the interface styles (`docs/development/design/ui-styles-spec.md`); new
  helper classes `.table-scroll`, `.save-bar-page`, `.card-header`, `.page-title`,
  `.text-muted`, `.badge-on-photo`, `.badge-info`, `.status-tile`, `.fact-tile`; an
  icon without a size class takes the size of its component.
- Easier to hit and to read (stage 2, shell foundation): on a touch screen the small
  buttons, the menu links and the pin buttons are 44 px high; a link to a place on the
  page no longer stops under the top bar; the initials on an avatar have enough contrast
  (4.66:1, was 3.12:1); section titles and breadcrumbs are darker. Twelve help and tour
  texts are reworded to match the coming shell.
- For developers: the groundwork of the stage 2 shell. Modules declare their place in
  the menu, search and home page through new registry fields; the layout is built from
  macro files; styles and scripts are split per owner (`shell.css`, `search.css`,
  `brand.css`, `home.css`); the three shell routers are mounted empty. The design is
  `docs/development/design/shell-and-home.md`.
- The club's time zone ("Параметри клубу") decides which day is "today" in every section
  instead of the server's clock (requirement 2.4): attendance and "today by the
  schedule", the schedule and training plans, memberships (state, tabs, payments, the
  daily check, the cabinet card), ages and the "minor" flag, birthdays, medical
  certificates and insurance, restrictions, federation fees, competitions and trips,
  the cabinets, reports with a relative period, names of downloaded files, and every
  reminder. A date that must not be in the future is checked against the club's day.
- Times on pages, in the password reset letters and in a quoted mail header are shown in
  the club's zone. A Telegram post is scheduled by the club's wall clock.
- The daily membership and medical checks and the "storage is low" notice count from
  each club's own day.
- For developers: `tests/unit/test_clock_rule.py` refuses any clock other than the
  club's under `app/` and `tests/**` (`date.today()` and kin, `fromtimestamp` without a
  zone, `time.localtime` / `gmtime` / `strftime`, `utcnow().date()`,
  `func.current_date()`, `CURRENT_DATE` in SQL); the allow-list holds the three UTC
  readers and one migration. The tests hold the club's clock at the start of the run;
  `tests.conftest.club_day()` is "today"; `SCM_TEST_NOW=<ISO moment>` sets the moment;
  the browser tests use `tests.e2e.conftest.server_day()`. `mount_record_routes` calls
  `out(record, today)`; `insurance.policy_status` / `athlete_status` require `today`;
  `telegram_hub.schedule.local_today` and `teams.service.local_now` are gone
  (`club_today`, `wall_clock(ctx)`); `Page.zone()` and `Page.fmt_iso()` are new.
- An exchange import is stored row by row: each athlete is written and committed on its
  own. A row that fails unexpectedly is counted under "Помилки", logged with its
  traceback and without the person's data, and no longer stops or half-loses the
  import. A long import no longer shuts everybody else out: about once a second it
  stands still for 0.12 s so that other users' saves and the background jobs get their
  turn (`SCM_EXCHANGE_IMPORT_YIELD_EVERY_SECONDS`, `SCM_EXCHANGE_IMPORT_YIELD_SECONDS`).
  Notices about proposed changes and the removal of replaced photos happen per row.
- When the database cannot be written during an import (locked for more than 5 seconds,
  or gone), the import stops with a message instead of an error page. What was imported
  stays, and the package is kept for its hour and remembers which rows are stored.
  Pressing «Імпортувати» again, or sending the same API request again, imports only the
  rest: nobody is imported twice and a proposed change is not proposed twice. The same
  holds for a second click or a request sent again while the first still runs. The page
  shows the stored rows as done; «Скасувати» gives the package up; «Імпортувати» is
  switched off by the first click. One import record per package. API: `503` with a
  `Retry-After` header, `code: "exchange.import.stopped"`, the counts and `done` (row id
  to outcome); the counts of every answer describe the package, each row once. Upgrade:
  migration `exchange_0002` adds a column to the parked uploads, and a column with a
  unique index to the import records.
- A reminder rule that breaks half way queues nothing of that rule on that scan (it is
  rolled back whole and tried again at the next scan), and the scan's log counts only
  what was stored.
- SQLite 3.35 or newer is required; the application says so and does not start on an
  older one. Python 3.12 from python.org or installed by uv, and the Docker image
  (SQLite 3.46), already have a newer SQLite.
- For developers: `app.core.db.savepoint(session)` is the only way to open a savepoint;
  on SQLite it begins with the write lock (`BEGIN IMMEDIATE`).
  `app.core.db.after_commit(session, fn)` and `after_rollback(session, fn)` replace
  listeners of the session's own events: domain events and after-commit work wait for
  the commit of the outermost transaction, a rolled-back savepoint takes what was
  registered inside it. `install_event_hooks()` is removed.
  `tests/unit/test_architecture.py` enforces all of this, including `begin(True)`.
- One Ukrainian word for one thing in the interface and the manual (requirement 2.6):
  "Резервні копії" (the settings tab was "Бекапи"), "Електронна пошта" (was "Email",
  "E-mail", "e-mail"), "програма" for the application itself (was also "застосунок",
  "система"), "обліковий запис", "сеанс", "типово", "блок" of the home page,
  "Двофакторна автентифікація", "Клуб" for a club of the installation (was also "Клуб /
  філія", "Клуб членства"); a deleted record is restored "з кошика в налаштуваннях". What
  the application writes by itself is a "сповіщення" ("Тестове сповіщення"). Keys of the
  locale files are unchanged.
  - Gmail set-up uses Google's own names: "Паролі додатків" and "двохетапна перевірка";
    the field is "Пароль додатка від пошти". Shorter labels: "Адреса скриньки", "Адреса
    електронної пошти клубу", "Клуб, якщо у файлі не вказано" in the athlete import.
  - The column "Email" of athlete reports and of the contacts CSV is now "Електронна
    пошта"; the athlete import accepts files with either header.
  - In the cabinet's "Сповіщення" a long address next to the mail channel wraps instead
    of running past the card on a phone.
  - `docs/manual.md` has a glossary of interface terms; `tests/unit/test_terms.py` fails
    when a phrase it bans appears in a locale value or a manual chapter.
  - README: a paragraph on where the project is going, a "Configuration" section, and
    the list of what is not built yet brought up to date; `docs/architecture.md`
    likewise.
- UX fixes after the owner's own test:
  - Every password field has an eye button inside it to show or hide what was typed
    (`static/js/app.js`, labels from `auth.password.show` / `auth.password.hide`): login,
    password change, invitation, first-run setup, password reset, both mail pages and the
    rest. It replaces the "Показати пароль" text switch under the password rules.
  - The club name (and the logo in the sidebar) at the top left links to the home page.
  - "Налаштування → Користувачі": one compact card per person with the name and the
    position ("Головний адміністратор" for the super-admin, else the role); a tap opens
    login, status, last sign-in and "Відкрити й змінити". No table to scroll sideways on
    a phone.
  - "Пошта" → mailbox settings: the fields in the order they are filled in, each with a
    one-line hint (address, app password with "Як створити →" to the manual, sender
    name, signature with an example); the login and the servers are hidden for Gmail
    (the hidden server fields are disabled, so nothing typed there earlier replaces the
    Gmail servers); the servers block is "Додатково: сервери (для інших поштових служб)".
  - Mailbox save: one status at the top instead of a "saved" toast next to a failed
    check: "Збережено. Перевіряємо…", then "Збережено. З'єднання працює" or "Збережено,
    але перевірка з'єднання не вдалася" with the next step; for Gmail "Gmail не прийняв
    пароль. Потрібен пароль застосунку Google (16 символів)…" and a link to the steps.
  - Gmail app passwords (mail module and "Пошта клубу"): whitespace is removed, and a
    password that is not 16 characters is refused at the save with an explanation (the
    usual mistake is the normal Gmail password, which Gmail refuses only later).
  - "Пошта клубу": hints for the address, the app password (with a link to the new
    manual section) and the sender name.
  - Manual: "Як створити пароль застосунку Gmail" in the chapters "Пошта" and "Пошта
    клубу"; the users chapter describes the cards. Pictures `login` and `admin-users`
    refreshed.
- The "Інтерфейс" settings (hidden menu entries and blocks) apply to coaches only; the
  club's defaults no longer hide pages of the personal cabinets.
- `POST /api/v1/changes/{id}/approve` and `/reject` answer 404 instead of 403 for a
  request the user cannot see at all (somebody else's, not theirs to decide); 403 stays
  for the own proposal.
- Lists of "users of the club" that mean colleagues (recipients of reminders, coaches
  to assign, staff of a team, Telegram links, birthdays of users) contain administrators
  and coaches only; accounts of athletes and parents stay out.
- Invitations to a personal cabinet are managed on the athlete's page and are not
  listed among the invitations of the staff in "Користувачі"; the role of an athlete's
  account cannot be changed there. The role is now called "Спортсмен або батьки".
- The athlete profile has tabs instead of one long page: "Огляд", "Спорт", "Здоров'я й
  документи", "Оплата", "Зв'язок", "Історія". A tab with nothing to show for the viewer
  is left out; a link to a section (`#weight`, `#membership`...) opens its tab; the
  browser tab remembers the last tab of each athlete; on paper everything is printed.
  `?tab=health` opens a tab directly. Modules place their sections with
  `ProfileSection.tab`.
- The dashboard shows fewer blocks to start with: "Потребує уваги", "Відвідуваність",
  "Найближчі 7 днів", "Найближчі турніри" and "Абонементи", plus mail and Telegram when
  there is something waiting. Every user switches the other blocks on (or these off) with
  "Налаштувати головну"; a block that is off does not run its queries. API:
  `GET` / `PUT /api/v1/dashboard/widgets`. The mail block is not shown to a user without a
  mailbox, the Telegram block when nothing waits for an answer.
- The sidebar menu is grouped: "Спортсмени", "Змагання", "Зв'язок", "Звіти й обмін" and
  "Клуб", each opening on click; the browser remembers which groups are open. The order
  depends on the role: a coach gets attendance first and the messengers before the
  reports, an administrator the list, the memberships and the reports first. A group
  with a single visible entry is shown as that entry. Any entry can be pinned to the top
  of the menu with the star next to it (up to six).
- Administration moved behind a gear in the top right corner ("Налаштування"), shown to
  administrators only; the "Адміністрування" menu item is gone. Change requests waiting
  for a decision appear in the menu as "Запити на зміни" with a counter. Notifications
  moved from the sidebar to the same corner.
- Two-factor sign-in is no longer a separate menu item: the sidebar has one link "Пароль
  і безпека" (password and the optional 2FA), also reachable from the profile.
- Password rules: a new password needs at least 12 characters with an upper-case letter,
  a lower-case letter and a digit (Cyrillic letters count). The password fields (first-run
  setup, change password, temporary passwords set by an administrator) show the rules as
  a checklist that ticks while typing, and a "Показати пароль" switch. Existing passwords
  keep working; the rules apply when a password is set.

### Fixed

- The athlete status on photos is readable in the dark theme; long warnings on list cards wrap; the print-and-export menu items are aligned.
- The athlete list API ignores weight and consent filters and the weight sort for users without those rights, so hidden values cannot be inferred.
- Reports: the athletes filter «Пошук» again matches phone and e-mail for users who may
  read contacts, and only for them.
- Mail: the «link to athlete» picker again finds an athlete by e-mail address (for readers
  of contacts).
- Users page: each account's role is named as in its own sidebar; an account that is both
  athlete and parent is named «Спортсмен і батьки спортсмена».
- Reminders: a rule, the module or the server paused for a whole day no longer sends the
  missed day's reminders late. A time-zone jump east, or a short outage around midnight
  that took the send time, is still caught up.
- Exchange import: each field handler's writes are atomic per row; a failing or raising
  handler no longer keeps partial writes or fails the whole row.
- A phone number typed as "+380 67…", "067…" or with no prefix finds the athlete; before,
  only the stored form did. Phone and e-mail are matched only for users who may see
  contacts, so a coach without that right cannot find an athlete by a phone number.

- A reminder set for a time after 23:45 (the last check of the day) was never sent; it is
  now sent at 23:45 of its own day.
- The dates of the audit log filter are the club's days, like the times in the list.
- The exchange import history and package preview, and the Telegram bot's "last check",
  printed UTC digits as local time.
- The Telegram bot's `/events` lists competitions from the club's day.
- Moving the club's time zone east across midnight before a reminder's send time no
  longer loses that day's reminders: they are sent right after the change, once.
  Upgrade: migration `notifications_0004` adds `reminder_rule.scanned_on`.
- A Telegram post scheduled inside the hour the clocks repeat in autumn, after its first
  occurrence has passed, waits for the second instead of going out at once.
- On SQLite, what a request wrote inside a savepoint as its first write was committed at
  once, behind the request's own commit or rollback: restoring from the trash, the rows
  of an exchange import, the first plan of a week, the "watched" mark of a lesson, the
  notification queue, linking an account to an athlete.
- An action that reads and then writes inside a savepoint (a row of an exchange import,
  a restore from the trash) could fail at once with "database is locked" when somebody
  else saved at the same moment. It now waits its turn, for up to 5 seconds.
- Administrators were not told about change requests proposed by an exchange import.
- A photo or scan replaced inside an import row could be deleted although the change was
  rolled back (the photo then returned 404), and files of a failed row stayed in the
  storage. The same applied to the photo of a shop item.
- An exchange package without photos or scans (from about five athletes) was refused at
  the preview as "too large".
- While a package was uploaded, exported or imported from the page, every other request
  waited until it was done. That work now runs in a worker thread, as through the API.
- The application log and the tracebacks of failures no longer quote the values of a
  failed SQL statement.
- Reminders of a deleted or switched-off member club are no longer sent (requirement
  2.5). A rule limited to such a club queues nothing, its group, channel or address
  receives nothing, a rule for all clubs skips the athletes and teams of a switched-off
  club, and the medal congratulation follows the same rule. Personal cabinets hear
  nothing on behalf of a deleted club either: its athletes are still reported to
  administrators as athletes without a club, but not to parents and athletes, and
  deleting a switched-off club does not restart their reminders.
  - What was queued before the club was deleted or switched off is checked again right
    before sending and gets the status "Скасовано" with the reason (`Member club deleted`
    / `Member club switched off`) in the delivery log, including Telegram and e-mail
    notices that waited for the end of the quiet hours; it is not retried and not sent
    again when the club comes back. Restoring the club or switching it on brings its
    reminders back from the next scan.
  - An announcement addressed to a deleted or switched-off member club sends no notices
    to cabinets; one queued earlier is cancelled with the club's reason.
  - The rules page, the rule form and the notification settings show "Клуб вимкнено:
    нагадування не надсилаються" / "Клуб видалено: …" next to a rule or destination of
    such a club; the forms keep the club selected instead of silently turning the rule
    into one for all clubs.
- Two-factor sign-in step on a phone: "Немає доступу до телефону? Використати резервний
  код" no longer stretches the card past the screen; it wraps inside it.
- Mailbox check: "Перевірка з'єднання не вдалася" (was the ungrammatical "Перевірка
  з'єднання — Не вдалося").
- Uploaded pictures: the 40-megapixel limit is now checked from the file's header,
  before anything is decoded. Pillow only warned between the limit and twice the limit,
  so a PNG of a few hundred kilobytes could take seconds and hundreds of megabytes of
  memory. A large baseline JPEG (a 50-megapixel phone photo) is still accepted: it is
  decoded at half its size (the crop of a profile photo follows), which also makes such
  uploads several times faster. A progressive JPEG, a PNG or a WebP over the limit is
  refused with a message of its own (`error.upload.too_many_pixels`) instead of "not an
  image". A PNG whose text or colour-profile chunk breaks Pillow's limits is refused as
  "not an image" instead of failing with an error page.
- Deleting a member club really leaves its athletes "without a club", as the
  confirmation says: the coaches of the deleted club no longer see its athletes,
  trainings and notifications, and the administrator finds the athletes on the "Без
  клубу" tab. Shares of the deleted club stop, the athletes'
  cabinets no longer show its name, coaches and announcements. Restoring the club from
  the trash gives everything back. Restoring a deleted training is refused when the
  same training was marked again in the meantime (it was counted twice).
- Delete confirmations no longer promise a restore that had no screen: tournaments,
  results, registrations, team rows, belts and titles, insurance policies, restrictions,
  payments and plans are restored from the trash, and the confirmations say so.
- Password reset: the notice to the old address after an administrator changes a user's
  e-mail is sent through the club that has mail set up (it was lost when the
  administrator's current club had none), and a letter never shows an IPv6 scope id
  (`fe80::1%eth0`) of the requester's address.
- Narrow screens: the club tabs of the athlete list no longer widen the page; the
  status tabs of the change requests scroll instead of pushing the page sideways; five
  tables (session marks, import preview, medical history, membership payments, grading
  rules) scroll inside their cards; on a phone, messages come down from the top instead
  of covering the save button.
- An amount too large to be money (for example `1e30`) typed into a price or payment
  field is refused as a wrong amount instead of answering with an error page.
- Signing in again while already signed in (a second `POST /api/v1/auth/login` with a
  live session cookie) answered 500 on SQLite.
- Attendance sheet: unticking the checkbox of an athlete who was marked present did not
  change the mark (the sheet saved "present"); only the "Поважна причина" button and the
  keyboard worked. The checkbox had lost its change handler because two attributes ran
  together in the page. The same defect is fixed on the modules page (a role switch of a
  module that is off for the club looked enabled) and on the setup form. A test now
  checks the crawled pages for such attributes.

## [1.0.0] - 2026-12-13

First release. Everything below was built before it; the "Changed" and "Fixed" entries
describe changes made during development.

### Verification

- PC with Docker and without it, backup and restore in both directions, and the upgrade
  path with data: checked on 2026-12-12 ([docs/release-checklist.md](docs/release-checklist.md)).
- Google Drive was tested against a real Google account on 2026-12-13: device-flow
  connect, encrypted and plain uploads, resumable backup uploads with retention, verify,
  restore, offline queueing, revoked access and reconnect, disaster recovery
  (`fetch-backup`, hand-downloaded `decrypt`, `restore-missing`), disconnect and a secrets
  check. See [docs/cloud.md](docs/cloud.md).
- Mail and e-mail notifications were tested against a real Gmail mailbox on 2026-12-13:
  connect, folders, sync, reading, flags and moves both ways, sending, reply and forward,
  revoked app password, unreachable server, sharing and a secrets check. See
  [docs/mail.md](docs/mail.md).
- Telegram was partly tested against a real bot on 2026-12-13: an incoming private
  message, a reply from the application (delivered once), `/chatid`, and in a channel
  and a group: send, edit, pin, delete and invite links; the token is not in the
  database and is masked in the HTTP log. See [docs/telegram.md](docs/telegram.md).

Not verified yet, planned after the release:

- Real hardware: Synology DS925+ ([docs/synology.md](docs/synology.md) is written from
  the repository files).
- The rest of the Telegram checklist against a real bot: attachments and voice messages,
  linking by code, broadcasts, reminders, the coach role, `/events` and `/ask`, failure
  cases (tested with a simulated Bot API only).

### Changed

- Administration is split into four sections: "Користувачі й права", "Довідники",
  "Зв'язок" and "Система". Each shows only its own tabs, instead of one list of 21. The
  current tab is now marked on every admin page (Тренери, Хмара and Telegram were not).
- A discipline switched off in Administration → Дисципліни now disappears for coaches
  everywhere: cards, filters, reports, `GET /api/v1/disciplines` and athlete API output.
  Before, it was hidden only from forms and the filter panel.
- Notifications: the Telegram poll is shared through the extension point
  `telegram.update_handler`. The behaviour of `/start CODE` and `/chatid` is unchanged.
- The bot token is masked in the request URLs that `httpx` writes to the log.
- SQLite migrations run with foreign keys off and verify integrity afterwards
  (`PRAGMA foreign_key_check`). Before this, upgrading a database with data
  could delete athlete disciplines and weights (`athletes_0002`).
- Admin tabs wrap onto several lines instead of scrolling out of view.
- The application is now called **Sport Club Manager (SCM)**. Settings use the
  `SCM_` prefix, the database file is `data/scm.db`, backups are named
  `scm-backup-*.zip`, exchange packages `scm-exchange-*.gce`. Development
  installations from before the rename: rename the variables in `.env`, rename
  the old database file in `data/` to `scm.db`, and set up 2FA again.

### Added

- Deployment on a Windows PC with Tailscale Funnel: scripts in `deploy/windows/`
  (`run.cmd`, `stop.cmd`, one-command `update.cmd`) and a guide in
  [docs/deployment.md](docs/deployment.md#windows-pc-with-tailscale-funnel): a
  scheduled task starts the app at boot without a signed-in user.
- Athlete progress history ("Історія прогресу"): weight over time (chart, first and last
  weigh-in, change, range), the belt and rank ladder with months between promotions and
  titles, and achievements (medals, medals by year, results), plus the timeline. Every
  block collapses and the browser remembers its state. It replaces the timeline card on
  the profile and also opens in a dialog from the profile and from the roster table
  (`GET /athletes/{id}/progress`). Blocks follow the permissions of their source
  (`athlete.weight`, `athlete.regalia`, `athlete.results`) and hide when their module is
  off. Modules add blocks through the new extension point `athlete.progress`.
- Consent: one consent covers the club's records and publications. It can now be
  recorded for adult athletes too (before, the fields appeared for minors only, so adults
  never appeared in Telegram posts). The profile prints a consent form with the athlete
  filled in ("Бланк згоди"); for a minor it names the guardian.
- Athlete profile: a "copy" button next to every value (phone, e-mail, document numbers,
  the whole name at once); links that open a chat with the phone number in the user's
  own Telegram or Viber; a Telegram section that shows whether the athlete or the
  guardian is linked to the club's bot, with "Написати" or a link code.
- CSV of hand-picked athletes: "Сформувати CSV" on a profile, or add athletes to a
  personal selection from their profiles and download one file. The user chooses the
  fields (all report columns, each with its own permission); the choice is remembered.
  API: `/api/v1/athletes/selection`.
- Telegram groups: members can ask the bot for the club's coming competitions
  (`/events`) and send a request to the club (`/ask`). Requests appear on the chat's page
  and in the dashboard widget for the people who may post to that chat; the answer is
  sent to the group as a reply. Both are off until an administrator switches them on for
  a group. Names of athletes are shown only with a consent.
- Administration → Інтерфейс: hide menu sections, dashboard widgets, athlete filters
  and member-club tabs, and membership tabs and filters. Each can be set for all coaches
  or for one coach. Hidden parts answer 404, or are ignored, on the server too.
  `GET /api/v1/auth/me` returns `hidden_ui`. See `docs/interface.md`.
- Administration → Вікові групи: rename, re-limit, switch off or add age groups. They
  were fixed in code before.
- Telegram module ("Telegram"):
  - conversations with the bot, linked to athletes, guardians, helpers or users;
  - channels and groups confirmed by an admin;
  - posts with templates, files, pinning, scheduling, editing and deleting;
  - broadcasts with a preview, per-recipient status and cancel;
  - team roster to the group and invite links;
  - an admin tab, a dashboard widget and the API `/api/v1/telegram`.

  Public posts name athletes only with consent. See `docs/telegram.md`.
- Exchange packages (`.gce`) between installations: export chosen athletes,
  columns and files, optional passphrase encryption (mandatory for documents,
  medical and insurance data), import with a preview and per-row decisions.
- Two-factor sign-in (TOTP) with recovery codes; resets by administrators and
  the `reset-2fa` CLI; `SCM_REQUIRE_2FA_FOR_ADMINS`. Menu links: "Двофакторний
  вхід" in the sidebar and profile, tab "2FA" in Administration.
- Competition teams: roster and reserves, staff, travel legs, CSV export and a
  printable A4 sheet, dashboard widget, athlete profile section.
- The tournament page lists its teams and has a "Створити команду" button
  (new extension point `tournament.section`).
- Reminder kind "Виїзд команди на змагання" (N days before a team's start).
- Team staff can be edited on the team page; the API has PATCH and DELETE for
  team staff and travel legs.
- Contacts ("Контакти", module `helpers`): private per-user lists of useful people,
  shared by the owner with chosen users and not visible to other administrators. They
  hold helpers of the club and people outside it (the IT administrator, security or
  manager of a venue), with organization, position and address; the list is grouped by
  organization.
- Mail ("Пошта"): connect a work mailbox over IMAP/SMTP (presets for Gmail,
  Outlook, ukr.net, i.ua), background sync, three-pane reader with sanitized HTML
  in a sandboxed frame, reply / forward / compose with attachments, links to
  athletes and helpers, athlete profile section "Листування", dashboard widget
  "Нові листи". Mailboxes are private to their owner and shared explicitly.
- Storage monitor: *Administration → Сховище*.
  - Free disk space, what uses it (database, files by area, backups) and the cloud
    quota.
  - When space is low: an admin banner, a dashboard widget and a daily "Мало місця"
    notification.
  - New uploads are refused below `SCM_STORAGE_MIN_FREE_MB` (`SCM_STORAGE_WARN_PERCENT`
    sets the warning threshold).
- Cloud copies in Google Drive (module `cloud`, `docs/cloud.md`).
  - Connection: OAuth device flow with the `drive.file` scope.
  - Per area: off, manual or automatic upload; sensitive scans and all backups are
    encrypted before upload.
  - Background sync with retries, daily verification, restore from the cloud and
    `python -m app.modules.cloud restore-missing` for disaster recovery.
  - `fetch-backup` finds the newest backup in the Drive folder when the local database
    has no record of it (fresh installation); `decrypt FILE.enc` decrypts a copy
    downloaded by hand.
  - Extension points: `storage.listener` (core storage), `backup.created` (core backups),
    `storage.quota`.
- First-run setup at `/setup`: a fresh installation asks for a one-time setup
  code (server log / `data/setup-code`), the club name and the club manager.
- "Перші кроки" checklist on the dashboard for new clubs (coaches,
  disciplines, athletes), dismissible by an administrator.
- Crawl test that visits every page with demo data and fails on server errors
  or missing translation keys.
- Guard test that forbids inline `on*=` event handlers in templates (they are
  blocked by the Content Security Policy).

### Fixed

- Mail: a user with read-only access to a mailbox who submitted the compose form with
  too many attachments or a wrong document got the form back with an empty "from" list
  instead of a refusal. Sending was already refused.
- Permission matrix and the cloud "sync now" button answered 500 although the change
  was saved: the Ukrainian toast text was written unescaped into a response header.
- Athlete profile: text in the membership card overlapped (status badge and price over
  the dates).
- Mail: the buttons on an open message ("Позначити", "Позначити непрочитаним",
  "В архів", "У кошик") and "Перевірити з'єднання" answered "Сесія застаріла" (403):
  their forms were rendered without the CSRF token.
- Mail: after a read, flag or move was written back to the server, the message no
  longer took flag changes from the server (for example "unread" set in Gmail web), and
  the mailbox was processed on every run. Existing installations heal on the next sync.
- Cloud: "Підключити знову" (shown when Google no longer accepts the stored permission)
  now starts a new device flow on the same account. Before, it disconnected the account
  and dropped the cached Drive folders. Found on a real Drive.
- Cloud: `restore-missing` on a restored installation whose tokens were sealed with
  another app secret key now says that the cloud must be connected again, and the cloud
  tab explains why. Before, it printed only "failed 1".
- Cloud: reconnecting with a different Google account no longer reuses the folder ids of
  the previous account's Drive.
- Cloud: `python -m app.cli backup create` now queues the backup for the cloud copy,
  like the scheduled backup does.
- Cloud: a resumable upload answered with `308` and no `Range` header sends the chunk
  again instead of skipping it.
- The sidebar menu scrolls when it is taller than the window; before, the
  lower items and "Вийти" were cut off on small screens.
- Shared-column groups on the sharing form could split into repeated groups.
- The chosen file name was not shown on the athlete CSV import and weight
  category import forms (a broken Alpine expression).
- Pages no longer scroll sideways in a narrow window (about 1024 px): athlete
  profile, reports, audit log, attendance sessions, disciplines, ranks,
  dashboard and teams list.
- The "Мій профіль" menu item was highlighted on "Медицина" and "Абонементи"
  pages (prefix match on `/me`).
- Weight-category filters and the federation external link did nothing because
  the Content Security Policy blocked their inline handlers.
- The backup status showed a bare "с" for duration when no backup existed.

## Development milestones before 1.0.0

### M1 — Core and athletes

- Modular monolith with a module registry, per-club and per-role module toggles,
  internal event bus and versioned JSON API (`/api/v1`, OpenAPI docs).
- Multi-club data model: every business table has `club_id`; tenant-scoped
  repositories.
- Authentication: session cookies, Argon2 hashing, CSRF protection, login rate
  limiting, `create-admin` CLI, password change.
- RBAC with explicit permission strings and the coach permission matrix
  (none / read / propose / write); change requests with before/after diff and
  admin approval.
- Soft delete for everything, admin restore and purge; append-only audit log
  with field-level changes.
- Athletes: profile, photo upload with square crop, EXIF stripping and
  thumbnails, documents, contacts, filters, card and table views, CSV export.
- Ukrainian UI through JSON i18n catalogs; light and dark themes.

### Club sharing

- Coaches see only athletes of their assigned member clubs; a club can share
  selected athletes and selected fields with other clubs, read-only, with an
  expiry date.

### Deployment and backups (PR #1)

- Online SQLite backups (zip with database, uploads and manifest), retention,
  scheduled daily job, admin tab, CLI `backup create | list | restore`.
- `/healthz`, multi-arch Docker image (amd64 and arm64), docker-compose with an
  optional Caddy HTTPS profile, deployment docs for PC, Synology and VPS.

### M3 — Sport records and insurance (PR #2)

- Disciplines, rank scales, weight categories, federations; tournaments and
  results with medal statistics; insurance policies.

### M4 — Attendance, membership, medical (PR #3)

- Training sessions and attendance, membership plans and payments, medical
  certificates, daily expiry checks publishing domain events.

### M5 — Print, import, e2e, docs (PR #4)

- Printable athlete sheet, CSV import with preview, Playwright smoke tests,
  user documentation.

### Profiles and notifications (PRs #5 and #6)

- Coach profiles and assignment history, `/me` page.
- Core job scheduler (`jobs list`, `jobs run`).
- Notification rules, Telegram / e-mail / in-app channels with de-duplication
  and retries; unread-notification bell in the top bar; permission re-check
  at send time.
