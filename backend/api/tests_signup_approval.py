"""Godkjenn, avslå, kanseller: what waits, what counts, and who is told."""
from unittest.mock import patch

from . import signup_log
from .models import Assignment, Event, Membership, ShiftSignup, SignupLog, SignupNote, User, VaktDecision
from .placement import board, suggest
from .tests import SignupRuleBase


class ApprovalTests(SignupRuleBase):
    def setUp(self):
        super().setUp()
        sent = patch("api.notices._tell")
        self.told = sent.start()
        self.addCleanup(sent.stop)

    def post(self, slot, action="signup", user=None):
        self.client.force_authenticate(user=user or self.volunteer)
        reply = self.client.post(f"/api/oppgave-slots/{slot.id}/{action}/", {}, format="json")
        self.assertLess(reply.status_code, 300, reply.data)

    def decide(self, action, *indexes, message="", user=None):
        self.client.force_authenticate(user=user or self.admin)
        shifts = [self.shifts[i - 1].id for i in indexes]
        body = {"event": self.event.id, "user": self.volunteer.id, "shifts": shifts, "action": action, "message": message}
        return self.client.post("/api/signups/decide/", body, format="json")

    def status(self, index):
        row = VaktDecision.objects.filter(user=self.volunteer, shift=self.shifts[index - 1]).first()
        return row.status if row else None

    def on_board(self, index):
        return [p["id"] for p in board(self.shifts[index - 1], self.admin, runs_the_door=True)["people"]]

    def test_a_new_signup_waits_and_counts_once_approved(self):
        slot = self.slot(1, "Buffet")
        self.post(slot)
        self.assertEqual((self.status(1), self.on_board(1), suggest(self.shifts[0])["placements"]), ("waiting", [], []))
        self.assertEqual(board(self.shifts[0], self.admin, runs_the_door=True)["waiting"], 1)
        self.assertEqual(self.decide("approve", 1, message="Velkommen!").data, {"changed": [self.shifts[0].id]})
        self.assertEqual((self.status(1), self.on_board(1)), ("approved", [self.volunteer.id]))
        lines = self.told.call_args.args[2]
        self.assertTrue(lines[0].startswith("Påmeldingen din er godkjent: "))
        self.assertIn("Melding fra arrangøren: Velkommen!", lines)
        self.post(self.slot(1, "Kjøkken"))  # another oppgave on an approved vakt asks nothing new
        self.assertEqual(self.status(1), "approved")

    def test_each_vakt_is_answered_for_itself_and_one_message_covers_several(self):
        self.post(self.slot(1, "Buffet"))
        self.post(self.slot(3, "Oppvask"))
        self.decide("approve", 1)
        self.assertEqual((self.status(1), self.status(3)), ("approved", "waiting"))
        self.post(self.slot(5, "Buffet"))
        self.told.reset_mock()
        self.decide("approve", 1, 3, 5)
        self.assertEqual(self.told.call_count, 1)
        self.assertEqual(sum(line.startswith("Påmeldingen din er godkjent: ") for line in self.told.call_args.args[2]), 2)

    def test_denying_takes_the_signups_away_and_approving_brings_them_back_in_order(self):
        for slot in (self.slot(1, "Vertskap"), self.slot(1, "Buffet")):
            self.post(slot)
        Assignment.objects.create(oppgave_slot=self.slot(1, "Buffet"), user=self.volunteer, confirmed_by=self.admin)  # approves
        VaktDecision.objects.update(status=VaktDecision.WAITING)
        self.decide("deny", 1)
        self.assertEqual((self.status(1), ShiftSignup.objects.count(), Assignment.objects.count()), ("denied", 0, 0))
        (person,) = signup_log.everyone(self.event)
        self.assertEqual([(v["status"], [c["name"] for c in v["choices"]]) for v in person["vakter"]], [("denied", ["Vertskap", "Buffet"])])
        self.decide("approve", 1)
        (person,) = signup_log.everyone(self.event)
        self.assertEqual([(v["status"], [c["name"] for c in v["choices"]]) for v in person["vakter"]], [("approved", ["Vertskap", "Buffet"])])
        self.assertEqual(
            list(SignupLog.objects.filter(source="admin").order_by("id").values_list("action", flat=True)),
            ["deny", "approve"],
        )

    def test_signing_up_again_after_a_no_waits_again_and_a_swap_after_a_yes_does_not(self):
        Event.objects.update(cancel_needs_approval=False)  # leaving on their own
        buffet, kitchen = self.slot(1, "Buffet"), self.slot(1, "Kjøkken")
        self.post(buffet)
        self.decide("deny", 1)
        self.post(buffet)
        self.assertEqual(self.status(1), "waiting")
        self.decide("approve", 1)
        self.post(buffet, "withdraw")
        self.post(kitchen)
        self.assertEqual(self.status(1), "approved")

    def test_a_no_is_for_the_waiting_and_an_approved_signup_is_cancelled(self):
        self.post(self.slot(1, "Buffet"))
        self.assertEqual(self.decide("cancel", 1).data, {"changed": []})
        self.decide("approve", 1)
        self.told.reset_mock()
        self.assertEqual(self.decide("deny", 1).data, {"changed": []})
        self.assertEqual((self.status(1), ShiftSignup.objects.count(), self.told.call_count), ("approved", 1, 0))
        self.assertEqual(self.decide("cancel", 1).data, {"changed": [self.shifts[0].id]})
        self.assertEqual((self.status(1), ShiftSignup.objects.count()), ("cancelled", 0))

    def test_withdrawing_an_unanswered_signup_leaves_no_question(self):
        Event.objects.update(cancel_needs_approval=False)  # leaving on their own
        buffet = self.slot(1, "Buffet")
        self.post(buffet)
        self.post(buffet, "withdraw")
        self.assertIsNone(self.status(1))

    def test_signups_from_before_count_as_approved(self):
        ShiftSignup.objects.create(oppgave_slot=self.slot(1, "Buffet"), user=self.volunteer)
        self.assertEqual(self.on_board(1), [self.volunteer.id])
        (person,) = signup_log.everyone(self.event)
        self.assertEqual(person["vakter"][0]["status"], "approved")
        self.post(self.slot(1, "Kjøkken"))
        self.assertIsNone(self.status(1))

    def test_placing_someone_approves_them(self):
        slot = self.slot(1, "Buffet")
        self.post(slot)
        Assignment.objects.create(oppgave_slot=slot, user=self.volunteer, confirmed_by=self.admin)
        self.assertEqual(self.status(1), "approved")

    def test_only_admins_answer_and_comment_and_the_comment_is_theirs_alone(self):
        self.post(self.slot(1, "Buffet"))
        leder = User.objects.create_user(username="leder", email="leder@example.test")
        Membership.objects.create(event=self.event, user=leder, role=Membership.ROLE_LEDER)
        for user in (leder, self.volunteer):
            self.assertEqual(self.decide("approve", 1, user=user).status_code, 403)
        self.client.force_authenticate(user=self.admin)
        body = {"event": self.event.id, "user": self.volunteer.id, "comment": "Ring først"}
        self.assertEqual(self.client.put("/api/signups/note/", body, format="json").status_code, 200)
        self.assertEqual(signup_log.everyone(self.event)[0]["note"], "Ring først")
        self.client.force_authenticate(user=self.volunteer)
        self.assertNotIn("Ring først", str(self.client.get(f"/api/users/{self.volunteer.id}/profile/").data))
        self.client.force_authenticate(user=self.admin)
        self.client.put("/api/signups/note/", {**body, "comment": " "}, format="json")
        self.assertEqual(SignupNote.objects.count(), 0)

    def test_a_refused_request_changes_nothing(self):
        self.post(self.slot(1, "Buffet"))
        self.assertEqual(self.decide("delete", 1).status_code, 400)
        self.assertEqual(self.decide("approve").status_code, 400)
        self.assertEqual(self.status(1), "waiting")

    def test_the_volunteer_sees_whether_they_are_approved(self):
        self.post(self.slot(1, "Buffet"))
        self.client.force_authenticate(user=self.volunteer)
        (entry,) = self.client.get(f"/api/events/{self.event.id}/my-schedule/").data["signups"]
        self.assertEqual(entry["approval"], "waiting")
