import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0075_artist_profiles_data")]

    operations = [
        migrations.RemoveField(model_name="donormessage", name="artist"),
        migrations.RenameField(model_name="donormessage", old_name="artist_profile", new_name="artist"),
        migrations.AlterField(
            model_name="donormessage",
            name="artist",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="messages", to="api.artist"
            ),
        ),
        migrations.AlterField(
            model_name="artistapplication",
            name="artist",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE, related_name="applications", to="api.artist"
            ),
        ),
        migrations.RemoveField(model_name="artistapplication", name="notes"),
    ]
