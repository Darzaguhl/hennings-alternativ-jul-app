import datetime

from django.db import connection
from django.test.utils import CaptureQueriesContext

from .models import Assignment, Event, EventCheckIn, Shift, ShiftSignup, User
from .tests import make_slot
from .tests_planning import PlanningBase


class FewQueriesTests(PlanningBase):
    """The lists used to ask the database once per vakt and oppgave, which made
    every page load slow on a database that isn't next door. Their cost must not
    grow with the number of vakter."""

    def setUp(self):
        super().setUp()
        self.slots = [self.kitchen, self.hosting]
        for n in range(1, 8):
            shift = self.vakt(f"Vakt {8 + n}", self.later + datetime.timedelta(days=n))
            shift.capacity = 3
            shift.save()
            for name in ("Kjøkken", "Vertskap", "Sikkerhet"):
                slot = make_slot(shift, skill_name=name, capacity=2)
                slot.leaders.add(self.leader)
                ShiftSignup.objects.create(oppgave_slot=slot, user=self.kari)
                self.slots.append(slot)

    def queries(self, path, who=None):
        self.client.force_authenticate(user=who)
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response.data, len(ctx)

    def test_the_public_event_page_does_not_ask_once_per_oppgave(self):
        data, n = self.queries("/api/public/event/")
        self.assertLess(n, 10)
        self.assertEqual(len(data["oppgave_slots"]), len(self.slots))

    def test_the_vakt_and_oppgave_lists_do_not_either(self):
        shifts, n = self.queries(f"/api/shifts/?event={self.event.id}", self.admin)
        self.assertLess(n, 12)
        slots, n = self.queries(f"/api/oppgave-slots/?event={self.event.id}", self.admin)
        self.assertLess(n, 10)

    def test_the_counts_are_still_right(self):
        Event.objects.update(show_oppgave_counts=True)
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.kari)
        slots, _ = self.queries(f"/api/oppgave-slots/?event={self.event.id}", self.admin)
        kitchen = next(s for s in slots if s["id"] == self.kitchen.id)
        self.assertEqual((kitchen["signup_count"], kitchen["assigned_count"], kitchen["is_full"]), (1, 1, True))
        shifts, _ = self.queries(f"/api/shifts/?event={self.event.id}", self.admin)
        first = next(s for s in shifts if s["id"] == self.shift.id)
        self.assertEqual((first["signup_count"], first["assigned_count"]), (3, 1))
        later = next(s for s in shifts if s["title"] == "Vakt 9")
        self.assertEqual((later["signup_count"], later["assigned_count"], later["is_full"]), (3, 0, True))
        public, _ = self.queries("/api/public/event/")
        mine = next(s for s in public["oppgave_slots"] if s["id"] == self.kitchen.id)
        self.assertEqual((mine["signup_count"], mine["is_full"]), (1, True))

    def test_a_leader_is_still_told_which_vakter_they_lead(self):
        shifts, _ = self.queries(f"/api/shifts/?event={self.event.id}", self.leader)
        led = {s["title"] for s in shifts if s["is_led_by_viewer"]}
        self.assertIn("Vakt 8", led)
        self.assertIn("Vakt 9", led)

    def test_the_volunteer_list_does_not_ask_once_per_person(self):
        _, before = self.queries("/api/users/", self.admin)
        for n in range(25):
            User.objects.create_user(username=f"extra{n}@example.test", email=f"extra{n}@example.test")
        _, after = self.queries("/api/users/", self.admin)
        self.assertEqual(after, before)

    def test_the_volunteer_list_still_shows_who_has_taken_part(self):
        old = Event.objects.create(title="Jul 2024", is_active=False)
        then = Shift.objects.create(
            event=old, created_by=self.admin, title="Vakt", date=datetime.date(2024, 12, 24),
            start_time=datetime.time(10), end_time=datetime.time(14),
        )
        Assignment.objects.create(oppgave_slot=make_slot(then, skill_name="Kjøkken", capacity=2), user=self.kari)
        EventCheckIn.objects.create(user=self.kari, shift=then)
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.kari)  # this year, not checked in yet
        people, _ = self.queries("/api/users/", self.admin)
        kari = next(p for p in people if p["id"] == self.kari.id)
        self.assertEqual(kari["participation_years"], ["Jul 2024"])
