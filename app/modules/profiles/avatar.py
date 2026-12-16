"""The user's own photo for the user menu of the top bar (``app.core.usermenu``): the
address of the thumbnail of the photo from the signed-in user's profile, or None when the
profile has no photo (the avatar then shows initials). An account of the personal cabinet
gets None: the photo pages are not open to it.
"""

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.models import Role
from app.core.usermenu import UserAvatar


def avatar_url(db: Session, ctx: ClubContext) -> str | None:
    # Imported here: the router imports the package, which imports this module.
    from app.modules.profiles.router import photo_url
    from app.modules.profiles.service import profile_of

    actor = ctx.actor
    if not actor.user_id or actor.role == Role.ATHLETE:
        return None
    return photo_url(actor.user_id, profile_of(db, actor.user_id), "thumb")


AVATAR = UserAvatar(avatar_url)
