"""What the door needs to know about each of today's vakter: who belongs there, who is in, who waits."""
from unittest import mock

from .models import Assignment, EventCheckIn, OppgaveSlot, ShiftSignup, User, VaktDecision
from .tests_attendance_vakt import VaktBase, at


class ArrivalsTests(VaktBase):
    def morning_vakt(self):
        with mock.patch("django.utils.timezone.now", return_value=at(9, 30)):
            reply = self.client.get(f"/api/events/{self.event.id}/arrivals/")
        return next(v for v in reply.data["vakter"] if v["shift"] == self.morning.id)

    def person(self, name):
        return User.objects.create_user(username=name, email=f"{name}@example.com", password="pw")

    def test_placed_people_and_leaders_belong_to_the_vakt_without_a_signup(self):
        slot = OppgaveSlot.objects.get(shift=self.morning)
        placed, leader = self.person("placed"), self.person("leader")
        Assignment.objects.create(oppgave_slot=slot, user=placed)
        slot.leaders.add(leader)
        vakt = self.morning_vakt()
        missing = {p["user"]: p["oppgaver"] for p in vakt["missing"]}
        self.assertEqual(set(missing), {self.me.pk, placed.pk, leader.pk})
        self.assertEqual((missing[placed.pk], missing[leader.pk]), (["Oppgave"], ["Leder Oppgave"]))
        self.assertEqual(vakt["expected"], 3)

    def test_who_is_in_walk_ins_too_and_who_waits_for_approval(self):
        waiting, walk_in = self.person("waiting"), self.person("walkin")
        ShiftSignup.objects.create(oppgave_slot=OppgaveSlot.objects.get(shift=self.morning), user=waiting)
        VaktDecision.objects.create(user=waiting, shift=self.morning, event=self.event)
        EventCheckIn.objects.create(user=walk_in, shift=self.morning, event=self.event)
        vakt = self.morning_vakt()
        self.assertEqual(vakt["waiting"], [waiting.pk])
        self.assertEqual(vakt["here"], [walk_in.pk])
        self.assertEqual((vakt["expected"], vakt["arrived"]), (1, 0))

    def test_the_check_in_window(self):
        vakt = self.morning_vakt()
        self.assertEqual((vakt["opens"], vakt["closes"]), (at(8, 15).isoformat(), at(16).isoformat()))
