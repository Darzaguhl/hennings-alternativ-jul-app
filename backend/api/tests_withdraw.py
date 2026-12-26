"""Taking yourself off a vakt: the placement you had been told about goes with it."""

from rest_framework.test import APITestCase

from .models import Assignment, Event, OppgaveSlot, PublishedPlacement, Shift, ShiftSignup, Skill, User
from .publishing import diff


class WithdrawAfterPublishTests(APITestCase):
    def setUp(self):
        self.event = Event.objects.create(title="Jul", is_active=True)
        boss = User.objects.create_user(username="boss@x.no", email="boss@x.no")
        shift = Shift.objects.create(
            event=self.event, title="Vakt 4", date="2099-12-24", start_time="09:00", end_time="13:00", created_by=boss
        )
        self.kitchen = OppgaveSlot.objects.create(event=self.event, shift=shift, skill=Skill.objects.create(name="Kokk-test"))
        self.dishes = OppgaveSlot.objects.create(event=self.event, shift=shift, skill=Skill.objects.create(name="Oppvask-test"))
        self.one = User.objects.create_user(username="one@x.no", email="one@x.no")
        for slot in (self.kitchen, self.dishes):
            ShiftSignup.objects.create(oppgave_slot=slot, user=self.one)
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.one)
        PublishedPlacement.objects.create(event=self.event, shift=shift, user=self.one, oppgave_slot=self.kitchen)
        self.client.force_authenticate(self.one)

    def withdraw(self, slot):
        self.assertEqual(self.client.post(f"/api/oppgave-slots/{slot.pk}/withdraw/").status_code, 200)

    def planned(self):
        return self.client.get(f"/api/events/{self.event.pk}/my-schedule/").json()["planned"]

    def test_the_placement_stays_while_something_on_the_vakt_is_left(self):
        self.withdraw(self.dishes)
        self.assertEqual(len(self.planned()), 1)

    def test_leaving_the_vakt_takes_the_placement_and_needs_no_notice(self):
        Event.objects.update(cancel_needs_approval=False)  # leaving on their own
        self.withdraw(self.kitchen)
        self.withdraw(self.dishes)
        self.assertEqual(self.planned(), [])
        self.assertEqual(diff(self.event), ([], [], []))
