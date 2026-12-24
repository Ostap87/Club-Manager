"""What the change log shows for this module's tables (extension point
``audit.entity``, settings specification 4.5): the labels of the forms, the words of
the stored values and which record an entry is about."""

from app.core.audit.labels import AuditEntity, choice, money, named, owned, path

ENTITIES: list[AuditEntity] = [
    AuditEntity(
        "shop_item",
        "entity.shop_item",
        important_fields=frozenset({"price"}),
        values={
            "category": choice("shop.category."),
            "availability": choice("shop.availability."),
            "price": money(),
        },
        title=named("shop_item", "name"),
        url=path("/shop/items/{id}"),
    ),
    AuditEntity(
        "shop_size",
        "entity.shop_size",
        fields={
            "item_id": "entity.shop_item",
            "name": "shop.field.size",
            "position": "shop.field.size_position",
        },
        values={"availability": choice("shop.availability.")},
        title=owned("shop_size", "item_id", "shop_item", "name"),
    ),
    AuditEntity(
        "shop_photo",
        "entity.shop_photo",
        fields={"item_id": "entity.shop_item", "position": "shop.field.sort_order"},
        title=owned("shop_photo", "item_id", "shop_item"),
    ),
    AuditEntity(
        "shop_order",
        "entity.shop_order",
        important=True,
        fields={
            "item_id": "entity.shop_item",
            "size_id": "entity.shop_size",
            "item_name": "shop.field.item_name",
            "status": "shop.orders.col.status",
            "paid": "shop.orders.paid",
            "basket_id": "shop.field.basket_id",
            "paid_on": "shop.field.paid_on",
            "paid_method": "shop.field.paid_method",
        },
        values={
            "status": choice("shop.status."),
            "paid_method": choice("shop.method."),
            "price": money(),
        },
        title=owned("shop_order", "athlete_id", "athlete", "item_name"),
    ),
]
