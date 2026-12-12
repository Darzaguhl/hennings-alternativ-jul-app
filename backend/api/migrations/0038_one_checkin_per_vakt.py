from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("api", "0037_checkins_to_vakter")]

    operations = [
        migrations.AddConstraint(
            model_name="eventcheckin",
            constraint=models.UniqueConstraint(
                condition=models.Q(("shift__isnull", False)), fields=("user", "shift"), name="one_checkin_per_vakt"
            ),
        ),
        migrations.AddConstraint(
            model_name="eventcheckin",
            constraint=models.UniqueConstraint(
                condition=models.Q(("shift__isnull", True)),
                fields=("event", "user", "date"),
                name="one_checkin_per_day_without_vakt",
            ),
        ),
        migrations.AddConstraint(
            model_name="absenceexcuse",
            constraint=models.UniqueConstraint(
                condition=models.Q(("shift__isnull", False)),
                fields=("user", "shift"),
                name="unique_absence_excuse_per_vakt",
            ),
        ),
        migrations.AddConstraint(
            model_name="absenceexcuse",
            constraint=models.UniqueConstraint(
                condition=models.Q(("shift__isnull", True)),
                fields=("event", "user", "date"),
                name="unique_absence_excuse_per_day",
            ),
        ),
    ]
