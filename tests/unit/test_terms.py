"""One Ukrainian word for one thing: the interface texts and the manual keep to the glossary
of ``docs/manual.md`` ("Glossary of interface terms").

A rule bans the phrases that meant the wrong thing, not an ordinary word: «система
оцінювання», «атлетика», «пробне заняття», «останнє відвідування» are fine. Every rule
carries texts it must catch and one it must let through, so a change of a rule is checked."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from app.core.i18n import ROOT_LOCALE_DIR
from tests.unit.test_i18n import LOCALE_DIRS, ROOT
from tests.unit.test_manual import _files as chapter_files


@dataclass(frozen=True)
class Rule:
    """A variant that must not appear, and what the glossary says to write instead."""

    pattern: str
    write: str
    catches: tuple[str, ...]  # texts the rule must find
    passes: str  # a text close to them that is right
    # Legitimate uses: text matching these is cut out before the check.
    allow: tuple[str, ...] = ()
    # Locale keys (or their prefixes ending with a dot) where the word is legitimate.
    keys: tuple[str, ...] = ()

    def found(self, text: str, key: str = "") -> list[str]:
        if any(key == k or (k.endswith(".") and key.startswith(k)) for k in self.keys):
            return []
        for allowed in self.allow:
            text = re.sub(allowed, " ", text, flags=re.IGNORECASE)
        return [m.group(0) for m in re.finditer(self.pattern, text, flags=re.IGNORECASE)]


RULES = (
    Rule(r"бекап\w*", "резервна копія", ("Бекапи",), "Резервні копії"),
    Rule(
        r"\be-?mail\b|\b[іе]?мейл\w*",
        "електронна пошта (у реченні також «пошта»)",
        ("Логін або e-mail", "E-mail для сповіщень", "Email", "Надішліть імейл"),
        "Вкажіть адресу електронної пошти, наприклад e-mail@example.com.",
    ),
    Rule(
        r"\bак+аунт\w*",
        "обліковий запис",
        ("Увійдіть у Google-акаунт клубу",),
        "Увійдіть в обліковий запис Google",
    ),
    Rule(
        # Next to the password it is the sign-in name; elsewhere it is somebody's name.
        r"ім['ʼ’]я користувача (?:та|і|й|або|чи) парол\w+"
        r"|парол\w+ (?:та|і|й|або|чи) ім['ʼ’]я користувача|\bюзернейм\w*",
        "логін",
        ("Невірне ім'я користувача або пароль.",),
        "Ім'я користувача, який видалив запис",
    ),
    Rule(
        r"застосун\w+",
        "програма",
        ("Сповіщення в застосунку", "Застосунок на головному екрані"),
        "Відкрийте застосунок-автентифікатор і додайте новий обліковий запис.",
        # The authenticator on the phone (the 2FA pages call it "застосунок" for short).
        allow=(r"застосун\w+-автентифікатор\w*",),
        keys=("auth.2fa.", "auth.confirm."),
    ),
    Rule(
        # Google's name of the thing is «пароль додатка» («Паролі додатків»).
        r"парол\w+ (?:застосунк\w+|програм(?:и|і|у|ою)\b)",
        "пароль додатка",
        ("Вкажіть пароль застосунку.", "Вкажіть пароль програми."),
        "Це не звичайний пароль від Gmail і не пароль до цієї програми.",
    ),
    Rule(
        # «Додаток» for the application; an appendix («додаток до …») and Google's
        # «пароль додатка» are other things.
        r"\b(?:у|в|до|з|із|від|цей|цього|цьому|цим|мобільн\w+)\s+додат(?:ок|ка|ку|ком|ки|ків|ках)\b"
        r"|\bдодат(?:ок|ка|ку|ком) клубу",
        "програма",
        ("Відкрити в додатку", "Встановіть мобільний додаток", "Додаток клубу на телефоні"),
        "Скопіюйте пароль додатка в поле; розклад у додатку до положення про турнір.",
        allow=(r"додат\w+ до \w+",),
    ),
    Rule(
        # «Система» for the application; the author of automatic entries of the change
        # log and the group of tabs are the bare word and are not matched.
        r"\b(?:у|в|до|з|із|від)\s+систем[иіу]\b"
        r"|\b(?:користувач|адміністратор|налаштуванн)\w* системи\b"
        r"|\bсистема\s+(?:по)?(?:просить|покаже|показує|надішле|надсилає|збереже|зберігає"
        r"|створить|створює|перевірить|перевіряє|нагадає|нагадує)\b",
        "програма",
        ("Користувач системи", "Ви вийшли із системи.", "Після пароля система попросить код"),
        "Система оцінювання турніру; файлова система диска; у системі суддівства.",
        allow=(
            r"файлов\w+ систем\w+",
            r"операційн\w+ систем\w+",
            r"систем\w+ (?:оцінювання|суддівства)",
        ),
    ),
    Rule(
        r"\b(?:за|по) (?:за)?мовчуванн\w+|\bза умовчанням|\bдефолтн\w+",
        "типово, типовий",
        ("Клуб за замовчуванням", "Вимкнено по замовчуванню."),
        "Типово вимкнено.",
    ),
    Rule(r"\bсесі[яїюєй]\w*", "сеанс", ("Сесія застаріла",), "Сеанс застарів."),
    Rule(
        r"\bадмініструванн\w+|\bадмінк\w+|\bадмінпанел\w+",
        "«Налаштування»",
        ("Відновити його можна з кошика в адмініструванні.",),
        "Відновити: Налаштування → Система → Видалені записи.",
    ),
    Rule(r"\bвіджет\w*", "блок", ("Віджет на головній",), "Блоки на головній"),
    Rule(
        r"\bдво[хк]?факторн\w+|\bаутентифікац\w+|\b2FA\b",
        "двоетапний вхід",
        ("Двофакторний вхід", "Двофакторна аутентифікація", "Увімкнути 2FA"),
        "Двоетапний вхід: Google Authenticator або 2FAS.",
        # The address of the page, in the "paths" of a chapter.
        allow=(r"/account/2fa\b",),
    ),
    Rule(
        # As a name for attendance; being present at an event is an ordinary phrase.
        r"\bприсутн[іо]ст\w+",
        "відвідуваність (про одного: «Присутній»)",
        ("пробіл — присутність", "Облік присутності"),
        "Підтвердьте присутність на турнірі.",
        allow=(r"присутн[іо]ст\w+ на (?:турнір\w+|змаганн\w+|зборах|семінар\w+|атестаці\w+)",),
    ),
    Rule(
        # «Відвідування» is one visit; the section and the statistics are «Відвідуваність».
        r"\b(?:журнал|облік|розділ|модул|статистик|графік)\w*\s+«?відвідуван(?:н\w+|ь)"
        r"|\bвідвідування за (?:місяц\w+|тижн\w+|рік|роками|період)",
        "відвідуваність",
        ("Відвідування за місяцями", "Журнал відвідувань"),
        "Останнє відвідування: 12.12; без відвідувань 30 днів.",
    ),
    Rule(
        r"\bатлет(?!и[кчз])\w*|\bвихован(?:ець|ц\w+|к\w+)\b"
        r"|\bуч(?:ень|ня|неві|нем|ні|нів|ням|нями|нях)\b",
        "спортсмен",
        ("Атлети клубу", "Учні групи", "Вихованці тренера"),
        "Легка атлетика та атлетична підготовка",
    ),
    Rule(
        r"\bзанят(?:т\w+|ь)\b",
        "тренування",
        ("Заняття скасовано", "Розклад занять"),
        "Запис на пробне заняття; два пробних заняття.",
        allow=(r"пробн\w+ занят(?:т\w+|ь)",),
    ),
    Rule(r"\bтарифн\w+ план\w*", "тариф", ("Оберіть тарифний план",), "Оберіть тариф."),
    Rule(
        # Being a member of a federation or of the club is not a paid pass.
        r"\bчленств\w+",
        "абонемент",
        ("Членство закінчується",),
        "Членство у федерації; згода діє на час членства в клубі.",
        allow=(r"членств\w+ [ув] (?:клубі|федераці\w+)",),
        keys=("sport.",),
    ),
    Rule(
        r"\bпідписк\w+",
        "абонемент",
        ("Підписка закінчується",),
        "Підписка на канал клубу в Telegram",
        allow=(r"підписк\w+ на \w+",),
    ),
    Rule(
        r"\bфілі[яїюєй]\w*|\bфіліал\w*|\bклуб\w* членства",
        "клуб",
        ("Клуб / філія", "Клуб членства", "Клуби та філії"),
        "Клуби, до яких належать спортсмени",
    ),
    Rule(
        r"\bкорзин\w+|\bсмітник\w*",
        "«Видалені записи» (у пошті — «Кошик»)",
        ("Перемістити в корзину",),
        "Перемістити у видалені",
    ),
    Rule(
        r"\bвилуч\w+",
        "видалити (зі списку чи групи: «прибрати»)",
        ("Вилучити з групи",),
        "Прибрати з групи",
    ),
    Rule(
        # The manual of this application; a textbook is an ordinary word.
        r"\b(?:у|в|цей|цього|цьому)\s+посібник\w*|\bпосібник\w* користувача|\bмануал\w*",
        "довідка (про програму)",
        ("Покрокова інструкція — у посібнику, розділ «Пошта».",),
        "Методичний посібник із боротьби; у посібнику з дзюдо.",
        allow=(r"посібник\w* (?:з|із) \w+",),
    ),
    Rule(
        r"\bнотифікаці\w+|\bоповіщенн\w+",
        "сповіщення",
        ("Нотифікації вимкнено",),
        "Сповіщення вимкнено",
    ),
    Rule(r"\bгрепплінг\w*", "греплінг", ("Розряди з грепплінгу",), "Розряди з греплінгу"),
    Rule(
        r"федераці\w+\s*/\s*асоціаці\w+",
        "федерація",
        ("Федерація / асоціація",),
        "Федерація",
    ),
)

# Never the interface's own words: what a person types, and what stands for a value.
ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PLACEHOLDER = re.compile(r"\{[a-z_]+\}")
CODE = re.compile(r"`[^`]*`")


def problems(text: str, key: str = "") -> list[str]:
    """What the glossary forbids in ``text`` (a locale value of ``key`` or a line of the
    manual), each with the word to write instead."""
    text = PLACEHOLDER.sub(" ", ADDRESS.sub(" ", text))
    return [f"«{word}»: пишіть «{rule.write}»" for rule in RULES for word in rule.found(text, key)]


@pytest.mark.parametrize("rule", RULES, ids=lambda r: r.write)
def test_a_rule_catches_its_variant_and_lets_the_right_text_through(rule: Rule) -> None:
    for text in rule.catches:
        assert rule.found(text), text
    # Not only this rule: no other rule may trip over the right text either.
    assert not problems(rule.passes), problems(rule.passes)


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("Перевірте пошту, зокрема папку «Спам».", ""),
        ("Сервер SMTP", ""),
        ("Код із застосунку", "auth.2fa.code"),
        ("Пароль додатка від пошти", ""),
        ("Відкрийте «Паролі додатків» і ввімкніть двохетапну перевірку.", ""),
        ("Пароль для поштових програм, який дає ваш поштовий сервіс.", ""),
        ("Додатково: сервери (для інших поштових сервісів)", ""),
        ("Додати членство", "sport.add"),
        ("Система", "admin.group.system"),
        ("Записи з позначкою **«Система»** зроблено програмою автоматично", ""),
        ("Доступне лише суперадміністратору.", ""),
        ("Параметри", "telegram_hub.post.options"),
        ("Присутній", ""),
        ("Відвідуваність збережено.", ""),
        ("Адреса {email} уже зайнята", ""),
        ("Збережіть файл із колонкою `email`", ""),
    ],
)
def test_a_legitimate_use_passes(text: str, key: str) -> None:
    assert not problems(CODE.sub(" ", text), key), text


def test_locale_values_keep_to_the_glossary() -> None:
    found = []
    for directory in [ROOT_LOCALE_DIR, *LOCALE_DIRS]:
        path = directory / "uk.json"
        for key, value in json.loads(path.read_text(encoding="utf-8")).items():
            found += [f"{path.relative_to(ROOT)}: {key}: {p}" for p in problems(value, key)]
    assert not found, "\n".join(found)


def test_manual_chapters_keep_to_the_glossary() -> None:
    files: list[Path] = [path for path, _module in chapter_files()]
    assert files
    found = []
    for path in files:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            found += [f"{path.relative_to(ROOT)}:{n}: {p}" for p in problems(CODE.sub(" ", line))]
    assert not found, "\n".join(found)
