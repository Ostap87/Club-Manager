"""Demo mailbox: about 20 messages in Inbox / Sent / Archive of a mailbox that never
connects anywhere (sync off, no password), one message linked to a demo athlete."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import utcnow
from app.modules.athletes.models import Athlete
from app.modules.mail.models import (
    BodyState,
    FolderRole,
    Mailbox,
    MailboxStatus,
    MailFolder,
    MailLink,
    MailMessage,
)
from app.modules.mail.parse import snippet_of
from app.modules.mail.sanitize import has_remote_images, sanitize
from app.modules.mail.sync import search_text

ADDRESS = "club.demo@example.com"
INBOX = (
    (
        "Федерація",
        "info@federation.example.org",
        "Положення про чемпіонат області",
        "Добрий день!\n\nНадсилаємо положення про чемпіонат області. "
        "Реєстрація до 20 числа.\n\nЗ повагою, секретаріат",
    ),
    (
        "Олена Демченко",
        "olena.demo@example.com",
        "Фото з турніру",
        "Привіт! Фото з минулого турніру вже в спільній папці. Олена",
    ),
    (
        "Батьки Іваненка",
        "parent.demo@example.com",
        "Пропуск тренування",
        "Доброго дня, тренере. Син пропустить тренування в четвер через хворобу.",
    ),
    (
        "Спортзал «Олімп»",
        "rent@olimp.example.com",
        "Рахунок за оренду залу",
        "Надсилаємо рахунок за оренду залу на наступний місяць.",
    ),
    (
        "Страхова компанія",
        "polis@insure.example.com",
        "Нагадування: закінчується поліс",
        "Повідомляємо, що строк дії групового полісу закінчується через 14 днів.",
    ),
    (
        "Андрій Тестовий",
        "driver.demo@example.com",
        "Автобус на змагання",
        "Автобус буде о 6:30 біля залу. Місць 30.",
    ),
    (
        "Магазин екіпіровки",
        "shop@gear.example.com",
        "Ваше замовлення відправлено",
        "Замовлення №1024 (рашгарди, 12 шт.) відправлено Новою поштою.",
    ),
    (
        "Суддівська колегія",
        "judges@federation.example.org",
        "Семінар для суддів",
        "Запрошуємо тренерів клубу на семінар з правил змагань.",
    ),
    (
        "Ірина Прикладна",
        "iryna.demo@example.com",
        "Закупівля медалей",
        "Скільки медалей замовляти на клубний турнір?",
    ),
    (
        "Міська рада",
        "sport@city.example.gov.ua",
        "Грант на розвиток спорту",
        "Оголошено прийом заявок на грант. Подання до кінця місяця.",
    ),
    (
        "Тренер гостей",
        "coach.guest@example.net",
        "Спільне тренування",
        "Пропонуємо спільне тренування в суботу о 12:00.",
    ),
    (
        "Розсилка федерації",
        "news@federation.example.org",
        "Новини тижня",
        "Результати етапу кубка, рейтинг клубів, анонси.",
    ),
    (
        "Медичний центр",
        "clinic@med.example.com",
        "Графік медоглядів",
        "Медогляди для спортсменів — щосереди з 9:00 до 13:00.",
    ),
    ("Олена Демченко", "olena.demo@example.com", "Re: Фото з турніру", "Додала ще відео з фіналу."),
)
SENT = (
    (
        "info@federation.example.org",
        "Заявка на чемпіонат",
        "Добрий день! Надсилаємо заявку клубу на чемпіонат області.",
    ),
    ("parent.demo@example.com", "Re: Пропуск тренування", "Дякую, одужуйте!"),
    (
        "driver.demo@example.com",
        "Список пасажирів",
        "Список на автобус — у вкладенні наступного листа.",
    ),
)
ARCHIVE = (
    (
        "Федерація",
        "info@federation.example.org",
        "Підсумки сезону",
        "Дякуємо клубу за участь у сезоні!",
    ),
    (
        "Спортзал «Олімп»",
        "rent@olimp.example.com",
        "Договір оренди",
        "Договір підписано, копія у вкладенні.",
    ),
)
HTML_SAMPLE = (
    "<p>Добрий день!</p><p>Розклад змагань:</p><table border='1' cellpadding='4'>"
    "<tr><th>День</th><th>Вагові</th></tr><tr><td>Субота</td><td>до 66 кг</td></tr>"
    "<tr><td>Неділя</td><td>понад 66 кг</td></tr></table>"
    "<p><img src='https://example.org/banner.png' alt='Банер'></p>"
    "<p>Деталі: <a href='https://example.org/'>example.org</a></p>"
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    owner = ctx.actor.user_id
    if owner is None:
        return
    if db.scalar(select(Mailbox.id).where(Mailbox.club_id == ctx.club_id).limit(1)):
        return
    now = utcnow()
    mb = Mailbox(
        club_id=ctx.club_id,
        owner_user_id=owner,
        display_name="Клуб (демо)",
        address=ADDRESS,
        provider="other",
        imap_host="imap.example.com",
        imap_port=993,
        imap_security="ssl",
        smtp_host="smtp.example.com",
        smtp_port=465,
        smtp_security="ssl",
        username=ADDRESS,
        password_blob=None,
        signature="Спортивний клуб (демо)",
        append_sent=True,
        sync_enabled=False,  # a demo: never connects anywhere
        status=MailboxStatus.OK.value,
        last_sync_at=now,
    )
    db.add(mb)
    db.flush()
    folders: dict[str, MailFolder] = {}
    for raw, name, role in (
        ("INBOX", "INBOX", FolderRole.INBOX),
        ("Sent", "Sent", FolderRole.SENT),
        ("Archive", "Archive", FolderRole.ARCHIVE),
        ("Trash", "Trash", FolderRole.TRASH),
    ):
        folder = MailFolder(
            mailbox_id=mb.id, name=name, raw_name=raw, role=role.value, uidvalidity=1
        )
        db.add(folder)
        folders[role.value] = folder
    db.flush()
    athlete = db.scalar(
        select(Athlete)
        .where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None))
        .order_by(Athlete.sort_name)
        .limit(1)
    )

    def add(
        folder: MailFolder,
        uid: int,
        sender: tuple[str, str],
        to: list[list[str]],
        subject: str,
        text: str,
        age: timedelta,
        *,
        seen: bool,
        html: str | None = None,
    ) -> MailMessage:
        clean = sanitize(html) if html else None
        msg = MailMessage(
            club_id=ctx.club_id,
            mailbox_id=mb.id,
            folder_id=folder.id,
            uid=uid,
            uidvalidity=1,
            message_id=f"<demo-{folder.role}-{uid}@example.com>",
            thread_key=f"<demo-{folder.role}-{uid}@example.com>",
            from_name=sender[0] or None,
            from_addr=sender[1],
            to_addrs=to,
            cc_addrs=[],
            subject=subject,
            sent_at=now - age,
            text_body=text,
            html_body=clean,
            has_remote_images=bool(clean and has_remote_images(clean)),
            snippet=snippet_of(text),
            size=len(text.encode()) + 600,
            seen=seen,
            body_state=BodyState.READY.value,
        )
        msg.search_text = search_text(msg)
        db.add(msg)
        return msg

    me = [["Клуб (демо)", ADDRESS]]
    inbox = folders[FolderRole.INBOX.value]
    for i, (name, addr, subject, text) in enumerate(INBOX):
        add(
            inbox,
            i + 1,
            (name, addr),
            me,
            subject,
            text,
            timedelta(hours=6 * i + 1),
            seen=i >= 4,
            html=HTML_SAMPLE if i == 0 else None,
        )
    for i, (addr, subject, text) in enumerate(SENT):
        add(
            folders[FolderRole.SENT.value],
            i + 1,
            ("Клуб (демо)", ADDRESS),
            [["", addr]],
            subject,
            text,
            timedelta(days=i + 1),
            seen=True,
        )
    for i, (name, addr, subject, text) in enumerate(ARCHIVE):
        add(
            folders[FolderRole.ARCHIVE.value],
            i + 1,
            (name, addr),
            me,
            subject,
            text,
            timedelta(days=30 + i),
            seen=True,
        )
    if athlete is not None:
        msg = add(
            inbox,
            len(INBOX) + 1,
            (athlete.full_name, athlete.email or "athlete.demo@example.com"),
            me,
            "Довідка для змагань",
            "Доброго дня! Довідку від лікаря принесу на тренування.",
            timedelta(minutes=30),
            seen=False,
        )
        db.flush()
        db.add(
            MailLink(
                club_id=ctx.club_id,
                message_id=msg.id,
                entity_type="athlete",
                entity_id=athlete.id,
                source="manual",
                created_by=owner,
            )
        )
    db.flush()
    for folder in folders.values():
        rows = list(db.scalars(select(MailMessage.seen).where(MailMessage.folder_id == folder.id)))
        folder.total = len(rows)
        folder.unread = sum(1 for s in rows if not s)
        folder.last_uid = len(rows)
