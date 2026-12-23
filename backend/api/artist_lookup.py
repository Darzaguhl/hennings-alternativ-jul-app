"""Looking an act up on the web when someone asks («Slå opp på nett»): the event's AI searches and reads the links
the act sent, and what it found is kept on the artist with its sources. It runs in the background, since it takes
up to a minute or two, and changes nothing else."""

import datetime
import logging
import threading

from django.db import close_old_connections, transaction
from django.utils import timezone

from .ai import AIError, run_task
from .ai.providers import PROVIDERS
from .models import ArtistLookup, Event

log = logging.getLogger(__name__)

# A search that has not finished by now was lost (the server restarted under it).
STALE = datetime.timedelta(minutes=8)
SOCIAL = ("instagram.com", "facebook.com", "tiktok.com", "x.com", "twitter.com", "linkedin.com", "threads.net", "snapchat.com")


def _event():
    return Event.objects.filter(is_active=True, is_rehearsal=False).first()


def _is_social(url):
    host = url.split("://", 1)[-1].split("/", 1)[0].lower()
    return any(host == site or host.endswith("." + site) for site in SOCIAL)


def build_context(artist):
    """What the AI is told: the act and what it has said about itself. No contact person, address or number."""
    latest = artist.applications.order_by("-year", "-created_at", "-id").first()
    written = f"{artist.links}\n{latest.links if latest else ''}".split()
    links = [u for u in dict.fromkeys(written) if u.lower().startswith(("http://", "https://")) and not _is_social(u)]
    return {
        "name": artist.name,
        "genre": artist.genre or (latest.genre if latest else ""),
        "description": (latest.description if latest else "")[:2000],
        "links": "\n".join(links[:6]),
    }


def start(artist, user):
    """Ask for a lookup. One at a time for an act. Raises AIError when the event's AI cannot do it."""
    event = _event()
    if event is None or event.ai_provider not in PROVIDERS:
        raise AIError("disabled", "AI er slått av. Slå den på under Oppsett for å slå opp artister.")
    if event.ai_provider != "anthropic":
        raise AIError("unsupported", "Nettoppslag virker bare med Claude (Anthropic) som leverandør.")
    running = artist.lookups.filter(status=ArtistLookup.STATUS_PENDING, created_at__gte=timezone.now() - STALE).first()
    if running:
        return running
    lookup = ArtistLookup.objects.create(artist=artist, requested_by=user)
    transaction.on_commit(lambda: threading.Thread(target=run, args=(lookup.pk,), daemon=True).start())
    return lookup


def run(lookup_id):
    try:
        lookup = ArtistLookup.objects.select_related("artist").get(pk=lookup_id)
        try:
            event = _event()
            if event is None:
                raise AIError("disabled", "Det finnes ikke noe aktivt arrangement.")
            result = run_task(event, "research_artist", build_context(lookup.artist))
            lookup.status, lookup.result, lookup.model = ArtistLookup.STATUS_DONE, result.data, result.model
        except AIError as err:
            lookup.status, lookup.error = ArtistLookup.STATUS_FAILED, err.message[:300]
        lookup.save(update_fields=["status", "result", "model", "error"])
    except Exception:  # noqa: BLE001 -- a background lookup must never take anything else down
        log.warning("Artist lookup %s failed", lookup_id, exc_info=True)
        ArtistLookup.objects.filter(pk=lookup_id, status=ArtistLookup.STATUS_PENDING).update(
            status=ArtistLookup.STATUS_FAILED, error="Noe gikk galt. Prøv igjen."
        )
    finally:
        close_old_connections()


def as_dict(lookup):
    state, error = lookup.status, lookup.error
    if state == ArtistLookup.STATUS_PENDING and lookup.created_at < timezone.now() - STALE:
        state, error = ArtistLookup.STATUS_FAILED, "Søket ble avbrutt. Prøv igjen."
    return {"id": lookup.id, "status": state, "created_at": lookup.created_at, "error": error, "result": lookup.result}
