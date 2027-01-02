"""Telling volunteers when something they have been told changes: a vakt's time or food break, a vakt that is
called off, and the general information. Moving a person is different, and goes out when the plan is
published (publishing.py). Sent by e-mail and to the app, only to people who have been told they are on."""

import logging
import threading
from types import SimpleNamespace

from django.db import close_old_connections, transaction
from django.utils import timezone

from . import checkin, plan_link, push
from .email import send_placement_emails
from .models import PublishedPlacement, User
from .publishing import when

log = logging.getLogger(__name__)

TIMES = ("date", "start_time", "end_time")
MEAL = ("meal_start", "meal_end", "meal_note")


def as_told(shift):
    """What a volunteer is told about a vakt. Take it before saving, to compare afterwards."""
    return {**{field: getattr(shift, field) for field in TIMES + MEAL}, "checkin": checkin.window_times(shift)}


def _told(**filters):
    return list(User.objects.filter(deleted_at__isnull=True, **filters).distinct())


def _send(messages):
    try:
        send_placement_emails(messages)
    except Exception:  # noqa: BLE001 -- never let a send problem break the change that caused it
        log.warning("Could not send the change e-mails", exc_info=True)
    finally:
        close_old_connections()


def _tell(event, users, lines, push_body, *, title="Endring i planen din", kind="changed"):
    """The same news to each of these people. Returns how many were told. An øvelse tells nobody."""
    if event.is_rehearsal or not users:
        return 0
    messages = [
        {"to": u.email, "first_name": u.first_name, "lines": lines, "kinds": {kind}, "link": plan_link.issue(event, u)}
        for u in users
        if u.email
    ]
    push.notify(users, title, push_body, {"type": "placement"}, lines=lines)
    transaction.on_commit(lambda: threading.Thread(target=_send, args=(messages,), daemon=True).start())
    return len(users)


def tell_read(feedback):
    """That somebody has read a volunteer's tilbakemelding. No e-mail: it is not news worth one."""
    if feedback.event.is_rehearsal:
        return
    about = f"{feedback.shift.title} ({when(feedback.shift)})"
    push.notify(
        _told(pk=feedback.user_id), "Tilbakemeldingen din er lest", f"Vi har lest det du skrev om {about}.",
        {"type": "placement"}, lines=[f"Vi har lest det du skrev om {about}: «{feedback.message}»"],
    )


def tell_reply(feedback):
    """A planner's answer to a volunteer's tilbakemelding."""
    lines = [
        f"Du skrev om {feedback.shift.title} ({when(feedback.shift)}): «{feedback.message}»",
        f"Svar: {feedback.reply}",
    ]
    return _tell(
        feedback.event, _told(pk=feedback.user_id), lines, feedback.reply,
        title="Svar på tilbakemeldingen din", kind="reply",
    )


def _meal(vakt):
    note = f" · {vakt['meal_note']}" if vakt["meal_note"] else ""
    return f"matpause {vakt['meal_start']:%H:%M}–{vakt['meal_end']:%H:%M}{note}"


def vakt_changed(shift, before):
    """After a vakt is saved: tell those on it if its time or food break changed."""
    now = as_told(shift)
    if now == before or max(now["date"], before["date"]) < timezone.localdate():
        return 0
    lines = []
    if any(now[f] != before[f] for f in TIMES):
        lines.append(f"{shift.title}: ny tid {when(shift)} (var {when(SimpleNamespace(**before))}).")
    if any(now[f] != before[f] for f in MEAL):
        news = _meal(now) if now["meal_start"] and now["meal_end"] else "matpausen er tatt bort"
        lines.append(f"{shift.title} ({when(shift)}): {news}.")
    if now["checkin"] != before["checkin"]:
        lines.append(f"{shift.title} ({when(shift)}): innsjekk {checkin.describe(now['checkin'])}.")
    return _tell(shift.event, _told(published_placements__shift=shift), lines, lines[0])


def vakt_cancelled(shift):
    """Call before the vakt is deleted: who was told about it goes with it."""
    if shift.date < timezone.localdate():
        return 0
    line = f"{shift.title} ({when(shift)}) er avlyst. Du skal ikke møte på denne vakten."
    return _tell(shift.event, _told(published_placements__shift=shift), [line], line)


def info_changed(event):
    """The general information was rewritten: tell everyone who has a vakt still to come."""
    text = event.volunteer_info.strip()
    if not text:
        return 0
    lines = ["Informasjonen til frivillige er oppdatert:"] + [line.strip() for line in text.splitlines() if line.strip()]
    users = _told(published_placements__event=event, published_placements__shift__date__gte=timezone.localdate())
    return _tell(event, users, lines, "Informasjonen til frivillige er oppdatert.")


def checkin_times(event):
    """The check-in times of the vakter still to come, by vakt. Take it before the event's settings are saved."""
    upcoming = event.shifts.filter(date__gte=timezone.localdate()).select_related("event")
    return {shift.pk: checkin.window_times(shift) for shift in upcoming}


def event_checkin_changed(event, before):
    """The event's check-in times were changed: tell each person the new times for their vakter."""
    after = checkin_times(event)
    changed = [pk for pk, times in after.items() if before.get(pk, times) != times]
    if not changed or event.is_rehearsal:
        return 0
    lines = {}
    placements = PublishedPlacement.objects.filter(
        shift_id__in=changed, user__deleted_at__isnull=True
    ).select_related("user", "shift").order_by("shift__date", "shift__start_time")
    for placed in placements:
        shift = placed.shift
        lines.setdefault(placed.user, []).append(
            f"{shift.title} ({when(shift)}): innsjekk {checkin.describe(after[shift.pk])}."
        )
    if not lines:
        return 0
    messages = [
        {"to": u.email, "first_name": u.first_name, "lines": each, "kinds": {"changed"}, "link": plan_link.issue(event, u)}
        for u, each in lines.items()
        if u.email
    ]
    for user, each in lines.items():
        push.notify([user], "Endring i planen din", each[0], {"type": "placement"}, lines=each)
    transaction.on_commit(lambda: threading.Thread(target=_send, args=(messages,), daemon=True).start())
    return len(lines)
