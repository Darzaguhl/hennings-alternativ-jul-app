"""The 3D map of the house: the page itself and what has been placed on it.

The page (the building's walls, stairs and doors) is uploaded by an eier and kept in the database, never in the
repositories, which are public. It is handed out only to people who have logged in and have a reason to be in the
house, and the storage spots only to those who lead or run the event.

The page talks to whoever shows it: «window.__KART__» gives it what has been placed, and it answers with messages
when something is changed (see the dashboard's «Kart» page)."""

import base64
import json
import math
import re

from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.decorators import api_view, parser_classes, permission_classes
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from .decisions import approved_only
from .models import (
    Assignment, Event, MapItem, Membership, OppgaveSlot, PublishedPlacement, ShiftSignup, Skill, VenueMap,
)

FLOORS = ("U", "1", "2", "3", "4")
KINDS = ("places", "rooms")
KEY = re.compile(r"[A-Za-z0-9_-]{1,40}")
FILE_NAME = re.compile(r"[\w.-]+\.(?:js|html)")
MAX_FILE_BYTES = 1_000_000
MAX_ITEMS = 1000
IMPORT_MAP = re.compile(r'(<script type="importmap">)(.*?)(</script>)', re.DOTALL)
RELATIVE_IMPORT = re.compile(r"""(\bfrom\s*|\bimport\s*\(\s*)(['"])\./([\w.-]+\.js)\2""")


class MapError(ValueError):
    pass


def build_page(files):
    """One self-contained page from index.html and the scripts it imports ({name: text}).

    Each script becomes a data: address under «kart/<name>» in the page's import map, so the page can be shown
    from a string, in a sandboxed frame or a web view, without fetching anything from us."""
    page = files.get("index.html")
    if page is None:
        raise MapError("Filen index.html mangler.")
    found = IMPORT_MAP.search(page)
    if not found:
        raise MapError("index.html har ikke noe importkart, så dette ser ikke ut som kartet.")
    scripts = {name: text for name, text in files.items() if name.endswith(".js")}

    def renamed(text):
        def swap(match):
            if match.group(3) not in scripts:
                raise MapError(f"Filen {match.group(3)} mangler.")
            return f"{match.group(1)}{match.group(2)}kart/{match.group(3)}{match.group(2)}"

        return RELATIVE_IMPORT.sub(swap, text)

    try:
        imports = json.loads(found.group(2))
        entries = imports["imports"]
    except (ValueError, KeyError, TypeError):
        raise MapError("Importkartet i index.html kan ikke leses.")
    for name, text in scripts.items():
        encoded = base64.b64encode(renamed(text).encode()).decode()
        entries[f"kart/{name}"] = f"data:text/javascript;base64,{encoded}"
    page = page[: found.start(2)] + json.dumps(imports) + page[found.end(2):]
    return renamed(page)


def _number(value, low, high, default=0.0):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number)) if math.isfinite(number) else default


def _text(value, length):
    return str(value or "")[:length]


def clean(kind, data):
    """Only what the map knows about, within its limits."""
    item = {
        "floor": str(data.get("floor")) if str(data.get("floor")) in FLOORS else "1",
        "x": _number(data.get("x"), -40, 40),
        "z": _number(data.get("z"), -40, 40),
    }
    if kind == "rooms":
        item.update(w=_number(data.get("w"), 1, 60, 4), d=_number(data.get("d"), 1, 60, 4), name=_text(data.get("name"), 40))
        return item
    item.update(
        kind="lager" if data.get("kind") == "lager" else "vakt",
        name=_text(data.get("name"), 60),
        oppgave=_text(data.get("oppgave"), 100),  # the oppgave's name
        antall=int(_number(data.get("antall"), 0, 99)),
        note=_text(data.get("note"), 500),
    )
    return item


def _leads(event, user):
    return event.can_run(user) or event.is_checkin_staff(user) or OppgaveSlot.objects.filter(event=event, leaders=user).exists()


def may_see(event, user):
    """Those who lead or run it, and volunteers with a vakt someone has said yes to. Anyone can register, so
    being logged in is not enough."""
    if _leads(event, user):
        return True
    if not event.is_active:
        return False
    return (
        approved_only(ShiftSignup.objects.filter(event=event, user=user)).exists()
        or Assignment.objects.filter(oppgave_slot__event=event, user=user).exists()
    )


def available(event, user):
    return VenueMap.objects.exists() and may_see(event, user)


def oppgave_names(event):
    """The arrangement's oppgaver, to choose from on the map. «Hva som helst» is not somewhere to stand."""
    skills = Skill.objects.filter(oppgave_slots__event=event, is_flexible=False)
    return list(skills.order_by("name").values_list("name", flat=True).distinct())


def next_oppgave(event, user):
    """The oppgave they have been told they are on at their next vakt. Planning is a draft until it is
    published, so only what is published counts."""
    placed = (
        PublishedPlacement.objects.filter(
            user=user, event=event, shift__date__gte=timezone.localdate(), oppgave_slot__isnull=False
        )
        .select_related("oppgave_slot__skill")
        .order_by("shift__date", "shift__start_time")
        .first()
    )
    return placed.oppgave_slot.skill.name if placed else ""


def _script_json(value):
    # Nothing in the data may end the script element it sits in.
    return json.dumps(value).replace("<", "\\u003c")


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def event_map(request, event_id):
    """The map as one page, with what has been placed for this arrangement. ?les=1 asks for it read-only."""
    event = get_object_or_404(Event, pk=event_id)
    if not may_see(event, request.user):
        return Response(
            {"detail": "Kartet vises når du har en godkjent vakt."}, status=status.HTTP_403_FORBIDDEN
        )
    venue = VenueMap.objects.order_by("-pk").first()
    if venue is None:
        return Response({"detail": "Kartet er ikke lastet opp ennå."}, status=status.HTTP_404_NOT_FOUND)
    can_edit = event.can_run(request.user) and request.query_params.get("les") != "1"
    leads = _leads(event, request.user)
    data = {
        "places": [], "rooms": [], "canEdit": can_edit, "oppgaver": oppgave_names(event),
        # What the map opens on for someone who only looks at it.
        "oppgave": "" if can_edit else next_oppgave(event, request.user),
    }
    for row in MapItem.objects.filter(event=event).order_by("pk"):
        if row.kind == "places" and row.data.get("kind") == "lager" and not leads:
            continue
        data[row.kind].append({**row.data, "id": row.key})
    start = f"<script>window.__KART__={_script_json(data)}</script>\n"
    at = IMPORT_MAP.search(venue.page).start()
    return Response({"html": venue.page[:at] + start + venue.page[at:], "can_edit": can_edit})


@api_view(["PUT", "DELETE"])
@permission_classes([permissions.IsAuthenticated])
def map_item(request, event_id, kind, key):
    """Place, move or remove one post, storage spot or room."""
    event = get_object_or_404(Event, pk=event_id)
    if not event.can_run(request.user):
        return Response({"detail": "Bare de som leder arrangementet kan endre kartet."}, status=status.HTTP_403_FORBIDDEN)
    if kind not in KINDS or not KEY.fullmatch(key):
        return Response({"detail": "Ukjent merke."}, status=status.HTTP_404_NOT_FOUND)
    mine = MapItem.objects.filter(event=event, kind=kind, key=key)
    if request.method == "DELETE":
        mine.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    if not isinstance(request.data, dict):
        return Response({"detail": "Ugyldig merke."}, status=status.HTTP_400_BAD_REQUEST)
    if not mine.exists() and MapItem.objects.filter(event=event).count() >= MAX_ITEMS:
        return Response({"detail": "Det er ikke plass til flere merker."}, status=status.HTTP_400_BAD_REQUEST)
    item = clean(kind, request.data)
    MapItem.objects.update_or_create(event=event, kind=kind, key=key, defaults={"data": item, "updated_by": request.user})
    return Response({**item, "id": key})


@api_view(["GET", "POST"])
@permission_classes([permissions.IsAuthenticated])
@parser_classes([MultiPartParser])
def venue_map(request):
    """When the map was last uploaded (GET), and uploading it (POST: index.html and its scripts). The page runs in
    people's browsers, so only an eier may replace it."""
    if not Membership.objects.current().filter(user=request.user, role=Membership.ROLE_OWNER).exists():
        return Response({"detail": "Bare en eier kan laste opp kartet."}, status=status.HTTP_403_FORBIDDEN)
    if request.method == "POST":
        files = {}
        for upload in request.FILES.getlist("files"):
            if not FILE_NAME.fullmatch(upload.name) or upload.size > MAX_FILE_BYTES:
                return Response(
                    {"detail": f"{upload.name} kan ikke brukes. Velg index.html og .js-filene til kartet."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                files[upload.name] = upload.read().decode("utf-8")
            except UnicodeDecodeError:
                return Response({"detail": f"{upload.name} er ikke en tekstfil."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            page = build_page(files)
        except MapError as error:
            return Response({"detail": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        VenueMap.objects.all().delete()
        VenueMap.objects.create(page=page, uploaded_by=request.user)
    venue = VenueMap.objects.order_by("-pk").first()
    return Response({"uploaded_at": venue.uploaded_at if venue else None})
