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

    def read(self, who, auto=False):
        self.client.force_authenticate(user=who)
        return self.client.post(
            f"/api/events/{self.event.id}/feedback/{self.item.id}/read/", {"auto": auto}, format="json"
        )

    def switch_on(self):
        self.event.feedback_auto_read = True
        self.event.save(update_fields=["feedback_auto_read"])

    def test_the_button_tells_them_once(self):
        first = self.read(self.admin)
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(first.data["read"]["by"], "Boss")
        self.assertEqual(self.read(self.leader).data["read"]["by"], "Boss")
        told = Message.objects.get()
        self.assertEqual((told.user, told.title), (self.kari, "Tilbakemeldingen din er lest"))
        self.assertIn("Kan jeg få en annen oppgave?", told.body)
        # Reading it is not dealing with it.
        self.assertEqual(first.data["status"], "new")

    def test_only_those_who_may_read_it(self):
        for other in (self.ola, self.kari):
            self.assertIn(self.read(other).status_code, (403, 404))
        self.assertFalse(Message.objects.exists())

    def test_opening_it_counts_only_where_the_event_says_so(self):
        self.assertIsNone(self.read(self.admin, auto=True).data["read"])
        self.assertFalse(Message.objects.exists())
        self.switch_on()
        shown = self.read(self.admin, auto=True)
        self.assertTrue(shown.data["auto_read"])
        self.assertIsNotNone(shown.data["read"])
        self.assertEqual(Message.objects.count(), 1)

    def test_old_ones_already_dealt_with_are_left_alone_when_opened(self):
        feedback_module.handle(self.item, self.admin, "handled", "")
        self.switch_on()
        self.assertIsNone(self.read(self.admin, auto=True).data["read"])
        self.assertFalse(Message.objects.exists())

    def test_dealing_with_it_counts_as_reading_it_when_automatic(self):
        self.switch_on()
        self.client.force_authenticate(user=self.admin)
        url = f"/api/events/{self.event.id}/feedback/{self.item.id}/handle/"
        self.assertEqual(self.client.post(url, {"status": "handled"}, format="json").status_code, 200)
        self.assertEqual(Message.objects.get().title, "Tilbakemeldingen din er lest")

    def test_nothing_more_after_an_answer_or_in_an_ovelse(self):
        PlacementFeedback.objects.filter(pk=self.item.pk).update(replied_at=self.item.created_at, reply="Ja.")
        self.assertIsNone(self.read(self.admin).data["read"])
        PlacementFeedback.objects.filter(pk=self.item.pk).update(replied_at=None, reply="")
        self.event.is_rehearsal = True
        self.event.save(update_fields=["is_rehearsal"])
        self.read(self.admin)
        self.assertFalse(Message.objects.exists())

    def test_admins_switch_it_on(self):
        self.client.force_authenticate(user=self.admin)
        got = self.client.patch(f"/api/events/{self.event.id}/", {"feedback_auto_read": True}, format="json")
        self.assertEqual(got.status_code, 200, got.data)
        self.assertTrue(got.data["feedback_auto_read"])
