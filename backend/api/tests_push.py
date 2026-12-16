import io
import json
from unittest import mock

from django.test import override_settings

from . import push
from .models import HelpRequest, PushDevice
from .tests_help import HelpBase

TOKEN = "ExponentPushToken[abc_DEF-123]"
OTHER = "ExponentPushToken[zzz999]"


class RegisterTests(HelpBase):
    def register(self, who, token=TOKEN, method="post", **extra):
        self.client.force_authenticate(user=who)
        call = self.client.delete if method == "delete" else self.client.post
        return call("/api/push-token/", {"token": token, **extra}, format="json")

    def test_a_phone_is_registered_and_taken_back(self):
        self.assertEqual(self.register(self.kari, platform="ios").status_code, 204)
        device = PushDevice.objects.get()
        self.assertEqual((device.user, device.token, device.platform), (self.kari, TOKEN, "ios"))
        self.assertEqual(self.register(self.kari, method="delete").status_code, 204)
        self.assertEqual(PushDevice.objects.count(), 0)

    def test_registering_again_does_not_duplicate_and_a_phone_follows_its_latest_user(self):
        self.register(self.kari)
        self.register(self.kari)
        self.assertEqual(PushDevice.objects.count(), 1)
        self.register(self.ola)
        self.assertEqual(PushDevice.objects.get().user, self.ola)

    def test_someone_else_cannot_remove_a_phone(self):
        self.register(self.kari)
        self.register(self.ola, method="delete")
        self.assertEqual(PushDevice.objects.count(), 1)

    def test_only_real_expo_tokens_are_accepted_and_only_when_signed_in(self):
        for bad in ("", "abc", "ExponentPushToken[]", "ExponentPushToken[a b]", None, 5, "x" * 300):
            self.assertEqual(self.register(self.kari, token=bad).status_code, 400, bad)
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.post("/api/push-token/", {"token": TOKEN}, format="json").status_code, 401)
        self.assertEqual(PushDevice.objects.count(), 0)


class SendingTests(HelpBase):
    def setUp(self):
        super().setUp()
        PushDevice.objects.create(user=self.crowd[0], token=TOKEN, platform="ios")
        PushDevice.objects.create(user=self.crowd[0], token=OTHER, platform="android")
        self.ask(self.leader, needed=1)
        self.request = HelpRequest.objects.get()

    def sent(self):
        """Run what was queued, with the network call replaced, and return the messages."""
        with mock.patch("api.push._deliver") as deliver, mock.patch("api.push.threading.Thread") as thread:
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            with self.captureOnCommitCallbacks(execute=True):
                self.send(self.other, self.request, self.crowd[0])
        return [call.args[0] for call in deliver.call_args_list]

    @override_settings(PUSH_ENABLED=True)
    def test_the_person_who_is_moved_is_told_on_every_phone(self):
        [messages] = self.sent()
        self.assertEqual({m["to"] for m in messages}, {TOKEN, OTHER})
        message = messages[0]
        self.assertEqual(message["title"], "Du har fått ny oppgave")
        self.assertIn("Kjøkken", message["body"])
        self.assertIn(self.shift.title, message["body"])
        # The leader of the new oppgave is named, and nothing else about anyone.
        self.assertIn("Leader", message["body"])
        self.assertEqual(message["data"]["type"], "help_move")
        self.assertNotIn("@", json.dumps(messages))

    def test_nothing_is_sent_unless_push_is_turned_on(self):
        self.assertEqual(self.sent(), [])

    @override_settings(PUSH_ENABLED=True)
    def test_nobody_without_a_phone_is_a_problem(self):
        PushDevice.objects.all().delete()
        self.assertEqual(self.sent(), [])
        # The move itself went through, with nobody to tell.
        self.assertEqual(self.crowd[0].assignments.get(shift=self.shift).oppgave_slot, self.kitchen)


class DeliverTests(HelpBase):
    def reply(self, tickets):
        body = io.BytesIO(json.dumps({"data": tickets}).encode())
        return mock.patch("urllib.request.urlopen", return_value=mock.MagicMock(__enter__=lambda s: body, __exit__=lambda *a: None))

    def test_a_token_the_phone_no_longer_answers_to_is_dropped(self):
        PushDevice.objects.create(user=self.kari, token=TOKEN)
        PushDevice.objects.create(user=self.ola, token=OTHER)
        messages = [{"to": TOKEN}, {"to": OTHER}]
        tickets = [{"status": "error", "details": {"error": "DeviceNotRegistered"}}, {"status": "ok"}]
        with self.reply(tickets):
            push._deliver(messages)
        self.assertEqual(list(PushDevice.objects.values_list("token", flat=True)), [OTHER])

    def test_a_failed_send_is_swallowed(self):
        PushDevice.objects.create(user=self.kari, token=TOKEN)
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            push._deliver([{"to": TOKEN}])
        self.assertEqual(PushDevice.objects.count(), 1)
