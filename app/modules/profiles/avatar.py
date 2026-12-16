"""The user's own photo for the user menu of the top bar (``app.core.usermenu``).

Stage 2, task A fills this function: the address of the thumbnail of the photo from the
signed-in user's profile, or None when the profile has no photo (the avatar then shows
initials).

Until task A it answers None: the user menu does not exist yet.
"""

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.usermenu import UserAvatar


def avatar_url(db: Session, ctx: ClubContext) -> str | None:
    return None


AVATAR = UserAvatar(avatar_url)
