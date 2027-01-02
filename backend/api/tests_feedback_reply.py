"""Answering a volunteer's tilbakemelding, and what they wrote showing on their profile."""
from unittest import mock

from . import feedback as feedback_module
from .models import Membership, Message, PlacementFeedback
from .tests_notices import told_about_a_vakt
from .tests_planning import PlanningBase


class FeedbackReplyTests(PlanningBase):
    def setUp(self):
        super().setUp()
        told_about_a_vakt(self)
        Membership.objects.get_or_create(event=self.event, user=self.admin, defaults={"role": Membership.ROLE_ADMIN})
        with mock.patch("api.feedback.start_sorting"):
            self.item, problem = feedback_module.submit(self.event, self.kari, self.shift.id, "Kan jeg få en annen oppgave?")
        self.assertIsNone(problem)

    def reply(self, who, message, item=None):
        """Send the answer, with the e-mails sent at once and captured."""
        self.sent = []
        with mock.patch("api.notices.threading.Thread") as thread, mock.patch(
            "api.notices.send_placement_emails", side_effect=lambda messages: self.sent.extend(messages)
        ):
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            self.client.force_authenticate(user=who)
            with self.captureOnCommitCallbacks(execute=True):
                return self.client.post(
                    f"/api/events/{self.event.id}/feedback/{(item or self.item).id}/reply/",
                    {"message": message}, format="json",
                )

    def test_the_answer_reaches_the_volunteer_and_closes_it(self):
        Message.objects.all().delete()
        answered = self.reply(self.admin, "Ja, vi flytter deg til Vertskap.")
        self.assertEqual(answered.status_code, 200, answered.data)
        self.assertEqual((answered.data["status"], answered.data["reply"]["text"]), ("handled", "Ja, vi flytter deg til Vertskap."))
        self.assertEqual(answered.data["reply"]["by"], "Boss")
        self.assertEqual([m["to"] for m in self.sent], [self.kari.email])
        self.assertEqual(self.sent[0]["kinds"], {"reply"})
        told = Message.objects.get()
        self.assertEqual((told.user, told.title), (self.kari, "Svar på tilbakemeldingen din"))
        self.assertIn("Kan jeg få en annen oppgave?", told.body)
        self.assertIn("Svar: Ja, vi flytter deg til Vertskap.", told.body)

    def test_only_one_answer(self):
        self.assertEqual(self.reply(self.admin, "Ja.").status_code, 200)
        again = self.reply(self.admin, "Nei.")
        self.assertEqual((again.status_code, again.data["detail"]), (400, "Denne er allerede besvart."))
        self.assertEqual(self.sent, [])
        # Opening it again keeps the answer.
        self.client.post(f"/api/events/{self.event.id}/feedback/{self.item.id}/handle/", {"status": "new"}, format="json")
        self.item.refresh_from_db()
        self.assertEqual((self.item.status, self.item.reply), ("new", "Ja."))

    def test_an_empty_or_long_answer_is_not_sent(self):
        for message in ("  ", "x" * 501):
            self.assertEqual(self.reply(self.admin, message).status_code, 400)
        self.assertEqual(self.sent, [])

    def test_the_oppgave_leader_may_answer_their_own_and_others_may_not(self):
        self.assertIn(self.reply(self.ola, "Hei").status_code, (403, 404))
        self.assertIn(self.reply(self.kari, "Hei").status_code, (403, 404))
        self.assertEqual(self.reply(self.leader, "Hei").status_code, 200)

    def test_sorting_afterwards_does_not_wipe_the_answer(self):
        stale = PlacementFeedback.objects.get(pk=self.item.pk)
        self.reply(self.admin, "Ja.")
        result = mock.Mock(model="m", data={"category": "vil_bytte", "urgency": "normal", "summary": "s", "suggestion": "f", "wished_oppgave": None})
        with mock.patch("api.feedback.run_task", return_value=result), mock.patch(
            "api.feedback.PlacementFeedback.objects.select_related"
        ) as read, mock.patch("api.feedback.close_old_connections", create=True):
            read.return_value.get.return_value = stale
            feedback_module._sort(self.item.pk)
        self.item.refresh_from_db()
        self.assertEqual((self.item.reply, self.item.status, self.item.ai_category), ("Ja.", "handled", "vil_bytte"))

    def test_the_profile_shows_it_to_those_who_run_the_event(self):
        url = f"/api/users/{self.kari.id}/feedback/"
        self.client.force_authenticate(user=self.admin)
        got = self.client.get(url)
        self.assertEqual(got.status_code, 200, got.data)
        self.assertEqual([i["message"] for i in got.data["items"]], ["Kan jeg få en annen oppgave?"])
        self.assertEqual(got.data["items"][0]["event"]["id"], self.event.id)
        self.client.force_authenticate(user=self.door)  # koordinator
        self.assertEqual(self.client.get(url).status_code, 200)
        for other in (self.leader, self.ola, self.kari):
            self.client.force_authenticate(user=other)
            self.assertIn(self.client.get(url).status_code, (403, 404))


class FeedbackReadTests(PlanningBase):
    def setUp(self):
        super().setUp()
        told_about_a_vakt(self)
        Membership.objects.get_or_create(event=self.event, user=self.admin, defaults={"role": Membership.ROLE_ADMIN})
        with mock.patch("api.feedback.start_sorting"):
            self.item, problem = feedback_module.submit(self.event, self.kari, self.shift.id, "Kan jeg få en annen oppgave?")
        self.assertIsNone(problem)
        Message.objects.all().delete()

    def mark(self, new_status):
        self.client.force_authenticate(user=self.admin)
        got = self.client.post(
            f"/api/events/{self.event.id}/feedback/{self.item.id}/handle/", {"status": new_status}, format="json"
        )
        self.assertEqual(got.status_code, 200, got.data)
        return got.data

    def switch_on(self):
        self.event.feedback_tell_read = True
        self.event.save(update_fields=["feedback_tell_read"])

    def seen_by_her(self):
        self.client.force_authenticate(user=self.kari)
        got = self.client.get(f"/api/events/{self.event.id}/my-schedule/")
        self.assertEqual(got.status_code, 200, got.data)
        return got.data["feedback"]

    def test_done_tells_them_once_where_the_event_asks_for_it(self):
        self.switch_on()
        self.assertTrue(self.mark("handled")["tells_read"])
        self.mark("new")
        self.assertEqual(self.mark("handled")["read"]["by"], "Boss")
        told = Message.objects.get()
        self.assertEqual((told.user, told.title), (self.kari, "Tilbakemeldingen din er lest"))
        self.assertIn("Kan jeg få en annen oppgave?", told.body)

    def test_no_word_is_sent_while_it_is_off(self):
        done = self.mark("handled")
        self.assertEqual((done["tells_read"], done["read"]), (False, None))
        self.assertFalse(Message.objects.exists())

    def test_nothing_more_after_an_answer_or_in_an_ovelse(self):
        self.switch_on()
        PlacementFeedback.objects.filter(pk=self.item.pk).update(replied_at=self.item.created_at, reply="Ja.")
        self.assertIsNone(self.mark("handled")["read"])
        PlacementFeedback.objects.filter(pk=self.item.pk).update(replied_at=None, reply="", status="new")
        self.event.is_rehearsal = True
        self.event.save(update_fields=["is_rehearsal"])
        self.mark("handled")
        self.assertFalse(Message.objects.exists())

    def test_they_see_what_they_wrote_and_what_happened_to_it(self):
        [sent] = self.seen_by_her()
        self.assertEqual((sent["shift"], sent["message"], sent["read"], sent["reply"]),
                         (self.shift.id, "Kan jeg få en annen oppgave?", False, None))
        # Read once it is dealt with, whether or not word was sent.
        self.mark("handled")
        self.assertTrue(self.seen_by_her()[0]["read"])
        PlacementFeedback.objects.filter(pk=self.item.pk).update(replied_at=self.item.created_at, reply="Ja.")
        [sent] = self.seen_by_her()
        self.assertEqual(sent["reply"]["text"], "Ja.")
        # Nothing of the planners' own.
        self.assertEqual(set(sent), {"id", "shift", "at", "message", "read", "reply"})
        self.client.force_authenticate(user=self.ola)
        self.assertEqual(self.client.get(f"/api/events/{self.event.id}/my-schedule/").data["feedback"], [])

    def test_admins_switch_it_on(self):
        self.client.force_authenticate(user=self.admin)
        got = self.client.patch(f"/api/events/{self.event.id}/", {"feedback_tell_read": True}, format="json")
        self.assertEqual(got.status_code, 200, got.data)
        self.assertTrue(got.data["feedback_tell_read"])
