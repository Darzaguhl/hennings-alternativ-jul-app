"""A person's own hotel rooms: what they see on their profile, and what they are told when it changes.

The person sees the hotel, the nights, the number of rooms and whether it is confirmed. Never the price, who pays,
the cancellation deadline or the planners' notes."""

from django.utils import timezone

from . import notices
from .models import Event, HotelBooking

MONTHS = ["jan.", "feb.", "mars", "apr.", "mai", "juni", "juli", "aug.", "sep.", "okt.", "nov.", "des."]


def _day(date):
    return f"{date.day}. {MONTHS[date.month - 1]}"


def mine(user):
    """The person's rooms from today on, cancelled ones left out."""
    rows = (
        HotelBooking.objects.filter(guest=user, check_out__gte=timezone.localdate())
        .exclude(status=HotelBooking.STATUS_CANCELLED)
        .select_related("hotel")
        .order_by("check_in", "id")
    )
    return [
        {"id": b.id, "hotel": b.hotel.name if b.hotel else "", "check_in": b.check_in, "check_out": b.check_out,
         "rooms": b.rooms, "confirmed": b.status == HotelBooking.STATUS_CONFIRMED}
        for b in rows
    ]


def snapshot(booking):
    """What a person has been told about a booking. Take it before saving, to compare afterwards."""
    return {
        "guest": booking.guest,
        "confirmed": booking.status == HotelBooking.STATUS_CONFIRMED,
        "what": (booking.hotel.name if booking.hotel else "", booking.check_in, booking.check_out, booking.rooms),
    }


def _describe(what):
    hotel, check_in, check_out, rooms = what
    extra = f", {rooms} rom" if rooms > 1 else ""
    return f"{hotel or 'hotell'}, {_day(check_in)} – {_day(check_out)}{extra}"


def _send(person, line, push):
    event = Event.objects.filter(is_active=True, is_rehearsal=False).first()
    if event is None or person is None or person.deleted_at is not None:
        return
    notices._tell(event, [person], [line], push)


def tell(before, after):
    """Tell the person about a change, from snapshots (None: there was no booking, or it is gone). Only confirmed
    rooms are announced: a request that is still open is visible on the profile, but is not news yet."""
    today = timezone.localdate()
    had = before if before and before["guest"] and before["confirmed"] and before["what"][2] >= today else None
    has = after if after and after["guest"] and after["confirmed"] and after["what"][2] >= today else None
    if had and (not has or has["guest"] != had["guest"]):
        _send(had["guest"], f"Hotellrommet ditt er ikke lenger bekreftet: {_describe(had['what'])}", "Hotellbookingen din er endret.")
        had = None
    if has and not had:
        _send(has["guest"], f"Du har fått hotellrom: {_describe(has['what'])}", "Du har fått hotellrom.")
    elif has and had and has["what"] != had["what"]:
        _send(has["guest"], f"Hotellbookingen din er endret: {_describe(has['what'])}", "Hotellbookingen din er endret.")
