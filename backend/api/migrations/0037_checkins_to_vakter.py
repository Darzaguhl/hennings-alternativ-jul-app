from django.db import migrations


def day_checkins_to_vakter(apps, schema_editor):
    """A check-in used to mean "here that day", so it counts for every vakt the
    person had that day. Nobody's attendance changes."""
    EventCheckIn = apps.get_model("api", "EventCheckIn")
    ShiftSignup = apps.get_model("api", "ShiftSignup")
    Assignment = apps.get_model("api", "Assignment")

    for checkin in list(EventCheckIn.objects.filter(shift__isnull=True)):
        mine = {"event_id": checkin.event_id, "user_id": checkin.user_id, "date": checkin.date}
        shifts = set()
        for model in (ShiftSignup, Assignment):
            shifts.update(model.objects.filter(**mine).values_list("shift_id", flat=True))
        if not shifts:
            continue  # turned up without signing up: stays a day check-in
        first, *others = sorted(shifts)
        EventCheckIn.objects.filter(pk=checkin.pk).update(shift_id=first)
        for shift_id in others:
            copy = EventCheckIn.objects.create(shift_id=shift_id, **mine)
            # The time they arrived, not the time of this migration.
            EventCheckIn.objects.filter(pk=copy.pk).update(checked_in_at=checkin.checked_in_at)


def vakt_checkins_to_days(apps, schema_editor):
    EventCheckIn = apps.get_model("api", "EventCheckIn")
    seen = set()
    for checkin in EventCheckIn.objects.order_by("checked_in_at", "pk"):
        key = (checkin.event_id, checkin.user_id, checkin.date)
        if key in seen:
            EventCheckIn.objects.filter(pk=checkin.pk).delete()
        else:
            seen.add(key)
            EventCheckIn.objects.filter(pk=checkin.pk).update(shift=None)


class Migration(migrations.Migration):

    dependencies = [("api", "0036_attendance_per_vakt")]

    operations = [migrations.RunPython(day_checkins_to_vakter, vakt_checkins_to_days)]
