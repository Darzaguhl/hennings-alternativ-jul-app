"""Internal volunteer "standing": a derived, never-volunteer-facing summary
of how someone has been to work with, used by admins to filter who gets
asked back (and, later, who gets the sign-up e-mail).

Nothing here is stored except that somebody has marked a person's concern as
dealt with (StandingOverride): the rest is recomputed from the underlying
ratings, check-ins and flags every time, so it can never go stale or drift
from the data it summarises.

Automatic rule (deliberately simple and explainable -- every "concern" comes
with the reasons that caused it):
  * concern -- at least one "Bekymring" rating, OR a no-show rate above
    NO_SHOW_THRESHOLD;
  * new     -- nothing to judge by yet (no ratings, no past attendance data);
  * good    -- everything else.

«Marker som avklart» sets aside what had happened by then: a Bekymring written
before it, and vakter up to that day, no longer count towards «concern» (they
are still shown). Anything new brings it back. A StandingOverride with the level
«good» is such a mark, dated by when it was saved. One with «concern» is from
when «Følg opp» could be set by hand, and holds until it is marked as dealt with.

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
    overrides = {o.user_id: o for o in StandingOverride.objects.select_related("set_by")}
    cleared = {
        user_id: o for user_id, o in overrides.items() if o.level == StandingOverride.LEVEL_GOOD
    }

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
                # What has happened since the person was last marked as dealt with; everything, if never.
                "since": {"bekymring": 0, "attended": 0, "no_shows": 0},
            }
        return rows[user_id]

    for rec in attendance_records(event_ids, today):
        r = row(rec["user"])
        r["events"].add(rec["event"])
        mark = cleared.get(rec["user"])
        if not mark or rec["date"] > timezone.localtime(mark.updated_at).date():
            if rec["status"] == STATUS_ATTENDED:
                r["since"]["attended"] += 1
            elif rec["status"] == STATUS_NO_SHOW:
                r["since"]["no_shows"] += 1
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

    for event_id, user_id, level, changed in Rating.objects.filter(event_id__in=event_ids).values_list(
        "event_id", "user_id", "level", "updated_at"
    ):
        r = row(user_id)
        r["events"].add(event_id)
        r["ratings"][level] += 1
        mark = cleared.get(user_id)
        if level == Rating.LEVEL_BEKYMRING and (not mark or changed > mark.updated_at):
            r["since"]["bekymring"] += 1

    for user_id in Commendation.objects.filter(event_id__in=event_ids).values_list("user_id", flat=True):
        row(user_id)["commendations"] += 1

    for user_id, r in rows.items():
        judged = r["attended"] + r["no_shows"]
        r["no_show_rate"] = round(r["no_shows"] / judged, 3) if judged else None
        r["events"] = len(r["events"])

        since = r["since"]
        judged_since = since["attended"] + since["no_shows"]
        reasons = []
        if since["bekymring"]:
            reasons.append(REASON_BEKYMRING)
        if judged_since and since["no_shows"] / judged_since > NO_SHOW_THRESHOLD:
            reasons.append(REASON_NO_SHOWS)
        r["reasons"] = reasons

        mark = overrides.get(user_id)
        note = None
        if mark:
            by = mark.set_by
            note = {
                "at": mark.updated_at,
                "note": mark.note,
                "by": (f"{by.first_name} {by.last_name}".strip() or by.email) if by else None,
            }
        by_hand = mark is not None and mark.level == StandingOverride.LEVEL_CONCERN
        r["cleared"] = note if mark and not by_hand else None
        r["flagged"] = note if by_hand else None

        if reasons or by_hand:
            r["standing"] = STANDING_CONCERN
        elif judged == 0 and not r["walk_ins"] and not any(r["ratings"].values()):
            r["standing"] = STANDING_NEW
        else:
            r["standing"] = STANDING_GOOD

    return rows
