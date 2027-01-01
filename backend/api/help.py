"""«Hent hjelp»: a leader asks for more people on their oppgave while the vakt is
running, and the system points at who can be spared.

Who can help, best first:
1. people who have arrived and have no oppgave yet (waiting);
2. oppgaver with more people there than their minimum, the least important first;
3. oppgaver less important than the one asking, even if it takes them below
   their minimum (flagged: it costs them).
A critical oppgave is never asked to give up people it needs, for a less critical one."""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import push
from .models import Assignment, EventCheckIn, FloorRequest, HelpMove, HelpRequest
from .placement import _name
from .staffing import RANK


class HelpError(Exception):
    def __init__(self, detail, status=400):
        super().__init__(detail)
        self.detail, self.status = detail, status


def suggestions(request, stations, waiting):
    """Who could help `request`, from the station figures of the live view.
    `stations` are the live view's stations (dicts), `waiting` the number of
    people who have arrived with no oppgave."""
    asking = next((s for s in stations if s["id"] == request.oppgave_slot_id), None)
    rank = RANK[asking["priority"]] if asking else RANK["important"]
    spare, dipping = [], []
    for s in stations:
        if s["id"] == request.oppgave_slot_id or s["on_station"] == 0:
            continue
        extra = s["on_station"] - (s["min"] or 0)
        entry = {
            "id": s["id"], "name": s["name"], "color": s["color"], "priority": s["priority"],
            "rank": s["rank"], "present": s["on_station"],
        }
        if extra > 0:
            spare.append({**entry, "spare": extra, "below_minimum": False})
        elif RANK[s["priority"]] > rank:
            dipping.append({**entry, "spare": 0, "below_minimum": True})
    # The least important first (a higher rank number is less important), then the one with most to spare.
    spare.sort(key=lambda e: (-RANK[e["priority"]], -e["rank"], -e["spare"], e["name"].lower()))
    dipping.sort(key=lambda e: (-RANK[e["priority"]], -e["rank"], e["name"].lower()))
    return {"waiting": waiting, "stations": spare + dipping}


def present(shift, assignment):
    """Whether someone with this placement is there now: at the station when the
    event asks for that, else checked in at the door."""
    if shift.event.station_checkin:
        return assignment.on_station_at is not None
    return EventCheckIn.objects.filter(shift=shift, user_id=assignment.user_id).exists()


def send(help_request, user_id, by, *, runs_the_door):
    """Send one person across to the oppgave that asked. A leader may send their
    own people; staff may send anyone who is there, including those waiting."""
    with transaction.atomic():
        # Lock the request, so two answers can't both send the last person.
        locked = HelpRequest.objects.select_for_update().select_related("oppgave_slot__skill", "shift__event").get(
            pk=help_request.pk
        )
        if not locked.is_open:
            raise HelpError("Forespørselen er allerede lukket.")
        shift, target = locked.shift, locked.oppgave_slot
        current = Assignment.objects.filter(shift=shift, user_id=user_id).select_related("oppgave_slot").first()
        if current is not None:
            if current.oppgave_slot_id == target.pk:
                raise HelpError("Er allerede på denne oppgaven.")
            if not runs_the_door and not current.oppgave_slot.is_led_by(by):
                raise HelpError("Du kan bare sende folk fra oppgaver du leder.", 403)
            if not present(shift, current):
                raise HelpError("Personen er ikke på plass ennå.")
            if FloorRequest.objects.filter(
                shift=shift, user_id=user_id, kind=FloorRequest.KIND_PAUSE,
                status=FloorRequest.STATUS_APPROVED, ended_at__isnull=True,
            ).exists():
                raise HelpError("Personen har pause.")
        else:
            if not runs_the_door:
                raise HelpError("Bare administrator eller innsjekk kan sende dem som venter.", 403)
            if not EventCheckIn.objects.filter(shift=shift, user_id=user_id).exists():
                raise HelpError("Personen har ikke møtt på denne vakten.")
        if target.capacity is not None and target.assignments.count() >= target.capacity:
            raise HelpError(f"{target.skill.name} er full.")

        origin = current.oppgave_slot if current else None
        assignment = current or Assignment(user_id=user_id)
        assignment.oppgave_slot = target
        assignment.confirmed_by = by
        # They have to be at the new station before they count there.
        assignment.on_station_at = None
        assignment.save()
        HelpMove.objects.create(request=locked, user_id=user_id, from_slot=origin, sent_by=by)
        # Whatever they had asked to move to, they have a new oppgave now.
        FloorRequest.objects.filter(
            Q(user_id=user_id) | Q(mate_id=user_id),
            shift=shift, kind__in=(FloorRequest.KIND_SWAP, FloorRequest.KIND_ROTATE), ended_at__isnull=True,
        ).update(status=FloorRequest.STATUS_CANCELLED, ended_at=timezone.now())
        if locked.moves.count() >= locked.needed:
            locked.closed_at = timezone.now()
            locked.save(update_fields=["closed_at"])
        leaders = [n for n in (_name(u) for u in target.leaders.all()) if n]
        push.notify(
            [assignment.user],
            "Du har fått ny oppgave",
            f"Du er flyttet til {target.skill.name} på {shift.title}."
            + (f" Leder: {', '.join(leaders)}." if leaders else ""),
            {"type": "help_move", "shift": shift.pk, "slot": target.pk},
        )
        return locked
