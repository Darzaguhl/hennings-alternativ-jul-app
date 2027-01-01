"""«Pause», «Bytte oppgave» and «Bytte plass i oppgaven» while a vakt is running.

A volunteer who is there asks; the leader of the oppgave they are on (or anyone who runs the door) answers.
A leader may also put one of their people on pause without being asked.

Changing spot is within one oppgave. The spots are the posts saved on the house map for it (typed words when there
are none), and the system doesn't record who stands where, so the volunteer says who they are changing with. That
person has to agree first, then the leader. A «yes» moves nothing here: they change places on the floor. Someone on pause does not count as
«på plass», so the figures on Live stay true. Only the person and those who may answer them see a request."""

import datetime

from django.db import transaction
from django.utils import timezone

from . import push
from .help import present
from .models import Assignment, EventCheckIn, FloorRequest, MapItem, OppgaveSlot, Shift
from .names import short_names_for_event
from .placement import _name

PAUSE = datetime.timedelta(minutes=15)
# Asking, taking it back and asking again within this long doesn't alert the leaders a second time.
QUIET = datetime.timedelta(minutes=5)
NOTE_LENGTH = 120


class FloorError(Exception):
    def __init__(self, detail, status=400):
        super().__init__(detail)
        self.detail, self.status = detail, status


def running(shift, now=None):
    from .live import window

    start, end = window(shift)
    return start <= (now or timezone.now()) <= end


def open_requests(shift):
    return FloorRequest.objects.filter(shift=shift, ended_at__isnull=True)


def _placement(shift, user_id):
    return (
        Assignment.objects.filter(shift=shift, user_id=user_id)
        .select_related("oppgave_slot__skill", "shift__event", "user")
        .first()
    )


def _there(shift, user_id):
    """The placement of someone who is at the vakt now, or a reason why they can't ask or be paused."""
    if not running(shift):
        raise FloorError("Vakten pågår ikke nå.")
    placement = _placement(shift, user_id)
    if placement is None:
        raise FloorError("Har ingen oppgave på denne vakten.")
    # Checked in is enough to ask, also where the event has people say they are at the station.
    if not EventCheckIn.objects.filter(shift=shift, user_id=user_id).exists() and not present(shift, placement):
        raise FloorError("Har ikke sjekket inn på vakten.")
    return placement


def may_answer(event, by, slot):
    return event.is_checkin_staff(by) or slot.is_led_by(by)


def _full(slot):
    return slot.capacity is not None and slot.assignments.count() >= slot.capacity


def targets(shift, current_slot_id):
    """The other oppgaver on the vakt with room."""
    slots = shift.oppgave_slots.select_related("skill").order_by("skill__name")
    return [s for s in slots if s.pk != current_slot_id and not s.skill.is_flexible and not _full(s)]


def _leaders(slot):
    return [u for u in slot.leaders.all()]


def spots(event, skill_name):
    """The posts saved on the house map for an oppgave."""
    rows = MapItem.objects.filter(event=event, kind="places").values_list("data", flat=True)
    names = {d.get("name", "").strip() for d in rows if d.get("kind") != "lager" and d.get("oppgave") == skill_name}
    return sorted(names - {""}, key=str.lower)


def _paused(shift):
    return set(
        open_requests(shift)
        .filter(kind=FloorRequest.KIND_PAUSE, status=FloorRequest.STATUS_APPROVED)
        .values_list("user_id", flat=True)
    )


def teammates(shift, placement):
    """The others on the same oppgave who are there and not on pause: who one could change spot with."""
    rows = (
        Assignment.objects.filter(shift=shift, oppgave_slot=placement.oppgave_slot_id)
        .exclude(user_id=placement.user_id)
        .select_related("user", "shift__event")
    )
    arrived = set(EventCheckIn.objects.filter(shift=shift).values_list("user_id", flat=True))
    away = _paused(shift)
    return [a.user for a in rows if a.user_id not in away and (a.user_id in arrived or present(shift, a))]


def _push_leaders(request, slot, wants, quiet=False):
    push.notify(
        [] if quiet else [u for u in _leaders(slot) if u.pk != request.user_id],
        "Forespørsel fra laget ditt",
        f"Noen i {slot.skill.name} {wants}.",
        {"type": "floor_request", "shift": request.shift_id},
    )


def ask(event, user, shift, kind, *, to_slot_id=None, note="", mate_id=None):
    with transaction.atomic():
        Shift.objects.select_for_update(no_key=True).get(pk=shift.pk)
        placement = _there(shift, user.pk)
        target = mate = None
        note = note.strip()[:NOTE_LENGTH]
        if kind == FloorRequest.KIND_ROTATE:
            on_map = spots(event, placement.oppgave_slot.skill.name)
            if on_map and note not in on_map:
                raise FloorError("Velg en plass fra kartet.")
            if mate_id is not None:
                mate = next((u for u in teammates(shift, placement) if u.pk == mate_id), None)
                if mate is None:
                    raise FloorError("Den du vil bytte med er ikke på plass på oppgaven nå.")
                if open_requests(shift).filter(mate=mate, status=FloorRequest.STATUS_MATE).exists():
                    raise FloorError("Den du vil bytte med har allerede en forespørsel å svare på.")
        if kind == FloorRequest.KIND_SWAP:
            target = next((s for s in targets(shift, placement.oppgave_slot_id) if s.pk == to_slot_id), None)
            if target is None:
                raise FloorError("Velg en annen oppgave med ledig plass.")
        elif kind not in (FloorRequest.KIND_PAUSE, FloorRequest.KIND_ROTATE):
            raise FloorError("Velg pause eller bytte.")
        current = open_requests(shift).filter(user=user).first()
        if current is not None:
            # An answer that hasn't been closed doesn't stand in the way of asking something else.
            if not _answered(current):
                raise FloorError("Du har allerede en forespørsel.")
            current.ended_at = timezone.now()
            current.save(update_fields=["ended_at"])
        asked_lately = FloorRequest.objects.filter(
            shift=shift, user=user, by_leader=False, created_at__gte=timezone.now() - QUIET
        ).exists()
        request = FloorRequest.objects.create(
            event=event, shift=shift, user=user, kind=kind, to_slot=target,
            note="" if kind == FloorRequest.KIND_PAUSE else note,
            mate=mate, status=FloorRequest.STATUS_MATE if mate else FloorRequest.STATUS_WAITING,
        )
        if mate:
            # The leader hears of it once the other one has agreed.
            push.notify(
                [] if asked_lately else [mate], "Bytte av plass", "Noen på laget ditt vil bytte plass med deg.",
                {"type": "floor_answer", "shift": shift.pk},
            )
        else:
            wants = {
                FloorRequest.KIND_PAUSE: "ber om pause",
                FloorRequest.KIND_SWAP: "vil bytte oppgave",
                FloorRequest.KIND_ROTATE: "vil bytte plass i oppgaven",
            }[kind]
            _push_leaders(request, placement.oppgave_slot, wants, quiet=asked_lately)
        return request


def mate_answer(request, by, yes):
    """The person on the wanted spot says yes or no."""
    if request.mate_id != by.pk:
        raise FloorError("Du kan ikke svare på denne.", 403)
    with transaction.atomic():
        request = _locked(request)
        if request.status != FloorRequest.STATUS_MATE:
            raise FloorError("Forespørselen er allerede besvart.")
        placement = _placement(request.shift, request.user_id)
        theirs = _placement(request.shift, by.pk)
        if placement is None or theirs is None or theirs.oppgave_slot_id != placement.oppgave_slot_id:
            raise FloorError("Dere er ikke lenger på samme oppgave.")
        request.mate_ok = yes
        if yes:
            request.status = FloorRequest.STATUS_WAITING
            _push_leaders(request, placement.oppgave_slot, "vil bytte plass i oppgaven")
        else:
            request.status = FloorRequest.STATUS_DENIED
            _tell(request, "Bytte av plass", "Den du spurte vil helst bli der. Du blir der du står.")
        request.save()
        return request


def seen(request, by):
    """The other one has read that the change was approved."""
    if request.mate_id != by.pk:
        raise FloorError("Du kan ikke svare på denne.", 403)
    if request.status != FloorRequest.STATUS_APPROVED:
        raise FloorError("Det er ikke noe å lukke.")
    request.mate_read_at = timezone.now()
    request.save(update_fields=["mate_read_at"])
    return request


def _answered(request):
    """Nothing more will happen to it; it is only waiting to be read."""
    return request.status == FloorRequest.STATUS_DENIED or (
        request.kind == FloorRequest.KIND_ROTATE and request.status == FloorRequest.STATUS_APPROVED
    )


def set_pause(event, by, shift, user_id):
    """A leader puts one of their people on pause."""
    with transaction.atomic():
        Shift.objects.select_for_update(no_key=True).get(pk=shift.pk)
        placement = _placement(shift, user_id)
        if placement is None or not may_answer(event, by, placement.oppgave_slot):
            raise FloorError("Du kan bare sette pause for folk på oppgaver du leder.", 403)
        _there(shift, user_id)
        now = timezone.now()
        current = open_requests(shift).filter(user_id=user_id).first()
        if current is not None and current.kind == FloorRequest.KIND_PAUSE and current.status != FloorRequest.STATUS_DENIED:
            request = current
            if request.status == FloorRequest.STATUS_APPROVED:
                return request
        else:
            if current is not None:
                if not _answered(current):
                    current.status = FloorRequest.STATUS_CANCELLED
                current.ended_at = now
                current.save(update_fields=["status", "ended_at"])
            request = FloorRequest(event=event, shift=shift, user_id=user_id, kind=FloorRequest.KIND_PAUSE, by_leader=True)
        request.status, request.answered_by, request.answered_at = FloorRequest.STATUS_APPROVED, by, now
        request.save()
        push.notify([placement.user], "Pause", "Du er satt på pause.", {"type": "floor_answer", "shift": shift.pk})
        return request


def _tell(request, title, body):
    push.notify([request.user], title, body, {"type": "floor_answer", "shift": request.shift_id})


def _locked(request):
    Shift.objects.select_for_update(no_key=True).get(pk=request.shift_id)
    fresh = FloorRequest.objects.select_related("user", "to_slot__skill", "shift__event", "event").get(pk=request.pk)
    if fresh.ended_at is not None:
        raise FloorError("Forespørselen er allerede avsluttet.")
    return fresh


def answer(request, by, what):
    """«approve», «later» (pause or spot) or «deny» (oppgave or spot), by a leader of the oppgave or by staff."""
    with transaction.atomic():
        request = _locked(request)
        placement = _placement(request.shift, request.user_id)
        if placement is None:
            raise FloorError("Personen er ikke lenger satt opp på vakten.")
        if not may_answer(request.event, by, placement.oppgave_slot):
            raise FloorError("Bare lederen for oppgaven kan svare.", 403)
        if request.status == FloorRequest.STATUS_MATE and what != "deny":
            raise FloorError("Den de vil bytte med har ikke svart ennå.")
        if request.status not in (FloorRequest.STATUS_MATE, FloorRequest.STATUS_WAITING, FloorRequest.STATUS_LATER):
            raise FloorError("Forespørselen er allerede besvart.")
        swap = request.kind == FloorRequest.KIND_SWAP
        rotate = request.kind == FloorRequest.KIND_ROTATE
        now = timezone.now()
        request.answered_by, request.answered_at = by, now
        if rotate and what == "approve" and request.mate_id:
            theirs = _placement(request.shift, request.mate_id)
            if theirs is None or theirs.oppgave_slot_id != placement.oppgave_slot_id:
                raise FloorError("De er ikke lenger på samme oppgave.")
        if rotate and what in ("approve", "later", "deny"):
            request.status, message = {
                "approve": (FloorRequest.STATUS_APPROVED, "Ja, du kan bytte plass. Avklar med lederen hvor du skal stå."),
                "later": (FloorRequest.STATUS_LATER, "Vent litt med å bytte plass. Du får beskjed."),
                "deny": (FloorRequest.STATUS_DENIED, "Bli der du står inntil videre."),
            }[what]
            _tell(request, "Bytte av plass", message)
            if request.mate_ok and what != "later":
                push.notify(
                    [request.mate], "Bytte av plass",
                    "Lederen sa ja. Dere kan bytte plass." if what == "approve" else "Lederen sa nei. Du blir der du står.",
                    {"type": "floor_answer", "shift": request.shift_id},
                )
        elif what == "later" and not swap:
            request.status = FloorRequest.STATUS_LATER
            _tell(request, "Pause", "Vent litt med pausen. Du får beskjed.")
        elif what == "deny" and swap:
            request.status = FloorRequest.STATUS_DENIED
            _tell(request, "Bytte av oppgave", f"Du blir på {placement.oppgave_slot.skill.name} inntil videre.")
        elif what == "approve" and swap:
            target = request.to_slot
            if placement.oppgave_slot_id != target.pk:
                if _full(target):
                    raise FloorError(f"{target.skill.name} er full.")
                placement.oppgave_slot = target
                placement.confirmed_by = by
                # They have to be at the new station before they count there.
                placement.on_station_at = None
                placement.save()
            request.status, request.ended_at = FloorRequest.STATUS_APPROVED, now
            leaders = [n for n in (_name(u) for u in _leaders(target)) if n]
            _tell(request, "Du har fått ny oppgave", f"Du er flyttet til {target.skill.name}."
                  + (f" Leder: {', '.join(leaders)}." if leaders else ""))
        elif what == "approve":
            request.status = FloorRequest.STATUS_APPROVED
            _tell(request, "Pause", "Pausen er godkjent.")
        else:
            raise FloorError("Det svaret passer ikke her.")
        request.save()
        return request


def end(request, by):
    """The volunteer takes the request back, comes back from the pause or has read the answer; a leader
    says they are back from the pause."""
    with transaction.atomic():
        request = _locked(request)
        if by.pk != request.user_id:
            placement = _placement(request.shift, request.user_id)
            on_pause = request.kind == FloorRequest.KIND_PAUSE and request.status == FloorRequest.STATUS_APPROVED
            if not (on_pause and placement and may_answer(request.event, by, placement.oppgave_slot)):
                raise FloorError("Du kan ikke avslutte denne.", 403)
        if request.status in (FloorRequest.STATUS_MATE, FloorRequest.STATUS_WAITING, FloorRequest.STATUS_LATER):
            request.status = FloorRequest.STATUS_CANCELLED
        request.ended_at = timezone.now()
        request.save(update_fields=["status", "ended_at"])
        return request


def mine(event, user):
    """For «I dag»: each running vakt they are at with an oppgave, and where their request stands."""
    placements = (
        Assignment.objects.filter(event=event, user=user)
        .select_related("shift__event", "oppgave_slot__skill")
        .prefetch_related("oppgave_slot__leaders")
        .order_by("shift__date", "shift__start_time")
    )
    names = short_names_for_event(event)

    def named(pk):
        return names.get(pk) or "Uten navn"

    vakter = []
    for placement in placements:
        shift = placement.shift
        if not running(shift) or not (
            EventCheckIn.objects.filter(shift=shift, user=user).exists() or present(shift, placement)
        ):
            continue
        latest = FloorRequest.objects.filter(shift=shift, user=user).select_related("to_slot__skill").order_by("-pk").first()
        current = latest if latest and latest.ended_at is None else None
        # Someone on the same oppgave asking to change spot with the viewer, until it is over and read.
        same_oppgave = set(
            Assignment.objects.filter(shift=shift, oppgave_slot=placement.oppgave_slot_id).values_list("user_id", flat=True)
        )
        with_me = next(
            (
                r
                for r in FloorRequest.objects.filter(shift=shift, mate=user, mate_read_at__isnull=True).order_by("-pk")
                if r.user_id in same_oppgave
                and (
                    r.status == FloorRequest.STATUS_APPROVED
                    or (r.ended_at is None and r.status in (
                        FloorRequest.STATUS_MATE, FloorRequest.STATUS_WAITING, FloorRequest.STATUS_LATER
                    ))
                )
            ),
            None,
        )
        vakter.append({
            "shift": shift.pk,
            "slot": placement.oppgave_slot_id,
            "skill_name": placement.oppgave_slot.skill.name,
            "leaders": sorted(_name(u) for u in placement.oppgave_slot.leaders.all() if u.pk != user.pk and _name(u)),
            # Just moved, at their own asking.
            "moved": bool(
                latest
                and latest.kind == FloorRequest.KIND_SWAP
                and latest.status == FloorRequest.STATUS_APPROVED
                and latest.to_slot_id == placement.oppgave_slot_id
            ),
            "targets": [{"slot": s.pk, "name": s.skill.name} for s in targets(shift, placement.oppgave_slot_id)],
            "spots": spots(event, placement.oppgave_slot.skill.name),
            "teammates": sorted(
                ({"id": u.pk, "name": named(u.pk)} for u in teammates(shift, placement)), key=lambda m: m["name"].lower()
            ),
            "with_me": None if with_me is None else {
                "id": with_me.pk,
                "status": with_me.status,
                "name": named(with_me.user_id),
                "spot": with_me.note,
            },
            "request": None if current is None else {
                "id": current.pk,
                "kind": current.kind,
                "status": current.status,
                "by_leader": current.by_leader,
                "note": current.note,
                "mate_name": named(current.mate_id) if current.mate_id else "",
                # «Nei» came from the one they wanted to change with, not the leader.
                "mate_said_no": current.mate_ok is False,
                "to_name": current.to_slot.skill.name if current.to_slot else "",
                "back_by": current.answered_at + PAUSE
                if current.kind == FloorRequest.KIND_PAUSE and current.status == FloorRequest.STATUS_APPROVED else None,
            },
        })
    return {"vakter": vakter}
