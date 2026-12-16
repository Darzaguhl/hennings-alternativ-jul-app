from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0039_oppgaveslot_min_count")]

    operations = [
        migrations.AddField(
            model_name="skill",
            name="fills_first",
            field=models.BooleanField(
                default=False,
                help_text="Planning fills this oppgave before the others, and may place people on it who didn't ask "
                "for it (Helse, Sikkerhet and the kitchen).",
            ),
        ),
    ]
