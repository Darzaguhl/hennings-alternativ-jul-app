"""Volunteers' feedback on their placement, and the sorting of it.

A volunteer sends a comment from the app about a vakt they have been told their placement on. The planners
read it in Planlegging. If the event has an AI chosen (api/ai), it sorts each comment in the background
and fills in a category, urgency, summary and a suggestion. It never changes a placement or answers the
volunteer: a person reads every one."""

import datetime
import logging
import threading

from django.db import close_old_connections, transaction
from django.utils import timezone

from .ai import AIError, run_task
from .models import OppgaveSlot, PlacementFeedback, PublishedPlacement

log = logging.getLogger(__name__)


def start_sorting(feedback):
    """Sort it in the background once the request that made it has been committed."""
    transaction.on_commit(lambda: threading.Thread(target=_sort, args=(feedback.pk,), daemon=True).start())


def _sort(feedback_id):
    try:
        feedback = PlacementFeedback.objects.select_related("event", "shift", "oppgave_slot__skill").get(pk=feedback_id)
        slots = OppgaveSlot.objects.filter(shift=feedback.shift, skill__is_flexible=False).select_related("skill")
        context = {
            "message": feedback.message,
            "shift": feedback.shift.title,
            "oppgave": feedback.oppgave_slot.skill.name if feedback.oppgave_slot else "(ukjent)",
            "oppgaver": sorted({s.skill.name for s in slots}),
        }
        try:
            result = run_task(feedback.event, "classify_feedback", context)
        except AIError as err:
            feedback.ai_status = PlacementFeedback.AI_OFF if err.code in ("disabled", "not_configured") else PlacementFeedback.AI_FAILED
            feedback.save(update_fields=["ai_status"])
            return
        data = result.data
        feedback.ai_status = PlacementFeedback.AI_DONE
        feedback.ai_category = data["category"]
        feedback.ai_urgency = data["urgency"]
        feedback.ai_summary = data["summary"]
        feedback.ai_suggestion = data["suggestion"]
        feedback.ai_wished_oppgave = data["wished_oppgave"] or ""
        feedback.ai_model = result.model
        # Only what the sorting wrote: a person may have answered while it was at work.
        feedback.save(update_fields=[
            "ai_status", "ai_category", "ai_urgency", "ai_summary", "ai_suggestion", "ai_wished_oppgave", "ai_model",
        ])
    except Exception:  # noqa: BLE001 -- a sorting problem must never lose the feedback itself
        log.warning("Could not sort feedback %s", feedback_id, exc_info=True)
    finally:
        close_old_connections()


def visible_to(event, user):
    """The feedback this person may read: the people running the planning see all of it, an oppgave leader
    only what is about an oppgave they lead."""
    queryset = PlacementFeedback.objects.filter(event=event).select_related(
        "event", "user", "shift", "oppgave_slot__skill", "replied_by", "read_by"
    )
    if event.can_run(user):
        return queryset
    return queryset.filter(oppgave_slot__leaders=user)


def as_dict(feedback):
    from .placement import _name

    return {
        "id": feedback.pk,
        "created_at": feedback.created_at,
        "status": feedback.status,
        "message": feedback.message,
        "volunteer": {"id": feedback.user_id, "name": _name(feedback.user) or "Uten navn"},
        "shift": {"id": feedback.shift_id, "title": feedback.shift.title, "date": feedback.shift.date},
        "oppgave": feedback.oppgave_slot.skill.name if feedback.oppgave_slot else None,
        "ai": {
            "status": feedback.ai_status,
            "category": feedback.ai_category,
            "urgency": feedback.ai_urgency,
            "summary": feedback.ai_summary,
            "suggestion": feedback.ai_suggestion,
            "wished_oppgave": feedback.ai_wished_oppgave,
        },
        "handled_note": feedback.handled_note,
        "event": {"id": feedback.event_id, "title": feedback.event.title},
        "reply": {
            "text": feedback.reply,
            "at": feedback.replied_at,
            "by": _name(feedback.replied_by) if feedback.replied_by else None,
        } if feedback.replied_at else None,
        "read": {
            "at": feedback.read_at,
            "by": _name(feedback.read_by) if feedback.read_by else None,
        } if feedback.read_at else None,
        # Whether marking it done sends them word that it has been read.
        "tells_read": feedback.event.feedback_tell_read,
    }


def handle(feedback, by, status, note):
    feedback.status = status
    feedback.handled_note = (note or "").strip()[:300]
    if status == PlacementFeedback.STATUS_NEW:
        feedback.handled_by, feedback.handled_at = None, None
    else:
        feedback.handled_by, feedback.handled_at = by, timezone.now()
    feedback.save(update_fields=["status", "handled_note", "handled_by", "handled_at"])
    if status == PlacementFeedback.STATUS_HANDLED and feedback.event.feedback_tell_read:
        mark_read(feedback, by)


def mark_read(feedback, by):
    """Tell the volunteer that their tilbakemelding has been read: in «Beskjeder» and as an app alert, once.
    Nothing is sent once it is answered, to whoever wrote it about their own, or in an øvelse."""
    from .notices import tell_read

    if by.pk == feedback.user_id:
        return
    # One update that only takes the first time, so two planners opening it send one message.
    taken = PlacementFeedback.objects.filter(pk=feedback.pk, read_at__isnull=True, replied_at__isnull=True).update(
        read_at=timezone.now(), read_by=by,
    )
    if taken:
        feedback.refresh_from_db()
        tell_read(feedback)


def mine(event, user):
    """What this person has written about their placements on the event, newest first, as they see it: «read» once
    it has been dealt with, and the answer if there is one. Never the planners' own note or the AI's sorting."""
    rows = PlacementFeedback.objects.filter(event=event, user=user).order_by("-created_at", "-pk")
    return [
        {
            "id": f.pk,
            "shift": f.shift_id,
            "at": f.created_at,
            "message": f.message,
            "read": f.status != PlacementFeedback.STATUS_NEW or f.read_at is not None,
            "reply": {"text": f.reply, "at": f.replied_at} if f.replied_at else None,
        }
        for f in rows
    ]


def reply(feedback, by, text):
    """Answer the volunteer, by e-mail and in their «Beskjeder» (and as an app alert), and mark it dealt with.
    Once per piece of feedback. Returns None, or a message saying why it was not sent. An øvelse tells nobody."""
    from .notices import tell_reply

    text = str(text or "").strip()
    if not 1 <= len(text) <= 500:
        return "Skriv et svar på inntil 500 tegn."
    now = timezone.now()
    # One update that only takes if nobody has answered, so two planners cannot both send.
    taken = PlacementFeedback.objects.filter(pk=feedback.pk, replied_at__isnull=True).update(
        reply=text, replied_by=by, replied_at=now,
        status=PlacementFeedback.STATUS_HANDLED, handled_by=by, handled_at=now,
    )
    if not taken:
        return "Denne er allerede besvart."
    feedback.refresh_from_db()
    tell_reply(feedback)
    return None


MAX_PER_DAY = 20


def over_the_daily_limit(event, user):
    since = timezone.now() - datetime.timedelta(days=1)
    return PlacementFeedback.objects.filter(event=event, user=user, created_at__gte=since).count() >= MAX_PER_DAY


def submit(event, user, shift_id, message):
    """A volunteer's feedback on a placement they were told (from the app or from «Min plan»). Returns
    (feedback, None), or (None, a message to show them). Sorting starts in the background."""
    message = str(message or "").strip()
    if not 1 <= len(message) <= 1000:
        return None, "Skriv en tilbakemelding på inntil 1000 tegn."
    placement = PublishedPlacement.objects.filter(
        event=event, user=user, shift_id=shift_id, oppgave_slot__isnull=False
    ).first()
    if placement is None:
        return None, "Du har ingen publisert plassering på denne vakten."
    created = PlacementFeedback.objects.create(
        event=event, user=user, shift=placement.shift, oppgave_slot=placement.oppgave_slot, message=message
    )
    start_sorting(created)
    return created, None
