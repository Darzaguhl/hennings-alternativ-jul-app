import datetime

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from . import checkin_code
from .models import EventCheckIn, Membership, ShiftSignup
from .tests import self_checkin
from .tests_planning import PlanningBase

T0 = 1_800_000_000.0  # any fixed moment, on a step boundary: T0 % STEP == 0


class CodeTests(PlanningBase):
    def test_a_code_is_valid_now_and_for_a_couple_of_minutes_but_not_forever(self):
        code = checkin_code.current(self.event, T0)["code"]
        self.assertTrue(checkin_code.is_valid(self.event, code, T0))
        self.assertTrue(checkin_code.is_valid(self.event, code, T0 + 100))
        self.assertTrue(checkin_code.is_valid(self.event, code, T0 + 29 + 4 * 30))
        self.assertFalse(checkin_code.is_valid(self.event, code, T0 + 5 * 30))
        self.assertFalse(checkin_code.is_valid(self.event, code, T0 + 3600))

    def test_the_code_changes_every_half_minute(self):
        a = checkin_code.current(self.event, T0)
        b = checkin_code.current(self.event, T0 + checkin_code.STEP)
        self.assertNotEqual(a["code"], b["code"])
        self.assertEqual(checkin_code.current(self.event, T0 + 29)["code"], a["code"])
        self.assertEqual((a["expires_in"], checkin_code.current(self.event, T0 + 20)["expires_in"]), (30, 10))

    def test_a_code_from_the_future_is_not_accepted(self):
        later = checkin_code.current(self.event, T0 + 300)["code"]
        self.assertFalse(checkin_code.is_valid(self.event, later, T0))

    def test_it_belongs_to_one_event(self):
        other = self.event.__class__.objects.create(title="Neste år", created_by=self.admin)
        code = checkin_code.current(self.event, T0)["code"]
        self.assertFalse(checkin_code.is_valid(other, code, T0))
        # Even with the other event's number swapped in.
        swapped = code.replace(f":{self.event.pk}:", f":{other.pk}:")
        self.assertFalse(checkin_code.is_valid(other, swapped, T0))

    def test_junk_is_refused_without_a_crash(self):
        for junk in (None, 5, "", "haj", "haj:1", "haj:1:", f"nope:{self.event.pk}:abc", "a:b:c:d", {"x": 1}, [], "\n"):
            self.assertFalse(checkin_code.is_valid(self.event, junk, T0), junk)

    @override_settings(SECRET_KEY="another-secret-key-that-is-long-enough-for-hmac-1234567890")
    def test_a_code_cannot_be_made_without_the_server_key(self):
        other = checkin_code.current(self.event, T0)["code"]
        with override_settings(SECRET_KEY="the-first-secret-key-that-is-long-enough-1234567890-abc"):
            self.assertFalse(checkin_code.is_valid(self.event, other, T0))


class ScreenAtTheDoorTests(PlanningBase):
    def code(self, who):
        self.client.force_authenticate(user=who)
        return self.client.get(f"/api/events/{self.event.id}/checkin-code/")

    def test_only_the_people_running_the_door_can_see_the_code(self):
        for who in (self.admin, self.door):
            reply = self.code(who)
            self.assertEqual(reply.status_code, 200, who)
            self.assertTrue(reply.data["code"].startswith(f"haj:{self.event.pk}:"))
            self.assertTrue(1 <= reply.data["expires_in"] <= checkin_code.STEP)
        for who in (self.kari, self.leader, self.stranger):
            self.assertEqual(self.code(who).status_code, 403, who)

    def test_the_event_no_longer_hands_out_a_fixed_code_or_a_mode(self):
        self.client.force_authenticate(user=self.kari)
        data = self.client.get(f"/api/events/{self.event.id}/").data
        self.assertNotIn("code", data)
        self.assertNotIn("checkin_mode", data)


class ScanningTests(PlanningBase):
    def setUp(self):
        super().setUp()
        self.shift.date = timezone.localdate()
        self.shift.start_time = (timezone.localtime() - datetime.timedelta(hours=1)).time().replace(microsecond=0)
        self.shift.end_time = datetime.time(23, 59)
        self.shift.save()
        self.client = APIClient()
        self.client.force_authenticate(user=self.kari)

    def test_the_code_on_the_screen_checks_the_volunteer_in(self):
        self.client.force_authenticate(user=self.door)
        code = self.client.get(f"/api/events/{self.event.id}/checkin-code/").data["code"]
        self.client.force_authenticate(user=self.kari)
        reply = self_checkin(self.client, self.event, code=code)
        self.assertIn(reply.status_code, (200, 201, 202), reply.data)
        self.assertTrue(EventCheckIn.objects.filter(user=self.kari, shift=self.shift).exists())

    def test_an_old_or_made_up_code_checks_nobody_in(self):
        old = checkin_code.current(self.event, timezone.now().timestamp() - 600)["code"]
        for code in (old, "haj:1:aaaaaaaaaaaaaaaa", ""):
            reply = self_checkin(self.client, self.event, code=code)
            self.assertEqual(reply.status_code, 400, code)
            self.assertIn("utløpt", reply.data["detail"])
        self.assertFalse(EventCheckIn.objects.exists())

    def test_being_signed_in_without_the_code_is_not_enough(self):
        ShiftSignup.objects.get_or_create(user=self.kari, oppgave_slot=self.kitchen)
        self.assertEqual(self.client.post(f"/api/events/{self.event.id}/self-checkin/").status_code, 400)
        self.assertEqual(self.client.post(f"/api/events/{self.event.id}/self-checkin/", {"code": None}, format="json").status_code, 400)
        self.assertFalse(EventCheckIn.objects.exists())

    def test_staff_can_still_check_someone_in_by_hand_for_people_without_a_phone(self):
        self.client.force_authenticate(user=self.door)
        reply = self.client.post(f"/api/events/{self.event.id}/checkin/", {"user_id": self.kari.pk}, format="json")
        self.assertIn(reply.status_code, (200, 201, 202))
        self.assertTrue(EventCheckIn.objects.filter(user=self.kari).exists())


class FixedCodeTests(PlanningBase):
    """An event can choose one fixed code (to print and hang up) instead of the rotating one."""

    def fix(self):
        self.event.checkin_code_rotates = False
        self.event.save()

    def test_a_fixed_code_does_not_change_and_does_not_run_out(self):
        self.fix()
        a = checkin_code.current(self.event, T0)
        b = checkin_code.current(self.event, T0 + 10_000_000)
        self.assertEqual(a["code"], b["code"])
        self.assertEqual((a["rotates"], a["expires_in"]), (False, None))
        self.assertTrue(checkin_code.is_valid(self.event, a["code"], T0 + 10_000_000))

    def test_a_fixed_code_is_still_this_events_and_still_checked_by_the_server(self):
        self.fix()
        code = checkin_code.current(self.event)["code"]
        other = self.event.__class__.objects.create(title="Neste år", created_by=self.admin, checkin_code_rotates=False)
        self.assertFalse(checkin_code.is_valid(other, code))
        self.assertFalse(checkin_code.is_valid(self.event, f"haj:{self.event.pk}:aaaaaaaaaaaaaaaa"))

    def test_the_two_kinds_of_code_are_not_interchangeable(self):
        fixed = checkin_code.current(self.event.__class__(pk=self.event.pk, code=self.event.code, checkin_code_rotates=False))["code"]
        rotating = checkin_code.current(self.event)["code"]
        self.assertFalse(checkin_code.is_valid(self.event, fixed))
        self.fix()
        self.assertFalse(checkin_code.is_valid(self.event, rotating))
        self.assertTrue(checkin_code.is_valid(self.event, fixed))


class NewCodeTests(PlanningBase):
    def refresh(self, who):
        self.client.force_authenticate(user=who)
        return self.client.post(f"/api/events/{self.event.id}/checkin-code/refresh/")

    def test_making_a_new_code_ends_every_old_one_at_once(self):
        for rotates in (True, False):
            self.event.refresh_from_db()
            self.event.checkin_code_rotates = rotates
            self.event.save()
            old = checkin_code.current(self.event)["code"]
            reply = self.refresh(self.door)
            self.assertEqual(reply.status_code, 200)
            self.assertNotEqual(reply.data["code"], old)
            self.event.refresh_from_db()
            self.assertFalse(checkin_code.is_valid(self.event, old), rotates)
            self.assertTrue(checkin_code.is_valid(self.event, reply.data["code"]), rotates)

    def test_only_the_people_running_the_door_can(self):
        before = checkin_code.current(self.event)["code"]
        self.assertEqual(self.refresh(self.admin).status_code, 200)
        for who in (self.kari, self.leader, self.stranger):
            self.assertEqual(self.refresh(who).status_code, 403, who)
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.post(f"/api/events/{self.event.id}/checkin-code/refresh/").status_code, 401)
        self.event.refresh_from_db()
        self.assertNotEqual(checkin_code.current(self.event)["code"], before)

    def test_the_setting_is_an_admins_to_change(self):
        url = f"/api/events/{self.event.id}/"
        self.client.force_authenticate(user=self.admin)
        reply = self.client.patch(url, {"checkin_code_rotates": False}, format="json")
        self.assertEqual((reply.status_code, reply.data["checkin_code_rotates"]), (200, False))
        for who in (self.door, self.leader, self.kari):
            self.client.force_authenticate(user=who)
            self.assertEqual(self.client.patch(url, {"checkin_code_rotates": True}, format="json").status_code, 403, who)
        self.event.refresh_from_db()
        self.assertFalse(self.event.checkin_code_rotates)

    def test_a_new_event_rotates_by_default(self):
        self.assertTrue(self.event.checkin_code_rotates)
