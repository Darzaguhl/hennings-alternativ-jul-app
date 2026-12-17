"""Øvelse: the practice event. The tests that matter most are the ones about what it must never do: reach a real
person, become the active event, or take a real person with it when it is thrown away."""

from unittest import mock

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from . import rehearsal
from .email import send_invite_email, send_placement_emails
from .models import (
    Assignment,
    Event,
    EventCheckIn,
    Invite,
    Membership,
    PlacementPublication,
    PushDevice,
    ShiftSignup,
    Skill,
    User,
    WorkPackage,
)
from .push import notify


def make_admin(name="a"):
    user = User.objects.create_user(username=f"{name}@example.test", email=f"{name}@example.test", password="x")
    return user


class RehearsalTests(TestCase):
    def setUp(self):
        self.admin = make_admin("owner")
        self.real = Event.objects.create(title="Ekte 2026", is_active=True)
        Membership.objects.create(event=self.real, user=self.admin, role=Membership.ROLE_OWNER)
        self.other = make_admin("koord")
        Membership.objects.create(event=self.real, user=self.other, role=Membership.ROLE_CHECKIN_STAFF)
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def start(self):
        reply = self.api.post("/api/events/rehearsal/")
        self.assertEqual(reply.status_code, 201, reply.content)
        return Event.objects.get(pk=reply.data["id"])

    def test_starting_one_makes_a_full_practice_event(self):
        event = self.start()
        self.assertTrue(event.is_rehearsal)
        self.assertFalse(event.is_active)
        self.assertEqual(event.shifts.count(), 6)
        self.assertTrue(ShiftSignup.objects.filter(event=event).exists())
        self.assertTrue(Assignment.objects.filter(event=event).exists())
        self.assertTrue(EventCheckIn.objects.filter(event=event).exists())
        self.assertTrue(PlacementPublication.objects.filter(event=event).exists())
        self.assertEqual(WorkPackage.objects.filter(event=event).count(), 3)
        self.assertTrue(event.help_requests.filter(closed_at__isnull=True).exists())
        # The real event is untouched and is still the one shown.
        self.real.refresh_from_db()
        self.assertTrue(self.real.is_active)
        self.assertEqual(self.real.shifts.count(), 0)

    def test_it_has_matserv_with_orders_at_different_steps(self):
        event = self.start()
        self.assertEqual(event.kitchens.count(), 2)
        self.assertEqual(event.serving_stations.count(), 3)
        statuses = set(event.food_orders.values_list("status", flat=True))
        self.assertEqual(statuses, {"ordered", "ready"})
        self.assertTrue(event.food_orders.filter(urgent=True).exists())

    def test_everyone_invented_has_an_address_that_can_never_be_real(self):
        self.start()
        invented = User.objects.filter(email__iendswith="@ovelse.invalid")
        self.assertEqual(invented.count(), rehearsal.PEOPLE)
        self.assertFalse(invented.exclude(username__endswith="ovelse.invalid").exists())
        self.assertFalse(any(u.has_usable_password() for u in invented))

    def test_the_team_gets_the_same_roles_in_it(self):
        event = self.start()
        roles = set(Membership.objects.filter(event=event).values_list("user__email", "role"))
        self.assertIn(("owner@example.test", Membership.ROLE_OWNER), roles)
        self.assertIn(("koord@example.test", Membership.ROLE_CHECKIN_STAFF), roles)

    def test_only_one_at_a_time(self):
        event = self.start()
        again = self.api.post("/api/events/rehearsal/")
        self.assertEqual(again.status_code, 409)
        self.assertEqual(again.data["id"], event.pk)

    def test_it_cannot_become_the_active_event(self):
        event = self.start()
        reply = self.api.post(f"/api/events/{event.pk}/activate/")
        self.assertEqual(reply.status_code, 400)
        event.refresh_from_db()
        self.assertFalse(event.is_active)
        self.real.refresh_from_db()
        self.assertTrue(self.real.is_active)

    def test_the_flag_cannot_be_set_by_editing_an_event(self):
        reply = self.api.patch(f"/api/events/{self.real.pk}/", {"is_rehearsal": True}, format="json")
        self.assertIn(reply.status_code, (200, 400))
        self.real.refresh_from_db()
        self.assertFalse(self.real.is_rehearsal)

    def test_a_stranger_cannot_start_one(self):
        stranger = make_admin("stranger")
        client = APIClient()
        client.force_authenticate(stranger)
        self.assertEqual(client.post("/api/events/rehearsal/").status_code, 403)
        self.assertFalse(Event.objects.filter(is_rehearsal=True).exists())

    def test_removing_it_removes_only_the_invented_people(self):
        real_person = User.objects.create_user(username="ekte@example.test", email="ekte@example.test", password="x")
        event = self.start()
        reply = self.api.delete(f"/api/events/{event.pk}/")
        self.assertEqual(reply.status_code, 204)
        self.assertFalse(Event.objects.filter(is_rehearsal=True).exists())
        self.assertFalse(User.objects.filter(email__iendswith="@ovelse.invalid").exists())
        self.assertTrue(User.objects.filter(pk=real_person.pk).exists())
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())
        self.assertTrue(Event.objects.filter(pk=self.real.pk, is_active=True).exists())

    def test_remove_refuses_a_real_event(self):
        with self.assertRaises(ValueError):
            rehearsal.remove(self.real)
        self.assertTrue(Event.objects.filter(pk=self.real.pk).exists())

    def test_starting_over_makes_a_fresh_one_and_keeps_the_real_event(self):
        event = self.start()
        reply = self.api.post(f"/api/events/{event.pk}/rehearsal/restart/")
        self.assertEqual(reply.status_code, 201)
        self.assertFalse(Event.objects.filter(pk=event.pk).exists())
        self.assertEqual(Event.objects.filter(is_rehearsal=True).count(), 1)
        self.assertEqual(User.objects.filter(email__iendswith="@ovelse.invalid").count(), rehearsal.PEOPLE)
        self.assertTrue(Event.objects.filter(pk=self.real.pk).exists())

    def test_starting_over_is_refused_for_a_real_event(self):
        reply = self.api.post(f"/api/events/{self.real.pk}/rehearsal/restart/")
        self.assertEqual(reply.status_code, 400)
        self.assertTrue(Event.objects.filter(pk=self.real.pk).exists())

    def test_it_uses_the_real_oppgaver_when_there_are_some(self):
        Skill.objects.create(name="Eksisterende", priority="critical")
        before = set(Skill.objects.values_list("name", flat=True))
        event = self.start()
        self.assertTrue(event.oppgave_slots.filter(skill__name="Eksisterende").exists())
        # It added nothing to the catalogue except, at most, «Hva som helst».
        self.assertEqual(set(Skill.objects.values_list("name", flat=True)) - before, {"Hva som helst"})

    def test_the_real_roster_does_not_show_the_invented_people(self):
        self.start()
        plain = {u["email"] for u in self.api.get("/api/users/").data}
        self.assertFalse(any(e.endswith("@ovelse.invalid") for e in plain))
        practice = {u["email"] for u in self.api.get("/api/users/?rehearsal=1").data}
        self.assertTrue(any(e.endswith("@ovelse.invalid") for e in practice))

    def test_an_ovelse_cannot_be_the_template_for_a_real_event(self):
        event = self.start()
        reply = self.api.post(f"/api/events/{self.real.pk}/work-packages/copy/", {"from_event": event.pk}, format="json")
        self.assertEqual(reply.status_code, 400)
        self.assertFalse(WorkPackage.objects.filter(event=self.real).exists())


@override_settings(RESEND_API_KEY="key", PUSH_ENABLED=True)
class NothingIsSentTests(TestCase):
    def setUp(self):
        self.admin = make_admin("owner")
        self.api = APIClient()
        self.api.force_authenticate(self.admin)
        Event.objects.create(title="Ekte", is_active=True)
        Membership.objects.create(event=Event.objects.get(), user=self.admin, role=Membership.ROLE_OWNER)

    def test_placement_emails_to_invented_addresses_never_leave(self):
        with mock.patch("api.email.urllib.request.urlopen") as call:
            sent = send_placement_emails(
                [{"to": "deltaker1@ovelse.invalid", "first_name": "Kari", "lines": ["x"], "kinds": {"new"}, "link": None}]
            )
        self.assertEqual(sent, 0)
        call.assert_not_called()

    def test_a_mixed_batch_sends_only_to_the_real_ones(self):
        class Reply:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch("api.email.urllib.request.urlopen", return_value=Reply()) as call:
            sent = send_placement_emails(
                [
                    {"to": "deltaker1@ovelse.invalid", "first_name": "A", "lines": ["x"], "kinds": {"new"}},
                    {"to": "ekte@example.test", "first_name": "B", "lines": ["y"], "kinds": {"new"}},
                ]
            )
        self.assertEqual(sent, 1)
        body = call.call_args[0][0].data.decode()
        self.assertIn("ekte@example.test", body)
        self.assertNotIn("ovelse.invalid", body)

    def test_an_invite_to_an_invented_address_never_leaves(self):
        event = Event.objects.get()
        invite = Invite.objects.create(event=event, email="x@ovelse.invalid", role=Membership.ROLE_ADMIN, invited_by=self.admin)
        with mock.patch("api.email.urllib.request.urlopen") as call:
            self.assertTrue(send_invite_email(invite))
        call.assert_not_called()

    def test_push_to_an_invented_person_never_leaves(self):
        person = User.objects.create_user(username="p@ovelse.invalid", email="p@ovelse.invalid", password="x")
        PushDevice.objects.create(user=person, token="ExponentPushToken[abc123]")
        with mock.patch("api.push.threading.Thread") as thread:
            notify([person], "Hei", "Hallo")
        thread.assert_not_called()

    def test_publishing_in_an_ovelse_sends_nothing_and_shows_the_links(self):
        event = rehearsal.build(self.admin)
        with mock.patch("api.email.urllib.request.urlopen") as call, mock.patch("api.push.threading.Thread"):
            reply = self.api.post(f"/api/events/{event.pk}/placements/publish/")
            self.assertEqual(reply.status_code, 201, reply.content)
        call.assert_not_called()
        links = reply.data["practice_links"]
        self.assertTrue(links)
        self.assertTrue(all("min-plan.html#" in item["link"] for item in links))
        self.assertTrue(all(item["name"] for item in links))

    def test_a_real_publish_does_not_carry_practice_links(self):
        real = Event.objects.get()
        reply = self.api.post(f"/api/events/{real.pk}/placements/publish/")
        self.assertNotIn("practice_links", reply.data)
