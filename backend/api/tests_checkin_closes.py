"""A vakt can close for check-in: volunteers can't check themselves in after that, and those who never
came are «ikke møtt» in their history from then on, not only when the day is over."""
import datetime
from unittest import mock

from rest_framework.test import APIClient

from .checkin import is_closed, window
from .models import Event, EventCheckIn, ShiftSignup
from .standing import STATUS_ATTENDED, STATUS_EXCUSED, STATUS_NO_SHOW, STATUS_UPCOMING, attendance_records
from .tests import self_checkin
from .tests_attendance_vakt import DAY, VaktBase, at


class ClosingTests(VaktBase):
    """The morning vakt runs 09:00–16:00; check-in opens at 08:15."""

    def close_after(self, minutes):
        Event.objects.filter(pk=self.event.pk).update(checkin_closes_after=minutes)
        self.event.refresh_from_db()
        for shift in (self.morning, self.evening, self.night):
            shift.refresh_from_db()

    def status(self, now):
        records = attendance_records([self.event.pk], today=DAY, now=now)
        return {r["shift_title"]: r["status"] for r in records if r["user"] == self.me.pk}

    def test_it_closes_that_many_minutes_after_the_start_and_never_after_the_end(self):
        self.assertEqual(window(self.morning)[1], at(16))  # not set: open until the vakt ends
        self.assertFalse(is_closed(self.morning, at(20)))
        self.close_after(60)
        self.assertEqual(window(self.morning)[1], at(10))
        self.assertEqual((is_closed(self.morning, at(9, 59)), is_closed(self.morning, at(10))), (False, True))
        self.close_after(600)
        self.assertEqual(window(self.morning)[1], at(16))

    def test_those_who_never_came_are_ikke_mott_as_soon_as_it_closes(self):
        self.close_after(60)
        self.assertEqual(self.status(at(9, 30))["Vakt 7"], STATUS_UPCOMING)
        self.assertEqual(self.status(at(10, 0))["Vakt 7"], STATUS_NO_SHOW)
        self.assertEqual(self.status(at(10, 0))["Vakt 8"], STATUS_UPCOMING)  # its own vakt hasn't closed

    def test_without_a_closing_time_it_is_as_before(self):
        self.assertEqual(self.status(at(23, 0))["Vakt 7"], STATUS_UPCOMING)

    def test_someone_checked_in_late_by_staff_turns_into_attended_and_an_excuse_still_counts(self):
        self.close_after(60)
        with mock.patch("django.utils.timezone.now", return_value=at(12)):  # two hours after it closed
            reply = self.client.post(f"/api/events/{self.event.id}/checkin/", {"user_id": self.me.id, "shift_id": self.morning.id}, format="json")
        self.assertIn(reply.status_code, (200, 201, 202), reply.data)
        self.assertEqual(self.status(at(12))["Vakt 7"], STATUS_ATTENDED)
        EventCheckIn.objects.filter(user=self.me).delete()
        with mock.patch("django.utils.timezone.now", return_value=at(12)):
            self.client.post(f"/api/events/{self.event.id}/attendance/excuse/", {"user_id": self.me.id, "date": DAY.isoformat(), "shift_id": self.morning.id, "note": "syk"}, format="json")
        self.assertEqual(self.status(at(12))["Vakt 7"], STATUS_EXCUSED)

    def test_a_night_vakt_that_is_still_open_is_not_ikke_mott_at_midnight(self):
        self.close_after(240)  # the night vakt starts 22:00 and closes 02:00
        tomorrow = DAY + datetime.timedelta(days=1)
        records = attendance_records([self.event.pk], today=tomorrow, now=at(0, 30, tomorrow))
        self.assertEqual({r["shift_title"]: r["status"] for r in records}["Vakt 9"], STATUS_UPCOMING)
        records = attendance_records([self.event.pk], today=tomorrow, now=at(2, 30, tomorrow))
        self.assertEqual({r["shift_title"]: r["status"] for r in records}["Vakt 9"], STATUS_NO_SHOW)


class SelfCheckinTests(VaktBase):
    def scan(self, now):
        client = APIClient()
        client.force_authenticate(user=self.me)
        with mock.patch("django.utils.timezone.now", return_value=now):
            return self_checkin(client, self.event)

    def setUp(self):
        super().setUp()
        Event.objects.filter(pk=self.event.pk).update(checkin_closes_after=60)
        self.event.refresh_from_db()
        ShiftSignup.objects.filter(oppgave_slot__shift__in=[self.evening, self.night]).delete()  # only the morning vakt

    def test_open_then_closed(self):
        self.assertIn(self.scan(at(9, 30)).status_code, (200, 201, 202))
        EventCheckIn.objects.all().delete()
        reply = self.scan(at(10, 30))
        self.assertEqual(reply.status_code, 400)
        self.assertIn("stengt", reply.data["detail"])
        self.assertFalse(EventCheckIn.objects.exists())

    def test_scanning_again_after_closing_is_not_an_error_for_someone_already_in(self):
        self.scan(at(9, 30))
        self.assertIn(self.scan(at(10, 30)).status_code, (200, 201, 202))

    def test_the_door_screen_list_says_which_vakter_are_closed(self):
        client = APIClient()
        client.force_authenticate(user=self.admin)
        with mock.patch("django.utils.timezone.now", return_value=at(10, 30)):
            vakter = client.get(f"/api/events/{self.event.id}/arrivals/").data["vakter"]
        self.assertEqual({v["title"]: v["closed"] for v in vakter}["Vakt 7"], True)


class PerVaktTimesTests(VaktBase):
    """The event sets the times; a busy or a quiet vakt can have its own."""

    def set_event(self, **fields):
        Event.objects.filter(pk=self.event.pk).update(**fields)
        for shift in (self.morning, self.evening, self.night):
            shift.refresh_from_db()
            shift.event.refresh_from_db()

    def status(self, now):
        records = attendance_records([self.event.pk], today=DAY, now=now)
        return {r["shift_title"]: r["status"] for r in records if r["user"] == self.me.pk}

    def test_check_in_opens_when_the_event_says_and_not_before(self):
        self.assertEqual(window(self.morning)[0], at(8, 15))  # 45 minutes, as before
        self.set_event(checkin_opens_before=30)
        self.assertEqual(window(self.morning)[0], at(8, 30))

    def test_a_vakt_can_have_its_own_times(self):
        self.set_event(checkin_opens_before=30, checkin_closes_after=60)
        Shift = type(self.evening)
        Shift.objects.filter(pk=self.evening.pk).update(checkin_opens_before=60, checkin_closes_after=180)
        self.evening.refresh_from_db()
        self.morning.refresh_from_db()
        self.assertEqual(window(self.morning), (at(8, 30), at(10)))
        self.assertEqual(window(self.evening), (at(15), at(19)))  # an hour before, three hours after the start

    def test_a_vakt_that_closes_on_its_own_is_ikke_mott_even_when_the_event_has_no_closing_time(self):
        type(self.evening).objects.filter(pk=self.evening.pk).update(checkin_closes_after=60)
        self.assertEqual(self.status(at(17))["Vakt 8"], STATUS_NO_SHOW)
        self.assertEqual(self.status(at(17))["Vakt 7"], STATUS_UPCOMING)

    def test_the_admin_sets_them_through_the_api_within_limits(self):
        client = APIClient()
        client.force_authenticate(user=self.admin)
        ok = client.patch(f"/api/shifts/{self.evening.id}/", {"checkin_opens_before": 60, "checkin_closes_after": 180}, format="json")
        self.assertEqual((ok.status_code, ok.data["checkin_opens_before"], ok.data["checkin_closes_after"]), (200, 60, 180))
        self.assertEqual(client.patch(f"/api/shifts/{self.evening.id}/", {"checkin_closes_after": 5000}, format="json").status_code, 400)
        cleared = client.patch(f"/api/shifts/{self.evening.id}/", {"checkin_opens_before": None, "checkin_closes_after": None}, format="json")
        self.assertIsNone(cleared.data["checkin_closes_after"])
        event = client.patch(f"/api/events/{self.event.id}/", {"checkin_opens_before": 35}, format="json")
        self.assertEqual(event.data["checkin_opens_before"], 35)
        self.assertEqual(client.patch(f"/api/events/{self.event.id}/", {"checkin_opens_before": 999}, format="json").status_code, 400)

    def test_the_signup_page_is_told_when_check_in_opens(self):
        self.set_event(checkin_opens_before=40, is_active=True)
        self.assertEqual(APIClient().get("/api/public/event/").data["checkin_opens_before"], 40)
