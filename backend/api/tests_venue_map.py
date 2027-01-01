import base64
import datetime
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from .models import (
    Assignment, Event, MapItem, Membership, OppgaveSlot, PublishedPlacement, Shift, ShiftSignup, Skill, User,
    VaktDecision, VenueMap,
)
from .venue_map import MapError, build_page

# A made-up two-room stand-in for the real map, which is not in the repository.
INDEX = """<!DOCTYPE html><html lang="no"><head><meta charset="utf-8">
<script type="importmap">{"imports":{"three":"https://cdn.example/three.js"}}</script></head><body>
<script type="module">import { build } from './building.js'; build();</script></body></html>"""
BUILDING = "import { plan } from './plan.js';\nexport const build = () => plan;"
PLAN = "export const plan = {};"


def upload(name, text):
    return SimpleUploadedFile(name, text.encode(), content_type="text/plain")


class BuildPageTests(APITestCase):
    def test_the_scripts_go_into_the_import_map(self):
        page = build_page({"index.html": INDEX, "building.js": BUILDING, "plan.js": PLAN})
        imports = json.loads(page.split('<script type="importmap">')[1].split("</script>")[0])["imports"]
        self.assertEqual(imports["three"], "https://cdn.example/three.js")
        self.assertIn("from 'kart/building.js'", page)
        script = base64.b64decode(imports["kart/building.js"].split(",", 1)[1]).decode()
        self.assertIn("from 'kart/plan.js'", script)
        self.assertNotIn("./", page.split("</head>")[1])

    def test_a_missing_file_is_named(self):
        with self.assertRaisesMessage(MapError, "plan.js"):
            build_page({"index.html": INDEX, "building.js": BUILDING})
        with self.assertRaisesMessage(MapError, "index.html"):
            build_page({"building.js": BUILDING})


class VenueMapTests(APITestCase):
    def setUp(self):
        self.owner = self.person("eier")
        self.event = Event.objects.create(
            title="Jul", date=timezone.now() + datetime.timedelta(days=30), created_by=self.owner, is_active=True
        )
        self.role(self.owner, Membership.ROLE_OWNER)
        self.shift = Shift.objects.create(
            event=self.event, title="Vakt 1.A – Varer inn", date=timezone.localdate() + datetime.timedelta(days=30),
            start_time=datetime.time(10), end_time=datetime.time(15), created_by=self.owner,
        )
        self.slot = OppgaveSlot.objects.create(event=self.event, shift=self.shift, skill=Skill.objects.create(name="Vertskap"))
        self.url = f"/api/events/{self.event.pk}/map/"

    def person(self, name):
        return User.objects.create_user(username=name, email=f"{name}@example.test", password="x")

    def role(self, user, role):
        Membership.objects.create(event=self.event, user=user, role=role)

    def volunteer(self, name, approved=True):
        user = self.person(name)
        ShiftSignup.objects.create(
            user=user, oppgave_slot=self.slot, event=self.event, shift=self.shift, date=self.shift.date
        )
        VaktDecision.objects.create(
            user=user, shift=self.shift, event=self.event,
            status=VaktDecision.APPROVED if approved else VaktDecision.WAITING,
        )
        return user

    def put_map(self, user):
        self.client.force_authenticate(user)
        files = [upload("index.html", INDEX), upload("building.js", BUILDING), upload("plan.js", PLAN)]
        return self.client.post("/api/venue-map/", {"files": files}, format="multipart")

    def place(self, key, **data):
        return self.client.put(f"{self.url}places/{key}/", {"floor": "1", "x": 1, "z": 2, **data}, format="json")

    def data_in(self, html):
        return json.loads(html.split("window.__KART__=")[1].split("</script>")[0])

    def test_only_an_owner_uploads_it(self):
        admin = self.person("admin")
        self.role(admin, Membership.ROLE_ADMIN)
        self.assertEqual(self.put_map(admin).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.put_map(self.owner).status_code, status.HTTP_200_OK)
        self.assertEqual(self.put_map(self.owner).status_code, status.HTTP_200_OK)
        self.assertEqual(VenueMap.objects.count(), 1)

    def test_a_bad_upload_keeps_the_old_one(self):
        self.put_map(self.owner)
        reply = self.client.post("/api/venue-map/", {"files": [upload("index.html", "<html></html>")]}, format="multipart")
        self.assertEqual(reply.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(VenueMap.objects.count(), 1)
        reply = self.client.post("/api/venue-map/", {"files": [upload("map.exe", "x")]}, format="multipart")
        self.assertEqual(reply.status_code, status.HTTP_400_BAD_REQUEST)

    def test_who_may_see_it(self):
        self.put_map(self.owner)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_401_UNAUTHORIZED)
        for user, expected in (
            (self.person("fremmed"), 403),  # anyone can register
            (self.volunteer("venter", approved=False), 403),
            (self.volunteer("godkjent"), 200),
            (self.owner, 200),
        ):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.get(self.url).status_code, expected, user.username)

    def test_nothing_to_show_before_it_is_uploaded(self):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_404_NOT_FOUND)

    def test_storage_is_for_those_who_lead(self):
        self.put_map(self.owner)
        self.assertEqual(self.place("a1", kind="vakt", name="Døra", oppgave="Vertskap").status_code, 200)
        self.assertEqual(self.place("b2", kind="lager", name="Pynt").status_code, 200)
        self.assertEqual(len(self.data_in(self.client.get(self.url).data["html"])["places"]), 2)

        volunteer = self.volunteer("godkjent")
        self.client.force_authenticate(volunteer)
        reply = self.client.get(self.url)
        data = self.data_in(reply.data["html"])
        self.assertEqual([p["name"] for p in data["places"]], ["Døra"])
        self.assertEqual((data["canEdit"], reply.data["can_edit"]), (False, False))
        self.assertEqual(data["places"][0]["oppgave"], "Vertskap")

    def test_it_offers_the_oppgaver_and_opens_on_the_published_one(self):
        self.put_map(self.owner)
        anything = Skill.objects.create(name="Hva som helst", is_flexible=True)
        OppgaveSlot.objects.create(event=self.event, shift=self.shift, skill=anything)
        Skill.objects.create(name="Finnes ikke i år")
        volunteer = self.volunteer("godkjent")
        Assignment.objects.create(user=volunteer, oppgave_slot=self.slot, shift=self.shift)
        self.client.force_authenticate(volunteer)
        data = self.data_in(self.client.get(self.url).data["html"])
        self.assertEqual(data["oppgaver"], ["Vertskap"])
        self.assertEqual(data["oppgave"], "")  # a draft placement is not told

        PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=volunteer, oppgave_slot=self.slot)
        self.assertEqual(self.data_in(self.client.get(self.url).data["html"])["oppgave"], "Vertskap")

    def test_only_those_who_run_it_change_it(self):
        self.put_map(self.owner)
        self.client.force_authenticate(self.volunteer("godkjent"))
        self.assertEqual(self.place("a1", kind="vakt").status_code, status.HTTP_403_FORBIDDEN)

        leder = self.person("leder")
        self.role(leder, Membership.ROLE_LEDER)
        self.client.force_authenticate(leder)
        self.assertEqual(self.place("a1", kind="vakt").status_code, status.HTTP_403_FORBIDDEN)
        koordinator = self.person("koordinator")
        self.role(koordinator, Membership.ROLE_CHECKIN_STAFF)
        self.client.force_authenticate(koordinator)
        self.assertEqual(self.place("a1", kind="vakt", antall="500", oppgave="Vertskap", vakter=["1A"]).status_code, 200)
        item = MapItem.objects.get()
        self.assertEqual((item.data["antall"], item.data["oppgave"]), (99, "Vertskap"))
        self.assertNotIn("vakter", item.data)
        self.assertEqual(self.client.put(f"{self.url}folk/a1/", {}, format="json").status_code, 404)
        self.assertEqual(self.client.delete(f"{self.url}places/a1/").status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(MapItem.objects.exists())

    def test_a_name_cannot_end_the_script(self):
        self.put_map(self.owner)
        self.place("a1", kind="vakt", name="</script><script>alert(1)</script>")
        html = self.client.get(self.url).data["html"]
        self.assertNotIn("<script>alert", html)
        self.assertEqual(self.data_in(html)["places"][0]["name"], "</script><script>alert(1)</script>")

    def test_the_schedule_says_what_there_is(self):
        volunteer = self.volunteer("godkjent")
        self.client.force_authenticate(volunteer)
        self.assertFalse(self.client.get(f"/api/events/{self.event.pk}/my-schedule/").data["map"])
        self.put_map(self.owner)
        self.client.force_authenticate(volunteer)
        with self.settings(WEBSITE_URL="https://web.example.test/"):
            schedule = self.client.get(f"/api/events/{self.event.pk}/my-schedule/").data
        self.assertTrue(schedule["map"])
        self.assertEqual(schedule["video_url"], "https://web.example.test/video/frivillig.mp4")
