import json
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings

from .ai import AIError, Completion, run_task
from .ai.providers import PROVIDERS
from .ai.providers.openai_compatible import as_openai, check_base_url
from .ai.tasks import TASKS, ClassifyFeedback, FeedbackSorted
from .models import AIRun, InventoryCategory, PlacementFeedback, PublishedPlacement
from .tests_planning import PlanningBase

GOOD = {"category": "vil_bytte", "urgency": "vanlig", "summary": "Vil bytte til Helse.", "wished_oppgave": "helse", "suggestion": "Flytt til Helse."}


def fake_complete(data=None, error=None):
    def complete(**kwargs):
        if error:
            raise error
        return Completion(dict(data or GOOD), "test-model", 10, 5)

    return complete


class AIBase(PlanningBase):
    def use(self, provider="anthropic", model="", base_url=""):
        self.event.ai_provider, self.event.ai_model, self.event.ai_base_url = provider, model, base_url
        self.event.save()


class RunTaskTests(AIBase):
    def test_off_means_no_ai(self):
        with self.assertRaises(AIError) as raised:
            run_task(self.event, "ping", {})
        self.assertEqual(raised.exception.code, "disabled")
        self.assertEqual(AIRun.objects.count(), 0)

    @override_settings(ANTHROPIC_API_KEY="")
    def test_missing_key_is_reported_not_crashed(self):
        self.use()
        with self.assertRaises(AIError) as raised:
            run_task(self.event, "ping", {})
        self.assertEqual(raised.exception.code, "not_configured")
        self.assertIn("ANTHROPIC_API_KEY", raised.exception.message)

    @override_settings(ANTHROPIC_API_KEY="k")
    def test_runs_with_the_chosen_provider_and_logs_without_the_text(self):
        self.use(model="claude-haiku-5-5")
        seen = {}
        def complete(**kwargs):
            seen.update(kwargs)
            return Completion({"ok": True, "word": "jul"}, "claude-haiku-5-5", 12, 3)
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=complete):
            result = run_task(self.event, "ping", {})
        self.assertEqual(result.data, {"ok": True, "word": "jul"})
        self.assertEqual(seen["model"], "claude-haiku-5-5")
        run = AIRun.objects.get()
        self.assertEqual((run.task, run.provider, run.ok, run.input_tokens, run.output_tokens), ("ping", "anthropic", True, 12, 3))
        self.assertNotIn("jul", " ".join(str(v) for v in vars(run).values() if isinstance(v, str)).replace("Jul", ""))

    @override_settings(ANTHROPIC_API_KEY="k")
    def test_a_failure_is_logged_and_raised(self):
        self.use()
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=AIError("refused", "nei")):
            with self.assertRaises(AIError):
                run_task(self.event, "ping", {})
        run = AIRun.objects.get()
        self.assertEqual((run.ok, run.error_code), (False, "refused"))

    @override_settings(ANTHROPIC_API_KEY="k")
    def test_an_unexpected_crash_becomes_an_ai_error(self):
        self.use()
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=RuntimeError("boom")):
            with self.assertRaises(AIError) as raised:
                run_task(self.event, "ping", {})
        self.assertEqual(raised.exception.code, "provider_error")
        self.assertEqual(AIRun.objects.get().error_code, "unexpected")

    def test_every_task_states_what_it_sends(self):
        for task in TASKS.values():
            self.assertTrue(task.data_sent, task.name)
            self.assertTrue(task.title and task.description, task.name)


class ClassifyTaskTests(SimpleTestCase):
    context = {"message": "Kan jeg få Helse?", "shift": "Vakt 8", "oppgave": "Kjøkken", "oppgaver": ["Helse", "Kjøkken"]}

    def test_a_wished_oppgave_must_be_one_that_exists(self):
        task = ClassifyFeedback()
        self.assertEqual(task.clean(dict(GOOD), self.context)["wished_oppgave"], "Helse")
        self.assertIsNone(task.clean({**GOOD, "wished_oppgave": "Rakettoppskyting"}, self.context)["wished_oppgave"])

    def test_the_text_sent_has_no_names_and_marks_the_message_as_data(self):
        sent = ClassifyFeedback().user(self.context)
        self.assertIn("<tilbakemelding>", sent)
        self.assertIn("Kan jeg få Helse?", sent)
        self.assertEqual(sorted(self.context), ["message", "oppgave", "oppgaver", "shift"])
        self.assertIn("aldri", ClassifyFeedback.system)

    def test_the_schema_limits_categories(self):
        with self.assertRaises(Exception):
            FeedbackSorted(**{**GOOD, "category": "hacket"})


class OpenAICompatibleTests(SimpleTestCase):
    def test_only_public_https_addresses(self):
        for bad in ("http://api.example.com/v1", "https://user:pw@example.com/v1", "ftp://x", "", "https://127.0.0.1/v1", "https://localhost/v1", "https://10.0.0.5/v1", "https://169.254.169.254/latest"):
            with self.assertRaises(AIError, msg=bad):
                check_base_url(bad)

    def test_a_public_address_passes_and_loses_a_trailing_slash(self):
        with mock.patch("api.ai.providers.openai_compatible.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]):
            self.assertEqual(check_base_url("https://api.example.com/v1/"), "https://api.example.com/v1")

    def test_a_name_that_resolves_inside_the_network_is_refused(self):
        with mock.patch("api.ai.providers.openai_compatible.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("192.168.1.10", 443))]):
            with self.assertRaises(AIError):
                check_base_url("https://sneaky.example.com/v1")

    @override_settings(AI_OPENAI_COMPATIBLE_API_KEY="secret")
    def test_complete_sends_the_key_and_validates_the_answer(self):
        provider = PROVIDERS["openai_compatible"]
        body = {"model": "m", "choices": [{"message": {"content": json.dumps({"ok": True, "word": "jul"})}}], "usage": {"prompt_tokens": 4, "completion_tokens": 2}}
        class Reply:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(body).encode()
        captured = {}
        def fake_open(request, timeout):
            captured["auth"] = request.headers.get("Authorization")
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data)
            return Reply()
        from .ai.tasks import PingAnswer
        with mock.patch("api.ai.providers.openai_compatible.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
             mock.patch("api.ai.providers.openai_compatible.urllib.request.urlopen", side_effect=fake_open):
            done = provider.complete_json(system="s", user="u", schema=PingAnswer, model="m", base_url="https://api.example.com/v1", max_tokens=50)
        self.assertEqual(done.data, {"ok": True, "word": "jul"})
        self.assertEqual((done.input_tokens, done.output_tokens), (4, 2))
        self.assertEqual(captured["auth"], "Bearer secret")
        self.assertEqual(captured["url"], "https://api.example.com/v1/chat/completions")
        self.assertEqual(captured["body"]["messages"][1]["content"], "u")

    def test_an_answer_in_the_wrong_shape_is_rejected(self):
        provider = PROVIDERS["openai_compatible"]
        body = {"choices": [{"message": {"content": "{\"ok\": \"kanskje\"}"}}]}
        class Reply:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(body).encode()
        from .ai.tasks import PingAnswer
        with mock.patch("api.ai.providers.openai_compatible.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]), \
             mock.patch("api.ai.providers.openai_compatible.urllib.request.urlopen", return_value=Reply()):
            with self.assertRaises(AIError) as raised:
                provider.complete_json(system="s", user="u", schema=PingAnswer, model="m", base_url="https://api.example.com/v1", max_tokens=50)
        self.assertEqual(raised.exception.code, "invalid_output")


class SettingsApiTests(AIBase):
    def url(self, tail=""):
        return f"/api/events/{self.event.id}/ai/{tail}"

    def test_only_admins_see_or_change_it(self):
        for who in (self.door, self.leader, self.kari):
            self.client.force_authenticate(user=who)
            self.assertEqual(self.client.get(self.url()).status_code, 403)
            self.assertEqual(self.client.put(self.url(), {"provider": "anthropic"}, format="json").status_code, 403)
        self.assertEqual(self.event.ai_provider, "off")

    @override_settings(ANTHROPIC_API_KEY="")
    def test_shows_providers_tasks_and_whether_keys_exist_but_never_a_key(self):
        self.client.force_authenticate(user=self.admin)
        data = self.client.get(self.url()).data
        self.assertEqual(data["provider"], "off")
        anthropic = next(p for p in data["providers"] if p["key"] == "anthropic")
        self.assertFalse(anthropic["configured"])
        self.assertEqual(anthropic["api_key_variable"], "ANTHROPIC_API_KEY")
        self.assertEqual([t["name"] for t in data["tasks"]], ["classify_feedback", "sort_donor_message", "draft_donor_reply", "draft_donor_thanks", "plan_signup_message", "draft_volunteer_reply", "research_artist", "identify_inventory_photo"])
        self.assertTrue(data["tasks"][0]["data_sent"])

    def test_saves_a_choice_and_rejects_nonsense(self):
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.put(self.url(), {"provider": "claude-ish"}, format="json").status_code, 400)
        reply = self.client.put(self.url(), {"provider": "anthropic", "model": "claude-haiku-5-5", "base_url": "https://ignored"}, format="json")
        self.assertEqual(reply.status_code, 200)
        self.event.refresh_from_db()
        self.assertEqual((self.event.ai_provider, self.event.ai_model, self.event.ai_base_url), ("anthropic", "claude-haiku-5-5", ""))

    def test_an_internal_base_address_is_refused(self):
        self.client.force_authenticate(user=self.admin)
        reply = self.client.put(self.url(), {"provider": "openai_compatible", "model": "m", "base_url": "https://127.0.0.1/v1"}, format="json")
        self.assertEqual(reply.status_code, 400)
        self.event.refresh_from_db()
        self.assertEqual(self.event.ai_provider, "off")

    @override_settings(ANTHROPIC_API_KEY="k")
    def test_the_test_button_reports_success_and_failure(self):
        self.use()
        self.client.force_authenticate(user=self.admin)
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=fake_complete({"ok": True, "word": "jul"})):
            reply = self.client.post(self.url("test/"))
        self.assertEqual((reply.data["ok"], reply.data["model"]), (True, "test-model"))
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=fake_complete(error=AIError("provider_error", "nede"))):
            reply = self.client.post(self.url("test/"))
        self.assertEqual((reply.data["ok"], reply.data["message"]), (False, "nede"))
        self.client.force_authenticate(user=self.door)
        self.assertEqual(self.client.post(self.url("test/")).status_code, 403)

    @override_settings(ANTHROPIC_API_KEY="k")
    def test_usage_is_summed_per_task(self):
        self.use()
        self.client.force_authenticate(user=self.admin)
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=fake_complete({"ok": True, "word": "jul"})):
            self.client.post(self.url("test/"))
            self.client.post(self.url("test/"))
        usage = self.client.get(self.url()).data["usage_30_days"]["ping"]
        self.assertEqual((usage["runs"], usage["failed"], usage["input_tokens"]), (2, 0, 20))


class FeedbackTests(AIBase):
    def setUp(self):
        super().setUp()
        PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=self.kari, oppgave_slot=self.kitchen)
        self.url = f"/api/events/{self.event.id}/feedback/"

    def send(self, who, message="Kan jeg få Vertskap i stedet?", shift=None):
        self.client.force_authenticate(user=who)
        with mock.patch("api.feedback.threading.Thread") as thread:
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            with self.captureOnCommitCallbacks(execute=True):
                return self.client.post(self.url, {"shift": (shift or self.shift).id, "message": message}, format="json")

    def test_a_volunteer_comments_on_a_placement_they_were_told(self):
        reply = self.send(self.kari)
        self.assertEqual(reply.status_code, 201)
        item = PlacementFeedback.objects.get()
        self.assertEqual((item.user, item.shift, item.oppgave_slot, item.status), (self.kari, self.shift, self.kitchen, "new"))
        self.assertEqual(item.ai_status, "off")  # no AI chosen: still queued for a person

    def test_only_with_a_published_placement_and_a_sensible_message(self):
        self.assertEqual(self.send(self.ola).status_code, 400)  # never told
        self.assertEqual(self.send(self.kari, message="  ").status_code, 400)
        self.assertEqual(self.send(self.kari, message="x" * 1001).status_code, 400)
        self.assertEqual(PlacementFeedback.objects.count(), 0)

    @override_settings(ANTHROPIC_API_KEY="k")
    def test_the_ai_sorts_it_and_only_suggests(self):
        self.use()
        before = list(self.shift.assignments.values_list("user_id", "oppgave_slot_id"))
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=fake_complete(GOOD)):
            self.send(self.kari)
        item = PlacementFeedback.objects.get()
        self.assertEqual((item.ai_status, item.ai_category, item.ai_urgency), ("done", "vil_bytte", "vanlig"))
        self.assertEqual(item.status, "new")
        self.assertEqual(list(self.shift.assignments.values_list("user_id", "oppgave_slot_id")), before)

    @override_settings(ANTHROPIC_API_KEY="k")
    def test_what_is_sent_to_the_ai_has_no_name_phone_or_email(self):
        self.use()
        seen = {}
        def complete(**kwargs):
            seen.update(kwargs)
            return Completion(dict(GOOD), "m", 1, 1)
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=complete):
            self.send(self.kari)
        everything = seen["system"] + seen["user"]
        for private in ("Kari", "kari@example.com", "99911122"):
            self.assertNotIn(private, everything)
        self.assertIn("Kjøkken", seen["user"])

    @override_settings(ANTHROPIC_API_KEY="k")
    def test_when_the_ai_fails_the_message_is_still_queued(self):
        self.use()
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=fake_complete(error=AIError("refused", "nei"))):
            self.send(self.kari)
        item = PlacementFeedback.objects.get()
        self.assertEqual((item.ai_status, item.status, item.message), ("failed", "new", "Kan jeg få Vertskap i stedet?"))

    def test_who_can_read_the_queue(self):
        self.send(self.kari)
        for who, expected in ((self.admin, 1), (self.door, 1), (self.leader, 1)):
            self.client.force_authenticate(user=who)
            self.assertEqual(len(self.client.get(self.url).data["items"]), expected, who.first_name)
        for who in (self.kari, self.ola, self.stranger):
            self.client.force_authenticate(user=who)
            self.assertEqual(self.client.get(self.url).status_code, 403, who.first_name)

    def test_a_leader_only_sees_feedback_about_their_own_oppgave(self):
        PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=self.ola, oppgave_slot=self.hosting)
        self.send(self.kari)
        self.send(self.ola)
        self.client.force_authenticate(user=self.leader)  # leads Kjøkken only
        items = self.client.get(self.url).data["items"]
        self.assertEqual([i["oppgave"] for i in items], ["Kjøkken"])
        other = PlacementFeedback.objects.get(user=self.ola)
        self.assertEqual(self.client.post(f"{self.url}{other.pk}/handle/", {"status": "handled"}, format="json").status_code, 404)

    def test_urgent_first_and_handled_ones_leave_the_open_list(self):
        PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=self.ola, oppgave_slot=self.hosting)
        self.send(self.kari)
        self.send(self.ola)
        PlacementFeedback.objects.filter(user=self.ola).update(ai_urgency="haster")
        self.client.force_authenticate(user=self.admin)
        items = self.client.get(self.url).data["items"]
        self.assertEqual([i["volunteer"]["name"] for i in items], ["Ola", "Kari"])
        reply = self.client.post(f"{self.url}{items[0]['id']}/handle/", {"status": "handled", "note": "Ringt"}, format="json")
        self.assertEqual((reply.status_code, reply.data["status"], reply.data["handled_note"]), (200, "handled", "Ringt"))
        self.assertEqual(self.client.get(self.url).data["open"], 1)
        self.assertEqual(len(self.client.get(self.url + "?status=all").data["items"]), 2)
        reopened = self.client.post(f"{self.url}{items[0]['id']}/handle/", {"status": "new"}, format="json")
        self.assertIsNone(PlacementFeedback.objects.get(pk=items[0]["id"]).handled_by)
        self.assertEqual(self.client.post(f"{self.url}{items[0]['id']}/handle/", {"status": "banan"}, format="json").status_code, 400)

    def test_erasing_a_person_deletes_their_feedback(self):
        from .erasure import erase_user
        self.send(self.kari)
        erase_user(self.kari)
        self.assertEqual(PlacementFeedback.objects.count(), 0)


class AnthropicProviderTests(SimpleTestCase):
    """The Claude provider, with the SDK's client replaced: nothing leaves the machine."""

    def call(self, response=None, error=None, model="claude-opus-5-5"):
        import anthropic
        from .ai.tasks import PingAnswer

        client = mock.Mock()
        if error:
            client.messages.parse.side_effect = error
        else:
            client.messages.parse.return_value = response
        with override_settings(ANTHROPIC_API_KEY="k"), mock.patch.object(anthropic, "Anthropic", return_value=client):
            try:
                return PROVIDERS["anthropic"].complete_json(
                    system="s", user="u", schema=PingAnswer, model=model, base_url="", max_tokens=50
                ), client
            except AIError as err:
                return err, client

    def reply(self, stop_reason="end_turn", parsed=None):
        from .ai.tasks import PingAnswer
        return mock.Mock(stop_reason=stop_reason, parsed_output=parsed, model="claude-opus-5-5", usage=mock.Mock(input_tokens=7, output_tokens=3))

    def test_a_good_answer_comes_back_as_a_dict_with_usage(self):
        from .ai.tasks import PingAnswer
        done, client = self.call(self.reply(parsed=PingAnswer(ok=True, word="jul")))
        self.assertEqual((done.data, done.input_tokens, done.output_tokens), ({"ok": True, "word": "jul"}, 7, 3))
        kwargs = client.messages.parse.call_args.kwargs
        self.assertEqual((kwargs["model"], kwargs["output_format"].__name__), ("claude-opus-5-5", "PingAnswer"))
        self.assertEqual(kwargs["output_config"], {"effort": "low"})

    def test_older_models_are_not_sent_an_effort_setting(self):
        from .ai.tasks import PingAnswer
        _, client = self.call(self.reply(parsed=PingAnswer(ok=True, word="jul")), model="claude-sonnet-4-5")
        self.assertNotIn("output_config", client.messages.parse.call_args.kwargs)

    def test_a_refusal_and_an_empty_answer_are_reported(self):
        self.assertEqual(self.call(self.reply(stop_reason="refusal"))[0].code, "refused")
        self.assertEqual(self.call(self.reply(parsed=None))[0].code, "invalid_output")

    def test_sdk_errors_become_readable_messages(self):
        import anthropic, httpx2 as httpx
        request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
        auth = anthropic.AuthenticationError("no", response=httpx.Response(401, request=request), body=None)
        err = self.call(error=auth)[0]
        self.assertEqual(err.code, "provider_error")
        self.assertIn("ANTHROPIC_API_KEY", err.message)
        self.assertEqual(self.call(error=anthropic.APIConnectionError(request=request))[0].code, "provider_error")


@override_settings(ANTHROPIC_API_KEY="test-key")
class InventoryPhotoTests(AIBase):
    def setUp(self):
        super().setUp()
        self.books = InventoryCategory.objects.create(name="Bøker")
        self.cook_books = InventoryCategory.objects.create(name="Kokebøker")
        self.event.is_active = True
        self.event.save()
        self.client.force_authenticate(user=self.kari)

    def identify(self, category="kokebøker"):
        seen = {}

        def complete(**kwargs):
            seen.update(kwargs)
            return Completion({"category": category, "description": " Tre kokebøker ", "quantity": 3}, kwargs["model"], 900, 40)

        photo = SimpleUploadedFile("item.jpg", b"picture", content_type="image/jpeg")
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=complete):
            response = self.client.post("/api/inventory/identify/", {"photo": photo}, format="multipart")
        self.assertEqual(response.status_code, 200)
        return response.json(), seen

    def test_the_ai_gets_the_categories_and_picks_one_of_them(self):
        self.use()
        answer, sent = self.identify()
        self.assertEqual(
            answer,
            {"category_id": self.cook_books.id, "category_guess": "Kokebøker", "description_guess": "Tre kokebøker", "quantity_guess": 3},
        )
        image, text = sent["user"]
        self.assertEqual((image["type"], image["source"]["media_type"], image["source"]["data"]), ("image", "image/jpeg", "cGljdHVyZQ=="))
        self.assertIn("- Bøker\n- Kokebøker", text["text"])
        self.assertEqual((sent["model"], sent["timeout"], sent["retries"]), ("claude-haiku-4-5-20251001", 20.0, 0))
        self.assertTrue(AIRun.objects.get(event=self.event, task="identify_inventory_photo").ok)

    def test_a_category_that_is_not_in_the_list_is_left_open(self):
        self.use()
        answer, _ = self.identify(category="Møbler")
        self.assertEqual((answer["category_id"], answer["category_guess"]), (None, ""))

    def test_the_model_chosen_for_the_event_is_used(self):
        self.use(model="claude-haiku-5-5")
        _, sent = self.identify()
        self.assertEqual(sent["model"], "claude-haiku-5-5")

    def test_nothing_is_sent_when_ai_is_off(self):
        answer, sent = self.identify()
        self.assertEqual((answer, sent), ({}, {}))
        self.assertEqual(AIRun.objects.count(), 0)

    def test_a_failing_service_leaves_the_form_empty(self):
        self.use()
        photo = SimpleUploadedFile("item.jpg", b"picture", content_type="image/jpeg")
        with mock.patch.object(PROVIDERS["anthropic"], "complete_json", side_effect=AIError("provider_error", "Nede.")):
            response = self.client.post("/api/inventory/identify/", {"photo": photo}, format="multipart")
        self.assertEqual((response.status_code, response.json()), (200, {}))

    def test_an_openai_compatible_service_gets_the_picture_in_its_own_form(self):
        blocks = TASKS["identify_inventory_photo"].user({"data": "abc", "media_type": "image/png", "categories": {"Leker": 1}})
        self.assertEqual(
            as_openai(blocks),
            [{"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}}, {"type": "text", "text": "Kategorier:\n- Leker"}],
        )
        self.assertEqual(as_openai("bare tekst"), "bare tekst")
