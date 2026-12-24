"""The wall screen shows no names and nothing written; an urgent hendelse is pushed to those chosen."""
import json
from unittest import mock

from django.test import override_settings

from .models import (
    Assignment, DoorScreen, HelpRequest, Incident, Membership, OppgaveSlot, PushDevice, Skill, User,
)
from .tests_attendance_vakt import VaktBase, at


class Base(VaktBase):
    def setUp(self):
        super().setUp()
        self.slot = OppgaveSlot.objects.get(shift=self.morning)
        self.lead = self.person("Ledersen")
        self.slot.leaders.add(self.lead)

    def person(self, name, role=None):
        user = User.objects.create_user(username=name, email=f"{name}@example.com", password="pw", first_name=name)
        if role:
            Membership.objects.create(event=self.event, user=user, role=role)
        return user

    def url(self, path):
        return f"/api/events/{self.event.id}/{path}/"


class WallScreenTests(Base):
    def link(self, kind="wall-screens"):
        self.client.force_authenticate(self.admin)
        reply = self.client.post(self.url(kind), {"label": "Pauserommet"}, format="json")
        self.assertEqual(reply.status_code, 201)
        return reply.data

    def feed(self, token, scheme="WallScreen", path="wall-screen"):
        self.client.force_authenticate(None)
        with mock.patch("django.utils.timezone.now", return_value=at(10)):
            return self.client.get(f"/api/{path}/", HTTP_AUTHORIZATION=f"{scheme} {token}")

    def test_it_shows_counts_and_oppgaver_but_no_names_or_text(self):
        hidden = self.person("Navnesen")
        Assignment.objects.create(oppgave_slot=self.slot, user=hidden)
        HelpRequest.objects.create(
            event=self.event, shift=self.morning, oppgave_slot=self.slot, requested_by=self.lead, needed=2, note="Hemmelig"
        )
        Incident.objects.create(
            event=self.event, shift=self.morning, oppgave_slot=self.slot, reported_by=self.lead, text="Privat", urgent=True
        )
        screen = self.link()
        with mock.patch("django.utils.timezone.now", return_value=at(10)):
            DoorScreen.objects.filter(pk=screen["id"]).update(expires_at=at(20))
        reply = self.feed(screen["token"])
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.data["incidents"], {"open": 1, "urgent": 1})
        vakt = reply.data["vakter"][0]
        self.assertEqual((vakt["stations"][0]["planned"], vakt["help"][0]["left"]), (1, 2))
        shown = json.dumps(reply.data, default=str)
        for secret in ("Navnesen", "Ledersen", "Hemmelig", "Privat", "example.com"):
            self.assertNotIn(secret, shown)

    def test_a_link_for_one_kind_of_screen_is_no_use_for_the_other(self):
        wall, door = self.link()["token"], self.link("door-screens")["token"]
        self.assertEqual(self.feed(wall, "DoorScreen", "door-screen").status_code, 401)
        self.assertEqual(self.feed(door).status_code, 401)
        self.client.force_authenticate(self.admin)
        self.assertEqual([len(self.client.get(self.url(k)).data) for k in ("wall-screens", "door-screens")], [1, 1])

    def test_a_disconnected_screen_shows_nothing_and_volunteers_cannot_link_one(self):
        screen = self.link()
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.delete(self.url(f"wall-screens/{screen['id']}")).status_code, 204)
        self.assertEqual(self.feed(screen["token"]).status_code, 401)
        self.client.force_authenticate(self.lead)
        self.assertEqual(self.client.post(self.url("wall-screens"), {}, format="json").status_code, 403)


@override_settings(PUSH_ENABLED=True)
class UrgentAlertTests(Base):
    def report(self, user, urgent=True):
        self.client.force_authenticate(user)
        body = {"shift": self.morning.id, "slot": self.slot.id, "kind": "health", "text": "Privat", "urgent": urgent}
        with mock.patch("api.incidents.push.notify") as notify:
            self.assertEqual(self.client.post(self.url("incidents"), body, format="json").status_code, 201)
        return notify

    def reached(self, notify):
        return {u.first_name or u.username for u in notify.call_args.args[0]}

    def test_admins_by_default_without_the_text(self):
        notify = self.report(self.lead)
        people, title, body, data = notify.call_args.args
        self.assertEqual({u.pk for u in people}, {self.admin.pk})
        self.assertEqual(title, "Haster: Helse og skade")
        self.assertNotIn("Privat", title + body)
        self.assertEqual(data["type"], "incident")

    def test_only_urgent_ones(self):
        self.report(self.lead, urgent=False).assert_not_called()

    def test_the_choice_decides_and_the_reporter_is_left_out(self):
        other = self.person("Annen")
        OppgaveSlot.objects.create(event=self.event, shift=self.morning, skill=Skill.objects.create(name="B")).leaders.add(other)
        boss = self.person("Sjef", Membership.ROLE_LEDER)
        for chosen, expected in (
            (["leder"], {"Sjef"}),
            (["oppgave_leader"], {"Ledersen"}),
            (["vakt_leaders"], {"Ledersen", "Annen"}),
        ):
            self.event.incident_alert_to = chosen
            self.event.save()
            self.assertEqual(self.reached(self.report(self.admin)), expected, chosen)
        self.assertEqual(self.reached(self.report(boss)), {"Annen", "Ledersen"})

    def test_admins_change_the_choice_and_see_how_many_it_reaches(self):
        PushDevice.objects.create(user=self.admin, token="ExponentPushToken[abc]")
        self.client.force_authenticate(self.admin)
        reply = self.client.patch(self.url("incident-alerts"), {"to": ["leder", "admin"]}, format="json")
        self.assertEqual(reply.data["to"], ["admin", "leder"])
        admins = reply.data["groups"][0]
        self.assertEqual((admins["people"], admins["with_app"]), (1, 1))
        self.assertEqual(self.client.patch(self.url("incident-alerts"), {"to": ["alle"]}, format="json").status_code, 400)
        boss = self.person("Sjef", Membership.ROLE_LEDER)
        self.client.force_authenticate(boss)
        self.assertEqual(self.client.get(self.url("incident-alerts")).status_code, 403)
