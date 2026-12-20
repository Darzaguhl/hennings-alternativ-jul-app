"""Profile pictures for ledere."""
import io
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image

from .tests_leder import Base


def picture(width=900, height=600, form="JPEG", name="meg.jpg"):
    out = io.BytesIO()
    image = Image.new("RGB", (width, height), "teal")
    exif = Image.Exif()
    exif[0x010F] = "A phone maker"  # stands in for what a phone writes into a photo
    image.save(out, form, exif=exif)
    return SimpleUploadedFile(name, out.getvalue(), content_type="image/jpeg")


MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA, STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class PhotoTests(Base):
    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(MEDIA, ignore_errors=True)
        super().tearDownClass()

    def upload(self, who, whose=None, file=None):
        return self.as_(who).post(f"/api/users/{(whose or who).id}/photo/", {"photo": file or picture()}, format="multipart")

    def test_a_leder_uploads_a_small_square_without_the_phones_details(self):
        reply = self.upload(self.leder)
        self.assertEqual(reply.status_code, 200, reply.data)
        self.assertIn("/avatars/", reply.data["photo"])
        self.leder.refresh_from_db()
        with Image.open(self.leder.avatar.path) as saved:
            self.assertEqual((saved.size, saved.format), ((512, 512), "JPEG"))
            self.assertFalse(dict(saved.getexif()))
        self.assertNotIn("meg", self.leder.avatar.name)

    def test_only_ones_own_and_only_for_those_who_may_lead(self):
        self.assertEqual(self.upload(self.volunteer).status_code, 403)
        self.assertEqual(self.upload(self.owner, whose=self.leder).status_code, 403)
        notreally = SimpleUploadedFile("x.jpg", b"not a picture", content_type="image/jpeg")
        self.assertEqual(self.upload(self.leder, file=notreally).status_code, 400)

    def test_an_admin_can_take_one_away_and_a_new_one_replaces_the_old(self):
        self.upload(self.leder)
        self.leder.refresh_from_db()
        first = self.leder.avatar.path
        self.upload(self.leder)
        self.leder.refresh_from_db()
        import os
        self.assertFalse(os.path.exists(first))
        self.assertEqual(self.as_(self.owner).delete(f"/api/users/{self.leder.id}/photo/").status_code, 204)
        self.leder.refresh_from_db()
        self.assertFalse(self.leder.avatar)

    def test_the_leader_grid_shows_it(self):
        self.upload(self.leder)
        self.slot.leaders.add(self.leder)
        grid = self.as_(self.owner).get(f"/api/events/{self.event.id}/leader-grid/").data
        leaders = [leader for row in grid["oppgaver"] for cell in row["cells"] if cell for leader in cell["leaders"]]
        self.assertIn("/avatars/", leaders[0]["photo"])
