"""Who signed up for what, who took it back, and where it came from -- and the list of everyone's signups that
the planners read («Påmeldinger»).

The signups themselves are ShiftSignup rows, which disappear when withdrawn; the log is what remains. Nothing here
decides anything."""

from .choices import choice_numbers, in_priority_order
from .models import ShiftSignup, SignupLog, X1Signup

HISTORY_SHOWN = 40


def record(user, slot, action, source):
    """action: "signup" or "withdraw". source: web, app, email or import."""
    from .signup_mail import slot_label

    SignupLog.objects.create(
        event_id=slot.event_id, user=user, shift=slot.shift, action=action, source=source, label=slot_label(slot)
    )


def history(user, event=None):
    """What a person has done, newest first; for one arrangement, or all of them."""
    rows = SignupLog.objects.filter(user=user)
    if event is not None:
        rows = rows.filter(event=event)
    return [_entry(row) for row in rows.order_by("-created_at", "-id")[:HISTORY_SHOWN]]


def _entry(row):
    return {"at": row.created_at, "action": row.action, "source": row.source, "label": row.label, "event": row.event_id}


def everyone(event):
    """Each person with what they want now (vakt by vakt, choices in priority order) and what they have done,
    whoever did something last first. Three reads, however many people."""
    signups = list(
        ShiftSignup.objects.filter(event=event, user__deleted_at__isnull=True).select_related("user", "shift", "oppgave_slot__skill")
    )
    logs = list(SignupLog.objects.filter(event=event, user__deleted_at__isnull=True).select_related("user").order_by("-created_at", "-id"))
    leaders = set(X1Signup.objects.filter(event=event).values_list("user_id", flat=True))
    numbers = choice_numbers(signups)

    people = {}

    def person(user):
        return people.setdefault(
            user.pk,
            {
                "user": user.pk,
                "name": user.get_full_name().strip() or user.email or user.username,
                "email": user.email,
                "phone": user.phone or "",
                "last_at": None,
                "sources": set(),
                "x1": user.pk in leaders,
                "vakter": {},
                "history": [],
            },
        )

    for signup in in_priority_order(signups):
        row = person(signup.user)
        shift = signup.shift
        vakt = row["vakter"].setdefault(
            shift.pk,
            {"shift": shift.pk, "title": shift.title, "date": shift.date, "start_time": shift.start_time,
             "end_time": shift.end_time, "choices": [], "fallback": False},
        )
        if signup.oppgave_slot.skill.is_flexible:
            vakt["fallback"] = True
        else:
            vakt["choices"].append({"choice": numbers[signup.pk], "name": signup.oppgave_slot.skill.name})
        if row["last_at"] is None or signup.created_at > row["last_at"]:
            row["last_at"] = signup.created_at
    for log in logs:  # newest first
        row = person(log.user)
        row["sources"].add(log.source)
        if row["last_at"] is None or log.created_at > row["last_at"]:
            row["last_at"] = log.created_at
        if len(row["history"]) < HISTORY_SHOWN:
            row["history"].append(_entry(log))

    for row in people.values():
        row["vakter"] = sorted(row["vakter"].values(), key=lambda v: (v["date"], v["start_time"]))
        row["sources"] = sorted(row["sources"])
    return sorted(people.values(), key=lambda p: (p["last_at"] is not None, p["last_at"]), reverse=True)
