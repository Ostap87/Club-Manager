"""One Ukrainian word for one thing: the interface texts and the manual keep to the glossary
of ``docs/manual.md`` ("Glossary of interface terms")."""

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
    # Legitimate uses: text matching these is cut out before the check.
    allow: tuple[str, ...] = ()
    # Locale keys (or their prefixes ending with a dot) where the word is legitimate.
    keys: tuple[str, ...] = ()


RULES = (
    Rule(r"бекап\w*", "резервна копія"),
    Rule(r"\be-?mail\b|\b[іе]?мейл\w*", "електронна пошта (у реченні також «пошта»)"),
    Rule(r"\bак+аунт\w*", "обліковий запис"),
    Rule(r"ім['ʼ’]я користувача|\bюзернейм\w*", "логін"),
    Rule(
        r"застосун\w+",
        "програма",
        # The authenticator on the phone, and the password a mail service gives to programs.
        allow=(r"застосун\w+-автентифікатор\w*", r"парол\w+ застосунк\w+"),
        keys=("auth.2fa.",),
    ),
    Rule(r"\bдодат(ок|ка|ку|ком|ки|ків|кам|ками|ках)\b", "програма"),
    Rule(r"\bпарол\w+ програм(и|і|у|ою)\b", "пароль застосунку"),
    Rule(
        r"\bсистем(а|и|і|у|ою)\b",
        "програма",
        # Who made an automatic entry of the change log; a group of tabs in the settings.
        allow=(r"«Система»",),
        keys=("admin.audit.system", "admin.group.system"),
    ),
    Rule(r"за (за)?мовчуванням|за умовчанням|\bдефолтн\w+", "типово, типовий"),
    Rule(r"\bсесі[яїюєй]\w*", "сеанс"),
    Rule(r"\bпараметр\w*|\bопці[яїюєй]\w*|\bконфігураці\w+", "налаштування"),
    Rule(r"\bадмініструванн\w+|\bадмінк\w+|\bадмінпанел\w+", "«Налаштування»"),
    Rule(r"\bвіджет\w*", "блок"),
    Rule(r"\bсуперадмін\w*", "головний адміністратор"),
    Rule(r"\bдво[хк]?факторн\w+ вх[іо]д\w*", "двофакторна автентифікація"),
    Rule(r"\bприсутн[іо]ст\w+|\bвідвідуванн\w+", "відвідуваність (про одного: «Присутній»)"),
    Rule(r"\bатлет\w*|\bвихован(ець|ц\w+|к\w+)\b|\bуч(ень|н\w+)\b", "спортсмен"),
    Rule(r"\bзанятт\w+", "тренування"),
    Rule(r"\bтарифн\w+ план\w*", "тариф"),
    Rule(
        r"\bчленств\w+|\bпідписк\w+",
        "абонемент",
        # Being a member of a federation or of the club is not a paid pass.
        allow=(r"членств\w+ (спортсмена )?у федераці\w+", r"членств\w+ в клубі"),
        keys=("sport.", "telegram_hub.selection.member_club"),
    ),
    Rule(r"\bкорзин\w+|\bсмітник\w*", "кошик"),
    Rule(r"\bвилуч\w+", "видалити (зі списку чи групи: «прибрати»)"),
    Rule(r"\bпосібник\w*|\bмануал\w*", "довідка"),
    Rule(r"\bнотифікаці\w+|\bоповіщенн\w+", "сповіщення"),
)

# Never the interface's own words: what a person types, and what stands for a value.
ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PLACEHOLDER = re.compile(r"\{[a-z_]+\}")
CODE = re.compile(r"`[^`]*`")


def problems(text: str, key: str = "") -> list[str]:
    """What the glossary forbids in ``text`` (a locale value of ``key`` or a line of the
    manual), each with the word to write instead."""
    text = PLACEHOLDER.sub(" ", ADDRESS.sub(" ", text))
    found = []
    for rule in RULES:
        if any(key == k or (k.endswith(".") and key.startswith(k)) for k in rule.keys):
            continue
        rest = text
        for allowed in rule.allow:
            rest = re.sub(allowed, " ", rest, flags=re.IGNORECASE)
        for m in re.finditer(rule.pattern, rest, flags=re.IGNORECASE):
            found.append(f"«{m.group(0)}»: пишіть «{rule.write}»")
    return found


@pytest.mark.parametrize(
    "text",
    [
        "Бекапи",
        "Логін або e-mail",
        "E-mail для сповіщень",
        "Email",
        "Надішліть імейл",
        "Увійдіть у Google-акаунт клубу",
        "Сповіщення в застосунку",
        "Вкажіть пароль програми.",
        "Створіть пароль додатка",
        "Користувач системи",
        "Клуб за замовчуванням",
        "Сесія застаріла",
        "Відновити його можна з кошика в адмініструванні.",
        "Віджет на головній",
        "Двофакторний вхід",
        "Відвідування за місяцями",
        "пробіл — присутність",
        "Членство закінчується",
        "Покрокова інструкція — у посібнику",
    ],
)
def test_a_banned_variant_is_caught(text: str) -> None:
    assert problems(text), text


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("Вкажіть одну адресу електронної пошти, наприклад e-mail@example.com.", ""),
        ("Перевірте пошту, зокрема папку «Спам».", ""),
        ("Сервер SMTP", ""),
        ("Резервні копії", ""),
        ("Відкрийте застосунок-автентифікатор і додайте новий обліковий запис.", ""),
        ("Код із застосунку", "auth.2fa.code"),
        ("Пароль застосунку від пошти", ""),
        ("Відкрийте «Паролі застосунків»", ""),
        ("Це не звичайний пароль від Gmail і не пароль до цієї програми.", ""),
        ("Пароль для поштових програм, який дає ваш поштовий сервіс.", ""),
        ("Членство у федерації", ""),
        ("записують членство спортсмена у федераціях", ""),
        ("Згода діє на час членства в клубі", ""),
        ("Клуб членства", "telegram_hub.selection.member_club"),
        ("Система", "admin.group.system"),
        ("у групі **«Система»** відкрийте вкладку", ""),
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
