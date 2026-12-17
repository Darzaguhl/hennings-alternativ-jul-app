"""Push notifications to the volunteers' phones, through Expo's push service.

Best effort: a failure to send never fails what caused it (someone was moved, a
vakt changed). Nothing is sent unless PUSH_ENABLED=1 is set, so local runs and
tests never reach out. Messages carry the oppgave and vakt, never contact details."""

import json
import logging
import re
import threading
import urllib.request

from django.conf import settings
from django.db import close_old_connections, transaction

from .models import PushDevice
from .rehearsal import is_invented

log = logging.getLogger(__name__)

EXPO_URL = "https://exp.host/--/api/v2/push/send"
TOKEN = re.compile(r"^(Expo|Exponent)PushToken\[[A-Za-z0-9_\-]+\]$")


def valid_token(token) -> bool:
    return isinstance(token, str) and len(token) <= 200 and bool(TOKEN.match(token))


def notify(users, title, body, data=None):
    """Tell these people, on every phone they have registered, once the
    surrounding transaction has been committed."""
    if not settings.PUSH_ENABLED:
        return
    people = [u for u in users if not is_invented(getattr(u, "email", ""))]  # never an øvelse's made-up people
    tokens = list(PushDevice.objects.filter(user__in=people).values_list("token", flat=True))
    if not tokens:
        return
    messages = [{"to": t, "title": title, "body": body, "data": data or {}, "sound": "default"} for t in tokens]
    transaction.on_commit(lambda: threading.Thread(target=_deliver, args=(messages,), daemon=True).start())


def _deliver(messages):
    try:
        request = urllib.request.Request(
            EXPO_URL,
            data=json.dumps(messages).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=10) as reply:
            tickets = json.load(reply).get("data", [])
        # A token the phone no longer answers to is dropped, so it isn't tried again.
        dead = [
            m["to"]
            for m, ticket in zip(messages, tickets)
            if ticket.get("status") == "error" and (ticket.get("details") or {}).get("error") == "DeviceNotRegistered"
        ]
        if dead:
            PushDevice.objects.filter(token__in=dead).delete()
    except Exception:  # noqa: BLE001 -- never let a notification break anything
        log.warning("Could not send push notifications", exc_info=True)
    finally:
        close_old_connections()
