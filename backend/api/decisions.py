"""Godkjenn, avslå, kanseller: the planners' answer to a signup, one vakt at a time.

A signup from the website, the app or e-mail waits («venter») until someone approves it, and only approved ones count
in planning, at the door and as absences. Denying or cancelling takes the signups away, so nothing else has to know
about it, and keeps what was wished for so the answer can be turned around.

No row for a (person, vakt) means approved: the signups from before this existed, imports and practice data."""

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from . import notices
from .models import (
    Assignment, EventCheckIn, OppgaveSlot, PublishedPlacement, Shift, ShiftSignup, SignupLog, User, VaktDecision,
)

APPROVE, DENY, CANCEL = "approve", "deny", "cancel"
# The answers to a volunteer's request to be taken off.
RELEASE, KEEP = "release", "keep"
CANCEL_NEEDS_REQUEST = "Påmeldingen er bindende. Be om å bli meldt av på «Min side» på nettsiden, med en melding om hvorfor."
_STATUS_OF = {APPROVE: VaktDecision.APPROVED, DENY: VaktDecision.DENIED, CANCEL: VaktDecision.CANCELLED}
_REFUSED = (VaktDecision.DENIED, VaktDecision.CANCELLED)
# A no answers a question still open; what has been approved is called off instead. Held here too, so that a page
# that is out of date never tells an approved person «we can't take you».
_ANSWERS = {APPROVE: (VaktDecision.WAITING, *_REFUSED), DENY: (VaktDecision.WAITING,), CANCEL: (VaktDecision.APPROVED,)}


def approved_only(signups):
    """The signups among these that someone has said yes to."""
    waiting = VaktDecision.objects.filter(status=VaktDecision.WAITING, shift=OuterRef("shift"), user=OuterRef("user"))
    return signups.exclude(Exists(waiting))


def statuses(**filters):
    """{(user id, vakt id): status} for the rows there are."""
    return {(u, s): status for u, s, status in VaktDecision.objects.filter(**filters).values_list("user_id", "shift_id", "status")}


def received(user, slot):
    """A volunteer signed up for this oppgave (it is saved already): does their vakt now wait for an answer?"""
    row = VaktDecision.objects.filter(user=user, shift=slot.shift_id).first()
    if row is None:
        # Already on this vakt without a row: approved from before, and another oppgave on it changes nothing.
        if not ShiftSignup.objects.filter(user=user, shift=slot.shift_id).exclude(oppgave_slot=slot).exists():
            VaktDecision.objects.create(user=user, shift_id=slot.shift_id, event_id=slot.event_id)
    elif row.status in _REFUSED:  # asking again after a no is a new question
        row.status, row.wishes, row.message, row.decided_by, row.decided_at = VaktDecision.WAITING, [], "", None, None
        row.cancel_reason, row.cancel_requested_at = "", None
        row.save()


def withdrawn(user, slot):
    """A volunteer took an oppgave back (it is gone already). Once nothing is left on the vakt, a question not yet
    answered falls away; a yes is remembered, so swapping one oppgave for another doesn't ask again."""
    if ShiftSignup.objects.filter(user=user, shift=slot.shift_id).exists():
        return
    row = VaktDecision.objects.filter(user=user, shift=slot.shift_id).first()
    if row is None:
        VaktDecision.objects.create(user=user, shift_id=slot.shift_id, event_id=slot.event_id, status=VaktDecision.APPROVED)
    elif row.status == VaktDecision.WAITING:
        row.delete()
    elif row.cancel_requested_at:  # they could take themselves off after all
        row.cancel_requested_at = None
        row.save(update_fields=["cancel_requested_at"])


def forget_placement(user, shift):
    """After someone has left: with nothing left on this vakt, the placement and what they were told about it go
    too, so they get no notice about it at the next publish."""
    mine = {"shift": shift, "user": user}
    if not ShiftSignup.objects.filter(**mine).exists() and not EventCheckIn.objects.filter(**mine).exists():
        Assignment.objects.filter(**mine).delete()
        PublishedPlacement.objects.filter(**mine).delete()


def _log(event_id, user, shift, action, source):
    SignupLog.objects.create(event_id=event_id, user=user, shift=shift, action=action, source=source, label=vakt_label(shift))


def ask_to_cancel(user, shift, reason, source):
    """The volunteer asks to be taken off a vakt. They stay on it until someone answers."""
    row, _ = VaktDecision.objects.get_or_create(
        user=user, shift=shift, defaults={"event_id": shift.event_id, "status": VaktDecision.APPROVED}
    )
    row.cancel_reason, row.cancel_requested_at = reason, timezone.now()
    row.save(update_fields=["cancel_reason", "cancel_requested_at"])
    _log(shift.event_id, user, shift, "request", source)
    return row


def retract(user, shift, source):
    row = VaktDecision.objects.filter(user=user, shift=shift, cancel_requested_at__isnull=False).first()
    if row is None:
        return False
    row.cancel_reason, row.cancel_requested_at = "", None
    row.save(update_fields=["cancel_reason", "cancel_requested_at"])
    _log(shift.event_id, user, shift, "retract", source)
    return True


def _take_off(user, shift, row):
    """Remove the signups and the placement, remembering what was wished for so it can be turned around."""
    signups = ShiftSignup.objects.filter(user=user, shift=shift)
    # In the order they were ticked, so turning it around restores the priorities.
    row.wishes = list(signups.order_by("created_at", "pk").values_list("oppgave_slot_id", flat=True))
    signups.delete()
    Assignment.objects.filter(user=user, shift=shift).delete()


def answer_request(event, volunteer, shift_ids, action, message, by):
    """RELEASE takes them off, KEEP leaves them on; either way they are told. Returns the vakter answered."""
    message = (message or "").strip()
    answered = []
    with transaction.atomic():
        User.objects.select_for_update(no_key=True).get(pk=volunteer.pk)
        for shift in Shift.objects.filter(event=event, pk__in=shift_ids).order_by("date", "start_time"):
            row = VaktDecision.objects.filter(user=volunteer, shift=shift, cancel_requested_at__isnull=False).first()
            if row is None:
                continue
            if action == RELEASE:
                _take_off(volunteer, shift, row)
                PublishedPlacement.objects.filter(user=volunteer, shift=shift).delete()  # they are told here
                row.status = VaktDecision.CANCELLED
            row.cancel_requested_at = None
            row.message, row.decided_by, row.decided_at = message, by, timezone.now()
            row.save()
            _log(event.pk, volunteer, shift, CANCEL if action == RELEASE else KEEP, "admin")
            answered.append(shift)
        if answered:
            _tell(event, volunteer, answered, action, message)
    return [shift.pk for shift in answered]


def vakt_label(shift):
    from .signup_mail import MONTHS

    return f"{shift.title} · {shift.date.day}. {MONTHS[shift.date.month - 1]} {shift.start_time:%H:%M}–{shift.end_time:%H:%M}"


def decide(event, volunteer, shift_ids, action, message, by):
    """Answer a person's signup for these vakter and tell them. Returns the ids of the vakter that changed."""
    status = _STATUS_OF[action]
    message = (message or "").strip()
    changed = []
    with transaction.atomic():
        User.objects.select_for_update(no_key=True).get(pk=volunteer.pk)  # the same lock a signup takes
        for shift in Shift.objects.filter(event=event, pk__in=shift_ids).order_by("date", "start_time"):
            row = VaktDecision.objects.filter(user=volunteer, shift=shift).first()
            signups = ShiftSignup.objects.filter(user=volunteer, shift=shift)
            current = row.status if row else (VaktDecision.APPROVED if signups.exists() else None)
            if current not in _ANSWERS[action]:
                continue
            row = row or VaktDecision(user=volunteer, shift=shift, event=event)
            if status == VaktDecision.APPROVED:
                if current in _REFUSED:
                    slots = OppgaveSlot.objects.filter(shift=shift).select_related("shift").in_bulk(row.wishes)
                    for pk in row.wishes:  # one by one, so the priorities come out as they were
                        if pk in slots:
                            ShiftSignup.objects.get_or_create(oppgave_slot=slots[pk], user=volunteer)
                    row.wishes = []
            else:
                _take_off(volunteer, shift, row)
                row.cancel_requested_at = None
            row.status, row.message, row.decided_by, row.decided_at = status, message, by, timezone.now()
            row.save()
            SignupLog.objects.create(
                event=event, user=volunteer, shift=shift, action=action, source="admin", label=vakt_label(shift)
            )
            changed.append(shift)
        if changed:
            _tell(event, volunteer, changed, action, message)
    return [shift.pk for shift in changed]


def _tell(event, volunteer, shifts, action, message):
    first = {
        APPROVE: "Påmeldingen din er godkjent",
        DENY: "Vi kan dessverre ikke ta deg imot",
        CANCEL: "Påmeldingen din er kansellert",
        RELEASE: "Du er meldt av",
        KEEP: "Du står fortsatt på vakten",
    }[action]
    lines = [f"{first}: {vakt_label(shift)}" for shift in shifts]
    if action == APPROVE:
        lines.append("Hvilken oppgave du får, bestemmes i planleggingen og kan endre seg. Du får beskjed når planen er klar.")
    if message:
        lines.append(f"Melding fra arrangøren: {message}")
    notices._tell(event, [volunteer], lines, f"{first}. Se e-posten din eller appen.", title="Påmeldingen din", kind="signup")
