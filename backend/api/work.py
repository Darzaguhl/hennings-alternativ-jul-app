"""Arbeidspakker: who may see and change them, and what state they are in.

A package is done by the volunteers on one oppgave (or on the vakt generally), led by that oppgave's leader,
and can run over several vakter. Admins and the door staff («Koordinator») manage all of them. A leader manages
the packages on an oppgave they lead, on any of its vakter, and ticks off the tasks of those they lead or own.
Status is worked out from the tasks."""

import datetime

from django.db.models import F, Q
from django.utils import timezone

from .live import window
from .models import Event, OppgaveSlot, WorkPackage


def staff(user, event) -> bool:
    return event.is_checkin_staff(user)


def slots_for(package):
    """The package's oppgave on each of its vakter (every oppgave, for a whole-vakt package). Reads prefetched
    data when the caller prefetched `shifts__oppgave_slots__leaders`, so listing many packages stays cheap."""
    for shift in package.shifts.all():
        for slot in shift.oppgave_slots.all():
            if package.skill_id is None or slot.skill_id == package.skill_id:
                yield slot


def leaders_of(package):
    """The leaders of those oppgaver, without repeats, in a stable order."""
    seen = {}
    for slot in slots_for(package):
        for leader in slot.leaders.all():
            seen.setdefault(leader.pk, leader)
    return sorted(seen.values(), key=lambda user: user.pk)


def leads(user, package) -> bool:
    """Leads the package's oppgave on at least one of its vakter."""
    return user.is_authenticated and any(leader.pk == user.pk for leader in leaders_of(package))


def can_own(event, user) -> bool:
    """Who a package may be given to: the people running things, or anyone who leads an oppgave in the event."""
    return staff(user, event) or OppgaveSlot.objects.filter(event=event, leaders=user).exists()


def may_create(user, shifts, skill) -> bool:
    """May this person make (or move to) a package on these vakter for this oppgave? Staff, or the leader of that
    oppgave on at least one of the vakter. A whole-vakt package (no oppgave) is staff's."""
    if not shifts:
        return False
    if staff(user, shifts[0].event):
        return True
    if skill is None:
        return False
    return OppgaveSlot.objects.filter(shift__in=shifts, skill=skill, leaders=user).exists()


def can_edit(user, package, is_staff=None) -> bool:
    """Create, change, extend or delete: staff, or the leader of its oppgave. A whole-vakt package is staff's.
    `is_staff` can be passed when the caller already knows, so a list does not ask once per package."""
    if is_staff if is_staff is not None else staff(user, package.event):
        return True
    return bool(package.skill_id) and leads(user, package)


def can_tick(user, package, is_staff=None) -> bool:
    """Tick tasks off: whoever may edit it, its owner, or (for a whole-vakt package) a leader on one of its vakter."""
    if can_edit(user, package, is_staff) or (package.owner_id and package.owner_id == user.pk):
        return True
    return package.skill_id is None and leads(user, package)


def can_see(user, package, is_staff=None) -> bool:
    return can_tick(user, package, is_staff)


def visible_to(event, user):
    """The packages of this event the person may read."""
    queryset = WorkPackage.objects.filter(event=event)
    if staff(user, event):
        return queryset
    mine = (
        Q(owner=user)
        | Q(skill__isnull=False, shifts__oppgave_slots__leaders=user, shifts__oppgave_slots__skill=F("skill"))
        | Q(skill__isnull=True, shifts__oppgave_slots__leaders=user)
    )
    return queryset.filter(mine).distinct()


def ordered_shifts(package):
    return sorted(package.shifts.all(), key=lambda shift: (shift.date, shift.start_time))


def progress(package):
    """(done, total, status) from the tasks. status: open, in_progress or done. A package with no tasks is open."""
    tasks = list(package.tasks.all())
    done = sum(1 for task in tasks if task.done_at)
    if tasks and done == len(tasks):
        return done, len(tasks), "done"
    return done, len(tasks), "in_progress" if done else "open"


def due(package):
    """When it should be finished: its due time on the last vakt's day, else when the last vakt ends. None if it
    has no vakt."""
    shifts = ordered_shifts(package)
    if not shifts:
        return None
    last = shifts[-1]
    if package.due_time is None:
        return window(last)[1]
    moment = datetime.datetime.combine(last.date, package.due_time)
    # Only a vakt that runs past midnight has an «after midnight» half: 01:00 on an 18:00-02:00 vakt is the next
    # day. On an ordinary vakt a time before it starts is simply earlier that same day (done before it opens).
    if last.end_time <= last.start_time and package.due_time < last.start_time:
        moment += datetime.timedelta(days=1)
    return timezone.make_aware(moment, timezone.get_current_timezone())


def is_late(package, status) -> bool:
    deadline = due(package)
    return status != "done" and deadline is not None and timezone.now() > deadline


def unowned(package) -> bool:
    """Nobody answers for it: no owner, and no leader on its oppgave (or on the vakt, for a whole-vakt package)."""
    if package.owner_id:
        return False
    return not leaders_of(package)


def copy_from(event, source: Event):
    """Copy last year's packages onto the vakter with the same titles. A package that finds none of its vakter is
    skipped, as is one that is already there. Nothing that was done comes along, and nobody is made owner.
    Returns (copied, skipped)."""
    by_title = {shift.title: shift for shift in event.shifts.all()}
    copied = skipped = 0
    for old in WorkPackage.objects.filter(event=source).prefetch_related("shifts", "tasks"):
        shifts = [by_title[s.title] for s in old.shifts.all() if s.title in by_title]
        if not shifts:
            skipped += 1
            continue
        if WorkPackage.objects.filter(event=event, title=old.title, shifts__in=shifts).exists():
            skipped += 1
            continue
        new = WorkPackage.objects.create(
            event=event,
            skill=old.skill,
            area=old.area,
            title=old.title,
            description=old.description,
            due_time=old.due_time,
            position=old.position,
        )
        new.shifts.set(shifts)
        for task in old.tasks.all():
            new.tasks.create(title=task.title, instructions=task.instructions, position=task.position)
        copied += 1
    return copied, skipped


def _loaded(queryset):
    return queryset.select_related("skill", "owner").prefetch_related("shifts__oppgave_slots__leaders", "tasks")


def summary(event, user, today):
    """What Oversikt needs about arbeidspakker, for the packages this person may read: how many are late, how many
    upcoming ones nobody answers for (staff's concern, so only counted for staff), and per vakt how many packages
    run over it and how many of those are not done."""
    packages = list(_loaded(WorkPackage.objects.filter(pk__in=visible_to(event, user).values("pk"))))
    late = unanswered = 0
    by_shift = {}
    for package in packages:
        _, _, status = progress(package)
        shifts = ordered_shifts(package)
        if is_late(package, status):
            late += 1
        if status != "done" and shifts and shifts[-1].date >= today and unowned(package) and staff(user, event):
            unanswered += 1
        for shift in shifts:
            row = by_shift.setdefault(shift.pk, {"open": 0, "total": 0})
            row["total"] += 1
            row["open"] += 0 if status == "done" else 1
    return {"late": late, "unowned": unanswered, "by_shift": by_shift}


def for_volunteer(event, placements):
    """The arbeidspakker a volunteer is part of through the placements they were told: per vakt, the packages that
    run over it and are for their oppgave (or for the whole vakt), with their tasks and instructions and what is
    done. Nothing about who owns or leads them. `placements` are the dicts from publishing.told()."""
    shift_ids = {p["shift"] for p in placements}
    if not shift_ids:
        return {}
    packages = list(_loaded(WorkPackage.objects.filter(event=event, shifts__in=shift_ids).distinct()))
    packages.sort(key=lambda package: (package.area.lower(), package.position, package.pk))
    out = {}
    for placement in placements:
        mine = []
        for package in packages:
            shifts = ordered_shifts(package)
            if placement["shift"] not in {shift.pk for shift in shifts}:
                continue
            if package.skill_id is not None and package.skill_id != placement["skill"]:
                continue
            done, total, _ = progress(package)
            mine.append(
                {
                    "id": package.pk,
                    "title": package.title,
                    "area": package.area,
                    "description": package.description,
                    "due_time": package.due_time,
                    "vakter": [shift.title for shift in shifts],
                    "whole_vakt": package.skill_id is None,
                    "tasks": [{"title": t.title, "instructions": t.instructions, "done": t.done_at is not None} for t in package.tasks.all()],
                    "done_count": done,
                    "task_count": total,
                }
            )
        out[placement["shift"]] = mine
    return out
