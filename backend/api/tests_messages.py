"""«Beskjeder»: what was sent to a person is kept for them, and for nobody else."""
from unittest import mock

from django.test import override_settings

from . import publishing, push, tests_notices
from .erasure import erase_user
from .models import Message, PublishedPlacement, User
from .tests_planning import PlanningBase

LIST = "/api/users/me/messages/"
READ = "/api/users/me/messages/read/"


class MessageTests(PlanningBase):
    # A vakt Kari has been told about, and the helpers that change it.
    change = tests_notices.NoticeTests.change
    save_vakt = tests_notices.NoticeTests.save_vakt
    event_patch = tests_notices.NoticeTests.event_patch

    def setUp(self):
        super().setUp()
        tests_notices.told_about_a_vakt(self)
        Message.objects.all().delete()  # the first plan, from the set-up

    def mine(self, who):
        self.client.force_authenticate(user=who)
        reply = self.client.get(LIST)
        self.assertEqual(reply.status_code, 200)
        return reply.data

    def test_the_first_plan_is_kept(self):
        PublishedPlacement.objects.all().delete()
        publishing.publish(self.event, self.admin)
        got = self.mine(self.kari)["messages"][0]
        self.assertEqual((got["title"], got["kind"]), ("Oppdatering i planen din", "placement"))
        self.assertIn(self.shift.title, got["body"])

    def test_the_whole_message_is_kept_also_without_a_phone(self):
        self.event_patch(volunteer_info="Husk innesko.\nTa med drikkeflaske.")
        got = self.mine(self.kari)
        self.assertEqual(got["unread"], 1)
        # Both lines, not only the start that a push would show.
        self.assertIn("Husk innesko.\nTa med drikkeflaske.", got["messages"][0]["body"])

    def test_nobody_reads_another_persons(self):
        self.save_vakt(start_time="09:00")
        self.assertEqual(len(self.mine(self.kari)["messages"]), 1)
        for other in User.objects.exclude(pk=self.kari.pk):
            self.assertEqual(self.mine(other)["messages"], [], other.email)
        self.client.force_authenticate(user=None)
        self.assertIn(self.client.get(LIST).status_code, (401, 403))
        self.assertIn(self.client.post(READ, {"up_to": 1}, format="json").status_code, (401, 403))

    def test_seen_is_up_to_what_was_shown(self):
        push.notify([self.kari], "En", "a")
        shown = self.mine(self.kari)["messages"][0]["id"]
        push.notify([self.kari], "To", "b")  # arrives while the list is on screen
        self.client.force_authenticate(user=self.kari)
        reply = self.client.post(READ, {"up_to": shown}, format="json")
        self.assertEqual(reply.data, {"unread": 1})
        self.assertEqual([(m["title"], m["unread"]) for m in self.mine(self.kari)["messages"]], [("To", True), ("En", False)])

    def test_marking_another_persons_does_nothing(self):
        push.notify([self.kari], "En", "a")
        self.client.force_authenticate(user=self.admin)
        self.client.post(READ, {"up_to": Message.objects.get().pk}, format="json")
        self.assertIsNone(Message.objects.get().read_at)

    def test_a_bad_mark_is_refused(self):
        self.client.force_authenticate(user=self.kari)
        for bad in ({}, {"up_to": "1"}, {"up_to": -1}, {"up_to": True}, {"up_to": 10**30}):
            self.assertEqual(self.client.post(READ, bad, format="json").status_code, 400, bad)

    @override_settings(PUSH_ENABLED=True)
    def test_one_each_and_none_for_a_deleted_or_made_up_account(self):
        from .rehearsal import is_invented

        made_up = User.objects.create_user(username="ovelse", email="test@ovelse.invalid")
        self.assertTrue(is_invented(made_up.email))
        with mock.patch("api.push._deliver"):
            push.notify([self.kari, self.kari, made_up], "Hei", "tekst")
        self.assertEqual(list(Message.objects.values_list("user_id", flat=True)), [self.kari.pk])

    def test_deleting_the_account_deletes_them(self):
        push.notify([self.kari], "Hei", "tekst")
        erase_user(self.kari)
        self.assertFalse(Message.objects.exists())
        self.kari.refresh_from_db()
        push.notify([self.kari], "Hei igjen", "tekst")
        self.assertFalse(Message.objects.exists())
