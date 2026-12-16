"""The code volunteers scan at the door to check themselves in.

By default it changes every STEP seconds and is shown on a screen at the entrance (the
dashboard's Innsjekk page, or the app for check-in staff), so a photo of it stops working after
a couple of minutes. An event can instead choose one fixed code (checkin_code_rotates off) that
can be printed and hung up; it then works until someone makes a new one. Either way the server
checks it when someone checks in: the phone's own comparison proves nothing. A rotating code
cannot stop someone at the door passing a fresh one to a friend within those minutes, and a
fixed one is open to a photo; that would need a location check.

Stateless: the code is an HMAC of the event, its code version and (when rotating) the current time
step, keyed from SECRET_KEY, so nothing is stored and every server instance agrees. Making a new
code just bumps the version, which ends every older code at once."""

import base64
import hashlib
import hmac
import time

from django.conf import settings

STEP = 30  # seconds one code is shown for, when it rotates
ACCEPT_STEPS = 5  # a scan is accepted this many steps back: about two and a half minutes
PREFIX = "haj"


def _key():
    return hashlib.sha256(b"checkin-code:" + settings.SECRET_KEY.encode()).digest()


def _token(event, step):
    message = f"{event.pk}:{event.code}:{event.checkin_code_version}:{step}".encode()
    digest = hmac.new(_key(), message, hashlib.sha256).digest()
    return base64.b32encode(digest[:10]).decode().rstrip("=").lower()


def current(event, now=None):
    """What the screen at the door shows: the code, and whether and when it changes."""
    now = time.time() if now is None else now
    if not event.checkin_code_rotates:
        return {"code": f"{PREFIX}:{event.pk}:{_token(event, 0)}", "rotates": False, "expires_in": None, "step_seconds": None}
    step = int(now // STEP)
    return {
        "code": f"{PREFIX}:{event.pk}:{_token(event, step)}",
        "rotates": True,
        "expires_in": max(int(STEP - now % STEP), 1),
        "step_seconds": STEP,
    }


def is_valid(event, scanned, now=None):
    """Whether a scanned code is this event's current one (and, if it rotates, recent enough)."""
    if not isinstance(scanned, str):
        return False
    parts = scanned.strip().split(":")
    if len(parts) != 3 or parts[0] != PREFIX or parts[1] != str(event.pk):
        return False
    if not event.checkin_code_rotates:
        return hmac.compare_digest(parts[2], _token(event, 0))
    now = time.time() if now is None else now
    step = int(now // STEP)
    return any(hmac.compare_digest(parts[2], _token(event, step - back)) for back in range(ACCEPT_STEPS))
