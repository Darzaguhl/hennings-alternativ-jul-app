"""Who is on too many vakter in a row, or on two that clash.

The signup rules already stop this (Event.max_consecutive_shifts and the pairs
an admin declares as conflicting), but people who are imported, or placed by
hand, skip them. These helpers let planning, the live page and the import
preview point it out. "In a row" is the same as the signup rule: neighbours in
the event's full vakt order, not merely touching in time."""

from collections import defaultdict

from .models import Assignment, EventCheckIn, Shift, ShiftConflict, ShiftSignup


def _short(title):
    return title.split(" – ")[0]


def _vakter(event):
    rows = list(Shift.objects.filter(event=event).order_by("date", "start_time").values_list("id", "title"))
    return [r[0] for r in rows], {r[0]: _short(r[1]) for r in rows}


def _clashes(event):
    pairs = defaultdict(set)
    for a, b in ShiftConflict.objects.filter(event=event).values_list("shift_a_id", "shift_b_id"):
        pairs[a].add(b)
        pairs[b].add(a)
    return pairs


def _mine(event, user_ids):
    mine = defaultdict(set)
    for model in (ShiftSignup, Assignment, EventCheckIn):
        rows = model.objects.filter(event=event, user_id__in=user_ids, shift__isnull=False)
        for user_id, shift_id in rows.values_list("user_id", "shift_id"):
            mine[user_id].add(shift_id)
    return mine


def runs(ordered, mine):
    """The stretches of neighbouring vakter in `mine`, as lists of vakt ids."""
    found, current = [], []
    for shift_id in ordered:
        if shift_id in mine:
            current.append(shift_id)
        else:
            if current:
                found.append(current)
            current = []
    if current:
        found.append(current)
    return found


def around(shift, user_ids):
    """For each person, how many vakter in a row they are on counting this one,
    and which vakter they have that clash with it."""
    event = shift.event
    ordered, titles = _vakter(event)
    clashes = _clashes(event)
    mine = _mine(event, user_ids)
    result = {}
    for user_id in user_ids:
        have = mine[user_id] | {shift.pk}
        length = next((len(r) for r in runs(ordered, have) if shift.pk in r), 1)
        result[user_id] = {
            "in_a_row": length,
            "clashes": sorted(titles[s] for s in clashes[shift.pk] & mine[user_id] if s in titles),
        }
    return result


def breaches(event, users):
    """People among `users` who break the limit or are on two clashing vakter,
    each with a plain reason. [(user, reason)]"""
    ordered, titles = _vakter(event)
    clashes = _clashes(event)
    limit = event.max_consecutive_shifts
    mine = _mine(event, [u.pk for u in users])
    found = []
    for user in users:
        reasons = []
        for run in runs(ordered, mine[user.pk]):
            if limit and len(run) > limit:
                reasons.append(f"{len(run)} vakter på rad ({titles[run[0]]}–{titles[run[-1]]})")
        for shift_id in sorted(mine[user.pk], key=ordered.index):
            others = sorted((o for o in clashes[shift_id] & mine[user.pk] if ordered.index(o) > ordered.index(shift_id)), key=ordered.index)
            reasons += [f"{titles[shift_id]} og {titles[o]} kan ikke kombineres" for o in others]
        if reasons:
            found.append((user, "; ".join(reasons)))
    return found
