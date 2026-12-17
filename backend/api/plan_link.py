"""The «Min plan» link in the placement e-mails (see models.PlanLink): a secret link to the website that shows
one person their published placements and lets them send feedback, without an account or the app."""

import datetime
import hashlib
import secrets

from django.conf import settings
from django.db.models import Max
from django.utils import timezone

from .models import PlanLink

KEEP = 10  # per person and event: older ones are dropped
AFTER_THE_EVENT = datetime.timedelta(days=7)


def hash_token(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def _expires(event):
    last = event.shifts.aggregate(last=Max("date"))["last"]
    end = datetime.datetime.combine(last or timezone.localdate(), datetime.time.max)
    end = timezone.make_aware(end) if timezone.is_naive(end) else end
    return max(end + AFTER_THE_EVENT, timezone.now() + datetime.timedelta(days=3))


def issue(event, user):
    """A new link for this person. Returns the full address; the token in it is not kept."""
    raw = secrets.token_urlsafe(32)
    PlanLink.objects.create(event=event, user=user, token_hash=hash_token(raw), expires_at=_expires(event))
    stale = PlanLink.objects.filter(event=event, user=user).order_by("-created_at").values_list("pk", flat=True)[KEEP:]
    PlanLink.objects.filter(pk__in=list(stale)).delete()
    # In the fragment, not the path: it is never sent to a server or written in a log.
    return f"{settings.WEBSITE_URL.rstrip('/')}/min-plan.html#{raw}"


def lookup(raw):
    """The link this token belongs to, if it is still valid."""
    if not isinstance(raw, str) or not 20 <= len(raw) <= 200:
        return None
    link = PlanLink.objects.select_related("event", "user").filter(token_hash=hash_token(raw)).first()
    return link if link and link.expires_at > timezone.now() else None
