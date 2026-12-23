"""Its own migration: on Postgres the rows are written after the table and its constraints are in place."""

from django.db import migrations

MONTHS = ["jan.", "feb.", "mars", "apr.", "mai", "juni", "juli", "aug.", "sep.", "okt.", "nov.", "des."]


def fill_from_signups(apps, schema_editor):
    """The signups that exist get their line in the log. Where they came from was never noted."""
    Signup, Log = apps.get_model("api", "ShiftSignup"), apps.get_model("api", "SignupLog")
    rows = []
    for s in Signup.objects.filter(event__is_rehearsal=False).select_related("shift", "oppgave_slot__skill").iterator():
        v = s.shift
        label = f"{v.title} · {v.date.day}. {MONTHS[v.date.month - 1]} {v.start_time:%H:%M}–{v.end_time:%H:%M} · {s.oppgave_slot.skill.name}"
        rows.append(Log(event_id=s.event_id, user_id=s.user_id, shift_id=s.shift_id, action="signup", source="unknown", label=label[:250], created_at=s.created_at))
    Log.objects.bulk_create(rows, batch_size=200)


class Migration(migrations.Migration):
    dependencies = [("api", "0082_signup_log")]
    operations = [migrations.RunPython(fill_from_signups, migrations.RunPython.noop)]
