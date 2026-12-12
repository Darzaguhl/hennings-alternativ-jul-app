import datetime
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import TestCase
from rest_framework.test import APIClient

from .checkin import choose_vakt
from .models import AbsenceExcuse, Assignment, EventCheckIn, ShiftSignup, User
from .standing import attendance_records
from .tests import make_event, make_slot

OSLO = ZoneInfo("Europe/Oslo")
DAY = datetime.date(2026, 12, 24)


def at(hour, minute=0, day=DAY):
    return datetime.datetime.combine(day, datetime.time(hour, minute), tzinfo=OSLO)


class VaktBase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="admin", email="a@example.com", password="pw")
        self.me = User.objects.create_user(username="me", email="me@example.com", password="pw")
        self.event = make_event(title="Jul", created_by=self.admin)
        self.morning = self.vakt("Vakt 7", 9, 16)
        self.evening = self.vakt("Vakt 8", 16, 22)
        self.night = self.vakt("Vakt 9", 22, 8)
        for shift in (self.morning, self.evening, self.night):
            ShiftSignup.objects.create(oppgave_slot=make_slot(shift), user=self.me)
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def vakt(self, title, start, end):
        return self.event.shifts.create(
            title=title, date=DAY, start_time=datetime.time(start), end_time=datetime.time(end), created_by=self.admin
        )


class ChooseVaktTests(VaktBase):
    def test_the_clock_picks_the_vakt(self):
        self.assertEqual(choose_vakt(self.event, self.me, at(8, 30)), self.morning)
        # Within 45 minutes of the next one, once the current one is done.
        EventCheckIn.objects.create(user=self.me, shift=self.morning)
        self.assertEqual(choose_vakt(self.event, self.me, at(15, 0)), self.morning)
        self.assertEqual(choose_vakt(self.event, self.me, at(15, 20)), self.evening)

    def test_a_night_vakt_is_still_open_after_midnight(self):
        after_midnight = at(1, 0, DAY + datetime.timedelta(days=1))
        self.assertEqual(choose_vakt(self.event, self.me, after_midnight), self.night)

    def test_arriving_early_picks_the_next_vakt(self):
        self.assertEqual(choose_vakt(self.event, self.me, at(6, 0)), self.morning)

    def test_no_vakt_today(self):
        self.assertIsNone(choose_vakt(self.event, self.me, at(12, 0, DAY + datetime.timedelta(days=5))))


class PerVaktTests(VaktBase):
    def check_in(self, shift, now):
        with mock.patch("django.utils.timezone.now", return_value=now):
            return self.client.post(
                f"/api/events/{self.event.id}/checkin/", {"user_id": self.me.id, "shift_id": shift.id}, format="json"
            )

    def test_each_vakt_is_checked_in_and_placed_on_its_own(self):
        first = self.check_in(self.morning, at(9))
        second = self.check_in(self.evening, at(16))
        self.assertEqual((first.status_code, second.status_code), (201, 201), second.data)
        self.assertEqual(Assignment.objects.filter(user=self.me).count(), 2)
        self.assertEqual(second.data["message"], "Sjekket inn til Vakt 8. Skal til Oppgave.")

    def test_one_check_in_does_not_cover_the_other_vakter(self):
        self.check_in(self.morning, at(9))
        later = DAY + datetime.timedelta(days=2)
        statuses = {r["shift_title"]: r["status"] for r in attendance_records([self.event.pk], today=later)}
        self.assertEqual(statuses, {"Vakt 7": "attended", "Vakt 8": "no_show", "Vakt 9": "no_show"})

    def test_only_todays_vakter_can_be_checked_in_to(self):
        response = self.check_in(self.morning, at(9, day=DAY + datetime.timedelta(days=3)))
        self.assertEqual(response.status_code, 400)

    def test_an_absence_is_excused_per_vakt(self):
        later = at(12, day=DAY + datetime.timedelta(days=2))
        with mock.patch("django.utils.timezone.now", return_value=later):
            body = {"user_id": self.me.id, "date": DAY.isoformat(), "shift": self.evening.id}
            response = self.client.post(f"/api/events/{self.event.id}/attendance/excuse/", body, format="json")
            self.assertEqual(response.data, {"excused": 1})
            statuses = {r["shift_title"]: r["status"] for r in attendance_records([self.event.pk])}
            self.assertEqual(statuses, {"Vakt 7": "no_show", "Vakt 8": "excused", "Vakt 9": "no_show"})
            self.client.delete(f"/api/events/{self.event.id}/attendance/excuse/", body, format="json")
        self.assertFalse(AbsenceExcuse.objects.exists())

    def test_old_day_check_ins_count_for_every_vakt_that_day(self):
        import importlib

        from django.apps import apps

        old = EventCheckIn.objects.create(event=self.event, user=self.me, date=DAY)
        importlib.import_module("api.migrations.0037_checkins_to_vakter").day_checkins_to_vakter(apps, None)

        rows = EventCheckIn.objects.filter(user=self.me)
        self.assertEqual(sorted(r.shift.title for r in rows), ["Vakt 7", "Vakt 8", "Vakt 9"])
        self.assertEqual({r.checked_in_at for r in rows}, {old.checked_in_at})
