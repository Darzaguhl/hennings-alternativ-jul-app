"""Looking an act up on the web: what is sent, what is kept of the answer, and who may ask."""
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from . import artist_lookup
from .ai import AIError
from .ai.providers.anthropic_provider import BLOCKED_SITES, AnthropicProvider
from .ai.service import TaskResult
from .ai.tasks import TASKS
from .models import Artist, ArtistApplication, ArtistContact, ArtistLookup, Membership, User
from .tests import make_event

TASK = TASKS["research_artist"]


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(username="eier", email="eier@example.test")
        self.leder = User.objects.create_user(username="leder", email="leder@example.test")
        self.event = make_event(title="Jul", created_by=self.owner, ai_provider="anthropic")
        Membership.objects.create(event=self.event, user=self.leder, role=Membership.ROLE_LEDER)
        self.artist = Artist.objects.create(name="Trio Test", genre="Folk", links="https://trio.example\nhttps://www.instagram.com/trio")
        ArtistContact.objects.create(artist=self.artist, name="Ada Privat", email="ada@example.test", phone="90000000")
        ArtistApplication.objects.create(artist=self.artist, name="Trio Test", contact_name="Ada Privat", email="ada@example.test",
                                         description="Vi spiller julesanger.", links="https://youtube.example/trio javascript:alert(1)")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)


class SentAndKeptTests(Base):
    def test_no_contact_details_and_no_social_links_are_sent(self):
        context = artist_lookup.build_context(self.artist)
        sent = TASK.user(context)
        for private in ("ada@example.test", "90000000", "Ada Privat", "instagram", "javascript"):
            self.assertNotIn(private, sent)
        self.assertIn("https://trio.example", sent)
        self.assertIn("https://youtube.example/trio", sent)

    def test_only_addresses_really_found_or_sent_are_kept(self):
        found, invented = "https://spotify.example/trio", "https://made-up.example/x"
        data = TASK.clean(
            {"identity": "helt sikker", "summary": "  En trio.  ", "experience": ["Jul 2025", ""], "activity": "Aktive",
             "audience_fit": "", "concerns": "", "seen_urls": [found, "ftp://x"],
             "platforms": [{"site": "Spotify", "url": found, "note": "2 utgivelser"}, {"site": "Oppdiktet", "url": invented, "note": ""}],
             "sources": [{"title": "A", "url": found}, {"title": "B", "url": invented}, {"title": "", "url": "https://trio.example"},
                         {"title": "A igjen", "url": found}, {"title": "C", "url": "ftp://x"}]},
            {"links": "https://trio.example"},
        )
        self.assertEqual([p["site"] for p in data["platforms"]], ["Spotify"])
        self.assertEqual([s["url"] for s in data["sources"]], [found, "https://trio.example"])
        self.assertEqual((data["identity"], data["summary"], data["experience"]), ("usikker", "En trio.", ["Jul 2025"]))
        self.assertNotIn("seen_urls", data)


def block(**fields):
    return SimpleNamespace(**fields)


class ProviderTests(TestCase):
    """The request made to Claude, with the SDK replaced."""

    def run_research(self, responses, model="claude-opus-5-5"):
        streams = []
        for response in responses:
            stream = mock.MagicMock()
            stream.__enter__.return_value.get_final_message.return_value = response
            streams.append(stream)
        with mock.patch("anthropic.Anthropic") as client, override_settings(ANTHROPIC_API_KEY="k"):
            client.return_value.beta.messages.stream.side_effect = streams
            done = AnthropicProvider().research(system="s", user="u", report_tool=TASK.report_tool, model=model, max_tokens=100)
        return done, client.return_value.beta.messages.stream.call_args_list

    def response(self, stop, *content):
        return block(stop_reason=stop, model="m", content=list(content), usage=block(input_tokens=10, output_tokens=5))

    def test_it_searches_without_social_sites_continues_a_pause_and_collects_the_pages(self):
        searched = block(type="web_search_tool_result", content=[block(url="https://a.example")])
        fetched = block(type="web_fetch_tool_result", content=block(type="web_fetch_result", url="https://b.example"))
        failed = block(type="web_fetch_tool_result", content=block(type="web_fetch_tool_result_error"))
        report = block(type="tool_use", name="report", input={"summary": "Funnet."})
        done, calls = self.run_research([self.response("pause_turn", searched), self.response("tool_use", fetched, failed, report)])
        self.assertEqual(done.data, {"summary": "Funnet.", "seen_urls": ["https://a.example", "https://b.example"]})
        self.assertEqual((done.input_tokens, done.output_tokens, len(calls)), (20, 10, 2))
        first = calls[0].kwargs
        search, fetch, tool = first["tools"]
        self.assertEqual((search["type"], fetch["type"], tool["name"]), ("web_search_20260318", "web_fetch_20260318", "report"))
        for web in (search, fetch):
            self.assertEqual((web["allowed_callers"], web["blocked_domains"]), (["direct"], BLOCKED_SITES))
        self.assertEqual(first["fallbacks"], "default")
        self.assertEqual(calls[1].kwargs["messages"][-1]["role"], "assistant")

    def test_a_model_without_a_fallback_is_not_given_one(self):
        report = block(type="tool_use", name="report", input={"summary": "x"})
        _, calls = self.run_research([self.response("tool_use", report)], model="claude-haiku-5-5")
        self.assertNotIn("fallbacks", calls[0].kwargs)

    def test_a_refusal_and_an_empty_answer_are_errors_and_plain_text_is_kept(self):
        with self.assertRaises(AIError):
            self.run_research([self.response("refusal")])
        with self.assertRaises(AIError):
            self.run_research([self.response("end_turn")])
        done, _ = self.run_research([self.response("end_turn", block(type="text", text="Fant ingenting."))])
        self.assertEqual(done.data["summary"], "Fant ingenting.")


class AskingTests(Base):
    def ask(self, result=None, error=None):
        with mock.patch("api.artist_lookup.threading.Thread") as thread, mock.patch("api.artist_lookup.run_task") as run, \
                mock.patch("api.artist_lookup.close_old_connections"):
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            run.side_effect = error
            run.return_value = TaskResult(result or {"summary": "Funnet."}, "claude-opus-5-5")
            with self.captureOnCommitCallbacks(execute=True):
                return self.client.post(f"/api/artists/{self.artist.id}/lookup/")

    def latest(self):
        return self.client.get("/api/artists/").data[0]["lookup"]

    def test_the_result_is_kept_on_the_artist(self):
        self.assertEqual(self.ask().status_code, 202)
        self.assertEqual((self.latest()["status"], self.latest()["result"]), ("done", {"summary": "Funnet."}))

    def test_a_failure_says_why(self):
        self.ask(error=AIError("provider_error", "Fikk ikke kontakt med Claude."))
        self.assertEqual((self.latest()["status"], self.latest()["error"]), ("failed", "Fikk ikke kontakt med Claude."))

    def test_only_one_runs_at_a_time_and_a_lost_one_is_shown_as_failed(self):
        first = artist_lookup.start(self.artist, self.owner)
        self.assertEqual(artist_lookup.start(self.artist, self.owner).id, first.id)
        ArtistLookup.objects.filter(pk=first.pk).update(created_at=first.created_at - artist_lookup.STALE * 2)
        self.assertEqual(self.latest()["status"], "failed")
        self.assertNotEqual(artist_lookup.start(self.artist, self.owner).id, first.id)

    def test_it_needs_claude(self):
        for provider, words in (("off", "slått av"), ("openai_compatible", "bare med Claude")):
            self.event.ai_provider = provider
            self.event.save()
            reply = self.client.post(f"/api/artists/{self.artist.id}/lookup/")
            self.assertEqual(reply.status_code, 503)
            self.assertIn(words, reply.data["detail"])
        self.assertEqual(ArtistLookup.objects.count(), 0)

    def test_only_admin_and_eier(self):
        self.client.force_authenticate(self.leder)
        self.assertEqual(self.client.post(f"/api/artists/{self.artist.id}/lookup/").status_code, 403)
