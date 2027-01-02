from django.db import migrations, models


def to_two(apps, schema_editor):
    # Utmerket, God and Ok all meant "no concern".
    apps.get_model("api", "Rating").objects.filter(level__in=["utmerket", "god", "ok"]).update(level="bra")


def back(apps, schema_editor):
    apps.get_model("api", "Rating").objects.filter(level="bra").update(level="god")


class Migration(migrations.Migration):

    dependencies = [("api", "0103_feedback_tell_read")]

    operations = [
        migrations.AlterField(
            model_name="rating",
            name="level",
            field=models.CharField(choices=[("bra", "Bra"), ("bekymring", "Bekymring")], max_length=10),
        ),
        migrations.RunPython(to_two, back),
    ]
