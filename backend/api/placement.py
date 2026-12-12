"""Planning who does what on a vakt, before the event.

A placement is an Assignment. It can now exist before anyone has arrived, so
"placed" no longer means "was there": attendance is the check-in.
"""

from django.db.models import Exists, OuterRef, Q

from .models import Assignment, EventCheckIn, OppgaveSlot, ShiftSignup


def attended(assignments):
    """Placements that count as having taken part: past years' (they were all
    made at check-in) and this year's where the person checked in."""
    checked_in = EventCheckIn.objects.filter(user=OuterRef("user"), shift=OuterRef("shift"))
    return assignments.filter(Q(event__is_active=False) | Q(Exists(checked_in)))


def _name(user):
    return f"{user.first_name} {user.last_name}".strip()


def board(shift, viewer, *, runs_the_door):
    """Everything the planning board shows for one vakt. No contact details.

    Admins and check-in staff see everyone. An oppgave leader sees who is
    still unplaced and their own team; other oppgaver show as numbers."""

    slots = list(shift.oppgave_slots.select_related("skill").prefetch_related("leaders"))
    specific = [s for s in slots if not s.skill.is_flexible]
    led = {s.pk for s in specific if any(u.pk == viewer.pk for u in s.leaders.all())}

    people = {}

    def person(user):
        return people.setdefault(
            user.pk,
            {
                "user": user,
                "wishes": [],
                "flexible": False,
                "experience_notes": user.experience_notes or "",
                "has_experience": None,
                "checked_in": False,
                "slot": None,
            },
        )

    for signup in ShiftSignup.objects.filter(shift=shift).select_related("user", "oppgave_slot__skill"):
        row = person(signup.user)
        skill = signup.oppgave_slot.skill
        if skill.is_flexible:
            row["flexible"] = True
        else:
            row["wishes"].append(skill.name)
        if signup.has_relevant_experience is not None:
            row["has_experience"] = bool(row["has_experience"]) or signup.has_relevant_experience
        row["experience_notes"] = signup.experience_notes or row["experience_notes"]
    for checkin in EventCheckIn.objects.filter(shift=shift).select_related("user"):
        person(checkin.user)["checked_in"] = True
    placed = {s.pk: 0 for s in specific}
    for assignment in Assignment.objects.filter(shift=shift).select_related("user"):
        person(assignment.user)["slot"] = assignment.oppgave_slot_id
        placed[assignment.oppgave_slot_id] = placed.get(assignment.oppgave_slot_id, 0) + 1

    # What they've done in earlier years.
    ids = list(people)
    years, last = {}, {}
    history = EventCheckIn.objects.filter(user_id__in=ids).exclude(event=shift.event)
    for user_id, event_id in history.values_list("user_id", "event_id"):
        years.setdefault(user_id, set()).add(event_id)
    earlier = attended(Assignment.objects.filter(user_id__in=ids).exclude(event=shift.event))
    for user_id, skill_name in earlier.order_by("date").values_list("user_id", "oppgave_slot__skill__name"):
        last[user_id] = skill_name

    visible = []
    for user_id, row in people.items():
        if not runs_the_door and row["slot"] is not None and row["slot"] not in led:
            continue
        user = row.pop("user")
        visible.append(
            {
                "id": user_id,
                # Leaders aren't given an email address to fall back on.
                "name": _name(user) or (user.email if runs_the_door else "Uten navn"),
                **row,
                "wishes": sorted(row["wishes"]),
                "years": len(years.get(user_id, ())),
                "last": last.get(user_id),
            }
        )
    visible.sort(key=lambda p: (p["name"].lower(), p["id"]))

    return {
        "shift": {
            "id": shift.pk,
            "title": shift.title,
            "date": shift.date,
            "start_time": shift.start_time,
            "end_time": shift.end_time,
        },
        "slots": [
            {
                "id": s.pk,
                "name": s.skill.name,
                "min": s.min_count,
                "max": s.capacity,
                "placed": placed.get(s.pk, 0),
                "leaders": [_name(u) for u in s.leaders.all() if _name(u)],
                "mine": s.pk in led,
            }
            for s in sorted(specific, key=lambda s: s.skill.name.lower())
        ],
        "people": visible,
        "total": len(people),
        "unplaced": sum(1 for r in people.values() if r["slot"] is None),
        "can_place_anyone": runs_the_door,
    }


def overview(event):
    """How far each vakt has come: people on it, how many are still unplaced,
    and how many the oppgaver are short of their minimum. Numbers only."""
    people, placed_people, placed_on_slot = {}, {}, {}
    for model in (ShiftSignup, EventCheckIn, Assignment):
        for shift_id, user_id in model.objects.filter(event=event, shift__isnull=False).values_list("shift_id", "user_id"):
            people.setdefault(shift_id, set()).add(user_id)
    for shift_id, user_id, slot_id in Assignment.objects.filter(event=event).values_list(
        "shift_id", "user_id", "oppgave_slot_id"
    ):
        placed_people.setdefault(shift_id, set()).add(user_id)
        placed_on_slot[slot_id] = placed_on_slot.get(slot_id, 0) + 1
    short = {}
    for shift_id, slot_id, needed in OppgaveSlot.objects.filter(event=event, min_count__isnull=False).values_list(
        "shift_id", "pk", "min_count"
    ):
        short[shift_id] = short.get(shift_id, 0) + max(needed - placed_on_slot.get(slot_id, 0), 0)

    return [
        {
            "shift": shift_id,
            "people": len(people.get(shift_id, ())),
            "unplaced": len(people.get(shift_id, set()) - placed_people.get(shift_id, set())),
            "short": short.get(shift_id, 0),
        }
        for shift_id in event.shifts.values_list("pk", flat=True)
    ]
