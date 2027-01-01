"""Kjørelister: making them from the agreed pickups and deliveries, who may be put on one, telling those who are,
and what each of them sees."""

import threading

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import decisions, notices, plan_link, push
from .models import Assignment, DriveRun, DriveStop, Membership, PlanLine, ShiftSignup, User
from .placement import _name
from .publishing import MONTHS, WEEKDAYS

DELIVERIES_TITLE = "Leveringer til oss"
PICKUP_TITLE = "Henting"
_OFF = (PlanLine.STATUS_CANCELLED, PlanLine.STATUS_DECLINED)


def day(date):
    return f"{WEEKDAYS[date.weekday()]} {date.day}. {MONTHS[date.month - 1]}"


def touch(run):
    """Something the people on it see was changed."""
    run.changed_at = timezone.now()
    run.save(update_fields=["changed_at"])


# ---- generating ----------------------------------------------------------------------------------------------
def _planned_for(line):
    """(kind, date, from, to) for a gift that is to be fetched or delivered, or None."""
    start = timezone.localtime(line.pickup_from) if line.pickup_from else None
    end = timezone.localtime(line.pickup_to) if line.pickup_to else None
    if line.delivery_mode == PlanLine.MODE_DELIVERY:
        date = line.delivery_date or (start.date() if start else None)
        kind = DriveStop.KIND_DELIVERY
    elif line.delivery_mode == PlanLine.MODE_PICKUP or start:
        date = start.date() if start else line.delivery_date
        kind = DriveStop.KIND_PICKUP
    else:
        return None
    if date is None:
        return None
    return kind, date, start.time().replace(second=0, microsecond=0) if start else None, (
        end.time().replace(second=0, microsecond=0) if end and start and end.date() == start.date() else None
    )


def _quantity(line):
    number = line.quantity_confirmed if line.quantity_confirmed is not None else line.quantity_requested
    if number is None:
        return line.quantity_note
    return f"{number.normalize():f} {line.unit}".strip()


def _load(line):
    return f"{_quantity(line)} {line.item.name}".strip()


def _contact(donor):
    if donor is None:
        return ""
    contact = donor.contacts.all()[:1]
    return " · ".join(p for p in (contact[0].name, contact[0].phone) if p)[:150] if contact else ""


def candidates(date):
    """The gifts to fetch or take delivery of on this date that no kjøreliste has yet."""
    lines = (
        PlanLine.objects.exclude(status__in=(*_OFF, PlanLine.STATUS_DELIVERED))
        .filter(
            Q(delivery_date=date) | Q(pickup_from__date=date),
            drive_stops__isnull=True,
        )
        .select_related("item", "donor")
        .prefetch_related("donor__contacts")
        .order_by("pickup_from", "donor__name", "pk")
    )
    found = [(line, _planned_for(line)) for line in lines]
    return [(line, planned) for line, planned in found if planned and planned[1] == date]


def _run_for(event, date, title, vehicle):
    run = DriveRun.objects.filter(event=event, date=date, title=title, vehicle=vehicle).first()
    return run or DriveRun.objects.create(event=event, date=date, title=title, vehicle=vehicle)


@transaction.atomic
def generate(event, date):
    """Put the day's agreed pickups and deliveries on kjørelister: one for each vehicle, and one for what is
    delivered to us. Only adds what is not on a list already; nothing made or edited by hand is touched.
    Returns how many gifts were added."""
    # One at a time for an event, so two clicks cannot make the same stops twice.
    type(event).objects.select_for_update(no_key=True).get(pk=event.pk)
    found = candidates(date)
    changed = {}
    for line, (kind, _, start, end) in found:
        if kind == DriveStop.KIND_DELIVERY:
            run = _run_for(event, date, DELIVERIES_TITLE, "")
        else:
            vehicle = line.pickup_vehicle.strip()
            run = _run_for(event, date, f"{PICKUP_TITLE} · {vehicle}" if vehicle else PICKUP_TITLE, vehicle)
        place = (line.donor.name if line.donor else line.item.name)[:150]
        address = line.pickup_address if kind == DriveStop.KIND_PICKUP else ""
        stop = run.stops.filter(kind=kind, place=place, address=address, time_from=start, done_at=None).first()
        if stop is None:
            stop = DriveStop.objects.create(
                run=run, kind=kind, time_from=start, time_to=end, place=place, address=address,
                contact=_contact(line.donor), load=_load(line)[:300], needs_cold=line.needs_cold,
            )
        else:
            stop.load = ", ".join(p for p in (stop.load, _load(line)) if p)[:300]
            stop.needs_cold = stop.needs_cold or line.needs_cold
            stop.save(update_fields=["load", "needs_cold"])
        stop.lines.add(line)
        if line.pickup_driver and line.pickup_driver not in run.note:
            run.note = "\n".join(p for p in (run.note, f"Avtalt hos giver: {line.pickup_driver} henter") if p)[:1000]
            run.save(update_fields=["note"])
        changed[run.pk] = run
    for run in changed.values():
        touch(run)
    return len(found)


def outdated(stop):
    """The agreement behind this stop has been called off or moved since it was put on the list."""
    for line in stop.lines.all():
        planned = _planned_for(line)
        if line.status in _OFF or planned is None or planned[1] != stop.run.date:
            return True
    return False


# ---- who -----------------------------------------------------------------------------------------------------
def people(event, date):
    """Who may be put on a kjøreliste: those with a role on the event and the volunteers taking part, each with
    the vakter they are placed on that day."""
    roles = {}
    for user_id, role in Membership.objects.filter(event=event).values_list("user_id", "role"):
        if role in Membership.LEADING_ROLES or user_id not in roles:
            roles[user_id] = role
    taking_part = set(decisions.approved_only(ShiftSignup.objects.filter(event=event)).values_list("user_id", flat=True))
    taking_part |= set(Assignment.objects.filter(event=event).values_list("user_id", flat=True))
    taking_part |= set(roles)
    on_day = {}
    for user_id, title in Assignment.objects.filter(event=event, date=date).values_list("user_id", "shift__title"):
        on_day.setdefault(user_id, []).append(title)
    users = User.objects.filter(pk__in=taking_part, deleted_at__isnull=True, is_active=True)
    return sorted(
        (
            {
                "id": u.pk,
                "name": _name(u) or "Uten navn",
                "leader": roles.get(u.pk) in Membership.LEADING_ROLES,
                "vakter": on_day.get(u.pk, []),
            }
            for u in users
        ),
        key=lambda p: (not p["leader"], p["name"].lower()),
    )


def on_run(run):
    """The driver and the helpers, without repeats."""
    seen = {u.pk: u for u in run.helpers.all()}
    if run.driver_id:
        seen[run.driver_id] = run.driver
    return list(seen.values())


def needs_sending(run):
    """Whether someone has not heard the latest about this list."""
    if run.sent_at is None:
        return False
    if {u.pk for u in on_run(run)} != {u.pk for u in run.told.all()}:
        return True
    return run.changed_at is not None and run.changed_at > run.sent_at


# ---- telling -------------------------------------------------------------------------------------------------
def _line(run):
    return f"{run.title}, {day(run.date)}" + (f" ({run.vehicle})" if run.vehicle and run.vehicle not in run.title else "")


def _say(event, users, lines, push_body):
    """E-mail and app notice. The contact numbers at the stops stay on the page, not in the e-mail."""
    users = [u for u in users if u.deleted_at is None]
    if event.is_rehearsal or not users:
        return 0
    messages = [
        {"to": u.email, "first_name": u.first_name, "lines": lines, "kinds": {"drive"}, "link": plan_link.issue(event, u)}
        for u in users
        if u.email
    ]
    push.notify(users, "Kjøreliste", push_body, {"type": "drive"}, lines=lines)
    transaction.on_commit(lambda: threading.Thread(target=notices._send, args=(messages,), daemon=True).start())
    return len(users)


def _summary(run):
    stops = list(run.stops.all())
    if not stops:
        return "Ingen stopp er lagt inn ennå."
    first = stops[0]
    at = f" kl. {first.time_from:%H:%M}" if first.time_from else ""
    return f"{len(stops)} stopp. Først: {first.place}{at}."


@transaction.atomic
def send(run):
    """Tell the people on it: those new to it that they are, the others that it has changed, and those taken off
    that they are off. Returns how many were told."""
    now = on_run(run)
    before = list(run.told.all())
    before_ids, now_ids = {u.pk for u in before}, {u.pk for u in now}
    changed = run.sent_at is not None and run.changed_at is not None and run.changed_at > run.sent_at
    told = 0
    for user in now:
        role = "Du er satt opp som sjåfør." if user.pk == run.driver_id else "Du er satt opp som medhjelper."
        if user.pk not in before_ids:
            told += _say(run.event, [user], [f"Kjøreliste: {_line(run)}.", role, _summary(run)], f"{role} {_line(run)}.")
        elif changed:
            told += _say(
                run.event, [user], [f"Kjørelisten er endret: {_line(run)}.", role, _summary(run)],
                f"Endret: {_line(run)}.",
            )
    removed = [u for u in before if u.pk not in now_ids]
    told += _say(run.event, removed, [f"Du er tatt av kjørelisten {_line(run)}."], f"Du er tatt av {_line(run)}.")
    run.told.set(now)
    run.sent_at = timezone.now()
    run.save(update_fields=["sent_at"])
    return told


def cancelled(run):
    """Call before a sent list is deleted."""
    if run.sent_at is None or run.date < timezone.localdate():
        return 0
    line = f"Kjørelisten {_line(run)} er avlyst."
    return _say(run.event, list(run.told.all()), [line], line)


# ---- what each sees ------------------------------------------------------------------------------------------
def visible_to(user):
    """The sent lists this person is on and has been told about."""
    return (
        DriveRun.objects.filter(Q(driver=user) | Q(helpers=user), sent_at__isnull=False, told=user)
        .distinct()
        .select_related("driver", "event")
        .prefetch_related("helpers", "stops")
    )


def stop_view(stop):
    return {
        "id": stop.pk,
        "kind": stop.kind,
        "time_from": stop.time_from,
        "time_to": stop.time_to,
        "place": stop.place,
        "address": stop.address,
        "contact": stop.contact,
        "load": stop.load,
        "needs_cold": stop.needs_cold,
        "done": stop.done_at is not None,
    }


def mine(event, user):
    """This person's kjørelister for the event, from yesterday on: a night run is still theirs in the morning."""
    since = timezone.localdate() - timezone.timedelta(days=1)
    return [
        {
            "id": run.pk,
            "date": run.date,
            "title": run.title,
            "vehicle": run.vehicle,
            "note": run.note,
            "driver": run.driver_id == user.pk,
            "with": sorted(_name(u) or "Uten navn" for u in on_run(run) if u.pk != user.pk),
            "stops": [stop_view(s) for s in run.stops.all()],
        }
        for run in visible_to(user).filter(event=event, date__gte=since).order_by("date", "title", "pk")
    ]


def tick(stop, user, done):
    if done and stop.done_at is None:
        stop.done_at, stop.done_by = timezone.now(), user
    elif not done:
        stop.done_at, stop.done_by = None, None
    stop.save(update_fields=["done_at", "done_by"])
