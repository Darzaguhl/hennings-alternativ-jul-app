"""What the signup page on the website is sent: the oppgave texts, and the answer to an e-mail already registered."""
import datetime

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Event, Membership, OppgaveSlot, Shift, Skill
from .tests_donor_inbox import person


class SignupPageTests(TestCase):
    def setUp(self):
        cache.clear()  # the register endpoint is rate limited
        self.admin = person("boss")
        self.event = Event.objects.create(title="Jul", created_by=self.admin, is_active=True)
        Membership.objects.create(event=self.event, user=self.admin, role=Membership.ROLE_ADMIN)
        shift = Shift.objects.create(
            event=self.event, title="Vakt 1", date=timezone.localdate(), start_time=datetime.time(9),
            end_time=datetime.time(15), created_by=self.admin,
        )
        self.skill = Skill.objects.create(name="Testoppgave", summary="Kort om den.", instructions="Bare for plasserte.")
        OppgaveSlot.objects.create(event=self.event, shift=shift, skill=self.skill)
        self.client = APIClient()

    def register(self, email):
        return self.client.post("/api/register/", {
            "email": email, "first_name": "Kari", "last_name": "Prøve", "phone": "00000000",
            "address": "Prøvegata 1", "birthdate": "1990-01-01",
        }, format="json")

    def test_the_summary_is_public_and_the_instructions_are_not(self):
        slot = self.client.get("/api/public/event/").json()["oppgave_slots"][0]
        self.assertEqual(slot["skill_summary"], "Kort om den.")
        listed = self.client.get("/api/public/skills/").json()
        mine = next(s for s in listed if s["name"] == "Testoppgave")
        self.assertEqual(mine["summary"], "Kort om den.")
        self.assertNotIn("instructions", mine)

    def test_an_email_already_registered_has_a_code_and_a_norwegian_message(self):
        self.assertEqual(self.register("kari@example.test").status_code, 201)
        again = self.register("Kari@Example.test")
        self.assertEqual(again.status_code, 400)
        self.assertEqual(again.json()["code"], "email_exists")
        self.assertEqual(again.json()["email"], ["Denne e-postadressen er allerede registrert."])

    def test_other_mistakes_have_no_code(self):
        reply = self.client.post("/api/register/", {"email": "ny@example.test"}, format="json")
        self.assertEqual(reply.status_code, 400)
        self.assertNotIn("code", reply.json())

    def test_staff_can_rewrite_the_summary(self):
        self.client.force_authenticate(user=self.admin)
        reply = self.client.patch(f"/api/skills/{self.skill.pk}/", {"summary": "Ny tekst."}, format="json")
        self.assertEqual(reply.status_code, 200)
        self.skill.refresh_from_db()
        self.assertEqual(self.skill.summary, "Ny tekst.")
