"""Give every existing artist application a profile: applications from one e-mail address for one act share it. Their
contact and notes move to the profile, and their mail points at it."""

from django.db import migrations


def forwards(apps, schema_editor):
    Application = apps.get_model("api", "ArtistApplication")
    Artist = apps.get_model("api", "Artist")
    Contact = apps.get_model("api", "ArtistContact")
    Message = apps.get_model("api", "DonorMessage")

    profiles = {}
    for application in Application.objects.order_by("created_at", "id"):
        email = application.email.strip().lower()
        key = (email, application.name.strip().lower()) if email else ("", application.pk)
        artist = profiles.get(key)
        if artist is None:
            artist = Artist.objects.create(
                name=application.name, genre=application.genre, links=application.links, notes=application.notes
            )
            profiles[key] = artist
            if email or application.phone or application.contact_name:
                Contact.objects.create(
                    artist=artist, name=application.contact_name, email=application.email, phone=application.phone, is_primary=True
                )
        elif application.notes:
            artist.notes = f"{artist.notes}\n{application.notes}".strip()[:2000]
            artist.save(update_fields=["notes"])
        application.artist = artist
        application.save(update_fields=["artist"])
        Message.objects.filter(artist_id=application.pk).update(artist_profile=artist)


class Migration(migrations.Migration):
    dependencies = [("api", "0074_artist_profiles")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
