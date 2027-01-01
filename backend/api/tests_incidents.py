"""«Hendelser»: who may report one during a vakt, who reads the list, and who may mark one done."""
from unittest import mock

from .models import HelpRequest, Incident, Membership, OppgaveSlot, Skill, User
from .tests_attendance_vakt import VaktBase, at


class IncidentTests(VaktBase):
    def setUp(self):
        super().setUp()
        self.slot = OppgaveSlot.objects.get(shift=self.morning)
        self.other = OppgaveSlot.objects.create(
            event=self.event, shift=self.morning, skill=Skill.objects.create(name="Annen")
        )
        self.boss = self.person("boss")
        Membership.objects.create(event=self.event, user=self.boss, role=Membership.ROLE_LEDER)
        self.kitchen = self.person("kitchen")
        self.slot.leaders.add(self.kitchen)
        self.floor = self.person("floor")
        self.other.leaders.add(self.floor)
        self.nobody = self.person("nobody")

    def person(self, name):
        return User.objects.create_user(username=name, email=f"{name}@example.com", password="pw", first_name=name)

    def report(self, user, **body):
        self.client.force_authenticate(user)
        data = {"shift": self.morning.id, "kind": "security", "text": "Krangel ved døren", **body}
        return self.client.post(f"/api/events/{self.event.id}/incidents/", data, format="json")

    def handle(self, user, incident, resolution=""):
        self.client.force_authenticate(user)
        url = f"/api/events/{self.event.id}/incidents/{incident}/handle/"
        return self.client.post(url, {"resolution": resolution}, format="json")

    def log(self, user):
        self.client.force_authenticate(user)
        return self.client.get(f"/api/events/{self.event.id}/live/?shift={self.morning.id}").data["log"]

    def now_at(self, user, hour, minute=0):
        self.client.force_authenticate(user)
        with mock.patch("django.utils.timezone.now", return_value=at(hour, minute)):
            return self.client.get(f"/api/events/{self.event.id}/live/").data

    def test_a_leader_reports_and_the_other_leaders_on_the_vakt_read_it(self):
        self.assertEqual(self.report(self.kitchen, slot=self.slot.id).status_code, 201)
        entry = self.log(self.floor)[0]
        self.assertEqual(
            (entry["type"], entry["kind"], entry["name"], entry["by"], entry["text"], entry["can_close"]),
            ("incident", "security", "Oppgave", "kitchen", "Krangel ved døren", False),
        )
        self.assertTrue(self.log(self.boss)[0]["can_close"])

    def test_who_may_not_report(self):
        self.assertEqual(self.report(self.nobody).status_code, 403)
        self.assertEqual(self.report(self.kitchen, shift=self.evening_shift().id).status_code, 403)
        self.assertFalse(Incident.objects.exists())

    def test_what_is_refused(self):
        for body in ({"text": "   "}, {"text": "x" * 1001}, {"kind": "help"}):
            self.assertEqual(self.report(self.kitchen, **body).status_code, 400, body)
        elsewhere = OppgaveSlot.objects.create(
            event=self.event, shift=self.evening_shift(), skill=Skill.objects.create(name="Kveld")
        )
        self.assertEqual(self.report(self.kitchen, slot=elsewhere.id).status_code, 404)
        self.assertEqual(self.report(self.kitchen, slot="abc").status_code, 404)

    def evening_shift(self):
        if not hasattr(self, "_evening"):
            self._evening = self.vakt("Natt", 22, 23)
        return self._evening

    def test_marking_done(self):
        incident = self.report(self.kitchen, slot=self.slot.id).data["id"]
        self.assertEqual(self.handle(self.floor, incident).status_code, 403)
        self.assertEqual(self.handle(self.boss, incident, "Ordnet").status_code, 200)
        # The first answer is the one on record.
        self.handle(self.kitchen, incident, "Noe annet")
        entry = self.log(self.kitchen)[0]
        self.assertEqual((entry["resolution"], entry["closed_by"], entry["can_close"]), ("Ordnet", "boss", False))

    def test_open_first_urgent_on_top_and_help_requests_stay_in_the_list(self):
        done = self.report(self.kitchen, text="ferdig").data["id"]
        self.handle(self.boss, done)
        self.report(self.kitchen, text="haster", urgent=True)
        HelpRequest.objects.create(
            event=self.event, shift=self.morning, oppgave_slot=self.slot, requested_by=self.kitchen, needed=2
        )
        self.assertEqual([e["text"] or e["type"] for e in self.log(self.floor)], ["haster", "help", "ferdig"])

    def test_overlapping_vakter_are_both_shown(self):
        self.vakt("Midt", 12, 18)
        shown = [v["shift"]["title"] for v in self.now_at(self.boss, 13)["running"]]
        self.assertEqual(len(shown), 2)
        self.assertEqual(shown[-1], "Midt")

    def test_an_unsolved_hendelse_follows_to_the_next_vakt_a_solved_one_does_not(self):
        self.report(self.kitchen, text="uløst")
        self.handle(self.boss, self.report(self.kitchen, text="løst").data["id"])
        self.vakt("Sent", 22, 23)
        data = self.now_at(self.boss, 22, 10)
        shown = [v["shift"]["title"] for v in data["running"]]
        self.assertIn("Sent", shown)
        self.assertNotIn(self.morning.title, shown)
        self.assertEqual([e["text"] for e in data["log"]], ["uløst"])

    def test_historikk_holds_everything_for_those_who_run_the_event(self):
        self.report(self.kitchen)
        url = f"/api/events/{self.event.id}/incidents/"
        self.client.force_authenticate(self.boss)  # a leder
        self.assertEqual(self.client.get(url).status_code, 403)
        Membership.objects.filter(user=self.boss).update(role=Membership.ROLE_CHECKIN_STAFF)
        self.assertEqual([e["text"] for e in self.client.get(url).data["log"]], ["Krangel ved døren"])
        self.client.force_authenticate(self.kitchen)
        self.assertEqual(self.client.get(url).status_code, 403)
