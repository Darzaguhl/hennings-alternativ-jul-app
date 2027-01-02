"""«Klar for arrangementet?»: is everything set up that has to be before the event runs?

A checklist for the admins, from what the system already knows. Each item is ok, still to do, or (for the
optional ones) just information, and says how much, never who. «Required» items count towards «klar».
The text and the links are the dashboard's."""

from django.conf import settings
from django.utils import timezone

from . import publishing
from .ai.providers import PROVIDERS
from .models import Assignment, DoorScreen, Membership, Shift, StaffingStandard, WorkPackage
from .placement import overview
from .staffing import table
from .todo import leaderless_by_shift, upcoming_slots

OK, TODO, INFO, WARN = "ok", "todo", "info", "warn"


def can_see(event, user) -> bool:
    return event.is_admin(user)


def build(event):
    today = timezone.localdate()
    shifts = list(event.shifts.filter(date__gte=today))
    slots = upcoming_slots(event, today)
    with_oppgaver = {slot.shift_id for slot in slots}
    without_oppgaver = sum(1 for shift in shifts if shift.pk not in with_oppgaver)
    progress = {row["shift"]: row for row in overview(event)}
    unplaced = sum(progress.get(shift.pk, {}).get("unplaced", 0) for shift in shifts)
    placements = Assignment.objects.filter(event=event, shift__date__gte=today).exists()
    new, changed, removed = publishing.diff(event)
    unpublished = len({c.user_id for c in new + changed + removed})
    leaderless = sum(leaderless_by_shift(slots, table(event)).values())

    test_sender = "resend.dev" in settings.RESEND_FROM_EMAIL
    if event.ai_provider in PROVIDERS:
        ai = OK if PROVIDERS[event.ai_provider].configured() else WARN
    else:
        ai = INFO

    items = []

    def add(key, status, required, **detail):
        items.append({"key": key, "status": status, "required": required, **detail})

    add("active", OK if event.is_active else TODO, True)
    add("vakter", OK if shifts and not without_oppgaver else TODO, True, count=len(shifts), without_oppgaver=without_oppgaver)
    numbers = StaffingStandard.objects.filter(event=event)
    if not event.use_staffing_profiles:
        numbers = numbers.filter(profile=Shift.PROFILE_MEDIUM)  # the only ones that count then
    add("staffing", OK if numbers.exists() else TODO, True)
    add("leaders", OK if not leaderless else TODO, True, count=leaderless)
    add("placed", OK if placements and not unplaced else TODO, True, unplaced=unplaced, any_placed=placements)
    add("published", OK if placements and not unpublished else TODO, True, people=unpublished, any_placed=placements)
    add("email", OK if settings.RESEND_API_KEY and not test_sender else TODO, True, has_key=bool(settings.RESEND_API_KEY), test_sender=test_sender)
    add("signup", OK if event.signups_open else INFO, False)
    add("work", OK if WorkPackage.objects.filter(event=event).exists() else INFO, False)
    add(
        "coordinator",
        OK if Membership.objects.filter(event=event, role=Membership.ROLE_CHECKIN_STAFF).exists() else INFO,
        False,
    )
    add("door", OK if any(screen.is_active and screen.kind == DoorScreen.KIND_DOOR for screen in event.door_screens.all()) else INFO, False)
    add("ai", ai, False)

    required = [i for i in items if i["required"]]
    return {
        "items": items,
        "required_total": len(required),
        "required_done": sum(1 for i in required if i["status"] == OK),
        # The event is over (it has vakter, and none are left): nothing to get ready for.
        "over": not shifts and event.shifts.exists(),
    }
