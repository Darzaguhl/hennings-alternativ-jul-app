import datetime
import json
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from . import publishing
from .models import Assignment, EventCheckIn, PlacementPublication, PublishedPlacement, User
from .tests import make_slot
from .tests_planning import PlanningBase


class PublishBase(PlanningBase):
    def setUp(self):
        super().setUp()
        self.helse = make_slot(self.shift, skill_name="Helse")
        self.place(self.kari, self.kitchen)
        self.place(self.ola, self.hosting)

    def place(self, user, slot):
        Assignment.objects.update_or_create(
            user=user, shift=slot.shift, defaults={"oppgave_slot": slot, "event": self.event, "date": slot.shift.date}
        )

    def publish(self, who):
        self.client.force_authenticate(user=who)
        return self.client.post(f"/api/events/{self.event.id}/placements/publish/")

    def unpublished(self, who):
        self.client.force_authenticate(user=who)
        return self.client.get(f"/api/events/{self.event.id}/placements/unpublished/")

    def publish_inline(self, who):
        """Publish with the e-mails sent at once and captured, instead of in a background thread."""
        sent = []
        with mock.patch("api.publishing.threading.Thread") as thread, mock.patch(
            "api.publishing.send_placement_emails", side_effect=lambda messages: sent.extend(messages) or len(messages)
        ):
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            with self.captureOnCommitCallbacks(execute=True):
                reply = self.publish(who)
        return reply, sent


class DiffTests(PublishBase):
    def test_everything_is_new_the_first_time(self):
        new, changed, removed = publishing.diff(self.event)
        self.assertEqual(sorted(c.user_id for c in new), sorted([self.kari.pk, self.ola.pk]))
        self.assertEqual((changed, removed), ([], []))

    def test_only_the_differences_after_a_publish(self):
        self.publish_inline(self.admin)
        self.assertEqual(publishing.diff(self.event), ([], [], []))
        self.place(self.kari, self.helse)  # moved
        Assignment.objects.filter(user=self.ola).delete()  # taken off
        self.place(self.stranger, self.hosting)  # newly placed
        new, changed, removed = publishing.diff(self.event)
        self.assertEqual([c.user_id for c in new], [self.stranger.pk])
        self.assertEqual([(c.user_id, c.before, c.after) for c in changed], [(self.kari.pk, self.kitchen.pk, self.helse.pk)])
        self.assertEqual([(c.user_id, c.before) for c in removed], [(self.ola.pk, self.hosting.pk)])

    def test_vakter_that_are_over_are_left_alone(self):
        past = self.vakt("Gammel", timezone.localdate() - datetime.timedelta(days=3))
        self.place(self.kari, make_slot(past, skill_name="Kjøkken"))
        self.assertNotIn(past.pk, {c.shift_id for group in publishing.diff(self.event) for c in group})


class PublishTests(PublishBase):
    def test_publishing_sends_one_message_per_person_and_remembers_what_was_told(self):
        reply, sent = self.publish_inline(self.admin)
        self.assertEqual((reply.status_code, reply.data), (201, {"new": 2, "changed": 0, "removed": 0, "people": 2}))
        self.assertEqual({m["to"] for m in sent}, {self.kari.email, self.ola.email})
        kari = next(m for m in sent if m["to"] == self.kari.email)
        self.assertEqual(kari["kinds"], {"new"})
        self.assertIn("Kjøkken", kari["lines"][0])
        self.assertIn(self.shift.title, kari["lines"][0])
        self.assertEqual(PublishedPlacement.objects.count(), 2)
        self.assertEqual(PlacementPublication.objects.get().published_by, self.admin)

    def test_a_second_publish_sends_only_what_changed(self):
        self.publish_inline(self.admin)
        self.place(self.kari, self.helse)
        reply, sent = self.publish_inline(self.door)
        self.assertEqual(reply.data, {"new": 0, "changed": 1, "removed": 0, "people": 1})
        [message] = sent
        self.assertEqual((message["to"], message["kinds"]), (self.kari.email, {"changed"}))
        self.assertIn("Helse", message["lines"][0])
        self.assertIn("var Kjøkken", message["lines"][0])
        self.assertEqual(PublishedPlacement.objects.get(user=self.kari).oppgave_slot, self.helse)

    def test_someone_taken_off_is_told_and_forgotten(self):
        self.publish_inline(self.admin)
        Assignment.objects.filter(user=self.ola).delete()
        reply, sent = self.publish_inline(self.admin)
        self.assertEqual(reply.data["removed"], 1)
        self.assertIn("ikke lenger satt opp", sent[0]["lines"][0])
        self.assertFalse(PublishedPlacement.objects.filter(user=self.ola).exists())

    def test_one_message_covers_all_of_a_persons_vakter(self):
        second = self.vakt("Vakt 9", self.later + datetime.timedelta(days=1))
        self.place(self.kari, make_slot(second, skill_name="Kjøkken"))
        _, sent = self.publish_inline(self.admin)
        kari = [m for m in sent if m["to"] == self.kari.email]
        self.assertEqual(len(kari), 1)
        self.assertEqual(len(kari[0]["lines"]), 2)

    def test_nothing_to_publish_is_not_an_error_but_says_so(self):
        self.publish_inline(self.admin)
        reply = self.publish(self.admin)
        self.assertEqual((reply.status_code, reply.data["detail"]), (400, "Ingen endringer å publisere."))
        self.assertEqual(PlacementPublication.objects.count(), 1)

    def test_who_may_publish_and_see_the_numbers(self):
        for who in (self.leader, self.kari, self.stranger):
            self.assertEqual(self.publish(who).status_code, 403, who)
            self.assertEqual(self.unpublished(who).status_code, 403, who)
        self.assertEqual(PublishedPlacement.objects.count(), 0)
        data = self.unpublished(self.door).data
        self.assertEqual((data["new"], data["changed"], data["removed"], data["people"]), (2, 0, 0, 2))
        self.assertIsNone(data["last_published_at"])

    def test_the_planning_overview_counts_what_is_unpublished_per_vakt(self):
        self.client.force_authenticate(user=self.admin)
        row = next(r for r in self.client.get(f"/api/events/{self.event.id}/planning/").data if r["shift"] == self.shift.id)
        self.assertEqual(row["unpublished"], 2)
        self.publish_inline(self.admin)
        row = next(r for r in self.client.get(f"/api/events/{self.event.id}/planning/").data if r["shift"] == self.shift.id)
        self.assertEqual(row["unpublished"], 0)

    @override_settings(PUSH_ENABLED=True)
    def test_people_with_the_app_get_a_notification_too(self):
        from .models import PushDevice

        PushDevice.objects.create(user=self.kari, token="ExponentPushToken[abc]")
        with mock.patch("api.push.notify") as notify:
            self.publish_inline(self.admin)
        recipients = [call.args[0][0] for call in notify.call_args_list]
        self.assertIn(self.kari, recipients)


class WhatTheVolunteerSeesTests(PublishBase):
    def schedule(self, who):
        self.client.force_authenticate(user=who)
        return self.client.get(f"/api/events/{self.event.id}/my-schedule/").data

    def test_nothing_until_it_is_published_then_what_was_published(self):
        self.assertEqual(self.schedule(self.kari)["planned"], [])
        self.publish_inline(self.admin)
        [planned] = self.schedule(self.kari)["planned"]
        self.assertEqual((planned["skill_name"], planned["shift_title"], planned["shift"]), ("Kjøkken", self.shift.title, self.shift.pk))
        # Not the leader: they hear that when they check in.
        self.assertNotIn("leaders", planned)

    def test_a_change_not_yet_published_is_not_shown(self):
        self.publish_inline(self.admin)
        self.place(self.kari, self.helse)
        self.assertEqual(self.schedule(self.kari)["planned"][0]["skill_name"], "Kjøkken")
        self.publish_inline(self.admin)
        self.assertEqual(self.schedule(self.kari)["planned"][0]["skill_name"], "Helse")

    def test_only_their_own_and_not_once_they_have_checked_in(self):
        self.publish_inline(self.admin)
        self.assertEqual([p["skill_name"] for p in self.schedule(self.ola)["planned"]], ["Vertskap"])
        self.assertEqual(self.schedule(self.stranger)["planned"], [])
        EventCheckIn.objects.create(event=self.event, shift=self.shift, user=self.kari, date=self.shift.date)
        self.assertEqual(self.schedule(self.kari)["planned"], [])

    def test_erasing_a_person_forgets_what_they_were_told(self):
        from .erasure import erase_user

        self.publish_inline(self.admin)
        erase_user(User.objects.get(pk=self.kari.pk))
        self.assertFalse(PublishedPlacement.objects.filter(user=self.kari).exists())


class EmailTests(PublishBase):
    def test_nothing_is_sent_without_a_resend_key_but_it_counts_as_sent(self):
        from .email import send_placement_emails

        with override_settings(RESEND_API_KEY=""):
            self.assertEqual(send_placement_emails([{"to": "a@example.com", "first_name": "A", "lines": ["x"], "kinds": {"new"}}]), 1)
            self.assertEqual(send_placement_emails([]), 0)

    @override_settings(RESEND_API_KEY="test-key", RESEND_FROM_EMAIL="Jul <jul@example.com>")
    def test_sent_in_batches_of_a_hundred_and_text_is_escaped(self):
        from .email import send_placement_emails

        people = [
            {"to": f"p{i}@example.com", "first_name": "<b>Kari</b>" if i == 0 else "", "lines": ["Vakt 1 (<x>): Kjøkken."], "kinds": {"new"}}
            for i in range(250)
        ]
        bodies = []

        def urlopen(request, timeout=None):
            bodies.append(json.loads(request.data))
            return mock.MagicMock(__enter__=lambda s: mock.Mock(status=200), __exit__=lambda *a: None)

        with mock.patch("urllib.request.urlopen", side_effect=urlopen):
            sent = send_placement_emails(people)
        self.assertEqual((sent, [len(b) for b in bodies]), (250, [100, 100, 50]))
        first = bodies[0][0]
        self.assertEqual(first["to"], ["p0@example.com"])
        self.assertNotIn("<b>", first["html"])
        self.assertIn("&lt;b&gt;Kari&lt;/b&gt;", first["html"])
        self.assertIn("Din plassering", first["subject"])

    @override_settings(RESEND_API_KEY="test-key")
    def test_a_message_that_is_only_changes_says_so_and_a_failure_does_not_raise(self):
        import urllib.error

        from .email import send_placement_emails

        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            self.assertEqual(send_placement_emails([{"to": "a@example.com", "first_name": "", "lines": ["x"], "kinds": {"changed"}}]), 0)
