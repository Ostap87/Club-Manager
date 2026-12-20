"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, path

# Not tables: the entries the hub records about what lives in Telegram.
ENTITIES: list[AuditEntity] = [
    AuditEntity("tg_chat", "entity.tg_chat", url=path("/telegram/chats/{id}")),
    AuditEntity("tg_post", "entity.tg_post", url=path("/telegram/posts/{id}")),
    AuditEntity("tg_broadcast", "entity.tg_broadcast", url=path("/telegram/broadcasts/{id}")),
    AuditEntity("tg_conversation", "entity.tg_conversation"),
]
