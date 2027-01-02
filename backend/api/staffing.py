"""What each oppgave needs on a vakt: the fewest people it can function on
(minimum), the number wanted (mål) and how much the vakt depends on it (priority).

The numbers are set per event and oppgave in StaffingStandard: one set for every
vakt, or, where the event uses profiles, one for each of Lav, Middels and Høy. An
oppgave slot's own min_count wins over that minimum, so a one-off vakt can still
be set by hand."""

from django.db.models import Count

from . import decisions
from .models import Assignment, OppgaveSlot, Shift, ShiftSignup, Skill, StaffingStandard

# Lower is more important: the order oppgaver are filled in, and the reverse of
# the order they give people away in.
RANK = {Skill.PRIORITY_CRITICAL: 0, Skill.PRIORITY_IMPORTANT: 1, Skill.PRIORITY_REDUCIBLE: 2}


def table(event):
    """The event's numbers, keyed by (profile, skill id). One query. Without profiles
    every vakt gets the Middels numbers and the oppgave's own priority; the other
    rows are kept for if profiles are switched on again."""
    rows = StaffingStandard.objects.filter(event=event)
    if event.use_staffing_profiles:
        return {(row.profile, row.skill_id): row for row in rows}
    same = {}
    for row in rows.filter(profile=Shift.PROFILE_MEDIUM):
        row.priority = None  # in memory only, never saved
        for profile, _ in Shift.PROFILE_CHOICES:
            same[(profile, row.skill_id)] = row
    return same


def needs(slot, standards, shift=None):
    """{minimum, target, priority, rank} for an oppgave slot. Minimum and target are
    None when nothing says how many are needed."""
    shift = shift or slot.shift
    row = standards.get((shift.profile, slot.skill_id))
    minimum = slot.min_count if slot.min_count is not None else (row.minimum if row else None)
    target = None
    if minimum is not None or row is not None:
        target = row.target if row else 0
        if slot.capacity is not None:
            target = min(target, slot.capacity)
        target = max(target, minimum or 0)
    priority = (row.priority if row and row.priority else None) or slot.skill.priority
    return {"minimum": minimum, "target": target, "priority": priority, "rank": slot.skill.rank}


def status(rows):
    """How a vakt stands against its minimum. Each row is (minimum, have,
    priority). «critical» means a critical oppgave is below its minimum, «short»
    that only others are, «ok» that every minimum is covered."""
    short = critical = 0
    for minimum, have, priority in rows:
        if minimum is None:
            continue
        missing = max(minimum - have, 0)
        short += missing
        if priority == Skill.PRIORITY_CRITICAL:
            critical += missing
    return {"level": "critical" if critical else "short" if short else "ok", "short": short, "short_critical": critical}


def standing_by_shift(event):
    """Per vakt: the sum of its oppgaver's minimums, and how it stands against them
    counting those placed (see status). A vakt with no oppgaver is not in the result."""
    standards = table(event)
    slots = (
        OppgaveSlot.objects.filter(event=event, skill__is_flexible=False)
        .select_related("skill", "shift")
        .annotate(placed=Count("assignments"))
    )
    rows = {}
    for slot in slots:
        need = needs(slot, standards)
        rows.setdefault(slot.shift_id, []).append((need["minimum"], slot.placed, need["priority"]))
    return {sid: {"minimum": sum(m or 0 for m, _, _ in r), **status(r)} for sid, r in rows.items()}


def _counted(event, model):
    """The signups or placements whose people go into the numbers volunteers are shown."""
    rows = model.objects.filter(event=event)
    if model is ShiftSignup and event.vakt_counts_mode == event.COUNT_APPROVED:
        rows = decisions.approved_only(rows)
    return rows


def volunteer_counts(event):
    """{vakt id: {signed_up, needed}} for what volunteers are shown, or None when the event doesn't show it.
    Signed up is people, not ticks: each counted once on a vakt, whether they signed up or were placed there.
    Event.vakt_counts_mode says whether signups still waiting for an answer are among them.
    Needed is the sum of the oppgaver's minimums, None where nothing says how many it takes."""
    if not event.show_vakt_counts:
        return None
    people = {}
    for model in (ShiftSignup, Assignment):
        for shift_id, user_id in _counted(event, model).values_list("shift_id", "user_id"):
            people.setdefault(shift_id, set()).add(user_id)
    standards = table(event)
    needed = {}
    for slot in OppgaveSlot.objects.filter(event=event, skill__is_flexible=False).select_related("skill", "shift"):
        needed[slot.shift_id] = needed.get(slot.shift_id, 0) + (needs(slot, standards)["minimum"] or 0)
    return {
        shift_id: {"signed_up": len(people.get(shift_id, ())), "needed": needed.get(shift_id) or None}
        for shift_id in Shift.objects.filter(event=event).values_list("pk", flat=True)
    }


def oppgave_counts(event):
    """{oppgave slot id: people signed up for it or placed on it}, counted as the vakt numbers are, or None when
    the event doesn't show numbers per oppgave."""
    if not event.show_oppgave_counts:
        return None
    people = {}
    for model in (ShiftSignup, Assignment):
        for slot_id, user_id in _counted(event, model).values_list("oppgave_slot_id", "user_id"):
            people.setdefault(slot_id, set()).add(user_id)
    return {
        slot_id: len(people.get(slot_id, ()))
        for slot_id in OppgaveSlot.objects.filter(event=event).values_list("pk", flat=True)
    }


# What a vakt without oppgaver stands at.
NO_NEEDS = {"minimum": 0, **status([])}
