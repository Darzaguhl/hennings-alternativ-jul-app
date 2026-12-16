from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("api", "0040_skill_fills_first")]

    operations = [
        migrations.AddField(
            model_name="skill",
            name="color",
            field=models.CharField(
                blank=True,
                choices=[
                    ("hvit", "Hvit"), ("gul", "Gul"), ("oransje", "Oransje"), ("rød", "Rød"), ("rosa", "Rosa"),
                    ("lilla", "Lilla"), ("blå", "Blå"), ("turkis", "Turkis"), ("grønn", "Grønn"), ("brun", "Brun"),
                    ("grå", "Grå"), ("svart", "Svart"),
                ],
                help_text="Name tag colour.",
                max_length=20,
            ),
        ),
    ]
