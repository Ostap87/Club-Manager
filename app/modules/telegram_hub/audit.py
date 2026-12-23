"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, joined, path
from app.core.i18n import Translator


def _template(t: Translator, value: object) -> str | None:
    key = f"telegram_hub.tpl.{value}.name"
    return t.gettext(key) if t.has(key) else None


ENTITIES: list[AuditEntity] = [
    # Not from the hook: the entries the hub records about what lives in Telegram.
    AuditEntity(
        "tg_chat",
        "entity.tg_chat",
        important_fields=frozenset({"post_user_ids", "post_roles"}),
        fields={
            "team_id": "telegram_hub.audit.team_id",
            "post_user_ids": "telegram_hub.audit.post_user_ids",
            "post_roles": "telegram_hub.audit.post_roles",
            "store_messages": "telegram_hub.audit.store_messages",
            "schedule_mode": "telegram_hub.chat.schedule",
            "allow_requests": "telegram_hub.audit.allow_requests",
        },
        values={
            "post_roles": joined(choice("role.")),
            "schedule_mode": choice("telegram_hub.chat.schedule."),
        },
        refs={"team_id": "team", "post_user_ids": "user"},
        lists=frozenset({"post_user_ids", "post_roles"}),
        url=path("/telegram/chats/{id}"),
    ),
    AuditEntity("tg_post", "entity.tg_post", url=path("/telegram/posts/{id}")),
    AuditEntity("tg_broadcast", "entity.tg_broadcast", url=path("/telegram/broadcasts/{id}")),
    AuditEntity("tg_conversation", "entity.tg_conversation"),
    AuditEntity(
        "tg_template",
        "entity.tg_template",
        fields={"key": "entity.tg_template", "text": "telegram_hub.audit.text"},
        values={"key": _template},
    ),
    AuditEntity(
        "tg_club_settings",
        "entity.tg_club_settings",
        important_fields=frozenset({"unlinked_user_ids"}),
        fields={"unlinked_user_ids": "telegram_hub.audit.unlinked_user_ids"},
        refs={"unlinked_user_ids": "user"},
        lists=frozenset({"unlinked_user_ids"}),
    ),
]
