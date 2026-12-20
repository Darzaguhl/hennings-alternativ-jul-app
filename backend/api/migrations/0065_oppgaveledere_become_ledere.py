from django.db import migrations

LEADING = ("owner", "admin", "leder")


def give_the_role(apps, schema_editor):
    """Only ledere, admins and eiere can be oppgaveleder from now on: those who already are get the role."""
    OppgaveSlot = apps.get_model("api", "OppgaveSlot")
    Membership = apps.get_model("api", "Membership")
    pairs = set(OppgaveSlot.objects.filter(leaders__isnull=False).values_list("event_id", "leaders"))
    covered = set(Membership.objects.filter(role__in=LEADING).values_list("event_id", "user_id"))
    Membership.objects.bulk_create(
        [Membership(event_id=event, user_id=user, role="leder") for event, user in sorted(pairs - covered)]
    )


class Migration(migrations.Migration):
    dependencies = [("api", "0064_leder_role")]
    operations = [migrations.RunPython(give_the_role, migrations.RunPython.noop)]
