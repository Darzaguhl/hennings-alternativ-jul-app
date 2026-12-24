"""«Hendelser»: what the leaders tell each other while a vakt is running, as one list on the Live view.
It holds the reported incidents and the «Hent hjelp» requests, open and finished."""

from django.db.models import Q
from django.utils import timezone

from . import push
from .models import HelpRequest, Incident, Membership, OppgaveSlot, PushDevice, User
from .placement import _name

MAX_TEXT, MAX_RESOLUTION = 1000, 300


# Who an urgent hendelse can be sent to. The event's `incident_alert_to` holds the keys chosen.
ALERT_GROUPS = (
    ("admin", "Eiere og admin"),
    ("leder", "Ledere"),
    ("checkin_staff", "Koordinatorer"),
    ("oppgave_leader", "Lederen for oppgaven det gjelder"),
    ("vakt_leaders", "Alle oppgaveledere på vakten"),
)
_ROLES = {
    "admin": (Membership.ROLE_OWNER, Membership.ROLE_ADMIN),
    "leder": (Membership.ROLE_LEDER,),
    "checkin_staff": (Membership.ROLE_CHECKIN_STAFF,),
}


def members(event, group, *, shift=None, slot=None):
    """The people in one group. The leader groups are about an oppgave or a vakt; without one they are
    every oppgave leader of the event (for saying how many a choice reaches)."""
    if group in _ROLES:
        return User.objects.filter(event_memberships__event=event, event_memberships__role__in=_ROLES[group]).distinct()
    slots = OppgaveSlot.objects.filter(event=event)
    if group == "oppgave_leader" and slot is not None:
        slots = slots.filter(pk=slot.pk)
    elif shift is not None:
        # A hendelse about the whole vakt has no oppgave, so there is no leader of it to tell.
        slots = slots.filter(shift=shift) if group == "vakt_leaders" else slots.none()
    return User.objects.filter(pk__in=slots.values("leaders"))


def alert_groups(event):
    """Each group, with how many are in it and how many of those have the app on a phone."""
    rows = []
    for value, label in ALERT_GROUPS:
        people = members(event, value)
        rows.append({
            "value": value, "label": label, "people": people.count(),
            "with_app": PushDevice.objects.filter(user__in=people).values("user").distinct().count(),
        })
    return rows


def alert(incident):
    """Push an urgent hendelse to those the event has chosen, not to whoever reported it. The text stays
    out: it can be about someone's health, and a locked phone shows the message to anyone."""
    chosen = {}
    for group in incident.event.incident_alert_to:
        for user in members(incident.event, group, shift=incident.shift, slot=incident.oppgave_slot):
            chosen[user.pk] = user
    chosen.pop(incident.reported_by_id, None)
    about = incident.oppgave_slot.skill.name if incident.oppgave_slot else "Hele vakten"
    push.notify(
        list(chosen.values()),
        f"Haster: {incident.get_kind_display()}",
        f"{about} · {incident.shift.title}. Åpne appen for å lese.",
        {"type": "incident", "id": incident.pk},
    )


def may_handle(incident, user, *, runs_the_door):
    """Staff, whoever reported it, or the leader of the oppgave it is about."""
    slot = incident.oppgave_slot
    return runs_the_door or incident.reported_by_id == user.pk or (slot is not None and slot.is_led_by(user))


def handle(incident, user, resolution):
    """Mark it dealt with. The first to do so is the one on record."""
    Incident.objects.filter(pk=incident.pk, handled_at__isnull=True).update(
        handled_at=timezone.now(), handled_by=user, resolution=resolution[:MAX_RESOLUTION]
    )


def labeller(runs_the_door):
    """How people are named in the list: staff may fall back to the e-mail, others never see one."""
    return lambda user: _name(user) or (user.email if runs_the_door else "Uten navn")


def log(shifts, viewer, *, runs_the_door, earlier=()):
    """The list for these vakter: what is still open first (urgent on top), then what is finished, newest
    first. From the `earlier` vakter only the hendelser nobody has dealt with come along."""
    label = labeller(runs_the_door)

    def who(user):
        return label(user) if user else ""

    entries = []
    incidents = Incident.objects.filter(Q(shift__in=shifts) | Q(shift__in=earlier, handled_at__isnull=True))
    for i in incidents.select_related("shift", "oppgave_slot__skill", "reported_by", "handled_by"):
        skill = i.oppgave_slot.skill if i.oppgave_slot else None
        entries.append({
            "key": f"incident-{i.pk}", "id": i.pk, "type": "incident", "kind": i.kind, "urgent": i.urgent,
            "shift": i.shift_id, "vakt": i.shift.title,
            "name": skill.name if skill else "", "color": skill.color if skill else "",
            "text": i.text, "by": who(i.reported_by), "created_at": i.created_at,
            "closed_at": i.handled_at, "closed_by": who(i.handled_by), "resolution": i.resolution,
            "can_close": i.handled_at is None and may_handle(i, viewer, runs_the_door=runs_the_door),
        })
    requests = HelpRequest.objects.filter(shift__in=shifts).select_related("shift", "oppgave_slot__skill", "requested_by")
    for ask in requests.prefetch_related("moves"):
        skill = ask.oppgave_slot.skill
        entries.append({
            "key": f"help-{ask.pk}", "id": ask.pk, "type": "help", "kind": "help", "urgent": False,
            "shift": ask.shift_id, "vakt": ask.shift.title,
            "name": skill.name, "color": skill.color,
            "needed": ask.needed, "sent": len(ask.moves.all()),
            "text": ask.note, "by": who(ask.requested_by), "created_at": ask.created_at,
            "closed_at": ask.closed_at, "closed_by": "", "resolution": "",
            # Answered and closed under «Trenger hjelp», not from the list.
            "can_close": False,
        })
    entries.sort(key=lambda e: e["created_at"], reverse=True)
    entries.sort(key=lambda e: (e["closed_at"] is not None, not (e["urgent"] and e["closed_at"] is None)))
    return entries
