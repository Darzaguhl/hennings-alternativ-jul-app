"""Which vakt someone is checking in to. Attendance is per vakt."""

import datetime

from django.utils import timezone

from .models import Assignment, EventCheckIn, ShiftSignup

def opens_before(shift) -> int:
    """Minutes before the start that check-in opens: the vakt's own, else the event's."""
    own = shift.checkin_opens_before
    return shift.event.checkin_opens_before if own is None else own


def closes_after(shift):
    """Minutes after the start that check-in closes: the vakt's own, else the event's. None = not until it ends."""
    own = shift.checkin_closes_after
    return shift.event.checkin_closes_after if own is None else own


def window(shift):
    """When a vakt can be checked in to: from `opens_before` minutes before it starts until it closes
    (`closes_after` minutes after the start, else until it ends). A night vakt ends the next day."""
    start = timezone.make_aware(datetime.datetime.combine(shift.date, shift.start_time))
    end = timezone.make_aware(datetime.datetime.combine(shift.date, shift.end_time))
    if end <= start:
        end += datetime.timedelta(days=1)
    minutes = closes_after(shift)
    if minutes is not None:
        end = min(end, start + datetime.timedelta(minutes=minutes))
    return start - datetime.timedelta(minutes=opens_before(shift)), end


def window_times(shift):
    """(opens, closes) as clock times, for telling people. `closes` is None when check-in stays open until the
    vakt ends."""
    opens, closes = window(shift)
    return opens.time(), (closes.time() if closes_after(shift) is not None else None)


def describe(times) -> str:
    """«åpner 08:15 og stenger 10:00», from window_times."""
    opens, closes = times
    return f"åpner {opens:%H:%M}" + (f" og stenger {closes:%H:%M}" if closes else "")


def is_closed(shift, now=None) -> bool:
    """Whether check-in has been closed on purpose. Only when the event sets a closing time: otherwise a
    vakt is never closed, and those who never came become «ikke møtt» when the day is over."""
    if closes_after(shift) is None:
        return False
    return (now or timezone.localtime()) >= window(shift)[1]


def running_or_today(event, now=None):
    """Today's vakter, and yesterday's night vakt if it is still going."""
    now = now or timezone.localtime()
    today = now.date()
    shifts = event.shifts.filter(date__in=[today - datetime.timedelta(days=1), today]).order_by("date", "start_time")
    return [s for s in shifts if s.date == today or window(s)[1] > now]


def choose_vakt(event, user, now=None):
    """The vakt a check-in is for when nobody says: among the person's own
    vakter (any vakt for someone who walks in), one that is open and not yet
    checked in to, else the open one, else the next, else the last."""
    now = now or timezone.localtime()
    shifts = running_or_today(event, now)
    if not shifts:
        return None
    mine = set()
    for model in (ShiftSignup, Assignment):
        mine.update(model.objects.filter(user=user, shift__in=shifts).values_list("shift_id", flat=True))
    pool = [s for s in shifts if s.pk in mine] or shifts
    done = set(EventCheckIn.objects.filter(user=user, shift__in=pool).values_list("shift_id", flat=True))
    is_open = [s for s in pool if window(s)[0] <= now < window(s)[1]]
    for group in (
        [s for s in is_open if s.pk not in done],
        is_open,
        [s for s in pool if window(s)[0] > now],
    ):
        if group:
            return group[0]
    return pool[-1]
