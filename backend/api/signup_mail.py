"""Mail from volunteers about their signup: to sign up, change or cancel a vakt or oppgave.

The AI reads such a mail and proposes concrete actions, picked from lists of the volunteer's own signups and the
oppgaver that still have room; a person then does them with one click. If the event is set to «selvstendig», the
AI also does avmeldinger and simple changes (one swap) itself, but only when the mail is clear, comes from the
address of exactly one registered volunteer, and concerns vakter that are still ahead. New signups always wait
for a click: capacity and who is placed where is for the planners.

Everything done goes through the same rules a volunteer meets when signing up themselves (a vakt that conflicts,
the most vakter in a row, capacity, the choice of oppgaver) and is all or nothing. The volunteer is always told
what was changed, and every change can be undone. The AI's ids are never trusted: they are checked against the
real lists before and after."""

import datetime
import logging

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from . import decisions, notices, signup_log
from .ai import AIError, run_task
from .models import Assignment, DonorMessage, EventCheckIn, OppgaveSlot, ShiftSignup, User, VaktDecision

log = logging.getLogger(__name__)

AUTO_MAX_ACTIONS = 4
MAX_AVAILABLE_LINES = 200
MONTHS = ["jan.", "feb.", "mars", "apr.", "mai", "juni", "juli", "aug.", "sep.", "okt.", "nov.", "des."]


class SignupRefused(Exception):
    """Something the rules, or what has changed since, do not allow. The text is shown to the person clicking."""


def match_volunteer(from_email):
    """The registered volunteer a mail is from: only when the address matches exactly one active person."""
    address = (from_email or "").strip()
    if not address:
        return None
    people = list(User.objects.filter(email__iexact=address, deleted_at__isnull=True)[:2])
    return people[0] if len(people) == 1 else None


def slot_label(slot):
    shift = slot.shift
    return (
        f"{shift.title} · {shift.date.day}. {MONTHS[shift.date.month - 1]} "
        f"{shift.start_time:%H:%M}–{shift.end_time:%H:%M} · {slot.skill.name}"
    )


def build_context(message, event, volunteer):
    from .donor_inbox import clean_body

    today = timezone.localdate()
    current = []
    if volunteer:
        mine = ShiftSignup.objects.filter(event=event, user=volunteer, shift__date__gte=today).select_related(
            "oppgave_slot__skill", "oppgave_slot__shift"
        )
        current = [s.oppgave_slot for s in mine]
    slots = list(
        OppgaveSlot.objects.filter(event=event, shift__date__gte=today)
        .select_related("shift", "skill")
        .annotate(n_signups=Count("signups", distinct=True))
        .order_by("shift__date", "shift__start_time", "skill__name")
    )
    available = [s for s in slots if not s.is_full][:MAX_AVAILABLE_LINES]
    return {
        "today": today.isoformat(),
        "known": volunteer is not None,
        "subject": message.subject,
        "body": clean_body(message.body),
        "current": "\n".join(f"id={s.id} · {slot_label(s)}" for s in current),
        "available": "\n".join(f"id={s.id} · {slot_label(s)}" for s in available),
        "current_ids": {s.id for s in current},
        "available_ids": {s.id for s in available},
    }


def route(message, event):
    """A mail the AI called «frivillig»: out of the donor inbox, to the signup list, matched to the volunteer, and
    planned (unless this event has switched it off)."""
    message.topic = DonorMessage.TOPIC_VOLUNTEER
    message.donor = None
    message.volunteer = match_volunteer(message.from_email)
    message.save(update_fields=["topic", "donor", "volunteer"])
    if event.signup_mail_mode != "off":
        plan(message, event)


def plan(message, event):
    """Ask the AI what the mail asks for and keep its proposal (checked against the real lists) on the message.
    Not once something has been done about it: a second reading must not wipe what was done, or do it again."""
    if message.signup_result:
        return
    context = build_context(message, event, message.volunteer)
    try:
        result = run_task(event, "plan_signup_message", context)
    except AIError:
        return
    data = result.data
    slots = {
        s.id: s
        for s in OppgaveSlot.objects.filter(id__in={a["slot_id"] for a in data["actions"]}).select_related("shift", "skill")
    }
    message.signup_plan = {
        "intent": data["intent"], "confidence": data["confidence"], "summary": data["summary"], "unclear": data["unclear"],
        "actions": [{**a, "label": slot_label(slots[a["slot_id"]])} for a in data["actions"] if a["slot_id"] in slots],
    }
    message.save(update_fields=["signup_plan"])
    if event.signup_mail_mode == "autonomous" and auto_eligible(message):
        try:
            apply(message, list(range(len(message.signup_plan["actions"]))), actor=None, auto=True)
        except SignupRefused as err:
            # Not done: it stays for a click, with the reason on it.
            message.signup_plan = {**message.signup_plan, "auto_refused": str(err)}
            message.save(update_fields=["signup_plan"])


def auto_eligible(message):
    """Clear enough, and small enough, for the AI to do without a click (see the module text)."""
    plan_ = message.signup_plan or {}
    actions = plan_.get("actions") or []
    if not (message.volunteer_id and plan_.get("confidence") == "hoy" and plan_.get("intent") in ("avmelding", "endring")):
        return False
    withdrawals = [a for a in actions if a["action"] == "withdraw"]
    signups = [a for a in actions if a["action"] == "signup"]
    if not withdrawals or len(actions) > AUTO_MAX_ACTIONS or len(signups) > 1:
        return False
    if plan_["intent"] == "avmelding" and signups:
        return False
    tomorrow = timezone.localdate() + datetime.timedelta(days=1)
    slots = OppgaveSlot.objects.filter(id__in=[a["slot_id"] for a in actions]).select_related("shift")
    return slots.count() == len({a["slot_id"] for a in actions}) and all(s.shift.date >= tomorrow for s in slots)


def _withdraw(volunteer, slot_id):
    slot = OppgaveSlot.objects.select_related("shift", "skill").get(pk=slot_id)
    deleted, _ = ShiftSignup.objects.filter(oppgave_slot=slot, user=volunteer).delete()
    if not deleted:
        raise SignupRefused(f"Er ikke lenger påmeldt: {slot_label(slot)}.")
    signup_log.record(volunteer, slot, "withdraw", "email")
    decisions.withdrawn(volunteer, slot)
    decisions.forget_placement(volunteer, slot.shift)
    return slot


def _signup(volunteer, slot_id):
    from .views import _conflicting_signup, _exceeds_consecutive_limit, _oppgave_choice_refusal

    slot = OppgaveSlot.objects.select_for_update(no_key=True).select_related("shift", "skill").get(pk=slot_id)
    label = slot_label(slot)
    if ShiftSignup.objects.filter(oppgave_slot=slot, user=volunteer).exists():
        raise SignupRefused(f"Er allerede påmeldt: {label}.")
    if slot.is_full:
        raise SignupRefused(f"Full: {label}.")
    if _conflicting_signup(volunteer, slot.shift):
        raise SignupRefused(f"Kan ikke kombineres med en vakt personen allerede er påmeldt: {label}.")
    if _exceeds_consecutive_limit(volunteer, slot.shift):
        raise SignupRefused(f"For mange vakter på rad: {label}.")
    refusal = _oppgave_choice_refusal(volunteer, slot)
    if refusal:
        raise SignupRefused(f"{label}: {refusal}")
    ShiftSignup.objects.create(oppgave_slot=slot, user=volunteer)
    signup_log.record(volunteer, slot, "signup", "email")
    decisions.received(volunteer, slot)
    return slot


def _run(volunteer, actions, reverse=False):
    """Do the actions, or undo them, all or nothing. Returns the lines to tell the volunteer."""
    lines = []
    for item in (reversed(actions) if reverse else actions):
        adds = (item["action"] == "signup") != reverse
        slot = _signup(volunteer, item["slot_id"]) if adds else _withdraw(volunteer, item["slot_id"])
        waiting = adds and VaktDecision.objects.filter(user=volunteer, shift=slot.shift_id, status=VaktDecision.WAITING).exists()
        said = "Vi har mottatt påmeldingen din (venter på godkjenning)" if waiting else "Du er meldt på" if adds else "Du er meldt av"
        lines.append(f"{said}: {slot_label(slot)}")
    return lines


def _tell(event, volunteer, lines, undone=False):
    notices._tell(
        event, [volunteer],
        lines + ["Hvis dette ikke stemmer, svar på denne e-posten eller skriv til post@alternativjul.no."],
        "Vi har tilbakeført endringen i påmeldingen din." if undone else "Påmeldingen din er endret etter e-posten din.",
    )


def _refuse_leaving(volunteer, actions):
    """Where a signup is binding, the AI doesn't take anyone off a vakt on its own: that is for a planner to
    answer. Raising rolls everything back."""
    ids = [a["slot_id"] for a in actions if a["action"] == "withdraw"]
    for slot in OppgaveSlot.objects.filter(pk__in=ids).select_related("shift__event"):
        if slot.shift.event.cancel_needs_approval and not ShiftSignup.objects.filter(user=volunteer, shift=slot.shift).exists():
            raise SignupRefused("Påmeldingen er bindende, så en avmelding må godkjennes av en arrangør.")


def apply(message, indexes, actor, auto=False):
    """Do the chosen actions of the plan. All or nothing: if one is refused, nothing changes and SignupRefused
    says why. The volunteer is told."""
    actions = (message.signup_plan or {}).get("actions") or []
    chosen = [actions[i] for i in sorted(set(indexes)) if isinstance(i, int) and 0 <= i < len(actions)]
    if not chosen:
        raise SignupRefused("Ingen handlinger er valgt.")
    volunteer = message.volunteer
    if volunteer is None:
        raise SignupRefused("Avsenderen er ikke en registrert frivillig, så ingenting kan gjøres herfra.")
    if (message.signup_result or {}).get("applied_at") and not message.signup_result.get("undone"):
        raise SignupRefused("Dette er allerede gjort.")
    with transaction.atomic():
        User.objects.select_for_update(no_key=True).get(pk=volunteer.pk)
        lines = _run(volunteer, chosen)
        if auto:
            _refuse_leaving(volunteer, chosen)
        now = timezone.now()
        message.signup_result = {
            "applied_at": now.isoformat(), "auto": auto, "by": actor.id if actor else None,
            "actions": [{"action": a["action"], "slot_id": a["slot_id"], "label": a["label"]} for a in chosen],
            "undone": False,
        }
        message.status = DonorMessage.STATUS_HANDLED
        message.handled_by, message.handled_at = actor, now
        message.save(update_fields=["signup_result", "status", "handled_by", "handled_at"])
        first = OppgaveSlot.objects.select_related("event").get(pk=chosen[0]["slot_id"])
        _tell(first.event, volunteer, lines)
    return message.signup_result


def undo(message, actor):
    """Take back what apply did (all or nothing), tell the volunteer, and put the mail back as new."""
    result = message.signup_result or {}
    if not result.get("applied_at") or result.get("undone"):
        raise SignupRefused("Det er ikke noe å angre.")
    volunteer = message.volunteer
    if volunteer is None:
        raise SignupRefused("Frivilligen finnes ikke lenger.")
    with transaction.atomic():
        User.objects.select_for_update(no_key=True).get(pk=volunteer.pk)
        lines = _run(volunteer, result["actions"], reverse=True)
        message.signup_result = {**result, "undone": True, "undone_at": timezone.now().isoformat(), "undone_by": actor.id if actor else None}
        message.status, message.handled_by, message.handled_at = DonorMessage.STATUS_NEW, None, None
        message.save(update_fields=["signup_result", "status", "handled_by", "handled_at"])
        first = OppgaveSlot.objects.select_related("event").get(pk=result["actions"][0]["slot_id"])
        _tell(first.event, volunteer, lines, undone=True)
    return message.signup_result
