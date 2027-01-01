"""The vakt that is running now: who is at which station.

Three levels of "there": expected (signed up or placed), arrived (checked in at
the door) and på plass (said, or a leader said, that they are at their station).
"på plass" depends on the event. By default it is implicit: checked in and
placed is enough. When the event asks for a check-in at the station it is
explicit, and on the honor system: nobody verifies it."""

import datetime
from collections import defaultdict

from django.utils import timezone

from . import photos
from .decisions import approved_only
from .inarow import around
from .help import suggestions
from .models import Assignment, EventCheckIn, FloorRequest, HelpRequest, ShiftSignup, User
from .placement import _name
from .staffing import needs, status, table


def window(shift):
    """When the vakt starts and ends. One that ends before it starts runs past midnight."""
    zone = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.datetime.combine(shift.date, shift.start_time), zone)
    end_day = shift.date if shift.end_time > shift.start_time else shift.date + datetime.timedelta(days=1)
    return start, timezone.make_aware(datetime.datetime.combine(end_day, shift.end_time), zone)


def current_shift(shifts, now=None):
    """The vakt running now (the latest to start, if two overlap), else the next
    one to start, else None."""
    now = now or timezone.now()
    running = [s for s in shifts if window(s)[0] <= now <= window(s)[1]]
    if running:
        return max(running, key=lambda s: window(s)[0])
    coming = [s for s in shifts if window(s)[0] > now]
    return min(coming, key=lambda s: window(s)[0]) if coming else None


def running_now(shifts, now=None):
    """Every vakt going on now, earliest first (two may overlap); else the next one to start."""
    now = now or timezone.now()
    running = [s for s in shifts if window(s)[0] <= now <= window(s)[1]]
    if running:
        return sorted(running, key=lambda s: window(s)[0])
    coming = current_shift(shifts, now)
    return [coming] if coming else []


def live(shift, viewer, *, runs_the_door, request=None):
    """Every oppgave of the vakt as a station. Those who run the event or the door
    see the people at all of them; an oppgave leader without such a role sees the
    people at their own, and only numbers for the rest. Seeing is not acting: see
    Event.can_run."""
    slots = [s for s in shift.oppgave_slots.select_related("skill").prefetch_related("leaders") if not s.skill.is_flexible]
    led = {s.pk for s in slots if any(u.pk == viewer.pk for u in s.leaders.all())}

    acts = shift.event.can_run(viewer)

    explicit = shift.event.station_checkin
    arrived_ids = set(EventCheckIn.objects.filter(shift=shift).values_list("user_id", flat=True))

    open_floor = list(FloorRequest.objects.filter(shift=shift, ended_at__isnull=True).select_related("mate"))
    pauses = {
        r.user_id: r.pk
        for r in open_floor
        if r.kind == FloorRequest.KIND_PAUSE and r.status == FloorRequest.STATUS_APPROVED
    }

    def at_station(assignment):
        # Nobody on pause is there. Else implicit: arriving is enough. Explicit: they, or a leader, said so.
        if assignment.user_id in pauses:
            return False
        return assignment.user_id in arrived_ids if not explicit else assignment.on_station_at is not None
    by_slot = defaultdict(list)
    placed = set()
    for assignment in Assignment.objects.filter(shift=shift).select_related("user"):
        by_slot[assignment.oppgave_slot_id].append(assignment)
        placed.add(assignment.user_id)
    expected = set(approved_only(ShiftSignup.objects.filter(shift=shift)).values_list("user_id", flat=True)) | placed

    def label(user):
        return _name(user) or (user.email if runs_the_door else "Uten navn")

    def picture(user):
        # Beside every name this view shows, so people can be recognised on the night.
        # Only for a signed-in request: the wall screen asks without one and gets none.
        return photos.url(user, request) if request is not None else None

    strain = around(shift, list(placed))
    standards = table(shift.event)
    stations = []
    for slot in sorted(slots, key=lambda s: s.skill.name.lower()):
        rows = by_slot.get(slot.pk, [])
        need = needs(slot, standards, shift)
        on_station = sum(1 for a in rows if at_station(a))
        station = {
            "id": slot.pk,
            "name": slot.skill.name,
            "color": slot.skill.color,
            "min": need["minimum"],
            "target": need["target"],
            "priority": need["priority"],
            "rank": need["rank"],
            # How many it is short of its minimum, counting those who are there now.
            "short": 0 if need["minimum"] is None else max(need["minimum"] - on_station, 0),
            "max": slot.capacity,
            "leaders": [_name(u) for u in slot.leaders.all() if _name(u)],
            "mine": slot.pk in led,
            "asking": False,
            "planned": len(rows),
            "arrived": sum(1 for a in rows if a.user_id in arrived_ids),
            "on_station": on_station,
            "resting": sum(1 for a in rows if a.user_id in pauses),
        }
        if runs_the_door or slot.pk in led:
            station["people"] = sorted(
                (
                    {
                        "id": a.user_id,
                        "name": label(a.user),
                        "photo": picture(a.user),
                        "arrived": a.user_id in arrived_ids,
                        "on_station": at_station(a),
                        "pause_id": pauses.get(a.user_id),
                        **strain[a.user_id],
                    }
                    for a in rows
                ),
                key=lambda p: (p["name"].lower(), p["id"]),
            )
        stations.append(station)

    waiting = User.objects.filter(pk__in=arrived_ids - placed)

    # «Pause» and «Bytte oppgave» waiting for an answer, for those who may give it.
    current = {a.user_id: a for rows in by_slot.values() for a in rows}
    requests = [
        {
            "id": r.pk,
            "kind": r.kind,
            "status": r.status,
            "name": label(current[r.user_id].user),
            "photo": picture(current[r.user_id].user),
            "slot": current[r.user_id].oppgave_slot_id,
            "to_slot": r.to_slot_id,
            "note": r.note,
            # Who they want to change spot with; that one answers before the leader can say yes.
            "mate": label(r.mate) if r.mate_id else "",
            # Whether they are in their oppgave's «på plass» now, so the answer's effect can be shown.
            "counted": at_station(current[r.user_id]),
            "can_answer": acts or current[r.user_id].oppgave_slot_id in led,
        }
        for r in open_floor
        if r.status in (FloorRequest.STATUS_MATE, FloorRequest.STATUS_WAITING, FloorRequest.STATUS_LATER)
        and r.user_id in current
        and (runs_the_door or current[r.user_id].oppgave_slot_id in led)
    ]

    # «Hent hjelp»: what the leaders have asked for, and who could be spared.
    asks = []
    by_id = {s["id"]: s for s in stations}
    for ask in HelpRequest.objects.filter(shift=shift, closed_at__isnull=True).select_related("requested_by"):
        station = by_id.get(ask.oppgave_slot_id)
        if station is None:
            continue
        sent = ask.moves.count()
        asks.append(
            {
                "id": ask.pk,
                "station": ask.oppgave_slot_id,
                "name": station["name"],
                "color": station["color"],
                "priority": station["priority"],
                "needed": ask.needed,
                "sent": sent,
                "left": max(ask.needed - sent, 0),
                "note": ask.note,
                "by": _name(ask.requested_by) if ask.requested_by else "",
                "created_at": ask.created_at,
                "mine": station["mine"],
                "suggestions": suggestions(ask, stations, len(arrived_ids - placed)),
            }
        )
        station["asking"] = True
    return {
        "shift": {
            "id": shift.pk,
            "title": shift.title,
            "date": shift.date,
            "start_time": shift.start_time,
            "end_time": shift.end_time,
            "profile": shift.profile,
        },
        "standing": status((s["min"], s["on_station"], s["priority"]) for s in stations),
        "explicit": explicit,
        "max_in_a_row": shift.event.max_consecutive_shifts,
        "expected": len(expected | arrived_ids),
        "arrived": len(arrived_ids),
        "on_station": sum(s["on_station"] for s in stations),
        "help": asks,
        "requests": requests,
        # Whether the viewer may act on every oppgave; otherwise only on their own («mine»).
        "staff": acts,
        "sees_all": runs_the_door,
        "unplaced_arrived": sorted(
            ({"id": u.pk, "name": label(u), "photo": picture(u)} for u in waiting), key=lambda p: p["name"].lower()
        ),
        "stations": stations,
    }
