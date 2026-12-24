"""Screens at the entrance that show the check-in code (see models.DoorScreen).

The link a screen is opened with holds a long random token. It can only read this event's door
code: it is not a login, so a tablet left on a wall (or lost) gives nobody anything but the code
that was on display anyway, until it expires or staff cut it off."""

import datetime
import hashlib
import secrets

from django.utils import timezone

from .models import DoorScreen

DEFAULT_HOURS = 24
MAX_HOURS = 72
MAX_ACTIVE = 10


def hash_token(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def create(event, by, *, label="", hours=DEFAULT_HOURS, kind=DoorScreen.KIND_DOOR):
    """A new screen. Returns the screen and the raw token, which is not kept and is shown once."""
    raw = secrets.token_urlsafe(32)
    screen = DoorScreen.objects.create(
        event=event,
        kind=kind,
        token_hash=hash_token(raw),
        label=label.strip()[:60],
        created_by=by,
        expires_at=timezone.now() + datetime.timedelta(hours=hours),
    )
    return screen, raw


def active(event, kind=DoorScreen.KIND_DOOR):
    return event.door_screens.filter(kind=kind, revoked_at__isnull=True, expires_at__gt=timezone.now())


def lookup(raw, kind=DoorScreen.KIND_DOOR):
    """The screen this token belongs to, if it is still allowed to show what its kind shows. A link for
    one kind is no use for the other."""
    if not isinstance(raw, str) or not 20 <= len(raw) <= 200:
        return None
    screen = DoorScreen.objects.select_related("event").filter(token_hash=hash_token(raw), kind=kind).first()
    return screen if screen and screen.is_active else None
