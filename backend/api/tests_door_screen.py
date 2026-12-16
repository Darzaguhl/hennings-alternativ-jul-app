import datetime

from django.utils import timezone
from rest_framework.test import APIClient

from . import checkin_code, door_screen
from .models import DoorScreen, EventCheckIn
from .tests_planning import PlanningBase


class ScreenBase(PlanningBase):
    def link(self, who, **body):
        self.client.force_authenticate(user=who)
        return self.client.post(f"/api/events/{self.event.id}/door-screens/", body, format="json")

    def screen_client(self, token):
        client = APIClient()
        if token is not None:
            client.credentials(HTTP_AUTHORIZATION=f"DoorScreen {token}")
        return client

    def shows(self, token):
        return self.screen_client(token).get("/api/door-screen/")


class LinkingTests(ScreenBase):
    def test_door_staff_and_admins_link_a_screen_and_get_the_secret_once(self):
        for who in (self.door, self.admin):
            reply = self.link(who, label="Hovedinngang", hours=12)
            self.assertEqual(reply.status_code, 201, who)
            self.assertEqual(reply.data["label"], "Hovedinngang")
            self.assertGreater(len(reply.data["token"]), 30)
        # Only a hash is kept: the secret itself is nowhere in the database.
        self.assertEqual(DoorScreen.objects.count(), 2)
        self.assertFalse(DoorScreen.objects.filter(token_hash=reply.data["token"]).exists())
        self.assertTrue(DoorScreen.objects.filter(token_hash=door_screen.hash_token(reply.data["token"])).exists())

    def test_nobody_else_can_link_list_or_disconnect(self):
        screen, _ = door_screen.create(self.event, self.admin)
        for who in (self.kari, self.leader, self.stranger):
            self.assertEqual(self.link(who).status_code, 403, who)
            self.client.force_authenticate(user=who)
            self.assertEqual(self.client.get(f"/api/events/{self.event.id}/door-screens/").status_code, 403, who)
            self.assertEqual(self.client.delete(f"/api/events/{self.event.id}/door-screens/{screen.pk}/").status_code, 403, who)
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.post(f"/api/events/{self.event.id}/door-screens/").status_code, 401)
        self.assertTrue(DoorScreen.objects.get(pk=screen.pk).is_active)

    def test_the_list_shows_what_is_on_but_never_the_secret(self):
        a, raw = door_screen.create(self.event, self.admin, label="A")
        b, _ = door_screen.create(self.event, self.admin, label="B")
        b.revoked_at = timezone.now()
        b.save()
        expired, _ = door_screen.create(self.event, self.admin, label="C")
        DoorScreen.objects.filter(pk=expired.pk).update(expires_at=timezone.now() - datetime.timedelta(minutes=1))
        self.client.force_authenticate(user=self.door)
        data = self.client.get(f"/api/events/{self.event.id}/door-screens/").data
        self.assertEqual([row["label"] for row in data], ["A"])
        self.assertNotIn("token", data[0])
        self.assertNotIn(raw, str(data))

    def test_how_long_it_lasts_is_limited(self):
        for bad in (0, -1, 73, "x", None, 1.5e9):
            reply = self.link(self.door, hours=bad) if bad is not None else self.link(self.door, hours=None)
            self.assertEqual(reply.status_code, 400, bad)
        self.assertEqual(self.link(self.door).status_code, 201)  # the default, a day
        screen = DoorScreen.objects.get()
        self.assertAlmostEqual(
            (screen.expires_at - timezone.now()).total_seconds(), 24 * 3600, delta=60
        )
        self.assertEqual(len(self.link(self.door, label="x" * 200, hours=72).data["label"]), 60)

    def test_there_is_a_limit_to_how_many_are_on_at_once(self):
        for _ in range(door_screen.MAX_ACTIVE):
            self.assertEqual(self.link(self.door).status_code, 201)
        self.assertEqual(self.link(self.door).status_code, 400)


class ShowingTheCodeTests(ScreenBase):
    def setUp(self):
        super().setUp()
        _, self.token = door_screen.create(self.event, self.admin, label="Inngang")

    def test_the_link_shows_the_events_current_code_and_nothing_personal(self):
        reply = self.shows(self.token)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.data["event"], {"title": self.event.title})
        self.assertEqual(reply.data["code"], checkin_code.current(self.event)["code"])
        self.assertEqual(reply["Cache-Control"], "no-store")
        self.assertEqual(
            set(reply.data), {"event", "screen_expires_at", "code", "rotates", "expires_in", "step_seconds"}
        )

    def test_a_new_code_made_by_staff_shows_up_on_the_screen(self):
        before = self.shows(self.token).data["code"]
        self.client.force_authenticate(user=self.door)
        self.client.post(f"/api/events/{self.event.id}/checkin-code/refresh/")
        self.assertNotEqual(self.shows(self.token).data["code"], before)

    def test_a_fixed_code_event_shows_a_fixed_code(self):
        self.event.checkin_code_rotates = False
        self.event.save()
        reply = self.shows(self.token)
        self.assertEqual((reply.data["rotates"], reply.data["expires_in"]), (False, None))

    def test_no_link_a_wrong_link_or_another_kind_of_login_shows_nothing(self):
        for client in (
            self.screen_client(None),
            self.screen_client("not-a-real-link-token-at-all-0000"),
            self.screen_client(""),
        ):
            reply = client.get("/api/door-screen/")
            self.assertEqual((reply.status_code, reply.data["code"]), (401, "screen_inactive"))
        bearer = APIClient()
        bearer.credentials(HTTP_AUTHORIZATION=f"Bearer {self.token}")
        self.assertEqual(bearer.get("/api/door-screen/").status_code, 401)
        # A signed-in person is not a screen either.
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.get("/api/door-screen/").status_code, 401)

    def test_a_disconnected_or_expired_screen_stops_at_once(self):
        other, other_token = door_screen.create(self.event, self.admin)
        self.client.force_authenticate(user=self.door)
        screen = DoorScreen.objects.exclude(pk=other.pk).get()
        self.assertEqual(self.client.delete(f"/api/events/{self.event.id}/door-screens/{screen.pk}/").status_code, 204)
        self.assertEqual(self.shows(self.token).status_code, 401)
        self.assertEqual(self.shows(other_token).status_code, 200)  # the other one is untouched
        DoorScreen.objects.filter(pk=other.pk).update(expires_at=timezone.now() - datetime.timedelta(seconds=1))
        self.assertEqual(self.shows(other_token).status_code, 401)

    def test_disconnecting_twice_is_harmless_and_unknown_screens_are_a_404(self):
        screen = DoorScreen.objects.get()
        self.client.force_authenticate(user=self.door)
        url = f"/api/events/{self.event.id}/door-screens/{screen.pk}/"
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(self.client.delete(f"/api/events/{self.event.id}/door-screens/99999/").status_code, 404)

    def test_a_screen_from_another_event_cannot_be_disconnected_through_this_one(self):
        other_event = self.event.__class__.objects.create(title="Neste år", created_by=self.admin)
        foreign, _ = door_screen.create(other_event, self.admin)
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.delete(f"/api/events/{self.event.id}/door-screens/{foreign.pk}/").status_code, 404)

    def test_when_it_was_last_seen_is_kept_up_to_date(self):
        self.assertIsNone(DoorScreen.objects.get().last_seen_at)
        self.shows(self.token)
        first = DoorScreen.objects.get().last_seen_at
        self.assertIsNotNone(first)
        self.shows(self.token)  # inside a minute: not written again
        self.assertEqual(DoorScreen.objects.get().last_seen_at, first)

    def test_the_link_can_do_nothing_but_show_the_code(self):
        client = self.screen_client(self.token)
        for method, url in (
            ("get", f"/api/events/{self.event.id}/"),
            ("get", f"/api/events/{self.event.id}/checkin-code/"),
            ("post", f"/api/events/{self.event.id}/self-checkin/"),
            ("get", "/api/users/"),
            ("get", f"/api/events/{self.event.id}/door-screens/"),
        ):
            self.assertEqual(getattr(client, method)(url).status_code, 401, url)
        self.assertFalse(EventCheckIn.objects.exists())
