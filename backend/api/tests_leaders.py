import datetime

from django.test import TestCase
from rest_framework.test import APIClient

from .models import Assignment, EventCheckIn, Membership, ShiftSignup, User
from .tests import make_event, make_slot


class OppgaveLeaderTests(TestCase):
    """Leadership belongs to one oppgave on one vakt, not to the whole vakt."""

    def setUp(self):
        self.admin = User.objects.create_user(username="admin", email="admin@example.com", password="pw")
        self.kitchen_leader = User.objects.create_user(username="kl", email="kl@example.com", password="pw")
        self.cook = User.objects.create_user(username="cook", email="cook@example.com", password="pw")
        self.host = User.objects.create_user(username="host", email="host@example.com", password="pw")
        self.event = make_event(title="Alternativ Jul", created_by=self.admin)
        self.today = datetime.date.today()
        self.shift = self.event.shifts.create(
            title="Vakt 5", date=self.today, start_time=datetime.time(16, 0),
            end_time=datetime.time(22, 0), created_by=self.admin,
        )
        self.kitchen = make_slot(self.shift, skill_name="Kjøkken")
        self.hosting = make_slot(self.shift, skill_name="Vertskap")
        self.client = APIClient()

    def _as(self, user):
        self.client.force_authenticate(user=user)
        return self.client

    def _make_leader(self):
        """An oppgaveleder with no event-wide role: what the oppgave alone lets a person do."""
        self.kitchen.leaders.add(self.kitchen_leader)

    def test_admin_sets_leaders_on_an_oppgave(self):
        Membership.objects.create(event=self.event, user=self.kitchen_leader, role=Membership.ROLE_LEDER)
        response = self._as(self.admin).patch(
            f"/api/oppgave-slots/{self.kitchen.id}/", {"leader_ids": [self.kitchen_leader.id]}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual([u["email"] for u in response.data["leaders"]], ["kl@example.com"])
        self.assertTrue(self.kitchen.is_led_by(self.kitchen_leader))
        self.assertFalse(self.hosting.is_led_by(self.kitchen_leader))

    def test_viewer_flags_follow_the_oppgave(self):
        self._make_leader()
        client = self._as(self.kitchen_leader)
        slots = client.get(f"/api/oppgave-slots/?shift={self.shift.id}").data
        self.assertEqual({s["skill_name"]: s["is_led_by_viewer"] for s in slots}, {"Kjøkken": True, "Vertskap": False})
        self.assertTrue(client.get(f"/api/shifts/{self.shift.id}/").data["is_led_by_viewer"])
        self.assertEqual(client.get(f"/api/events/{self.event.id}/").data["viewer_role"], "shift_leader")

    def test_leader_cannot_assign_another_oppgave_on_the_same_vakt(self):
        self._make_leader()
        ShiftSignup.objects.create(oppgave_slot=self.hosting, user=self.host)
        EventCheckIn.objects.create(event=self.event, user=self.host, date=self.today)
        response = self._as(self.kitchen_leader).post(
            f"/api/events/{self.event.id}/assign/",
            {"user_id": self.host.id, "oppgave_slot_id": self.hosting.id}, format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_leader_sees_and_follows_up_only_their_own_team(self):
        self._make_leader()
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.cook, confirmed_by=self.admin)
        Assignment.objects.create(oppgave_slot=self.hosting, user=self.host, confirmed_by=self.admin)
        client = self._as(self.kitchen_leader)

        team = client.get(f"/api/shifts/{self.shift.id}/assignments/").data
        self.assertEqual([a["user"]["email"] for a in team], ["cook@example.com"])

        own = {"shift": self.shift.id, "user": self.cook.id}
        other = {"shift": self.shift.id, "user": self.host.id}
        self.assertEqual(client.post("/api/commendations/", own, format="json").status_code, 201)
        self.assertEqual(client.post("/api/commendations/", other, format="json").status_code, 403)
        self.assertEqual(client.post("/api/ratings/", {**own, "level": "god"}, format="json").status_code, 201)
        self.assertEqual(client.post("/api/ratings/", {**other, "level": "god"}, format="json").status_code, 403)

    def test_admin_sees_the_whole_vakt(self):
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.cook, confirmed_by=self.admin)
        Assignment.objects.create(oppgave_slot=self.hosting, user=self.host, confirmed_by=self.admin)
        team = self._as(self.admin).get(f"/api/shifts/{self.shift.id}/assignments/").data
        self.assertEqual(len(team), 2)
