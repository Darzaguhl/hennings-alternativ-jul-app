from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("api", "0038_one_checkin_per_vakt")]

    operations = [
        migrations.AddField(
            model_name="oppgaveslot",
            name="min_count",
            field=models.PositiveIntegerField(
                blank=True, null=True, help_text="How many are needed. Only shown when planning; it stops nothing."
            ),
        ),
    ]
