"""The wall screen: how the vakter going on now stand, for a screen others can see. No names and nothing
anyone has written -- only counts, oppgaver, and how many hendelser are open. It is built by picking out
what may be shown from the live view, so something added there is not shown here unless picked."""

from django.contrib.auth.models import AnonymousUser

from .live import live, running_now, window
from .models import Incident

VAKT = ("expected", "arrived", "on_station")
STATION = ("id", "name", "color", "priority", "rank", "min", "planned", "on_station", "short", "asking")


def build(event, now):
    shifts = list(event.shifts.all())
    shown = running_now(shifts, now)
    vakter = []
    for shift in shown:
        figures = live(shift, AnonymousUser(), runs_the_door=False)
        vakter.append({
            "shift": {key: figures["shift"][key] for key in ("id", "title", "date", "start_time", "end_time")},
            "standing": figures["standing"],
            **{key: figures[key] for key in VAKT},
            "waiting": len(figures["unplaced_arrived"]),
            "stations": [{key: station[key] for key in STATION} for station in figures["stations"]],
            "help": [{"name": ask["name"], "color": ask["color"], "left": ask["left"]} for ask in figures["help"]],
        })
    earlier = [s for s in shifts if s not in shown and window(s)[1] < now]
    open_ones = Incident.objects.filter(shift__in=[*shown, *earlier], handled_at__isnull=True)
    return {
        "event": {"title": event.title},
        "vakter": vakter,
        "incidents": {"open": open_ones.count(), "urgent": open_ones.filter(urgent=True).count()},
    }
