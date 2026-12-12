"""Demo data of the Telegram hub (no network): a channel, a team group, three
conversations (an athlete, a guardian, an unknown sender), two posts and a broadcast.
Chat ids are made up; nothing is sent."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import utcnow
from app.modules.athletes.models import Athlete
from app.modules.telegram_hub.models import (
    BroadcastStatus,
    ChatKind,
    ChatStatus,
    Direction,
    EntityType,
    LinkSource,
    PostStatus,
    RecipientStatus,
    TgBroadcast,
    TgBroadcastRecipient,
    TgChat,
    TgConversation,
    TgMessage,
    TgPost,
)


def seed(db: Session, ctx: ClubContext, count: int) -> None:
    admin = ctx.actor.user_id
    if db.scalar(select(TgChat.id).where(TgChat.club_id == ctx.club_id).limit(1)):
        return
    now = utcnow()
    team_id = None
    try:
        from app.modules.teams.models import Team

        team_id = db.scalar(
            select(Team.id).where(Team.club_id == ctx.club_id, Team.deleted_at.is_(None)).limit(1)
        )
    except ImportError:  # teams module not installed
        team_id = None
    channel = TgChat(
        club_id=ctx.club_id,
        chat_id="-1009000000001",
        kind=ChatKind.CHANNEL.value,
        title="Клуб — новини (демо)",
        username=None,
        status=ChatStatus.ACTIVE.value,
        bot_status="administrator",
        can_post=True,
        can_pin=True,
        can_invite=True,
        post_roles=["coach"],
        checked_at=now,
        created_by=admin,
    )
    group = TgChat(
        club_id=ctx.club_id,
        chat_id="-1009000000002",
        kind=ChatKind.SUPERGROUP.value,
        title="Команда на турнір (демо)",
        status=ChatStatus.ACTIVE.value,
        bot_status="administrator",
        can_post=True,
        can_pin=True,
        can_invite=True,
        team_id=team_id,
        store_messages=True,
        checked_at=now,
        created_by=admin,
    )
    db.add_all([channel, group])
    db.flush()
    db.add_all(
        [
            TgPost(
                club_id=ctx.club_id,
                chat_ref_id=channel.id,
                author_user_id=admin,
                template="training_cancelled",
                text="<b>Тренування скасовано</b>\nЗавтра, 18:00. Наступне — у четвер.",
                status=PostStatus.SENT.value,
                message_id=11,
                attempts=1,
                sent_at=now - timedelta(days=2),
            ),
            TgPost(
                club_id=ctx.club_id,
                chat_ref_id=channel.id,
                author_user_id=admin,
                template="competition",
                text="<b>Відкритий кубок міста</b>\nРеєстрація до п'ятниці.",
                status=PostStatus.SCHEDULED.value,
                scheduled_at=now + timedelta(days=1),
                next_attempt_at=now + timedelta(days=1),
            ),
        ]
    )
    athletes = list(
        db.scalars(
            select(Athlete)
            .where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None))
            .order_by(Athlete.sort_name)
            .limit(2)
        )
    )
    people: list[tuple[str, str, str | None, str | None, str]] = [
        (
            "9000000101",
            "Демо Спортсмен",
            EntityType.ATHLETE.value,
            None,
            "Добрий день! Чи буде тренування у суботу?",
        ),
        (
            "9000000102",
            "Демо Батьки",
            EntityType.GUARDIAN.value,
            None,
            "Надсилаю довідку від лікаря.",
        ),
        ("9000000103", "Невідомий відправник", None, None, "Підкажіть, як записатися до клубу?"),
    ]
    convs: list[TgConversation] = []
    for i, (chat_id, name, etype, _eid, text) in enumerate(people):
        athlete = athletes[min(i, len(athletes) - 1)] if athletes and etype else None
        conv = TgConversation(
            club_id=ctx.club_id,
            chat_id=chat_id,
            name=name,
            entity_type=etype if athlete else None,
            entity_id=athlete.id if athlete else None,
            link_source=LinkSource.CODE.value if athlete else None,
            unread=1,
            last_message_at=now - timedelta(hours=i + 1),
            last_text=text,
        )
        db.add(conv)
        db.flush()
        db.add(
            TgMessage(
                club_id=ctx.club_id,
                conversation_id=conv.id,
                direction=Direction.IN.value,
                created_at=now - timedelta(hours=i + 1),
                sender_name=name,
                text=text,
            )
        )
        convs.append(conv)
    linked = [c for c in convs if c.entity_type]
    b = TgBroadcast(
        club_id=ctx.club_id,
        author_user_id=admin,
        text="Нагадуємо: у суботу збори о 9:00 біля залу.",
        selection={"kind": "member_club", "ref": "", "label": "Демо"},
        status=BroadcastStatus.DONE.value,
        total=len(linked),
        without_telegram=max(count - len(linked), 0) if count else 0,
        sent=len(linked),
        finished_at=now - timedelta(days=1),
    )
    db.add(b)
    db.flush()
    for c in linked:
        db.add(
            TgBroadcastRecipient(
                club_id=ctx.club_id,
                broadcast_id=b.id,
                chat_id=c.chat_id,
                conversation_id=c.id,
                name=c.name,
                status=RecipientStatus.SENT.value,
                attempts=1,
                sent_at=now - timedelta(days=1),
            )
        )
    db.commit()
