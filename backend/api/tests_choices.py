"""The priority of a volunteer's choices: the order they are picked in, «Hva som helst» last."""
from .choices import choice_numbers
from .models import VaktDecision, ShiftSignup
from .tests import SignupRuleBase


class PriorityTests(SignupRuleBase):
    def pick(self, *names):
        for name in names:
            slot = self.flex(1) if name == "Hva som helst" else self.slot(1, name)
            self.assertEqual(self.sign_up(slot).status_code, 201, name)

    def mine(self):
        self.client.force_authenticate(user=self.volunteer)
        data = self.client.get(f"/api/events/{self.event.id}/my-schedule/").data
        return [(s["skill_name"], s["choice"]) for s in data["signups"]]

    def test_choices_are_numbered_in_the_order_picked_and_the_fallback_is_last(self):
        self.pick("Vertskap", "Hva som helst", "Buffet", "Kjøkken")
        self.assertEqual(self.mine(), [("Vertskap", 1), ("Buffet", 2), ("Kjøkken", 3), ("Hva som helst", None)])

    def test_removing_and_picking_again_moves_a_choice_last(self):
        self.pick("Vertskap", "Buffet")
        self.client.post(f"/api/oppgave-slots/{ShiftSignup.objects.order_by('id').first().oppgave_slot_id}/withdraw/")
        self.pick("Vertskap")
        self.assertEqual(self.mine(), [("Buffet", 1), ("Vertskap", 2)])

    def test_numbers_are_per_vakt(self):
        self.pick("Vertskap")
        self.sign_up(self.slot(3, "Buffet"))
        rows = ShiftSignup.objects.select_related("oppgave_slot__skill")
        self.assertEqual(sorted(choice_numbers(rows).values()), [1, 1])

    def test_at_check_in_the_first_choice_is_suggested_first(self):
        self.pick("Vertskap", "Buffet", "Hva som helst")
        VaktDecision.objects.update(status=VaktDecision.APPROVED)  # only approved signups count at the door
        self.client.force_authenticate(user=self.admin)
        reply = self.client.post(f"/api/events/{self.event.id}/checkin/", {"user_id": self.volunteer.id}, format="json")
        self.assertEqual(reply.status_code, 202, reply.data)
        (entry,) = self.client.get(f"/api/events/{self.event.id}/pool/").data
        self.assertEqual([c["oppgave_slot"]["skill_name"] for c in entry["candidates"]], ["Vertskap", "Buffet", "Hva som helst"])
        self.assertEqual(entry["suggested_oppgave_slot"]["skill_name"], "Vertskap")
