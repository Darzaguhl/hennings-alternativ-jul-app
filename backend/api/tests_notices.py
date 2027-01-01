"""Volunteers hear about changes to what they have been told."""
import datetime
from unittest import mock

from django.utils import timezone

from . import publishing
from .models import Assignment, Event
from .tests_planning import PlanningBase


def told_about_a_vakt(case):
    """An active event with a vakt the day after tomorrow, where Kari has been told her oppgave."""
    case.shift.date = timezone.localdate() + datetime.timedelta(days=2)
    case.shift.save()
    Event.objects.filter(pk=case.event.pk).update(is_active=True)
    case.event.refresh_from_db()
    Assignment.objects.create(oppgave_slot=case.kitchen, user=case.kari)
    publishing.publish(case.event, case.admin)  # Kari has been told; nobody else


class NoticeTests(PlanningBase):
    def setUp(self):
        super().setUp()
        told_about_a_vakt(self)

    def change(self, method, path, body=None):
        """Make the change with the e-mails sent at once and captured."""
        sent = []
        with mock.patch("api.notices.threading.Thread") as thread, mock.patch(
            "api.notices.send_placement_emails", side_effect=lambda messages: sent.extend(messages)
        ):
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            self.client.force_authenticate(user=self.admin)
            with self.captureOnCommitCallbacks(execute=True):
                reply = getattr(self.client, method)(path, body, format="json")
        self.assertIn(reply.status_code, (200, 204), getattr(reply, "data", None))
        return sent

    def save_vakt(self, **body):
        return self.change("patch", f"/api/shifts/{self.shift.id}/", body)

    def event_patch(self, **body):
        return self.change("patch", f"/api/events/{self.event.id}/", body)

    def test_a_new_food_break_reaches_those_told_about_the_vakt(self):
        sent = self.save_vakt(meal_start="12:30", meal_end="13:00", meal_note="Pizza")
        self.assertEqual([m["to"] for m in sent], [self.kari.email])
        self.assertIn("matpause 12:30–13:00 · Pizza", sent[0]["lines"][0])
        self.assertIn("/min-plan.html#", sent[0]["link"])
        self.assertIn("tatt bort", self.save_vakt(meal_start=None, meal_end=None, meal_note="")[0]["lines"][0])

    def test_a_new_time_says_what_it_was(self):
        sent = self.save_vakt(start_time="09:00")
        self.assertIn("ny tid", sent[0]["lines"][0])
        self.assertIn("kl. 09:00", sent[0]["lines"][0])
        self.assertIn("(var ", sent[0]["lines"][0])

    def test_saving_without_a_change_says_nothing(self):
        self.assertEqual(self.save_vakt(title="Nytt navn", capacity=40), [])

    def test_a_deleted_vakt_is_called_off(self):
        sent = self.change("delete", f"/api/shifts/{self.shift.id}/")
        self.assertEqual([m["to"] for m in sent], [self.kari.email])
        self.assertIn("avlyst", sent[0]["lines"][0])

    def test_nobody_hears_about_an_ovelse(self):
        Event.objects.filter(pk=self.event.pk).update(is_rehearsal=True)
        self.assertEqual(self.save_vakt(meal_start="12:30", meal_end="13:00"), [])

    def test_the_information_is_announced_unless_unticked(self):
        rule = "Mat spises sammen med gjestene, ikke på pauserommet."
        sent = self.event_patch(volunteer_info=rule)
        self.assertEqual([m["to"] for m in sent], [self.kari.email])
        self.assertIn(rule, sent[0]["lines"])
        self.assertEqual(self.event_patch(volunteer_info=rule), [])  # unchanged
        self.assertEqual(self.event_patch(volunteer_info=rule + " Takk!", notify_volunteers=False), [])

    def test_the_plan_page_shows_the_information(self):
        self.event_patch(volunteer_info="Husk innesko.", notify_volunteers=False)
        link = self.save_vakt(meal_start="12:30", meal_end="13:00")[0]["link"]
        self.client.force_authenticate(user=None)
        reply = self.client.get("/api/plan/", HTTP_AUTHORIZATION="PlanLink " + link.split("#")[1])
        self.assertEqual(reply.data["event"]["volunteer_info"], "Husk innesko.")
        self.assertEqual(str(reply.data["placements"][0]["meal_start"]), "12:30:00")


class CheckinTimeNoticeTests(NoticeTests):
    """The check-in times reach people by e-mail and in the app, not on a public page."""

    def test_the_published_plan_says_when_check_in_opens(self):
        times = publishing.told(self.event, self.kari)[0]
        self.assertEqual((str(times["checkin_opens"]), times["checkin_closes"]), ("07:15:00", None))  # 45 minutes before 08:00
        message = publishing._messages(self.event, ([publishing.Change(self.kari.pk, self.shift.pk, None, self.kitchen.pk)], [], []))[0]
        self.assertIn("Innsjekk åpner 07:15", message["lines"][0])

    def test_a_vakts_own_times_are_told_when_they_change(self):
        sent = self.save_vakt(checkin_opens_before=60, checkin_closes_after=120)
        self.assertEqual([m["to"] for m in sent], [self.kari.email])
        self.assertIn("innsjekk åpner 07:00 og stenger 10:00", sent[0]["lines"][0])
        self.assertEqual(self.save_vakt(checkin_opens_before=60, checkin_closes_after=120), [])  # nothing new

    def test_the_events_times_are_told_per_person_and_only_to_those_told_about_a_vakt(self):
        sent = self.event_patch(checkin_opens_before=30)
        self.assertEqual([m["to"] for m in sent], [self.kari.email])
        self.assertIn("innsjekk åpner 07:30", sent[0]["lines"][0])
        self.assertEqual(self.event_patch(checkin_opens_before=30), [])
        self.assertEqual(self.event_patch(checkin_opens_before=20, notify_volunteers=False), [])
