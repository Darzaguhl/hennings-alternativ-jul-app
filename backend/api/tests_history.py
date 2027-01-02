"""«Julene dine» and achievements, changing oppgaver on a vakt, and the app links."""

import datetime
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from . import publishing
from .email import send_placement_emails
from .models import (
    Assignment, DriveRun, DriveStop, Event, EventCheckIn, Membership, OppgaveSlot, Shift, ShiftSignup, SignupLog, Skill,
    User, VaktDecision, WorkPackage,
)


def make_user(name):
    return User.objects.create_user(username=f"{name}@example.com", email=f"{name}@example.com", password="test-pass-123")


def make_event(title, year, **extra):
    date = timezone.make_aware(datetime.datetime(year, 12, 24, 12))
    return Event.objects.create(title=title, date=date, created_by=None, **extra)


def make_shift(event, date, start=(10, 0), end=(15, 0), title="Vakt"):
    by = User.objects.filter(username="oppsett@example.com").first() or make_user("oppsett")
    return Shift.objects.create(
        event=event, title=title, date=date, start_time=datetime.time(*start), end_time=datetime.time(*end), created_by=by
    )


class HistoryTests(APITestCase):
    def setUp(self):
        self.user = make_user("frivillig")
        self.kitchen = Skill.objects.create(name="Kjøkken")
        self.guard = Skill.objects.create(name="Vakthold")
        self.client.force_authenticate(self.user)

    def attend(self, event, date, skill=None, *, user=None, **times):
        shift = make_shift(event, date, **times)
        user = user or self.user
        if skill:
            slot = OppgaveSlot.objects.create(event=event, shift=shift, skill=skill)
            Assignment.objects.create(oppgave_slot=slot, user=user)
        EventCheckIn.objects.create(user=user, shift=shift, event=event, date=date)
        return shift

    def get(self):
        response = self.client.get("/api/users/me/history/")
        self.assertEqual(response.status_code, 200)
        return response.data

    def earned(self, data):
        return {a["key"] for a in data["achievements"] if a["earned_on"]}

    def test_nothing_yet(self):
        data = self.get()
        self.assertEqual(
            data["totals"],
            {"vakter": 0, "juler": 0, "days": 0, "hours": 0, "oppgaver": [], "tasks_done": 0, "drive_stops": 0},
        )
        self.assertEqual(self.earned(data), set())
        self.assertTrue(data["achievements_on"])

    def test_years_and_what_was_earned(self):
        first = make_event("Jul 2024", 2024)
        self.attend(first, datetime.date(2024, 12, 20), self.kitchen)
        self.attend(first, datetime.date(2024, 12, 24), self.guard)
        self.attend(first, datetime.date(2024, 12, 25), self.kitchen, start=(22, 0), end=(9, 0))
        second = make_event("Jul 2025", 2025)
        self.attend(second, datetime.date(2025, 12, 28), Skill.objects.create(name="Vertskap"))

        data = self.get()
        self.assertEqual((data["totals"]["vakter"], data["totals"]["juler"]), (4, 2))
        self.assertEqual([y["year"] for y in data["years"]], ["2025", "2024"])
        self.assertEqual(data["years"][1]["vakter"][0]["oppgave"], "Kjøkken")
        self.assertEqual(
            self.earned(data),
            {"first", "christmas_eve", "night", "setup", "cleanup", "three_in_one", "allround", "back", "every_day"},
        )
        by_key = {a["key"]: a for a in data["achievements"]}
        self.assertEqual(by_key["three_in_one"]["earned_on"], datetime.date(2024, 12, 25))
        self.assertEqual(by_key["ten"]["progress"], 4)
        self.assertEqual(by_key["five_years"]["progress"], 2)

    def test_what_was_done(self):
        event = make_event("Jul 2024", 2024)
        self.attend(event, datetime.date(2024, 12, 24), self.kitchen, start=(10, 0), end=(16, 0))
        # Overlaps the first by two hours, which are counted once.
        self.attend(event, datetime.date(2024, 12, 24), self.guard, start=(14, 0), end=(20, 0))
        self.attend(event, datetime.date(2024, 12, 25), self.kitchen, start=(22, 0), end=(8, 0))
        package = WorkPackage.objects.create(event=event, area="Kjøkken", title="Rigg")
        package.tasks.create(title="Sette ut bord", done_at=timezone.now(), done_by=self.user)
        package.tasks.create(title="Dekke", done_at=timezone.now(), done_by=make_user("annen"))
        run = DriveRun.objects.create(event=event, date=datetime.date(2024, 12, 23))
        DriveStop.objects.create(run=run, place="Bakeriet", done_at=timezone.now(), done_by=self.user)

        totals = self.get()["totals"]
        self.assertEqual((totals["vakter"], totals["days"], totals["hours"]), (3, 2, 20))
        self.assertEqual(totals["oppgaver"], [{"name": "Kjøkken", "count": 2}, {"name": "Vakthold", "count": 1}])
        self.assertEqual((totals["tasks_done"], totals["drive_stops"]), (1, 1))
        year = self.get()["years"][0]
        self.assertEqual((year["days"], year["hours"]), (2, 20))
        self.assertEqual((year["vakter"][0]["start_time"], year["vakter"][0]["end_time"]), ("10:00", "16:00"))

    def every_day(self):
        return next((a for a in self.get()["achievements"] if a["key"] == "every_day"), None)

    def test_every_day_is_one_vakt_a_day_not_every_vakt(self):
        event = make_event("Jul 2025", 2025, is_active=True)
        dates = [datetime.date(2025, 12, day) for day in (20, 24, 28)]
        make_shift(event, dates[0], start=(16, 0), end=(20, 0))  # one they did not take
        make_shift(event, dates[2], start=(16, 0), end=(20, 0))
        for date in dates[:2]:
            self.attend(event, date)
        got = self.every_day()
        self.assertEqual((got["progress"], got["goal"], got["earned_on"], got["rare"]), (2, 3, None, True))
        self.attend(event, dates[2])
        got = self.every_day()
        self.assertEqual((got["progress"], got["goal"], got["earned_on"]), (3, 3, dates[2]))

    def test_a_short_try_out_cannot_earn_every_day(self):
        event = make_event("Prøve", 2024)
        self.attend(event, datetime.date(2024, 12, 24))
        self.assertIsNone(self.every_day())

    def test_signing_up_without_turning_up_earns_nothing(self):
        event = make_event("Jul 2024", 2024)
        shift = make_shift(event, datetime.date(2024, 12, 24))
        slot = OppgaveSlot.objects.create(event=event, shift=shift, skill=self.kitchen)
        ShiftSignup.objects.create(oppgave_slot=slot, user=self.user)
        Assignment.objects.create(oppgave_slot=slot, user=self.user)
        self.assertEqual(self.get()["totals"]["vakter"], 0)

    def test_only_ones_own_and_never_an_ovelse(self):
        event = make_event("Jul 2024", 2024)
        self.attend(event, datetime.date(2024, 12, 24), self.kitchen, user=make_user("annen"))
        practice = make_event("Øvelse", 2024, is_rehearsal=True)
        self.attend(practice, datetime.date(2024, 12, 24), self.kitchen)
        self.assertEqual(self.get()["totals"]["vakter"], 0)

    def test_achievements_can_be_turned_off(self):
        event = make_event("Jul 2024", 2024, is_active=True, show_achievements=False)
        self.attend(event, datetime.date(2024, 12, 24), self.kitchen)
        data = self.get()
        self.assertFalse(data["achievements_on"])
        self.assertEqual(data["achievements"], [])
        self.assertEqual(data["totals"]["vakter"], 1)

    def test_needs_a_login(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get("/api/users/me/history/").status_code, 401)


class MyOppgaverTests(APITestCase):
    def setUp(self):
        self.user = make_user("frivillig")
        self.event = make_event("Jul", timezone.localdate().year, is_active=True, max_oppgaver_per_vakt=2)
        self.shift = make_shift(self.event, timezone.localdate() + datetime.timedelta(days=10))
        self.slots = {
            name: OppgaveSlot.objects.create(
                event=self.event, shift=self.shift, skill=Skill.objects.create(name=name, is_flexible=name == "Hva som helst")
            )
            for name in ("Kjøkken", "Vertskap", "Vakthold", "Hva som helst")
        }
        self.first = ShiftSignup.objects.create(
            oppgave_slot=self.slots["Kjøkken"], user=self.user, has_relevant_experience=True, experience_notes="Kokk"
        )
        self.client.force_authenticate(self.user)

    def put(self, names, flexible=False, shift=None):
        return self.client.put(
            f"/api/shifts/{(shift or self.shift).pk}/my-oppgaver/",
            {"slots": [self.slots[n].pk for n in names], "flexible": flexible, "via": "web"},
            format="json",
        )

    def mine(self):
        rows = ShiftSignup.objects.filter(user=self.user).order_by("created_at", "pk")
        return [r.oppgave_slot.skill.name for r in rows]

    def test_the_only_oppgave_can_be_swapped_where_binding(self):
        self.assertTrue(self.event.cancel_needs_approval)
        VaktDecision.objects.create(user=self.user, shift=self.shift, event=self.event, status=VaktDecision.APPROVED)
        first_signed_up = self.first.created_at

        response = self.put(["Vertskap", "Kjøkken"], flexible=True)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.mine(), ["Vertskap", "Kjøkken", "Hva som helst"])
        rows = ShiftSignup.objects.filter(user=self.user).order_by("created_at")
        self.assertEqual(rows[0].created_at, first_signed_up)
        self.assertEqual({r.experience_notes for r in rows}, {"Kokk"})
        self.assertEqual(VaktDecision.objects.get(user=self.user).status, VaktDecision.APPROVED)
        self.assertEqual(
            sorted(SignupLog.objects.values_list("action", "source")), [("signup", "web"), ("signup", "web")]
        )

    def test_a_waiting_signup_stays_waiting_and_an_approved_one_without_a_row_stays_approved(self):
        self.put(["Vakthold"])
        self.assertFalse(VaktDecision.objects.exists())
        VaktDecision.objects.create(user=self.user, shift=self.shift, event=self.event)
        self.put(["Vertskap"])
        self.assertEqual(VaktDecision.objects.get().status, VaktDecision.WAITING)

    def test_refusals_change_nothing(self):
        for response in (
            self.put([]),
            self.put(["Kjøkken", "Vertskap", "Vakthold"]),
            self.put(["Hva som helst"]),
            self.client.put(f"/api/shifts/{self.shift.pk}/my-oppgaver/", {"slots": "x"}, format="json"),
        ):
            self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(self.mine(), ["Kjøkken"])

    def test_not_on_a_vakt_one_has_not_signed_up_for(self):
        other = make_shift(self.event, self.shift.date + datetime.timedelta(days=2))
        self.assertEqual(self.put([], flexible=True, shift=other).status_code, 400)
        self.client.force_authenticate(make_user("annen"))
        self.assertEqual(self.put(["Vertskap"]).status_code, 400)

    def test_a_full_oppgave_cannot_be_added_but_one_already_held_can_be_kept(self):
        for name in ("Kjøkken", "Vertskap"):
            self.slots[name].capacity = 1
            self.slots[name].save()
        ShiftSignup.objects.create(oppgave_slot=self.slots["Vertskap"], user=make_user("annen"))
        self.assertEqual(self.put(["Vertskap"]).status_code, 400)
        self.assertEqual(self.put(["Kjøkken", "Vakthold"]).status_code, 200)

    def test_not_after_the_vakt(self):
        Shift.objects.filter(pk=self.shift.pk).update(date=timezone.localdate() - datetime.timedelta(days=1))
        self.assertEqual(self.put(["Vertskap"]).status_code, 400)


class AppLinkTests(APITestCase):
    def setUp(self):
        self.admin = make_user("admin")
        self.event = make_event("Jul", 2026, is_active=True)
        Membership.objects.create(event=self.event, user=self.admin, role=Membership.ROLE_ADMIN)
        self.client.force_authenticate(self.admin)

    def test_only_https_links_are_stored_and_the_website_can_read_them(self):
        url = f"/api/events/{self.event.pk}/"
        for bad in ("http://example.com/app", "javascript:alert(1)"):
            self.assertEqual(self.client.patch(url, {"app_ios_url": bad}).status_code, 400)
        self.assertEqual(self.client.patch(url, {"app_ios_url": "https://example.com/ios"}).status_code, 200)
        self.client.force_authenticate(None)
        public = self.client.get("/api/public/event/").data
        self.assertEqual(public["app_ios_url"], "https://example.com/ios")
        self.assertEqual(public["app_android_url"], "")

    @override_settings(RESEND_API_KEY="test-key")
    def test_the_placement_email_names_the_app_only_when_there_is_one(self):
        sent = []

        class Answer:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def urlopen(request, timeout):
            sent.append(request.data.decode())
            return Answer()

        message = {"to": "a@example.org", "first_name": "Ada", "lines": ["Vakt 1"], "kinds": {"new"}}
        with mock.patch("urllib.request.urlopen", urlopen):
            send_placement_emails([message])
            send_placement_emails([{**message, "app_links": [("iPhone", "https://example.com/ios")]}])
        self.assertNotIn("Last ned appen", sent[0])
        self.assertIn("https://example.com/ios", sent[1])

    def test_publishing_hands_the_links_to_the_email(self):
        self.event.app_android_url = "https://example.com/android"
        self.event.save()
        shift = make_shift(self.event, timezone.localdate() + datetime.timedelta(days=5))
        slot = OppgaveSlot.objects.create(event=self.event, shift=shift, skill=Skill.objects.create(name="Kjøkken"))
        Assignment.objects.create(oppgave_slot=slot, user=make_user("frivillig"))
        with mock.patch.object(publishing, "send_placement_emails", return_value=1) as send, mock.patch.object(
            publishing.threading, "Thread"
        ) as thread, mock.patch.object(publishing, "close_old_connections"):
            with self.captureOnCommitCallbacks(execute=True):
                publishing.publish(self.event, self.admin)
            publication_id, messages = thread.call_args.kwargs["args"]
            publishing._send(publication_id, messages)
        self.assertEqual(send.call_args.args[0][0]["app_links"], [("Android", "https://example.com/android")])
