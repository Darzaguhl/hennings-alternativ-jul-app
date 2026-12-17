"""Short names for name tags and printed lists: the first name in full and only as much of the last name as it takes
to tell apart everyone with that first name.

Worked out once for everyone in the event, not for one list at a time, so a person has the same name on the tag, on
every list and on screen. Everyone who shares a first name and a clash gets the same number of letters:
«Johan And» and «Johan Ans», never «Johan An» beside «Johan Ans». A last name that is the start of another
(«Berg», «Bergersen») stays whole and the longer one gets one more letter than it («Berge»). Two people with
exactly the same name are numbered («Kari Hansen (1)», «Kari Hansen (2)»), since nothing else tells them apart.
Someone with a name nobody else shares still shows the first letter of the last name («Kari H»), so it does not read
as a nickname."""

from collections import defaultdict

from django.contrib.auth import get_user_model

from .models import Assignment, EventCheckIn, ShiftSignup


def short_names(people):
    """{id: short name} for these (id, first name, last name) triples."""
    groups = defaultdict(list)
    for pk, first, last in people:
        first, last = (first or "").strip(), (last or "").strip()
        groups[first.casefold()].append((pk, first, last))

    names = {}
    for members in groups.values():
        lasts = sorted({last.casefold() for _, _, last in members})
        length = 1
        while len({last[:length] for last in lasts}) < len(lasts):
            length += 1
        seen = defaultdict(list)
        for pk, first, last in sorted(members):
            seen[last.casefold()].append(pk)
        for pk, first, last in members:
            text = f"{first} {last[:length]}".strip()
            twins = seen[last.casefold()]
            if len(twins) > 1:
                text += f" ({twins.index(pk) + 1})"
            names[pk] = text or None
    return names


def event_people(event):
    """Everyone who has signed up for, been placed on or checked in to a vakt of this event."""
    ids = set(ShiftSignup.objects.filter(event=event).values_list("user_id", flat=True))
    ids |= set(Assignment.objects.filter(event=event).values_list("user_id", flat=True))
    ids |= set(EventCheckIn.objects.filter(event=event).values_list("user_id", flat=True))
    return ids


def short_names_for_event(event, extra_ids=()):
    """{user id: short name} for everyone in the event (and any extra ids)."""
    ids = event_people(event) | set(extra_ids)
    rows = get_user_model().objects.filter(pk__in=ids).values_list("pk", "first_name", "last_name")
    return short_names(rows)
