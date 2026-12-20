"""Who leads what, vakt by vakt.

The leader view: one row per oppgave, one column per vakt, and in each cell the
leaders of that oppgave on that vakt. Leaders have many vakter and often many
in a row, so each leader's longest stretch is worked out too, for a soft
warning (Event.warn_consecutive_shifts). Names only, no contact details.
"""

from . import photos
from .inarow import _short, runs
from .models import OppgaveSlot, Shift
from .staffing import needs, table


def _name(user):
    return f"{user.first_name} {user.last_name}".strip() or "Uten navn"


def leader_grid(event, viewer, *, can_edit, request=None):
    shifts = list(Shift.objects.filter(event=event).order_by("date", "start_time"))
    ordered = [s.pk for s in shifts]
    slots = list(
        OppgaveSlot.objects.filter(event=event, skill__is_flexible=False)
        .select_related("skill")
        .prefetch_related("leaders")
    )

    standards = table(event)

    # Where each leader leads: user -> shift -> oppgave names.
    leads = {}
    people = {}
    for slot in slots:
        for user in slot.leaders.all():
            people[user.pk] = user
            leads.setdefault(user.pk, {}).setdefault(slot.shift_id, []).append(slot.skill.name)

    titles = {s.pk: _short(s.title) for s in shifts}
    summary = {}
    for user_id, by_shift in leads.items():
        stretches = runs(ordered, set(by_shift))
        run_of = {shift_id: len(run) for run in stretches for shift_id in run}
        longest = max(stretches, key=len)
        summary[user_id] = {
            "id": user_id,
            "name": _name(people[user_id]),
            "vakter": len(by_shift),
            "longest_run": len(longest),
            "longest_span": f"{titles[longest[0]]}–{titles[longest[-1]]}" if len(longest) > 1 else None,
            "run_of": run_of,
            "doubled": sorted(titles[s] for s, names in by_shift.items() if len(names) > 1),
            "me": user_id == viewer.pk,
        }

    by_skill = {}
    for slot in slots:
        by_skill.setdefault(slot.skill, {})[slot.shift_id] = slot

    rows = []
    for skill in sorted(by_skill, key=lambda s: s.name.lower()):
        cells = []
        for shift in shifts:
            slot = by_skill[skill].get(shift.pk)
            if slot is None:
                cells.append(None)
                continue
            cells.append(
                {
                    "slot": slot.pk,
                    "shift": shift.pk,
                    "min": needs(slot, standards, shift)["minimum"],
                    "max": slot.capacity,
                    "leaders": [
                        {"id": u.pk, "name": _name(u), "run": summary[u.pk]["run_of"][shift.pk], "photo": photos.url(u, request)}
                        for u in sorted(slot.leaders.all(), key=lambda u: (_name(u).lower(), u.pk))
                    ],
                }
            )
        rows.append({"skill": {"id": skill.pk, "name": skill.name, "color": skill.color}, "cells": cells})

    leaders = sorted(summary.values(), key=lambda p: (-p["longest_run"], p["name"].lower(), p["id"]))
    for leader in leaders:
        leader["cells"] = [
            {"shift": s.pk, "oppgaver": sorted(leads[leader["id"]].get(s.pk, [])), "run": leader["run_of"].get(s.pk, 0)}
            for s in shifts
        ]
        del leader["run_of"]

    return {
        "vakter": [
            {
                "id": s.pk,
                "title": titles[s.pk],
                "full_title": s.title,
                "date": s.date,
                "start_time": s.start_time,
                "end_time": s.end_time,
            }
            for s in shifts
        ],
        "oppgaver": rows,
        "leaders": leaders,
        "warn_in_a_row": event.warn_consecutive_shifts,
        "can_edit": can_edit,
    }
