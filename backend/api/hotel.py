"""Hotel rooms and the people in them: what they see, what they are told when it changes, and asking for one.

A volunteer or leader sees the hotel, the nights, the number of rooms and whether it is confirmed. Never the price,
who pays, the cancellation deadline or the planners' notes. An artist has no account, so the same news goes by
e-mail to the act's contact."""

import datetime
import logging
import threading

from django.db import close_old_connections, transaction
from django.utils import timezone

from . import notices
from .email import send_hotel_email
from .models import Event, HotelBooking, HotelRequest, Membership, OppgaveSlot, Shift, ShiftSignup

log = logging.getLogger(__name__)

MONTHS = ["jan.", "feb.", "mars", "apr.", "mai", "juni", "juli", "aug.", "sep.", "okt.", "nov.", "des."]
MAX_NIGHTS = 30
ONE_DAY = datetime.timedelta(days=1)


def _day(date):
    return f"{date.day}. {MONTHS[date.month - 1]}"


def active_event():
    return Event.objects.filter(is_active=True, is_rehearsal=False).first()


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


# --- What people are told ----------------------------------------------------------------------------------------


def artist_contact(artist):
    return artist.contacts.exclude(email="").order_by("-is_primary", "id").first() if artist else None


def snapshot(booking):
    """What has been told about a booking. Take it before saving, to compare afterwards."""
    person = ("person", booking.guest) if booking.guest else ("artist", booking.artist) if booking.artist else None
    return {
        "to": person,
        "booking": booking.pk,
        "name": booking.guest_name,
        "confirmed": booking.status == HotelBooking.STATUS_CONFIRMED,
        "what": (booking.hotel.name if booking.hotel else "", booking.check_in, booking.check_out, booking.rooms),
    }


def _describe(what):
    hotel, check_in, check_out, rooms = what
    extra = f", {rooms} rom" if rooms > 1 else ""
    return f"{hotel or 'hotell'}, {_day(check_in)} – {_day(check_out)}{extra}"


def mail_artist(booking_id, contact_email, contact_name, subject, line):
    """Send, and note on the booking when it really went. Returns whether it did."""
    sent = send_hotel_email(contact_email, contact_name, subject, line)
    if sent and booking_id:
        HotelBooking.objects.filter(pk=booking_id).update(told_at=timezone.now())
    return sent


def _mail_in_background(*args):
    def run():
        try:
            mail_artist(*args)
        except Exception:  # noqa: BLE001 -- a mail that fails must not break the booking
            log.warning("Could not send a hotel e-mail", exc_info=True)
        finally:
            close_old_connections()

    transaction.on_commit(lambda: threading.Thread(target=run, daemon=True).start())


def _send(news, kind, booking_id):
    """kind: given, changed or gone."""
    who, target = news["to"]
    what = _describe(news["what"])
    if who == "person":
        event = active_event()
        if event is None or target.deleted_at is not None:
            return
        line, push = {
            "given": (f"Du har fått hotellrom: {what}", "Du har fått hotellrom."),
            "changed": (f"Hotellbookingen din er endret: {what}", "Hotellbookingen din er endret."),
            "gone": (f"Hotellrommet ditt er ikke lenger bekreftet: {what}", "Hotellbookingen din er endret."),
        }[kind]
        notices._tell(event, [target], [line], push)
        return
    contact = artist_contact(target)
    if contact is None:
        return
    subject, line = {
        "given": ("Hotellrom – Hennings Alternativ Jul", f"Vi har bestilt hotellrom til {news['name']}: {what}."),
        "changed": ("Hotellbookingen er endret – Hennings Alternativ Jul", f"Hotellbookingen til {news['name']} er endret: {what}."),
        "gone": ("Hotellbookingen er endret – Hennings Alternativ Jul", f"Hotellrommet til {news['name']} er ikke lenger bekreftet: {what}."),
    }[kind]
    _mail_in_background(booking_id, contact.email, contact.name, subject, line)


def tell(before, after):
    """Tell whoever the room is for about a change, from snapshots (None: there was no booking, or it is gone). Only
    confirmed rooms are announced: a request that is still open is not news yet."""
    today = timezone.localdate()

    def announced(s):
        return s if s and s["to"] and s["confirmed"] and s["what"][2] >= today else None

    had, has = announced(before), announced(after)
    booking_id = after["booking"] if after else None
    if had and (not has or has["to"] != had["to"]):
        _send(had, "gone", booking_id)
        had = None
    if has and not had:
        _send(has, "given", booking_id)
    elif has and had and has["what"] != had["what"]:
        _send(has, "changed", booking_id)


# --- Asking for a room --------------------------------------------------------------------------------------------


def nights_of(event):
    """The nights a room can be asked for: from the evening before the first vakt to the night after the last one
    begins, today and on."""
    dates = list(Shift.objects.filter(event=event).values_list("date", flat=True))
    if not dates:
        return []
    night, last, found = max(min(dates) - ONE_DAY, timezone.localdate()), max(dates), []
    while night <= last and len(found) < MAX_NIGHTS:
        found.append(night)
        night += ONE_DAY
    return found


def may_ask(user, event):
    """Someone taking part: signed up for a vakt, leading an oppgave, or with a role."""
    return (
        ShiftSignup.objects.filter(event=event, user=user).exists()
        or Membership.objects.filter(event=event, user=user).exists()
        or OppgaveSlot.objects.filter(event=event, leaders=user).exists()
    )


def request_status(request):
    """waiting: not answered. pending: asked for at a hotel, not confirmed. booked: confirmed. declined: no."""
    found = set(
        HotelBooking.objects.filter(guest=request.user, check_in__lt=request.check_out, check_out__gt=request.check_in)
        .exclude(status=HotelBooking.STATUS_CANCELLED)
        .values_list("status", flat=True)
    )
    if found:
        return "booked" if HotelBooking.STATUS_CONFIRMED in found else "pending"
    return "declined" if request.declined_at else "waiting"


def request_state(user, event):
    """What the person's «Trenger du hotell?» box shows."""
    asked = HotelRequest.objects.filter(user=user, event=event).first() if event else None
    nights = nights_of(event) if event else []
    return {
        "can_ask": bool(nights) and may_ask(user, event),
        "nights": [n.isoformat() for n in nights],
        "request": None if asked is None else {
            "nights": [(asked.check_in + ONE_DAY * i).isoformat() for i in range((asked.check_out - asked.check_in).days)],
            "note": asked.note,
            "status": request_status(asked),
        },
    }


def save_request(user, event, nights, note):
    """Ask, or change what was asked. Returns what is wrong, or None."""
    if event is None or not may_ask(user, event):
        return "Du må være påmeldt en vakt for å be om hotell."
    allowed = nights_of(event)
    try:
        wanted = sorted({datetime.date.fromisoformat(str(n)) for n in nights or []})
    except ValueError:
        return "Velg hvilke netter du trenger."
    if not wanted or any(n not in allowed for n in wanted):
        return "Velg hvilke netter du trenger."
    if (wanted[-1] - wanted[0]).days != len(wanted) - 1:
        return "Velg netter som henger sammen."
    HotelRequest.objects.update_or_create(
        user=user, event=event,
        defaults={"check_in": wanted[0], "check_out": wanted[-1] + ONE_DAY, "note": str(note or "").strip()[:300], "declined_at": None},
    )
    return None


def decline(request):
    """The planners cannot give a room. The person is told."""
    request.declined_at = timezone.now()
    request.save(update_fields=["declined_at"])
    if request.user.deleted_at is None:
        notices._tell(
            request.event, [request.user],
            [f"Vi kan dessverre ikke tilby hotellrom {_day(request.check_in)} – {_day(request.check_out)}."],
            "Svar om hotellrom.",
        )
