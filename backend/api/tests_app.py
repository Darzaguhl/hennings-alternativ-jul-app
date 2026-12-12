import datetime

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Assignment, EventCheckIn, ShiftSignup, User
from .tests import make_event, make_slot


class MyScheduleTests(TestCase):
    """What the mobile app shows a volunteer about themselves."""

    def setUp(self):
        self.admin = User.objects.create_user(username="admin", email="a@example.com", password="pw")
        self.me = User.objects.create_user(username="me", email="me@example.com", password="pw")
        self.other = User.objects.create_user(username="other", email="o@example.com", password="pw")
        self.event = make_event(title="Alternativ Jul", created_by=self.admin)
        self.today = timezone.localdate()
        shift = self.event.shifts.create(
            title="Vakt 8", date=self.today, start_time=datetime.time(8), end_time=datetime.time(12),
            created_by=self.admin,
        )
        self.kitchen = make_slot(shift, skill_name="Kjøkken")
        self.hosting = make_slot(shift, skill_name="Vertskap")
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.me)
        ShiftSignup.objects.create(oppgave_slot=self.hosting, user=self.other)
        self.client = APIClient()
        self.client.force_authenticate(user=self.me)

    def schedule(self):
        response = self.client.get(f"/api/events/{self.event.id}/my-schedule/")
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_shows_only_my_own_signups(self):
        data = self.schedule()
        self.assertEqual([(s["shift_title"], s["skill_name"]) for s in data["signups"]], [("Vakt 8", "Kjøkken")])
        self.assertEqual((data["checked_in_at"], data["assignments"]), (None, []))

    def test_shows_check_in_and_assignment(self):
        EventCheckIn.objects.create(event=self.event, user=self.me, date=self.today)
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.me, confirmed_by=self.admin)
        data = self.schedule()
        self.assertIsNotNone(data["checked_in_at"])
        self.assertEqual(data["assignments"][0]["slot"], self.kitchen.id)

    def test_needs_a_login(self):
        self.assertIn(APIClient().get(f"/api/events/{self.event.id}/my-schedule/").status_code, (401, 403))
