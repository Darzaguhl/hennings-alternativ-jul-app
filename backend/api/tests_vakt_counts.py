"""«N påmeldt» per vakt for volunteers, and the setting that turns it off."""

from rest_framework.test import APITestCase

from .models import Assignment, Event, OppgaveSlot, Shift, ShiftSignup, Skill, User


class VaktCountTests(APITestCase):
    def setUp(self):
        self.event = Event.objects.create(title="Jul", is_active=True)
        boss = User.objects.create_user(username="boss@x.no", email="boss@x.no")
        day = {"event": self.event, "date": "2026-12-24", "created_by": boss}
        self.shift = Shift.objects.create(title="Vakt 4", start_time="09:00", end_time="13:00", **day)
        self.empty = Shift.objects.create(title="Vakt 5", start_time="13:00", end_time="23:00", **day)
        kitchen = Skill.objects.create(name="Kokk-test")
        dishes = Skill.objects.create(name="Oppvask-test")
        self.kitchen = OppgaveSlot.objects.create(event=self.event, shift=self.shift, skill=kitchen, min_count=2)
        self.dishes = OppgaveSlot.objects.create(event=self.event, shift=self.shift, skill=dishes, min_count=3)
        self.one = User.objects.create_user(username="one@x.no", email="one@x.no")
        self.two = User.objects.create_user(username="two@x.no", email="two@x.no")

    def public(self):
        response = self.client.get("/api/public/event/")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def shift_row(self, pk):
        return next(row for row in self.public()["shifts"] if row["id"] == pk)

    def test_each_person_counts_once_on_a_vakt(self):
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.one)
        ShiftSignup.objects.create(oppgave_slot=self.dishes, user=self.one)
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.one)
        Assignment.objects.create(oppgave_slot=self.dishes, user=self.two)  # placed without having signed up
        self.assertEqual(self.shift_row(self.shift.pk)["signed_up"], 2)
        self.assertEqual(self.shift_row(self.shift.pk)["needed"], 5)

    def test_a_vakt_nobody_has_set_numbers_for_has_no_needed(self):
        row = self.shift_row(self.empty.pk)
        self.assertEqual((row["signed_up"], row["needed"]), (0, None))

    def test_turned_off_shows_no_numbers_anywhere(self):
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.one)
        self.event.show_vakt_counts = False
        self.event.save()
        body = self.public()
        self.assertTrue(all(row["signed_up"] is None and row["needed"] is None for row in body["shifts"]))
        self.assertTrue(all(slot["signup_count"] is None for slot in body["oppgave_slots"]))
        self.client.force_authenticate(self.one)
        mine = self.client.get(f"/api/events/{self.event.pk}/my-schedule/").json()
        self.assertIsNone(mine["vakt_counts"])

    def test_the_app_gets_the_same_numbers(self):
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.one)
        self.client.force_authenticate(self.one)
        mine = self.client.get(f"/api/events/{self.event.pk}/my-schedule/").json()
        self.assertEqual(mine["vakt_counts"][str(self.shift.pk)], {"signed_up": 1, "needed": 5})

    def test_on_from_the_start(self):
        self.assertTrue(Event.objects.create(title="Ny").show_vakt_counts)
