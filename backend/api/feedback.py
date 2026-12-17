"""Volunteers' feedback on their placement, and the sorting of it.

A volunteer sends a comment from the app about a vakt they have been told their placement on. The planners
read it in Planlegging. If the event has an AI chosen (api/ai), it sorts each comment in the background
and fills in a category, urgency, summary and a suggestion. It never changes a placement or answers the
volunteer: a person reads every one."""

import logging
import threading

from django.db import close_old_connections, transaction
from django.utils import timezone

from .ai import AIError, run_task
from .models import OppgaveSlot, PlacementFeedback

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
        feedback.save()
    except Exception:  # noqa: BLE001 -- a sorting problem must never lose the feedback itself
        log.warning("Could not sort feedback %s", feedback_id, exc_info=True)
    finally:
        close_old_connections()


def visible_to(event, user):
    """The feedback this person may read: the people running the planning see all of it, an oppgave leader
    only what is about an oppgave they lead."""
    queryset = PlacementFeedback.objects.filter(event=event).select_related("user", "shift", "oppgave_slot__skill")
    if event.is_checkin_staff(user):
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
    }


def handle(feedback, by, status, note):
    feedback.status = status
    feedback.handled_note = (note or "").strip()[:300]
    if status == PlacementFeedback.STATUS_NEW:
        feedback.handled_by, feedback.handled_at = None, None
    else:
        feedback.handled_by, feedback.handled_at = by, timezone.now()
    feedback.save()
