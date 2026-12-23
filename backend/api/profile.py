"""One volunteer's history, gathered for their page in the dashboard.

Who gets what, on top of privacy.py (which decides whether the page can be
opened at all):
- an admin sees everything, every year;
- check-in staff see signups and placements, every year;
- an oppgave leader sees this year's, plus the ratings and flags they may
  already read;
- you see your own signups and attendance, never anyone's judgement of you.
"""

from django.db.models import Q

from .decisions import statuses as decisions_for
from .choices import in_priority_order
from .models import Assignment, Commendation, Event, EventCheckIn, Rating, ShiftSignup, X1Signup
from .placement import attended
from .standing import attendance_records


def _name(user):
    if not user:
        return ""
    return f"{user.first_name} {user.last_name}".strip() or user.email


def _days(event, person, statuses, hide_plans):
    """The person's days on one event, each with the vakter on it."""
    days = {}

    def day(date):
        return days.setdefault(date, {"date": date, "status": None, "excuse_note": "", "vakter": {}})

    def note(target, date, shift_id):
        record = statuses.get((event.pk, date, shift_id))
        if record:
            target["status"] = record["status"]
            target["excuse_note"] = record["excuse_note"]

    def vakt(row):
        slot = row.oppgave_slot
        return day(row.date)["vakter"].setdefault(
            slot.shift_id,
            {
                "shift": slot.shift_id,
                "title": slot.shift.title,
                "start_time": slot.shift.start_time,
                "end_time": slot.shift.end_time,
                "oppgaver": [],
                "assigned": None,
                "status": None,
                "excuse_note": "",
            },
        )

    mine = {"event": event, "user": person}
    signups = ShiftSignup.objects.filter(**mine).select_related("oppgave_slot__shift", "oppgave_slot__skill")
    answered = decisions_for(**mine)
    for signup in in_priority_order(signups):
        row = vakt(signup)
        row["oppgaver"].append(signup.oppgave_slot.skill.name)
        row["approval"] = answered.get((person.pk, signup.shift_id), "approved")
    placements = Assignment.objects.filter(**mine).select_related("oppgave_slot__shift", "oppgave_slot__skill")
    for placed in attended(placements) if hide_plans else placements:
        vakt(placed)["assigned"] = placed.oppgave_slot.skill.name
    for date, shift_id, title, start, end in EventCheckIn.objects.filter(**mine).values_list(
        "date", "shift_id", "shift__title", "shift__start_time", "shift__end_time"
    ):
        info = day(date)
        if shift_id:
            # Checked in to a vakt they never signed up for.
            info["vakter"].setdefault(
                shift_id,
                {
                    "shift": shift_id,
                    "title": title,
                    "start_time": start,
                    "end_time": end,
                    "oppgaver": [],
                    "assigned": None,
                    "status": None,
                    "excuse_note": "",
                },
            )
        else:
            note(info, date, None)

    for date, info in days.items():
        for shift_id, vakt_info in info["vakter"].items():
            note(vakt_info, date, shift_id)

    return [
        {
            **info,
            "vakter": sorted(
                (v for v in info["vakter"].values()),
                key=lambda v: v["start_time"],
            ),
        }
        for _, info in sorted(days.items())
    ]


def volunteer_profile(person, viewer, *, is_admin, is_staff):
    own = person.pk == viewer.pk
    ids = set()
    for model in (ShiftSignup, Assignment, EventCheckIn, X1Signup, Rating, Commendation):
        ids.update(model.objects.filter(user=person).values_list("event_id", flat=True))
    events = Event.objects.filter(pk__in=ids)
    if not (is_staff or own):
        events = events.filter(is_active=True)
    events = sorted(events, key=lambda e: (e.year_label, e.pk), reverse=True)

    # Attendance is a judgement of sorts: admins, and yourself.
    statuses = {}
    if is_admin or own:
        for record in attendance_records([e.pk for e in events]):
            if record["user"] == person.pk:
                statuses[(record["event"], record["date"], record["shift"])] = record
    if not is_admin:
        statuses = {key: {**r, "excuse_note": ""} for key, r in statuses.items()}

    ratings = Rating.objects.filter(user=person, event__in=events)
    flags = Commendation.objects.filter(user=person, event__in=events)
    if not is_admin:
        if own:
            ratings, flags = ratings.none(), flags.none()
        else:
            team = Q(event__rating_visibility=Event.RATING_VISIBILITY_TEAM, oppgave_slot__leaders=viewer)
            ratings = ratings.filter(Q(rated_by=viewer) | team).distinct()
            flags = flags.filter(flagged_by=viewer)
    ratings = list(ratings.select_related("shift", "rated_by", "oppgave_slot__skill").order_by("shift__date"))
    flags = list(flags.select_related("shift", "flagged_by", "oppgave_slot__skill").order_by("shift__date"))
    x1 = set(X1Signup.objects.filter(user=person).values_list("event_id", flat=True))

    return [
        {
            "id": event.pk,
            "title": event.title,
            "year": event.year_label,
            "is_active": event.is_active,
            "x1": event.pk in x1,
            # Your own plan may still change, so it shows once you've arrived.
            "days": _days(event, person, statuses, hide_plans=own and not is_admin),
            "ratings": [
                {
                    "id": r.pk,
                    "shift_title": r.shift.title,
                    "skill_name": r.oppgave_slot.skill.name if r.oppgave_slot else None,
                    "level": r.level,
                    "note": r.note,
                    "rated_by": _name(r.rated_by),
                }
                for r in ratings
                if r.event_id == event.pk
            ],
            "commendations": [
                {
                    "id": c.pk,
                    "shift_title": c.shift.title,
                    "skill_name": c.oppgave_slot.skill.name if c.oppgave_slot else None,
                    "note": c.note,
                    "flagged_by": _name(c.flagged_by),
                }
                for c in flags
                if c.event_id == event.pk
            ],
        }
        for event in events
    ]
