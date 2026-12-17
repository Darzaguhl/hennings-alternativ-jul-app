from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("api", "0035_oppgave_leaders")]

    operations = [
        migrations.AddField(
            model_name="eventcheckin",
            name="shift",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=models.deletion.CASCADE, related_name="arrivals", to="api.shift"
            ),
        ),
        migrations.AddField(
            model_name="absenceexcuse",
            name="shift",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=models.deletion.CASCADE, related_name="absence_excuses", to="api.shift"
            ),
        ),
        migrations.AlterUniqueTogether(name="eventcheckin", unique_together=set()),
        migrations.AlterUniqueTogether(name="assignment", unique_together={("user", "shift")}),
        migrations.RemoveConstraint(model_name="absenceexcuse", name="unique_absence_excuse_per_day"),
    ]
