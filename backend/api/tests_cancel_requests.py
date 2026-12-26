"""A binding signup: leaving a vakt is a request with a message, which the planners answer."""

from rest_framework.test import APITestCase

from .models import Assignment, Event, Membership, OppgaveSlot, PublishedPlacement, Shift, ShiftSignup, Skill, User, VaktDecision
from .publishing import diff


class CancelRequestTests(APITestCase):
    def setUp(self):
        self.event = Event.objects.create(title="Jul", is_active=True)
        self.boss = User.objects.create_user(username="boss@x.no", email="boss@x.no")
        Membership.objects.create(event=self.event, user=self.boss, role=Membership.ROLE_OWNER)
        self.shift = Shift.objects.create(
            event=self.event, title="Vakt 4", date="2099-12-24", start_time="09:00", end_time="13:00", created_by=self.boss
        )
        self.kitchen = OppgaveSlot.objects.create(event=self.event, shift=self.shift, skill=Skill.objects.create(name="Kokk-test"))
        self.one = User.objects.create_user(username="one@x.no", email="one@x.no")
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.one)
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.one)
        PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=self.one, oppgave_slot=self.kitchen)

    def ask(self, message="Jeg er syk", method="post"):
        self.client.force_authenticate(self.one)
        return getattr(self.client, method)(f"/api/shifts/{self.shift.pk}/cancel-request/", {"message": message, "via": "web"}, format="json")

    def withdraw(self):
        self.client.force_authenticate(self.one)
        return self.client.post(f"/api/oppgave-slots/{self.kitchen.pk}/withdraw/")

    def answer(self, action, message="", by=None):
        self.client.force_authenticate(by or self.boss)
        body = {"event": self.event.pk, "user": self.one.pk, "shifts": [self.shift.pk], "action": action, "message": message}
        return self.client.post("/api/signups/decide/", body, format="json")

    def schedule(self):
        self.client.force_authenticate(self.one)
        return self.client.get(f"/api/events/{self.event.pk}/my-schedule/").json()

    def on_the_vakt(self):
        return ShiftSignup.objects.filter(user=self.one).exists()

    def test_the_last_oppgave_on_a_vakt_cannot_simply_be_withdrawn(self):
        response = self.withdraw()
        self.assertEqual((response.status_code, response.json()["code"]), (400, "cancel_request_required"))
        self.assertTrue(self.on_the_vakt())

    def test_with_the_setting_off_they_leave_by_themselves_and_cannot_ask(self):
        Event.objects.update(cancel_needs_approval=False)
        self.assertEqual(self.ask().status_code, 400)
        self.assertEqual(self.withdraw().status_code, 200)
        self.assertFalse(self.on_the_vakt())

    def test_a_request_needs_a_message_and_leaves_them_on_the_vakt(self):
        self.assertEqual(self.ask("   ").status_code, 400)
        self.assertEqual(self.ask().status_code, 201)
        self.assertTrue(self.on_the_vakt())
        self.assertEqual(self.schedule()["cancel_requests"][str(self.shift.pk)]["message"], "Jeg er syk")

    def test_the_planners_see_the_request(self):
        self.ask()
        self.client.force_authenticate(self.boss)
        person = next(p for p in self.client.get(f"/api/signups/?event={self.event.pk}").json() if p["user"] == self.one.pk)
        self.assertEqual(person["vakter"][0]["cancel_reason"], "Jeg er syk")
        self.assertIsNotNone(person["vakter"][0]["cancel_requested_at"])
        self.assertEqual(person["history"][0]["action"], "request")
        items = self.client.get(f"/api/events/{self.event.pk}/todo/").json()["items"]
        self.assertEqual(next(i["count"] for i in items if i["key"] == "cancel_requests"), 1)

    def test_releasing_takes_them_off_and_needs_no_further_notice(self):
        self.ask()
        self.assertEqual(self.answer("release").json()["changed"], [self.shift.pk])
        self.assertFalse(self.on_the_vakt())
        self.assertFalse(Assignment.objects.exists())
        self.assertEqual(diff(self.event), ([], [], []))
        row = VaktDecision.objects.get(user=self.one)
        self.assertEqual((row.status, row.cancel_requested_at, row.cancel_reason), ("cancelled", None, "Jeg er syk"))

    def test_keeping_them_closes_the_request(self):
        self.ask()
        self.answer("keep", "Vi har ingen andre")
        self.assertTrue(self.on_the_vakt())
        self.assertEqual(self.schedule()["cancel_requests"], {})
        self.assertEqual(self.answer("release").json()["changed"], [])  # nothing is being asked any more

    def test_they_can_take_the_request_back(self):
        self.ask()
        self.assertEqual(self.ask(method="delete").status_code, 204)
        self.assertEqual(self.schedule()["cancel_requests"], {})

    def test_only_an_admin_answers(self):
        self.ask()
        self.assertEqual(self.answer("release", by=self.one).status_code, 403)

    def test_someone_not_on_the_vakt_cannot_ask(self):
        ShiftSignup.objects.all().delete()
        self.assertEqual(self.ask().status_code, 400)
