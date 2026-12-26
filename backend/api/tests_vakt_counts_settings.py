"""What the numbers count (all who asked, or the approved), and the numbers per oppgave."""

from rest_framework.test import APITestCase

from .models import Event, VaktDecision
from .tests_vakt_counts import VaktCountTests
from .models import ShiftSignup


class CountSettingTests(APITestCase):
    setUp = VaktCountTests.setUp
    public = VaktCountTests.public
    shift_row = VaktCountTests.shift_row

    def two_signups_one_waiting(self):
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.one)
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.two)
        VaktDecision.objects.create(event=self.event, shift=self.shift, user=self.two)  # waiting

    def slot_count(self, slot):
        return next(row for row in self.public()["oppgave_slots"] if row["id"] == slot.pk)["signup_count"]

    def test_requests_counts_those_still_waiting(self):
        self.two_signups_one_waiting()
        self.assertEqual(self.shift_row(self.shift.pk)["signed_up"], 2)

    def test_approved_leaves_them_out(self):
        self.two_signups_one_waiting()
        Event.objects.update(vakt_counts_mode="approved", show_oppgave_counts=True)
        self.assertEqual(self.shift_row(self.shift.pk)["signed_up"], 1)
        self.assertEqual(self.slot_count(self.kitchen), 1)
        self.assertEqual(self.public()["vakt_counts_mode"], "approved")

    def test_numbers_per_oppgave_are_off_until_turned_on(self):
        self.two_signups_one_waiting()
        self.assertIsNone(self.slot_count(self.kitchen))
        Event.objects.update(show_oppgave_counts=True)
        self.assertEqual((self.slot_count(self.kitchen), self.slot_count(self.dishes)), (2, 0))
