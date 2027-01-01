"""Publishing the plan to the volunteers.

Planning is a draft: placements (Assignment) change as planners move people about. «Publiser» tells
the volunteers, by e-mail and, for those with the app, a notification. What was last told is kept as a
PublishedPlacement per person per vakt, so a later publish only sends the differences: new
placements, changed ones and removed ones. Vakter that are over are left alone.

Who leads an oppgave is not part of it: a volunteer is told their leader when they check in."""

import logging
import threading
from dataclasses import dataclass

from django.db import close_old_connections, transaction
from django.utils import timezone

from . import plan_link, push
from .checkin import describe, window_times
from .email import send_placement_emails
from .models import Assignment, Event, PlacementPublication, PublishedPlacement

log = logging.getLogger(__name__)

WEEKDAYS = ["mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag"]
MONTHS = ["januar", "februar", "mars", "april", "mai", "juni", "juli", "august", "september", "oktober", "november", "desember"]


@dataclass
class Change:
    user_id: int
    shift_id: int
    before: int | None  # oppgave slot they were told, or None
    after: int | None  # oppgave slot they are on now, or None


def when(shift):
    """«lørdag 20. desember kl. 13:00–18:00»."""
    d = shift.date
    return (
        f"{WEEKDAYS[d.weekday()]} {d.day}. {MONTHS[d.month - 1]} "
        f"kl. {shift.start_time.strftime('%H:%M')}–{shift.end_time.strftime('%H:%M')}"
    )


def diff(event):
    """What has changed since the plan was last published: (new, changed, removed) as lists of Change."""
    today = timezone.localdate()
    now = {
        (a.user_id, a.shift_id): a.oppgave_slot_id
        for a in Assignment.objects.filter(event=event, shift__date__gte=today)
    }
    told = {
        (p.user_id, p.shift_id): p.oppgave_slot_id
        for p in PublishedPlacement.objects.filter(event=event, shift__date__gte=today)
    }
    new = [Change(u, s, None, slot) for (u, s), slot in now.items() if (u, s) not in told]
    changed = [Change(u, s, told[(u, s)], slot) for (u, s), slot in now.items() if (u, s) in told and told[(u, s)] != slot]
    removed = [Change(u, s, slot, None) for (u, s), slot in told.items() if (u, s) not in now]
    return new, changed, removed


def unpublished_by_shift(event):
    """How many people's placement on each vakt has not been published yet."""
    counts = {}
    for group in diff(event):
        for change in group:
            counts[change.shift_id] = counts.get(change.shift_id, 0) + 1
    return counts


def _messages(event, groups):
    """One message per person, with a line for each of their vakter that changed."""
    from .models import OppgaveSlot, Shift, User

    changes = [c for group in groups for c in group]
    slots = OppgaveSlot.objects.filter(
        pk__in=({c.before for c in changes} | {c.after for c in changes}) - {None}
    ).select_related("skill")
    slot_name = {s.pk: s.skill.name for s in slots}
    shifts = {s.pk: s for s in Shift.objects.filter(pk__in={c.shift_id for c in changes}).select_related("event")}
    users = {u.pk: u for u in User.objects.filter(pk__in={c.user_id for c in changes})}
    by_user = {}
    for c in sorted(changes, key=lambda c: (shifts[c.shift_id].date, shifts[c.shift_id].start_time)):
        shift = shifts[c.shift_id]
        if c.after is None:
            line = f"Du er ikke lenger satt opp på {shift.title} ({when(shift)})."
            kind = "removed"
        elif c.before is None:
            line = (
                f"{shift.title} ({when(shift)}): du er satt opp på {slot_name.get(c.after, 'en oppgave')}. "
                f"Innsjekk {describe(window_times(shift))}."
            )
            kind = "new"
        else:
            line = (
                f"{shift.title} ({when(shift)}): endret, du er nå på {slot_name.get(c.after, 'en oppgave')}"
                f" (var {slot_name.get(c.before, 'en annen oppgave')})."
            )
            kind = "changed"
        by_user.setdefault(c.user_id, []).append((kind, line, slot_name.get(c.after)))
    out = []
    for user_id, lines in by_user.items():
        user = users[user_id]
        out.append(
            {
                "user": user,
                "to": user.email,
                "first_name": user.first_name,
                "lines": [text for _, text, _ in lines],
                "kinds": {kind for kind, _, _ in lines},
                "push_body": lines[0][1],
            }
        )
    return out


def publish(event, by):
    """Tell everyone what has changed since last time and remember it. Returns the PlacementPublication,
    or None when there is nothing to publish. The e-mails go out in the background."""
    with transaction.atomic():
        # One publish at a time: a second press waits, then finds nothing left to send.
        Event.objects.select_for_update(no_key=True).get(pk=event.pk)
        groups = diff(event)
        new, changed, removed = groups
        if not (new or changed or removed):
            return None
        messages = _messages(event, groups)
        for change in new + changed:
            PublishedPlacement.objects.update_or_create(
                user_id=change.user_id,
                shift_id=change.shift_id,
                defaults={"event": event, "oppgave_slot_id": change.after, "published_at": timezone.now()},
            )
        for change in removed:
            PublishedPlacement.objects.filter(user_id=change.user_id, shift_id=change.shift_id).delete()
        publication = PlacementPublication.objects.create(
            event=event,
            published_by=by,
            new_count=len(new),
            changed_count=len(changed),
            removed_count=len(removed),
            recipients=len(messages),
        )
        app_links = [(name, url) for name, url in (("iPhone", event.app_ios_url), ("Android", event.app_android_url)) if url]
        for m in messages:
            m["app_links"] = app_links
            m["link"] = plan_link.issue(event, m["user"]) if m["to"] else None
            push.notify(
                [m["user"]], "Oppdatering i planen din", m["push_body"], {"type": "placement"}, lines=m["lines"]
            )
        transaction.on_commit(lambda: threading.Thread(target=_send, args=(publication.pk, messages), daemon=True).start())
    if event.is_rehearsal:
        # Nothing is sent from an øvelse, so show what each made-up person would have got, with their «Min plan» link.
        publication.practice_links = [
            {"name": f"{m['user'].first_name} {m['user'].last_name}".strip(), "link": m.get("link"), "lines": m["lines"]}
            for m in messages
        ]
    return publication


def _send(publication_id, messages):
    try:
        sent = send_placement_emails(
            [
                {
                    "to": m["to"], "first_name": m["first_name"], "lines": m["lines"], "kinds": m["kinds"],
                    "link": m.get("link"), "app_links": m.get("app_links"),
                }
                for m in messages
                if m["to"]
            ]
        )
        PlacementPublication.objects.filter(pk=publication_id).update(emailed=sent)
    except Exception:  # noqa: BLE001 -- never let a send problem break the publish that caused it
        log.warning("Could not send the placement e-mails", exc_info=True)
    finally:
        close_old_connections()


def told(event, user, *, exclude_shifts=()):
    """What this person has been told: their published placements on vakter still to come, soonest first.
    Not the live plan (a draft until it is published), and without who leads, which they hear on check-in."""
    def check_in(shift):
        opens, closes = window_times(shift)
        return {"checkin_opens": opens, "checkin_closes": closes}

    return [
        {
            **check_in(p.shift),
            "shift": p.shift_id,
            "shift_title": p.shift.title,
            "date": p.shift.date,
            "start_time": p.shift.start_time,
            "end_time": p.shift.end_time,
            "meal_start": p.shift.meal_start,
            "meal_end": p.shift.meal_end,
            "meal_note": p.shift.meal_note,
            "skill": p.oppgave_slot.skill_id,
            "skill_name": p.oppgave_slot.skill.name,
            "instructions": p.oppgave_slot.skill.instructions,
            "color": p.oppgave_slot.skill.color,
        }
        for p in PublishedPlacement.objects.filter(
            event=event, user=user, shift__date__gte=timezone.localdate(), oppgave_slot__isnull=False
        )
        .exclude(shift_id__in=exclude_shifts)
        .select_related("shift__event", "oppgave_slot__skill")
        .order_by("shift__date", "shift__start_time")
    ]
