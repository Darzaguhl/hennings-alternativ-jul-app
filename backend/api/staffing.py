"""What each oppgave needs on a vakt: the fewest people it can function on
(minimum), the number wanted (mål) and how much the vakt depends on it (priority).

The numbers come from the vakt's profile (Lav, Middels, Høy), set per event and
oppgave in StaffingStandard. An oppgave slot's own min_count wins over the
profile's minimum, so a one-off vakt can still be set by hand."""

from .models import Skill, StaffingStandard

# Lower is more important: the order oppgaver are filled in, and the reverse of
# the order they give people away in.
RANK = {Skill.PRIORITY_CRITICAL: 0, Skill.PRIORITY_IMPORTANT: 1, Skill.PRIORITY_REDUCIBLE: 2}


def table(event):
    """The event's profile numbers, keyed by (profile, skill id). One query."""
    return {(row.profile, row.skill_id): row for row in StaffingStandard.objects.filter(event=event)}


def needs(slot, standards, shift=None):
    """{minimum, target, priority} for an oppgave slot. Minimum and target are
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
    return {"minimum": minimum, "target": target, "priority": priority}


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
