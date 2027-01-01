"""Profile pictures, and who sees them."""
import io
import shutil
import tempfile

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image
from rest_framework.test import APIRequestFactory

from . import photos
from .models import Assignment, ShiftSignup
from .serializers import UserSerializer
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

    def test_a_volunteer_uploads_their_own_and_nobody_elses(self):
        reply = self.upload(self.volunteer)
        self.assertEqual(reply.status_code, 200, reply.data)
        self.volunteer.refresh_from_db()  # the signed-in copy in a test is not read anew
        me = self.as_(self.volunteer).get("/api/users/me/").data
        self.assertIn("/avatars/", me["photo"])
        self.assertEqual(self.upload(self.owner, whose=self.volunteer).status_code, 403)
        self.assertEqual(self.upload(self.leder, whose=self.volunteer).status_code, 403)
        notreally = SimpleUploadedFile("x.jpg", b"not a picture", content_type="image/jpeg")
        self.assertEqual(self.upload(self.volunteer, file=notreally).status_code, 400)
        self.assertEqual(self.as_(self.volunteer).delete(f"/api/users/{self.volunteer.id}/photo/").status_code, 204)
        self.volunteer.refresh_from_db()
        self.assertIsNone(self.as_(self.volunteer).get("/api/users/me/").data["photo"])

    def test_a_picture_with_too_many_pixels_is_refused(self):
        with patch.object(photos, "MAX_PIXELS", 100):
            self.assertEqual(self.upload(self.volunteer).status_code, 400)

    def test_who_sees_a_volunteers_picture(self):
        """The same people who see their other details."""
        self.upload(self.volunteer)

        def seen_by(who):
            data = self.as_(who).get("/api/users/").data
            rows = data["results"] if isinstance(data, dict) else data
            return any(row["id"] == self.volunteer.id and row.get("photo") for row in rows)

        self.assertTrue(seen_by(self.owner))
        self.assertFalse(seen_by(self.leder))  # not on their oppgave
        self.assertTrue(seen_by(self.volunteer))
        # The check-in search gives a leder names and e-mail only.
        door = self.as_(self.leder).get("/api/users/?door=1").data
        self.assertTrue(door)
        self.assertFalse(any("photo" in row for row in door))

        self.slot.leaders.add(self.leder)
        ShiftSignup.objects.create(event=self.event, user=self.volunteer, shift=self.slot.shift, oppgave_slot=self.slot)
        self.assertTrue(seen_by(self.leder))

    def test_the_night_view_has_it_beside_the_name(self):
        self.upload(self.volunteer)
        Assignment.objects.create(
            event=self.event, user=self.volunteer, shift=self.slot.shift, oppgave_slot=self.slot,
            date=self.slot.shift.date, confirmed_by=self.owner,
        )
        url = f"/api/events/{self.event.id}/live/?shift={self.slot.shift_id}"

        def pictures(who):
            live = self.as_(who).get(url).data["live"]
            return [p["photo"] for station in live["stations"] for p in station.get("people", [])]

        self.assertIn("/avatars/", pictures(self.leder)[0])  # a leder sees everyone on the night
        self.assertIn("/avatars/", pictures(self.owner)[0])
        self.assertEqual(self.as_(self.volunteer).get(url).status_code, 403)

    def test_it_is_left_out_where_only_the_name_is_shown(self):
        self.upload(self.volunteer)
        other = get_user_model().objects.create_user(username="other@example.com", email="other@example.com", password="x")
        request = APIRequestFactory().get("/")
        request.user = other
        data = UserSerializer(self.volunteer, context={"request": request}).data
        self.assertEqual((data["first_name"], data["photo"]), (self.volunteer.first_name, None))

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
