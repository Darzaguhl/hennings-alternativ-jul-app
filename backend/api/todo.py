"""«Oversikt»: what needs doing now, and how the coming vakter stand.

Numbers only, no names (one id, to open a single giver to follow up). The people who run the planning (admins and the door staff, «Koordinator») see
the whole event; an oppgave leader sees only what is about the oppgaver they lead (their feedback, help
requests and the vakter they are on). Each item says what it is about, how many, and how urgent; the
dashboard turns that into text and a link."""

import datetime

from django.db.models import Count
from django.utils import timezone

from . import feedback as feedback_module
from . import publishing
from . import work
from .live import window
from .models import Assignment, Donor, HelpRequest, OppgaveSlot, PlacementFeedback, VaktDecision
from .placement import overview
from .staffing import needs, table

URGENT, NORMAL = "urgent", "normal"


def upcoming_slots(event, today):
    """The oppgaver (not «Hva som helst») on vakter that have not been yet, with how many are placed on each."""
    return list(
        OppgaveSlot.objects.filter(event=event, shift__date__gte=today, skill__is_flexible=False)
        .select_related("skill", "shift")
        .prefetch_related("leaders")
        .annotate(placed=Count("assignments"))
    )


def leaderless_by_shift(slots, standards):
    """Per vakt, how many oppgaver have no leader. Only an oppgave that is actually wanted counts: one with
    a minimum, or with someone placed on it."""
    out = {}
    for slot in slots:
        need = needs(slot, standards)
        if not slot.leaders.all() and ((need["minimum"] or 0) > 0 or slot.placed > 0):
            out[slot.shift_id] = out.get(slot.shift_id, 0) + 1
    return out


def can_see(event, user) -> bool:
    return event.is_checkin_staff(user) or OppgaveSlot.objects.filter(event=event, leaders=user).exists()


def build(event, user):
    today = timezone.localdate()
    now = timezone.now()
    # A vakt is on the list until it ends. From yesterday, because one can run past midnight.
    since = today - datetime.timedelta(days=1)
    staff = event.is_checkin_staff(user)
    standards = table(event)

    slots = [s for s in upcoming_slots(event, since) if window(s.shift)[1] > now]
    led_by_me = {s.pk for s in slots if any(leader.pk == user.pk for leader in s.leaders.all())}
    shifts = {s.shift_id: s.shift for s in slots}
    # A shift with no oppgaver yet still belongs on the list for the people running things.
    if staff:
        for shift in event.shifts.filter(date__gte=since):
            if window(shift)[1] > now:
                shifts.setdefault(shift.pk, shift)
    else:
        shifts = {pk: shift for pk, shift in shifts.items() if any(s.shift_id == pk and s.pk in led_by_me for s in slots)}

    progress = {row["shift"]: row for row in overview(event)}
    people_placed = {
        row["shift_id"]: row["n"]
        for row in Assignment.objects.filter(event=event, shift_id__in=shifts)
        .values("shift_id")
        .annotate(n=Count("user", distinct=True))
    }
    open_help = HelpRequest.objects.filter(event=event, closed_at__isnull=True).select_related("oppgave_slot")
    if not staff:
        open_help = open_help.filter(oppgave_slot__in=led_by_me)
    help_by_shift = {}
    for ask in open_help:
        help_by_shift[ask.shift_id] = help_by_shift.get(ask.shift_id, 0) + 1

    minimum, target = {}, {}
    for slot in slots:
        need = needs(slot, standards)
        minimum[slot.shift_id] = minimum.get(slot.shift_id, 0) + (need["minimum"] or 0)
        target[slot.shift_id] = target.get(slot.shift_id, 0) + (need["target"] or 0)
    leaderless = leaderless_by_shift(slots, standards)
    packages = work.summary(event, user, today)

    vakter = []
    for shift in sorted(shifts.values(), key=lambda s: (s.date, s.start_time)):
        row = progress.get(shift.pk, {})
        vakter.append(
            {
                "id": shift.pk,
                "title": shift.title,
                "date": shift.date,
                "start_time": shift.start_time,
                "end_time": shift.end_time,
                "level": row.get("level", "ok"),
                "short": row.get("short", 0),
                "short_critical": row.get("short_critical", 0),
                "placed": people_placed.get(shift.pk, 0),
                "minimum": minimum.get(shift.pk, 0),
                "target": target.get(shift.pk, 0),
                # What only the people running the planning need to see.
                "unplaced": row.get("unplaced", 0) if staff else 0,
                "unpublished": row.get("unpublished", 0) if staff else 0,
                "no_leader": leaderless.get(shift.pk, 0) if staff else 0,
                "open_help": help_by_shift.get(shift.pk, 0),
                "work_open": packages["by_shift"].get(shift.pk, {}).get("open", 0),
                "work_total": packages["by_shift"].get(shift.pk, {}).get("total", 0),
            }
        )

    items = []

    def add(key, count, severity, first=None):
        if count:
            items.append({"key": key, "count": count, "severity": severity, "vakt": first})

    first_with = lambda field: next((v["id"] for v in vakter if v[field]), None)  # noqa: E731
    add("help", sum(v["open_help"] for v in vakter), URGENT, first_with("open_help"))
    if event.is_admin(user):  # only they can answer
        asked = VaktDecision.objects.filter(event=event, cancel_requested_at__isnull=False, shift__date__gte=since)
        add("cancel_requests", asked.count(), URGENT)
    critical = [v for v in vakter if v["level"] == "critical"]
    add("short_critical", len(critical), URGENT, critical[0]["id"] if critical else None)
    add("work_late", packages["late"], URGENT)
    mine = feedback_module.visible_to(event, user).filter(status=PlacementFeedback.STATUS_NEW).distinct()
    add("feedback", mine.count(), URGENT if mine.filter(ai_urgency="haster").exists() else NORMAL)
    if staff:
        add("unplaced", sum(v["unplaced"] for v in vakter), NORMAL, first_with("unplaced"))
        short = [v for v in vakter if v["level"] == "short"]
        add("short", len(short), NORMAL, short[0]["id"] if short else None)
        new, changed, removed = publishing.diff(event)
        if event.can_publish(user):
            add("unpublished", len({c.user_id for c in new + changed + removed}), NORMAL, first_with("unpublished"))
        if event.is_admin(user):  # appointing oppgaveledere is part of the setup
            add("no_leader", sum(v["no_leader"] for v in vakter), NORMAL, first_with("no_leader"))
        add("work_unowned", packages["unowned"], NORMAL)
        if event.is_admin(user):  # the givers are theirs alone
            due = list(Donor.objects.filter(is_active=True, next_contact_on__lte=today).values_list("id", flat=True))
            add("followups", len(due), NORMAL)
            if len(due) == 1:
                items[-1]["donor"] = due[0]  # only one: the dashboard opens it straight away

    items.sort(key=lambda item: item["severity"] != URGENT)  # urgent first, otherwise as listed
    return {"items": items, "vakter": vakter, "scope": "all" if staff else "own"}
