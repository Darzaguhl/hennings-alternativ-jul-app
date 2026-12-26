"""«Julene dine»: the vakter a volunteer has turned up to, year by year, and what that has earned them.

Nothing is stored. It is worked out from attendance each time, by the same rules as the attendance views (see
standing.attendance_records), so a check-in made or corrected later changes it too, and erasing a person leaves
nothing behind. Only one's own, and no comparing with anyone else: there is deliberately no ranking."""

from .models import Event
from .standing import STATUS_ATTENDED, STATUS_WALK_IN, attendance_records


def _christmas_eve(vakt):
    return (vakt["date"].month, vakt["date"].day) == (12, 24)


def _night(vakt):
    return vakt["end"] is not None and vakt["end"] <= vakt["start"]


def _setup(vakt):
    return vakt["date"].month == 12 and vakt["date"].day < 24


def _cleanup(vakt):
    return (vakt["date"].month == 12 and vakt["date"].day > 26) or vakt["date"].month == 1


def _count(wanted=None):
    """One for each vakt that matches."""
    return lambda vakter: [v["date"] for v in vakter if wanted is None or wanted(v)]


def _new(of):
    """One for each vakt that brings something not seen before (a new year, a new oppgave)."""

    def dates(vakter):
        seen, found = set(), []
        for vakt in vakter:
            value = vakt[of]
            if value and value not in seen:
                seen.add(value)
                found.append(vakt["date"])
        return found

    return dates


def _same_year(vakter):
    """The dates within whichever Christmas has had the most."""
    by_year = {}
    for vakt in vakter:
        by_year.setdefault(vakt["year"], []).append(vakt["date"])
    # The first Christmas to reach three keeps the date it was earned on.
    reached = [dates for dates in by_year.values() if len(dates) >= 3]
    if reached:
        return min(reached, key=lambda dates: dates[2])
    return max(by_year.values(), key=len, default=[])


# key, title, what it takes, how many, and the dates that count towards it (in order).
ACHIEVEMENTS = [
    ("first", "Første vakt", "Møt på din første vakt.", 1, _count()),
    ("christmas_eve", "Julaften", "Ta en vakt på julaften.", 1, _count(_christmas_eve)),
    ("night", "Nattevakt", "Ta en vakt gjennom natten.", 1, _count(_night)),
    ("setup", "Rigger", "Ta en vakt før julaften, når huset gjøres klart.", 1, _count(_setup)),
    ("cleanup", "Ryddehjelt", "Ta en vakt etter 2. juledag, når alt skal ned igjen.", 1, _count(_cleanup)),
    ("three_in_one", "Tre på én jul", "Ta tre vakter samme jul.", 3, _same_year),
    ("allround", "Allsidig", "Gjør tre forskjellige oppgaver.", 3, _new("oppgave")),
    ("ten", "Ti vakter", "Møt på ti vakter til sammen.", 10, _count()),
    ("twentyfive", "25 vakter", "Møt på 25 vakter til sammen.", 25, _count()),
    ("back", "Tilbake igjen", "Vær med to juler.", 2, _new("year")),
    ("five_years", "Fem juler", "Vær med fem juler.", 5, _new("year")),
    ("ten_years", "Ti juler", "Vær med ti juler.", 10, _new("year")),
]


def _attended(user):
    """The vakter this person turned up to, oldest first. An øvelse is not a Christmas."""
    events = {e.pk: e for e in Event.objects.filter(is_rehearsal=False)}
    records = [
        r
        for r in attendance_records(events, user=user)
        if r["status"] in (STATUS_ATTENDED, STATUS_WALK_IN) and r["shift"] is not None
    ]
    times = attendance_times([r["shift"] for r in records])
    vakter = [
        {
            "date": r["date"],
            "year": events[r["event"]].year_label,
            "title": r["shift_title"],
            # What they were placed on; what they only wished for is not something they did.
            "oppgave": r["assigned"],
            "start": times.get(r["shift"], (None, None))[0],
            "end": times.get(r["shift"], (None, None))[1],
        }
        for r in records
    ]
    return sorted(vakter, key=lambda v: (v["date"], str(v["start"])))


def attendance_times(shift_ids):
    from .models import Shift

    return {pk: (start, end) for pk, start, end in Shift.objects.filter(pk__in=shift_ids).values_list("pk", "start_time", "end_time")}


def history(user):
    active = Event.objects.filter(is_active=True).first()
    on = active.show_achievements if active else True
    vakter = _attended(user)

    years = {}
    for vakt in vakter:
        years.setdefault(vakt["year"], []).append(
            {"shift_title": vakt["title"], "date": vakt["date"], "oppgave": vakt["oppgave"]}
        )

    achievements = []
    if on:
        for key, title, description, goal, dates_for in ACHIEVEMENTS:
            dates = dates_for(vakter)
            achievements.append(
                {
                    "key": key,
                    "title": title,
                    "description": description,
                    "goal": goal,
                    "progress": min(len(dates), goal),
                    "earned_on": dates[goal - 1] if len(dates) >= goal else None,
                }
            )

    return {
        "totals": {"vakter": len(vakter), "juler": len(years)},
        "years": [{"year": year, "vakter": years[year]} for year in sorted(years, reverse=True)],
        "achievements_on": on,
        "achievements": achievements,
    }
