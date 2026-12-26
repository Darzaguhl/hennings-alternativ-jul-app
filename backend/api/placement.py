"""Planning who does what on a vakt, before the event.

A placement is an Assignment. It can now exist before anyone has arrived, so
"placed" no longer means "was there": attendance is the check-in.
"""

from collections import Counter

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .decisions import approved_only
from .choices import in_priority_order
from .names import short_names_for_event
from .inarow import around
from .models import VaktDecision, Assignment, EventCheckIn, OppgaveSlot, ShiftSignup
from .publishing import unpublished_by_shift
from .staffing import NO_NEEDS, RANK, needs, standing_by_shift, status, table


def attended(assignments):
    """Placements where the person was there: they checked in to that vakt.

    One exception, for older arrangements: on a past vakt of an inactive event
    where nobody at all is checked in, there is nothing to say who was missing,
    so the placement counts. An excused absence does not change that, since
    excusing everyone is how admins say check-in wasn't run.

    An inactive event can also be next year's being planned, or an øvelse;
    neither gets the exception."""
    checked_in = EventCheckIn.objects.filter(user=OuterRef("user"), shift=OuterRef("shift"))
    check_in_used = EventCheckIn.objects.filter(shift=OuterRef("shift"))
    unrecorded = Q(event__is_active=False, event__is_rehearsal=False, date__lt=timezone.localdate()) & ~Q(
        Exists(check_in_used)
    )
    return assignments.filter(Q(Exists(checked_in)) | unrecorded)


def taken_part(assignments):
    """What goes into someone's history: attended placements, never an øvelse's."""
    return attended(assignments).filter(event__is_rehearsal=False)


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

    signups = approved_only(ShiftSignup.objects.filter(shift=shift)).select_related("user", "oppgave_slot__skill")
    for signup in in_priority_order(signups):  # so the wishes read first choice first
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
    standards = table(shift.event)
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
    earlier = taken_part(Assignment.objects.filter(user_id__in=ids).exclude(event=shift.event))
    for user_id, skill_name in earlier.order_by("date").values_list("user_id", "oppgave_slot__skill__name"):
        last[user_id] = skill_name

    short = short_names_for_event(shift.event, people)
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
                # For name tags and printed lists: worked out across the whole event (api/names.py).
                "short_name": short.get(user_id) or "Uten navn",
                **row,
                "wishes": row["wishes"],
                "years": len(years.get(user_id, ())),
                "last": last.get(user_id),
            }
        )
    strain = around(shift, [p["id"] for p in visible])
    for p in visible:
        p.update(strain[p["id"]])
    visible.sort(key=lambda p: (p["name"].lower(), p["id"]))

    slot_needs = {s.pk: needs(s, standards, shift) for s in specific}
    return {
        "waiting": VaktDecision.objects.filter(shift=shift, status=VaktDecision.WAITING).count(),
        "shift": {
            "id": shift.pk,
            "title": shift.title,
            "date": shift.date,
            "start_time": shift.start_time,
            "end_time": shift.end_time,
            "profile": shift.profile,
        },
        "standing": status((slot_needs[s.pk]["minimum"], placed.get(s.pk, 0), slot_needs[s.pk]["priority"]) for s in specific),
        "slots": [
            {
                "id": s.pk,
                "name": s.skill.name,
                "color": s.skill.color,
                "min": slot_needs[s.pk]["minimum"],
                # What was set on this vakt by hand (it wins over the profile's minimum).
                "min_own": s.min_count,
                "target": slot_needs[s.pk]["target"],
                "priority": slot_needs[s.pk]["priority"],
                "max": s.capacity,
                "placed": placed.get(s.pk, 0),
                "leaders": [_name(u) for u in s.leaders.all() if _name(u)],
                "mine": s.pk in led,
            }
            for s in sorted(specific, key=lambda s: s.skill.name.lower())
        ],
        "people": visible,
        "max_in_a_row": shift.event.max_consecutive_shifts,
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
    standing = standing_by_shift(event)
    unpublished = unpublished_by_shift(event)

    return [
        {
            "shift": shift.pk,
            "profile": shift.profile,
            "people": len(people.get(shift.pk, ())),
            "unplaced": len(people.get(shift.pk, set()) - placed_people.get(shift.pk, set())),
            "short": standing.get(shift.pk, NO_NEEDS)["short"],
            "short_critical": standing.get(shift.pk, NO_NEEDS)["short_critical"],
            "level": standing.get(shift.pk, NO_NEEDS)["level"],
            # People whose placement on this vakt hasn't been published to them yet.
            "unpublished": unpublished.get(shift.pk, 0),
        }
        for shift in event.shifts.all()
    ]


# How well a person fits an oppgave. The order is what matters.
SIGNED_UP, WISHED, ANYTHING = 100, 60, 40
CHOICE_STEP = 40  # more than the most that experience can add


def suggest(shift):
    """A proposed placement of everyone on the vakt who is still unplaced.
    Nothing is saved: the planner looks at it, then accepts or moves people.

    1. Oppgaver marked "fills first" (Helse, Sikkerhet, the kitchen) are filled
       to their minimum, even with people who didn't ask for them.
    2. The other oppgaver are filled to their minimum from those who fit.
    3. Everyone else goes where they asked to, or spread out if they said "hva
       som helst". Whoever has no place left stays unplaced.

    "Fits" means they signed up for that oppgave on this vakt, have it among
    their wishes, or said anything goes. Having done it in an earlier year
    counts for more within each of those."""

    slots = [s for s in shift.oppgave_slots.select_related("skill") if not s.skill.is_flexible]
    standards = table(shift.event)
    slot_needs = {s.pk: needs(s, standards, shift) for s in slots}
    placed = Counter(Assignment.objects.filter(shift=shift).values_list("oppgave_slot_id", flat=True))
    already = set(Assignment.objects.filter(shift=shift).values_list("user_id", flat=True))

    people = {}

    def person(user):
        return people.setdefault(
            user.pk, {"user": user, "signed": {}, "flexible": False, "wishes": {s.pk for s in user.skills.all()}}
        )

    signups = approved_only(ShiftSignup.objects.filter(shift=shift)).select_related("user", "oppgave_slot__skill")
    for signup in in_priority_order(signups):
        row = person(signup.user)
        if signup.oppgave_slot.skill.is_flexible:
            row["flexible"] = True
        else:
            row["signed"][signup.oppgave_slot_id] = len(row["signed"])  # 0 = first choice
    # Someone who turned up with no vakt and no signup can be used anywhere.
    for checkin in EventCheckIn.objects.filter(shift=shift).select_related("user"):
        row = person(checkin.user)
        if not row["signed"]:
            row["flexible"] = True
    waiting = set(
        VaktDecision.objects.filter(shift=shift, status=VaktDecision.WAITING).values_list("user_id", flat=True)
    )
    unplaced = {uid: row for uid, row in people.items() if uid not in already and uid not in waiting}

    skill_of = {s.pk: s.skill_id for s in slots}
    wish_slots = {
        uid: {s.pk for s in slots if s.skill_id in row["wishes"]} for uid, row in unplaced.items()
    }
    done_before = Counter(
        taken_part(Assignment.objects.filter(user_id__in=list(unplaced)).exclude(event=shift.event)).values_list(
            "user_id", "oppgave_slot__skill_id"
        )
    )

    def fit(uid, slot):
        row = unplaced[uid]
        experience = min(done_before[(uid, slot.skill_id)], 3) * 10
        if slot.pk in row["signed"]:
            # A first choice counts for more than a second, whatever either has done before.
            priority = max(0, 2 - row["signed"][slot.pk]) * CHOICE_STEP
            return SIGNED_UP + priority + experience, "meldt på"
        if slot.pk in wish_slots[uid]:
            return WISHED + experience, "ønsket"
        if row["flexible"]:
            return ANYTHING + experience, "hva som helst"
        if experience:
            return experience, "har gjort det før"
        return 0, "ikke ønsket"

    def options(uid):
        return sum(1 for s in slots if fit(uid, s)[0] >= ANYTHING)

    def room(slot):
        return None if slot.capacity is None else slot.capacity - placed[slot.pk]

    def need(slot):
        return max((slot_needs[slot.pk]["minimum"] or 0) - placed[slot.pk], 0)

    chosen = {}

    def put(uid, slot, why):
        chosen[uid] = (slot, why)
        placed[slot.pk] += 1

    def fill(slot, *, anyone):
        wanted = need(slot)
        free = [uid for uid in unplaced if uid not in chosen]
        free.sort(key=lambda uid: (-fit(uid, slot)[0], options(uid), uid))
        for uid in free:
            if wanted <= 0 or room(slot) == 0:
                break
            score, why = fit(uid, slot)
            if score == 0 and not anyone:
                break
            put(uid, slot, why)
            wanted -= 1

    # Critical oppgaver first, and they may take people who didn't ask for them.
    for slot in sorted(slots, key=lambda s: (RANK[slot_needs[s.pk]["priority"]], slot_needs[s.pk]["rank"], -need(s))):
        fill(slot, anyone=slot_needs[slot.pk]["priority"] == "critical")

    def crowding(slot):
        wanted = slot_needs[slot.pk]
        return placed[slot.pk] / (wanted["target"] or slot.capacity or wanted["minimum"] or 10)

    for uid in sorted((u for u in unplaced if u not in chosen), key=lambda u: (options(u), u)):
        fits = [(fit(uid, s), s) for s in slots if room(s) != 0]
        fits = [(f, s) for f, s in fits if f[0] >= ANYTHING]
        if not fits:
            continue
        best = max(f[0] for f, _ in fits)
        # Among equally good places, the emptiest one.
        slot = min((s for f, s in fits if f[0] == best), key=lambda s: (crowding(s), s.pk))
        put(uid, slot, fit(uid, slot)[1])

    name = lambda u: _name(u) or "Uten navn"  # noqa: E731
    return {
        "placements": [
            {"user": uid, "name": name(unplaced[uid]["user"]), "slot": slot.pk, "slot_name": slot.skill.name, "why": why}
            for uid, (slot, why) in sorted(chosen.items(), key=lambda kv: (kv[1][0].skill.name.lower(), name(unplaced[kv[0]]["user"]).lower()))
        ],
        "left": [
            {
                "user": uid,
                "name": name(row["user"]),
                "wishes": sorted(s.skill.name for s in slots if s.pk in row["signed"] or s.skill_id in row["wishes"]),
            }
            for uid, row in sorted(unplaced.items(), key=lambda kv: name(kv[1]["user"]).lower())
            if uid not in chosen
        ],
        "short": [
            {"slot": s.pk, "name": s.skill.name, "missing": need(s)}
            for s in sorted(slots, key=lambda s: s.skill.name.lower())
            if need(s) > 0
        ],
    }
