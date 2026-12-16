from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0041_skill_color")]

    operations = [
        migrations.AddField(
            model_name="event",
            name="station_checkin",
            field=models.BooleanField(
                default=False,
                help_text="Off: someone who has checked in at the door and been placed counts as at their station. "
                "On: they must check in at the station too («på plass»), on the honor system: they say so themselves, "
                "and a leader can mark them.",
            ),
        ),
        migrations.AddField(
            model_name="assignment",
            name="on_station_at",
            field=models.DateTimeField(
                blank=True,
                null=True,
                help_text="When they, or a leader, said they were at their station. Only used when the event asks for it.",
            ),
        ),
    ]
