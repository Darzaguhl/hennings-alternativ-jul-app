"""Messages to the volunteers: kept in their «Beskjeder», and pushed to their phones through Expo's push
service.

Every message to a volunteer goes through notify(), the ones also sent by e-mail too, so the list can't miss
one. Account e-mails (set a password, invitations) don't: they hold secret links, which are never kept.

Pushing is best effort: a failure to send never fails what caused it (someone was moved, a vakt changed).
Nothing is pushed unless PUSH_ENABLED=1 is set, so local runs and tests never reach out. Messages carry the
oppgave and vakt, never contact details."""

import json
import logging
import re
import threading
import urllib.request

from django.conf import settings
from django.db import close_old_connections, transaction

from .models import Message, PushDevice
from .rehearsal import is_invented

log = logging.getLogger(__name__)

EXPO_URL = "https://exp.host/--/api/v2/push/send"
TOKEN = re.compile(r"^(Expo|Exponent)PushToken\[[A-Za-z0-9_\-]+\]$")


def valid_token(token) -> bool:
    return isinstance(token, str) and len(token) <= 200 and bool(TOKEN.match(token))


def notify(users, title, body, data=None, *, lines=None):
    """Tell these people: keep it in their «Beskjeder», and push it to every phone they have registered once
    the surrounding transaction has been committed. `lines` is the whole message where the push is only its
    start, as when it is also e-mailed."""
    # Never an øvelse's made-up people, nor an account that has been deleted.
    people = {
        u.pk: u for u in users
        if not is_invented(getattr(u, "email", "")) and not getattr(u, "deleted_at", None)
    }
    people = list(people.values())
    if not people:
        return
    text = "\n".join(lines) if lines else body
    kind = (data or {}).get("type", "")
    Message.objects.bulk_create([Message(user=u, title=title[:200], body=text, kind=kind) for u in people])
    if not settings.PUSH_ENABLED:
        return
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
