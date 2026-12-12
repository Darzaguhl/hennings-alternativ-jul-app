from django.conf import settings
from django.db import migrations, models


def vakt_leaders_to_slots(apps, schema_editor):
    """A vakt leader becomes leader of every oppgave on that vakt, so nobody
    loses access. An admin can then narrow it down."""
    Shift = apps.get_model("api", "Shift")
    OppgaveSlot = apps.get_model("api", "OppgaveSlot")
    for shift in Shift.objects.filter(leaders__isnull=False).distinct():
        leaders = list(shift.leaders.all())
        for slot in OppgaveSlot.objects.filter(shift=shift):
            slot.leaders.add(*leaders)


def slot_leaders_to_vakt(apps, schema_editor):
    OppgaveSlot = apps.get_model("api", "OppgaveSlot")
    # One add() per vakt: the unique index on the recreated table is only built
    # when the migration finishes, so it can't absorb repeats before then.
    by_shift = {}
    for slot in OppgaveSlot.objects.filter(leaders__isnull=False).distinct():
        by_shift.setdefault(slot.shift, set()).update(slot.leaders.all())
    for shift, leaders in by_shift.items():
        shift.leaders.add(*leaders)


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0034_signup_rules"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="oppgaveslot",
            name="leaders",
            field=models.ManyToManyField(
                blank=True,
                help_text="Oppgave leaders: can assign people to this oppgave on this vakt and follow up that team.",
                related_name="slots_led",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RunPython(vakt_leaders_to_slots, slot_leaders_to_vakt),
        migrations.RemoveField(model_name="shift", name="leaders"),
    ]
