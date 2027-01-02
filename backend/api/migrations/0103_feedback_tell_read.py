from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0102_event_feedback_auto_read_placementfeedback_read_at_and_more"),
    ]

    operations = [
        migrations.RenameField(model_name="event", old_name="feedback_auto_read", new_name="feedback_tell_read"),
        migrations.AlterField(
            model_name="event",
            name="feedback_tell_read",
            field=models.BooleanField(
                default=False,
                help_text="Tell a volunteer that their tilbakemelding has been read when it is marked done without an answer.",
            ),
        ),
    ]
