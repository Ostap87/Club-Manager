"""The photos of an item besides the main one: add, take away, make another one the main."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.storage import Storage, delete_after_commit, new_key
from app.core.storage.images import square_photo
from app.core.tenancy import NotFound
from app.modules.shop.models import ShopItem, ShopPhoto
from app.modules.shop.service import discard_on_rollback
from app.modules.shop.stock import StockBook

MORE_MAX = 5
AREA = "shop"
KEYS = ("photo_key", "photo_thumb_key", "photo_sha256")


class Gallery:
    """Rights are the caller's (the write level of the catalogue)."""

    def __init__(
        self, session: Session, ctx: ClubContext, storage: Storage, max_upload_mb: int
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.storage = storage
        self.max_upload_mb = max_upload_mb

    @staticmethod
    def photo(item: ShopItem, photo_id: str) -> ShopPhoto:
        found = next((p for p in item.more_photos if p.id == photo_id), None)
        if found is None:
            raise NotFound(f"ShopPhoto {photo_id}")
        return found

    def _locked(self, item: ShopItem) -> ShopItem:
        item = StockBook(self.session, self.ctx).lock(item.id)
        self.session.expire(item, ["more_photos"])
        return item

    def add(self, item: ShopItem, files: Sequence[bytes]) -> int:
        """Every file or none. The first photo of an item without one becomes the main;
        a photo that is there already is not added again."""
        if not files:
            raise ValidationFailed({"photos": "shop.error.photos_none"})
        if len(files) > MORE_MAX + 1:
            raise ValidationFailed({"photos": "shop.error.photos_many"})
        ready = {}
        for data in files:
            try:
                image = square_photo(data, max_mb=self.max_upload_mb)
            except ValidationFailed as exc:
                raise ValidationFailed({"photos": next(iter(exc.errors.values()))}) from exc
            ready[hashlib.sha256(data).hexdigest()] = image
        item = self._locked(item)
        have = {item.photo_sha256, *(p.photo_sha256 for p in item.more_photos)}
        new = [(sha, image) for sha, image in ready.items() if sha not in have]
        room = MORE_MAX - len(item.more_photos) + (0 if item.photo_key else 1)
        if len(new) > room:
            raise ValidationFailed({"photos": "shop.error.photos_many"})
        position = max((p.position for p in item.more_photos), default=-1) + 1
        for sha, image in new:
            keys = [new_key(self.ctx.club_id, AREA, "jpg") for _ in range(2)]
            discard_on_rollback(self.session, self.storage, keys)
            self.storage.put(keys[0], image.full)
            self.storage.put(keys[1], image.thumb)
            values = dict(zip(KEYS, (*keys, sha), strict=True))
            if not item.photo_key:
                for key, value in values.items():
                    setattr(item, key, value)
            else:
                self.session.add(
                    ShopPhoto(
                        club_id=self.ctx.club_id, item_id=item.id, position=position, **values
                    )
                )
                position += 1
        self.session.flush()
        self.session.expire(item, ["more_photos"])
        return len(new)

    def make_main(self, item: ShopItem, photo_id: str) -> None:
        """This photo is shown in the catalogue; the main one takes its place."""
        item = self._locked(item)
        photo = self.photo(item, photo_id)
        if not item.photo_key:  # the main one was taken away: the place stays empty
            for key in KEYS:
                setattr(item, key, getattr(photo, key))
            self._drop(photo)
        else:
            for key in KEYS:
                mine, other = getattr(item, key), getattr(photo, key)
                setattr(item, key, other)
                setattr(photo, key, mine or "")
        self.session.flush()
        self.session.expire(item, ["more_photos"])

    def remove(self, item: ShopItem, photo_id: str) -> None:
        item = self._locked(item)
        photo = self.photo(item, photo_id)
        delete_after_commit(
            self.session, self.storage, [photo.photo_key, photo.photo_thumb_key]
        )
        self._drop(photo)
        self.session.flush()
        self.session.expire(item, ["more_photos"])

    def _drop(self, photo: ShopPhoto) -> None:
        photo.deleted_at = utcnow()
        photo.deleted_by = self.ctx.actor.user_id
