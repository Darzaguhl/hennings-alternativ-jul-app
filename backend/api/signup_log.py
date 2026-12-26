"""Who signed up for what, who took it back, and where it came from -- and the list of everyone's signups that
the planners read («Påmeldinger»).

The signups themselves are ShiftSignup rows, which disappear when withdrawn; the log is what remains. Nothing here
decides anything."""

from django.utils import timezone

from .choices import choice_numbers, in_priority_order
from .models import Event, OppgaveSlot, ShiftSignup, SignupLog, SignupNote, VaktDecision, X1Signup
from .standing import STATUS_ATTENDED, STATUS_WALK_IN, attendance_records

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


def _stamp(row, when, *, signed_up):
    if row["last_at"] is None or when > row["last_at"]:
        row["last_at"] = when
    # The first signup: the log keeps it even when the signup itself has been taken away or brought back.
    if signed_up and (row["first_at"] is None or when < row["first_at"]):
        row["first_at"] = when


def _age(user, today):
    born = user.birthdate
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day)) if born else None


def _add_records(event, people):
    """Earlier arrangements: how many they signed up for, and how many vakter they turned up to."""
    earlier = list(Event.objects.filter(is_rehearsal=False).exclude(pk=event.pk).values_list("pk", flat=True))
    signed = {}
    for record in attendance_records(earlier):
        row = people.get(record["user"])
        if row is None or record["status"] == STATUS_WALK_IN:
            continue
        signed.setdefault(record["user"], set()).add(record["event"])
        if record["status"] == STATUS_ATTENDED:
            row["record"]["attended"] += 1
    for user_id, events in signed.items():
        people[user_id]["record"]["events"] = len(events)


def everyone(event):
    """Each person with what they want now (vakt by vakt, choices in priority order), the answer each vakt has had,
    and what has happened, whoever did something last first. The same few reads however many people."""
    today = timezone.localdate()
    signups = list(
        ShiftSignup.objects.filter(event=event, user__deleted_at__isnull=True).select_related("user", "shift", "oppgave_slot__skill")
    )
    logs = list(SignupLog.objects.filter(event=event, user__deleted_at__isnull=True).select_related("user").order_by("-created_at", "-id"))
    leaders = set(X1Signup.objects.filter(event=event).values_list("user_id", flat=True))
    numbers = choice_numbers(signups)
    decisions = list(VaktDecision.objects.filter(event=event, user__deleted_at__isnull=True).select_related("user", "shift"))
    answers = {(d.user_id, d.shift_id): d for d in decisions}
    notes = dict(SignupNote.objects.filter(event=event).values_list("user_id", "comment"))
    refused = [d for d in decisions if d.status in (VaktDecision.DENIED, VaktDecision.CANCELLED)]
    slots = {
        slot.pk: slot
        for slot in OppgaveSlot.objects.filter(pk__in=[pk for d in refused for pk in d.wishes]).select_related("skill")
    }

    people = {}

    def vakt_of(row, shift, decision):
        return row["vakter"].setdefault(
            shift.pk,
            {
                "shift": shift.pk, "title": shift.title, "date": shift.date, "start_time": shift.start_time,
                "end_time": shift.end_time, "choices": [], "fallback": False,
                "status": decision.status if decision else VaktDecision.APPROVED,
                "message": decision.message if decision else "",
                "cancel_reason": decision.cancel_reason if decision else "",
                "cancel_requested_at": decision.cancel_requested_at if decision else None,
            },
        )

    def person(user):
        return people.setdefault(
            user.pk,
            {
                "user": user.pk,
                "name": user.get_full_name().strip() or user.email or user.username,
                "email": user.email,
                "phone": user.phone or "",
                "age": _age(user, today),
                "qualifications": user.experience_notes,
                "about": user.about,
                "note": notes.get(user.pk, ""),
                "record": {"events": 0, "attended": 0},
                "first_at": None,  # when they first signed up
                "last_at": None,  # the latest thing that happened
                "sources": set(),
                "x1": user.pk in leaders,
                "vakter": {},
                "history": [],
            },
        )

    for signup in in_priority_order(signups):
        row = person(signup.user)
        shift = signup.shift
        vakt = vakt_of(row, shift, answers.get((signup.user_id, shift.pk)))
        if signup.oppgave_slot.skill.is_flexible:
            vakt["fallback"] = True
        else:
            vakt["choices"].append({"choice": numbers[signup.pk], "name": signup.oppgave_slot.skill.name})
        _stamp(row, signup.created_at, signed_up=True)
    for decision in refused:  # the signups are gone: what was wished for is kept on the answer
        vakt = vakt_of(person(decision.user), decision.shift, decision)
        ranked = 0
        for slot in (slots[pk] for pk in decision.wishes if pk in slots):
            if slot.skill.is_flexible:
                vakt["fallback"] = True
            else:
                ranked += 1
                vakt["choices"].append({"choice": ranked, "name": slot.skill.name})
    for log in logs:  # newest first
        row = person(log.user)
        row["sources"].add(log.source)
        _stamp(row, log.created_at, signed_up=log.action == "signup")
        if len(row["history"]) < HISTORY_SHOWN:
            row["history"].append(_entry(log))

    _add_records(event, people)
    for row in people.values():
        row["vakter"] = sorted(row["vakter"].values(), key=lambda v: (v["date"], v["start_time"]))
        row["sources"] = sorted(row["sources"])
    return sorted(people.values(), key=lambda p: (p["last_at"] is not None, p["last_at"]), reverse=True)
