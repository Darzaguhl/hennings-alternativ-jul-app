"""«Julene dine»: the vakter a volunteer has turned up to, year by year, what they did there and what that has
earned them.

Nothing is stored. It is worked out from attendance each time, by the same rules as the attendance views (see
standing.attendance_records), so a check-in made or corrected later changes it too, and erasing a person leaves
nothing behind. Only one's own, and no comparing with anyone else: there is deliberately no ranking."""

from collections import Counter
from datetime import datetime, timedelta

from .models import DriveStop, Event, Shift, WorkTask
from .standing import STATUS_ATTENDED, STATUS_WALK_IN, attendance_records

# An event with fewer days of vakter than this is a try-out, not a Christmas one can be at «every day».
EVERY_DAY_MIN_DAYS = 3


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


def _every_day(present, events):
    """«En ekte leder»: there on every day of one Christmas that has a vakt, from rigging to the last clearing
    up. One vakt a day is enough. None where no event is long enough to earn it."""
    days = {}
    for event_id, date in Shift.objects.filter(event_id__in=events).values_list("event_id", "date"):
        days.setdefault(event_id, set()).add(date)
    christmases = {event_id: dates for event_id, dates in days.items() if len(dates) >= EVERY_DAY_MIN_DAYS}
    if not christmases:
        return None

    complete = [dates for event_id, dates in christmases.items() if dates <= present.get(event_id, set())]
    if complete:
        first = min(complete, key=max)  # the first Christmas it was done keeps the date
        goal, progress, earned_on = len(first), len(first), max(first)
    else:
        # How far one has got this Christmas; between Christmases, the last one.
        shown = next(
            (event_id for event_id in christmases if events[event_id].is_active),
            max(christmases, key=lambda event_id: max(christmases[event_id])),
        )
        goal, progress, earned_on = len(christmases[shown]), len(christmases[shown] & present.get(shown, set())), None

    return {
        "key": "every_day",
        "title": "En ekte leder",
        "description": "Vær der hver eneste dag i julen, fra rigging til siste rydding. Én vakt om dagen holder.",
        "goal": goal,
        "progress": progress,
        "earned_on": earned_on,
        "rare": True,
    }


def _attended(user, events):
    """The vakter this person turned up to, oldest first, and the days they were there in each event (which
    also counts a day they checked in without there being a vakt to put them on)."""
    records = [
        r for r in attendance_records(events, user=user) if r["status"] in (STATUS_ATTENDED, STATUS_WALK_IN)
    ]
    present = {}
    for r in records:
        present.setdefault(r["event"], set()).add(r["date"])

    records = [r for r in records if r["shift"] is not None]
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
    return sorted(vakter, key=lambda v: (v["date"], str(v["start"]))), present


def attendance_times(shift_ids):
    return {pk: (start, end) for pk, start, end in Shift.objects.filter(pk__in=shift_ids).values_list("pk", "start_time", "end_time")}


def _hours(vakter):
    """Hours on vakt going by the vaktplan (not by when one checked in). Where two vakter overlap, the shared
    time is counted once."""
    spans = []
    for vakt in vakter:
        if vakt["start"] is None or vakt["end"] is None:
            continue
        start = datetime.combine(vakt["date"], vakt["start"])
        end = datetime.combine(vakt["date"], vakt["end"])
        spans.append((start, end + timedelta(days=1) if _night(vakt) else end))

    total, reached = timedelta(), None
    for start, end in sorted(spans):
        counted_from = start if reached is None else max(start, reached)
        total += max(end - counted_from, timedelta())
        reached = end if reached is None else max(reached, end)
    return int(total.total_seconds() / 3600 + 0.5)


def _summary(vakter, days):
    """What was done in these vakter: how many days and hours, and how often each oppgave."""
    oppgaver = Counter(v["oppgave"] for v in vakter if v["oppgave"])
    return {
        "days": len(days),
        "hours": _hours(vakter),
        "oppgaver": [
            {"name": name, "count": count} for name, count in sorted(oppgaver.items(), key=lambda o: (-o[1], o[0]))
        ],
    }


def _clock(time):
    return None if time is None else time.strftime("%H:%M")


def history(user):
    active = Event.objects.filter(is_active=True).first()
    on = active.show_achievements if active else True
    # An øvelse is not a Christmas.
    events = {e.pk: e for e in Event.objects.filter(is_rehearsal=False)}
    vakter, present = _attended(user, events)

    by_year = {}
    for vakt in vakter:
        by_year.setdefault(vakt["year"], []).append(vakt)
    days_by_year = {}
    for event_id, dates in present.items():
        days_by_year.setdefault(events[event_id].year_label, set()).update(dates)

    years = [
        {
            "year": year,
            **_summary(by_year[year], days_by_year[year]),
            "vakter": [
                {
                    "shift_title": v["title"],
                    "date": v["date"],
                    "start_time": _clock(v["start"]),
                    "end_time": _clock(v["end"]),
                    "oppgave": v["oppgave"],
                }
                for v in by_year[year]
            ],
        }
        for year in sorted(by_year, reverse=True)
    ]

    achievements = []
    if on:
        every_day = _every_day(present, events)
        if every_day:
            achievements.append(every_day)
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
                    "rare": False,
                }
            )

    return {
        "totals": {
            "vakter": len(vakter),
            "juler": len(by_year),
            **_summary(vakter, set().union(*present.values())),
            # Steps of the arbeidspakker they ticked off, and stops on a kjøreliste they marked done.
            "tasks_done": WorkTask.objects.filter(done_by=user, package__event__in=events).count(),
            "drive_stops": DriveStop.objects.filter(done_by=user, run__event__in=events).count(),
        },
        "years": years,
        "achievements_on": on,
        "achievements": achievements,
    }
