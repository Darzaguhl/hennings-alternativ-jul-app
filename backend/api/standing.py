"""Internal volunteer "standing": a derived, never-volunteer-facing summary
of how someone has been to work with, used by admins to filter who gets
asked back (and, later, who gets the sign-up e-mail).

Nothing here is stored except an admin's manual override
(StandingOverride): the automatic part is recomputed from the underlying
ratings, check-ins and flags every time, so it can never go stale or drift
from the data it summarises.

Automatic rule (deliberately simple and explainable -- every "concern" comes
with the reasons that caused it):
  * concern -- at least one "Bekymring" rating, OR a no-show rate above
    NO_SHOW_THRESHOLD;
  * new     -- nothing to judge by yet (no ratings, no past attendance data);
  * good    -- everything else.

A no-show is a *signup* for a past vakt with no check-in from that person
to that vakt (Assignments are only created at check-in, so signups are the
record of who said they would come). Check-in is expected to be used every
day, so a past day with signups and nobody checked in really does read as
everyone absent -- an admin can excuse those absences in bulk (see
AbsenceExcuse) if that's not what happened. Avmelding removes the signup, so
a volunteer who withdrew in time is not a no-show, and an excused absence
drops out of the rate entirely.
"""

import datetime
from collections import defaultdict

from django.db.models import Q
from django.utils import timezone

from .decisions import approved_only
from .models import AbsenceExcuse, Assignment, Commendation, EventCheckIn, Rating, Shift, ShiftSignup, StandingOverride

NO_SHOW_THRESHOLD = 0.25

STANDING_GOOD = "good"
STANDING_CONCERN = "concern"
STANDING_NEW = "new"

REASON_BEKYMRING = "bekymring"
REASON_NO_SHOWS = "no_shows"


STATUS_ATTENDED = "attended"
STATUS_NO_SHOW = "no_show"
STATUS_UPCOMING = "upcoming"
STATUS_EXCUSED = "excused"
STATUS_WALK_IN = "walk_in"


def _closed_and_open(event_ids, today, now):
    """Among the vakter of yesterday and today in events that close check-in: those closed by now, and those of
    yesterday (a night vakt) that are still open."""
    from . import checkin

    shifts = Shift.objects.filter(
        event_id__in=event_ids,
        date__in=[today - datetime.timedelta(days=1), today],
    ).filter(Q(event__checkin_closes_after__isnull=False) | Q(checkin_closes_after__isnull=False)).select_related("event")
    closed = {s.pk for s in shifts if s.date == today and checkin.is_closed(s, now)}
    still_open = {s.pk for s in shifts if s.date < today and not checkin.is_closed(s, now)}
    return closed, still_open


def attendance_records(event_ids, today=None, now=None, user=None):
    """One record per (vakt, person) who signed up for it, was placed on it or
    checked in to it, with a status:

      attended  -- signed up (or placed) and checked in to that vakt
      walk_in   -- checked in without having signed up
      no_show   -- signed up, the day is past (or check-in on that vakt has closed), and they never checked in
      excused   -- as no_show, but an admin has excused the absence
      upcoming  -- signed up for today or later and not (yet) checked in

    Someone who turned up on a day with no vakt to put them on has one record
    with shift None. With `user`, only that person's records are read. Shared by standing and the attendance views so they can
    never disagree about who was absent."""

    today = today or timezone.localdate()
    event_ids = list(event_ids)
    closed, still_open = _closed_and_open(event_ids, today, now or timezone.localtime())
    only = {} if user is None else {"user": user}

    excuses = {
        (event_id, user_id, date, shift_id): note
        for event_id, user_id, date, shift_id, note in AbsenceExcuse.objects.filter(event_id__in=event_ids, **only).values_list(
            "event_id", "user_id", "date", "shift_id", "note"
        )
    }

    people = {}  # (event, date, shift, user) -> what we know

    def entry(event_id, date, shift_id, user_id, title):
        return people.setdefault(
            (event_id, date, shift_id, user_id),
            {"title": title, "oppgaver": set(), "assigned": None, "checked_in": False},
        )

    fields = ("event_id", "user_id", "date", "shift_id", "shift__title")
    for event_id, user_id, date, shift_id, title, skill in approved_only(
        ShiftSignup.objects.filter(event_id__in=event_ids, **only)
    ).values_list(*fields, "oppgave_slot__skill__name"):
        entry(event_id, date, shift_id, user_id, title)["oppgaver"].add(skill)
    for event_id, user_id, date, shift_id, title, skill in Assignment.objects.filter(
        event_id__in=event_ids, **only
    ).values_list(*fields, "oppgave_slot__skill__name"):
        entry(event_id, date, shift_id, user_id, title)["assigned"] = skill
    for event_id, user_id, date, shift_id, title in EventCheckIn.objects.filter(event_id__in=event_ids, **only).values_list(
        *fields
    ):
        entry(event_id, date, shift_id, user_id, title)["checked_in"] = True

    records = []
    for (event_id, date, shift_id, user_id), info in people.items():
        signed_up = bool(info["oppgaver"] or info["assigned"])
        excuse = excuses.get((event_id, user_id, date, shift_id), excuses.get((event_id, user_id, date, None)))
        if info["checked_in"]:
            status = STATUS_ATTENDED if signed_up else STATUS_WALK_IN
        elif date > today or (date == today and shift_id not in closed) or shift_id in still_open:
            status = STATUS_UPCOMING
        elif excuse is not None:
            status = STATUS_EXCUSED
        else:
            status = STATUS_NO_SHOW
        records.append(
            {
                "event": event_id,
                "date": date,
                "shift": shift_id,
                "shift_title": info["title"],
                "user": user_id,
                "status": status,
                "signed_up": signed_up,
                "checked_in": info["checked_in"],
                "oppgaver": sorted(o for o in info["oppgaver"] if o),
                "assigned": info["assigned"],
                "excuse_note": excuse or "",
            }
        )
    return records


def compute_standings(event_ids, today=None):
    """Standing rows for every user with a signup, Assignment, check-in or
    Rating in `event_ids`, keyed by user id. Only data from those events is
    counted, so an admin's view never reflects events they don't
    administer."""

    event_ids = list(event_ids)
    rows = {}

    def row(user_id):
        if user_id not in rows:
            rows[user_id] = {
                "user": user_id,
                "ratings": {level: 0 for level, _ in Rating.LEVEL_CHOICES},
                "commendations": 0,
                "attended": 0,
                "walk_ins": 0,
                "no_shows": 0,
                "excused": 0,
                "upcoming": 0,
                "events": set(),
            }
        return rows[user_id]

    for rec in attendance_records(event_ids, today):
        r = row(rec["user"])
        r["events"].add(rec["event"])
        if rec["status"] == STATUS_ATTENDED:
            r["attended"] += 1
        elif rec["status"] == STATUS_WALK_IN:
            r["walk_ins"] += 1
        elif rec["status"] == STATUS_NO_SHOW:
            r["no_shows"] += 1
        elif rec["status"] == STATUS_EXCUSED:
            r["excused"] += 1
        elif rec["status"] == STATUS_UPCOMING:
            r["upcoming"] += 1

    for event_id, user_id, level in Rating.objects.filter(event_id__in=event_ids).values_list(
        "event_id", "user_id", "level"
    ):
        r = row(user_id)
        r["events"].add(event_id)
        r["ratings"][level] += 1

    for user_id in Commendation.objects.filter(event_id__in=event_ids).values_list("user_id", flat=True):
        row(user_id)["commendations"] += 1

    overrides = {o.user_id: o for o in StandingOverride.objects.filter(user_id__in=list(rows))}

    for user_id, r in rows.items():
        judged = r["attended"] + r["no_shows"]
        r["no_show_rate"] = round(r["no_shows"] / judged, 3) if judged else None
        r["events"] = len(r["events"])

        reasons = []
        if r["ratings"][Rating.LEVEL_BEKYMRING]:
            reasons.append(REASON_BEKYMRING)
        if r["no_show_rate"] is not None and r["no_show_rate"] > NO_SHOW_THRESHOLD:
            reasons.append(REASON_NO_SHOWS)

        if reasons:
            computed = STANDING_CONCERN
        elif judged == 0 and not r["walk_ins"] and not any(r["ratings"].values()):
            computed = STANDING_NEW
        else:
            computed = STANDING_GOOD

        override = overrides.get(user_id)
        r["reasons"] = reasons
        r["computed"] = computed
        r["override"] = override.level if override else None
        r["override_note"] = override.note if override else ""
        r["standing"] = override.level if override else computed

    return rows
