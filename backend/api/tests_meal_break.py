"""The food break on a vakt, and that the volunteer is told about it."""
import datetime

from django.utils import timezone
from rest_framework.test import APIClient

from . import publishing
from .models import Assignment
from .tests_planning import PlanningBase


class MealBreakTests(PlanningBase):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def save(self, **body):
        return self.api.patch(f"/api/shifts/{self.shift.id}/", body, format="json")

    def test_an_admin_sets_and_removes_the_break(self):
        reply = self.save(meal_start="12:30", meal_end="13:00", meal_note="Pizza")
        self.assertEqual(reply.status_code, 200)
        self.assertEqual((reply.json()["meal_start"], reply.json()["meal_end"], reply.json()["meal_note"]),
                         ("12:30:00", "13:00:00", "Pizza"))
        self.assertIsNone(self.save(meal_start=None, meal_end=None, meal_note="").json()["meal_start"])

    def test_half_a_break_is_refused(self):
        self.assertEqual(self.save(meal_start="12:30").status_code, 400)
        self.assertEqual(self.save(meal_start="12:30", meal_end="12:30").status_code, 400)
        self.assertEqual(self.save(meal_start="23:45", meal_end="00:15").status_code, 200)  # a night vakt

    def test_the_volunteer_sees_it_in_what_they_have_been_told(self):
        self.shift.date = timezone.localdate() + datetime.timedelta(days=1)
        self.shift.meal_start, self.shift.meal_end, self.shift.meal_note = datetime.time(12, 30), datetime.time(13), "Pizza"
        self.shift.save()
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.kari)
        publishing.publish(self.event, self.admin)
        mine = publishing.told(self.event, self.kari)[0]
        self.assertEqual((mine["meal_start"], mine["meal_end"], mine["meal_note"]),
                         (datetime.time(12, 30), datetime.time(13), "Pizza"))
