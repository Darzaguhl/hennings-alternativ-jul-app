import datetime
import json
from unittest import mock

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from . import plan_link
from .email import send_placement_emails
from .models import PlacementFeedback, PlanLink, PublishedPlacement
from .tests_publish import PublishBase


class PlanBase(PublishBase):
    def link(self, user=None, event=None):
        """A fresh link for the person, returned as the raw token (what the page sends back)."""
        return plan_link.issue(event or self.event, user or self.kari).split("#", 1)[1]

    def get(self, token, scheme="PlanLink"):
        headers = {"HTTP_AUTHORIZATION": f"{scheme} {token}"} if token is not None else {}
        return APIClient().get("/api/plan/", **headers)

    def send(self, token, shift=None, message="Kan jeg få Vertskap i stedet?"):
        with mock.patch("api.feedback.threading.Thread") as thread:
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            with self.captureOnCommitCallbacks(execute=True):
                return APIClient().post(
                    "/api/plan/feedback/",
                    {"shift": (shift or self.shift).id, "message": message},
                    format="json",
                    HTTP_AUTHORIZATION=f"PlanLink {token}",
                )

    def tell(self, user, slot):
        PublishedPlacement.objects.create(event=self.event, shift=slot.shift, user=user, oppgave_slot=slot)


class Issuing(PlanBase):
    @override_settings(WEBSITE_URL="https://web.example.com/")
    def test_the_address_puts_the_token_in_the_fragment_and_only_a_hash_is_kept(self):
        address = plan_link.issue(self.event, self.kari)
        base, token = address.split("#", 1)
        self.assertEqual(base, "https://web.example.com/min-plan.html")
        self.assertGreaterEqual(len(token), 40)
        row = PlanLink.objects.get()
        self.assertEqual(row.token_hash, plan_link.hash_token(token))
        self.assertNotIn(token, str(vars(row)))

    def test_valid_until_a_week_after_the_last_vakt(self):
        self.link()
        last = self.event.shifts.order_by("-date").first().date
        expected = datetime.datetime.combine(last, datetime.time.max) + datetime.timedelta(days=7)
        self.assertEqual(timezone.localtime(PlanLink.objects.get().expires_at).replace(tzinfo=None), expected)

    def test_only_the_ten_newest_are_kept(self):
        tokens = [self.link() for _ in range(12)]
        self.assertEqual(PlanLink.objects.filter(user=self.kari).count(), plan_link.KEEP)
        self.assertIsNone(plan_link.lookup(tokens[0]))
        self.assertIsNotNone(plan_link.lookup(tokens[-1]))

    def test_lookup_refuses_garbage_expired_and_unknown(self):
        token = self.link()
        for bad in (None, "", "short", "x" * 300, "y" * 43):
            self.assertIsNone(plan_link.lookup(bad), bad)
        PlanLink.objects.update(expires_at=timezone.now() - datetime.timedelta(seconds=1))
        self.assertIsNone(plan_link.lookup(token))


class ReadingThePlan(PlanBase):
    def test_shows_only_that_persons_published_placements(self):
        self.tell(self.kari, self.kitchen)
        self.tell(self.ola, self.hosting)
        token = self.link(self.kari)
        reply = self.get(token)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.data["first_name"], "Kari")
        self.assertEqual(reply.data["event"], {"title": self.event.title, "volunteer_info": ""})
        self.assertEqual([(p["skill_name"], p["shift_title"]) for p in reply.data["placements"]], [("Kjøkken", "Vakt 8")])
        self.assertEqual(reply["Cache-Control"], "no-store")

    def test_a_draft_that_is_not_published_is_not_shown_and_past_vakter_are_left_out(self):
        self.place(self.kari, self.kitchen)  # planned, not told
        token = self.link(self.kari)
        self.assertEqual(self.get(token).data["placements"], [])
        past = self.vakt("Vakt 1", self.today - datetime.timedelta(days=2))
        old = past.oppgave_slots.create(skill=self.kitchen.skill, event=self.event)
        PublishedPlacement.objects.create(event=self.event, shift=past, user=self.kari, oppgave_slot=old)
        self.assertEqual(self.get(token).data["placements"], [])

    def test_a_removed_placement_disappears_after_the_next_publish(self):
        self.publish_inline(self.admin)
        token = self.link(self.kari)
        self.assertEqual(len(self.get(token).data["placements"]), 1)
        from .models import Assignment

        Assignment.objects.filter(user=self.kari).delete()
        self.publish_inline(self.admin)
        self.assertEqual(self.get(token).data["placements"], [])

    def test_no_leader_name_email_or_phone_in_the_reply(self):
        self.tell(self.kari, self.kitchen)
        text = str(self.get(self.link(self.kari)).data)
        for private in ("Leader", "leader@example.com", "kari@example.com", "99911122", "Boss"):
            self.assertNotIn(private, text)

    def test_without_a_valid_link_nothing_is_shown(self):
        self.tell(self.kari, self.kitchen)
        token = self.link(self.kari)
        for reply in (self.get(None), self.get("nonsense" * 6), self.get(token, scheme="Bearer"), self.get(token, scheme="DoorScreen")):
            self.assertEqual(reply.status_code, 401)
            self.assertEqual(reply.data["code"], "plan_link_invalid")

    def test_the_link_is_not_a_login(self):
        token = self.link(self.kari)
        for url in ("/api/events/", f"/api/events/{self.event.id}/my-schedule/", f"/api/events/{self.event.id}/feedback/"):
            self.assertIn(APIClient().get(url, HTTP_AUTHORIZATION=f"PlanLink {token}").status_code, (401, 403), url)

    def test_it_stops_working_when_the_person_is_erased(self):
        from .erasure import erase_user

        token = self.link(self.kari)
        erase_user(self.kari)
        self.assertEqual(PlanLink.objects.count(), 0)
        self.assertEqual(self.get(token).status_code, 401)


class SendingFeedback(PlanBase):
    def test_feedback_from_the_page_lands_in_the_queue_like_one_from_the_app(self):
        self.tell(self.kari, self.kitchen)
        reply = self.send(self.link(self.kari))
        self.assertEqual(reply.status_code, 201)
        item = PlacementFeedback.objects.get()
        self.assertEqual((item.user, item.shift, item.oppgave_slot, item.status), (self.kari, self.shift, self.kitchen, "new"))

    def test_only_about_a_placement_they_were_told_and_with_a_sensible_message(self):
        self.tell(self.kari, self.kitchen)
        token = self.link(self.kari)
        other = self.vakt("Vakt 9", self.later + datetime.timedelta(days=1))
        self.assertEqual(self.send(token, shift=other).status_code, 400)
        self.assertEqual(self.send(token, message="   ").status_code, 400)
        self.assertEqual(self.send(token, message="x" * 1001).status_code, 400)
        self.tell(self.ola, self.hosting)
        # Ola's placement is on the same vakt, but Kari's link is for Kari: it cannot speak for Ola.
        self.assertEqual(PlacementFeedback.objects.count(), 0)

    def test_a_link_cannot_send_for_someone_else(self):
        self.tell(self.ola, self.hosting)  # Kari was never told anything
        self.assertEqual(self.send(self.link(self.kari)).status_code, 400)
        self.assertEqual(PlacementFeedback.objects.count(), 0)

    def test_a_bad_link_is_refused(self):
        self.tell(self.kari, self.kitchen)
        self.assertEqual(self.send("z" * 43).status_code, 401)
        self.assertEqual(PlacementFeedback.objects.count(), 0)

    def test_at_most_twenty_a_day(self):
        self.tell(self.kari, self.kitchen)
        token = self.link(self.kari)
        for _ in range(20):
            self.assertEqual(self.send(token).status_code, 201)
        self.assertEqual(self.send(token).status_code, 429)
        PlacementFeedback.objects.update(created_at=timezone.now() - datetime.timedelta(days=2))
        self.assertEqual(self.send(token).status_code, 201)


class InThePublishEmail(PlanBase):
    @override_settings(WEBSITE_URL="https://web.example.com")
    def test_everyone_with_an_address_gets_their_own_working_link(self):
        reply, sent = self.publish_inline(self.admin)
        self.assertEqual(reply.status_code, 201)
        links = {m["to"]: m["link"] for m in sent}
        self.assertEqual(set(links), {"kari@example.com", "ola@example.com"})
        self.assertEqual(len(set(links.values())), 2)
        for email, address in links.items():
            self.assertTrue(address.startswith("https://web.example.com/min-plan.html#"), address)
        token = links["kari@example.com"].split("#", 1)[1]
        self.assertEqual(self.get(token).data["first_name"], "Kari")

    def test_a_later_publish_gives_a_new_link_and_the_old_one_still_works(self):
        _, first = self.publish_inline(self.admin)
        old = next(m["link"] for m in first if m["to"] == "kari@example.com").split("#", 1)[1]
        self.place(self.kari, self.helse)
        _, second = self.publish_inline(self.admin)
        new = next(m["link"] for m in second if m["to"] == "kari@example.com").split("#", 1)[1]
        self.assertNotEqual(old, new)
        self.assertEqual(self.get(old).status_code, 200)
        self.assertEqual([p["skill_name"] for p in self.get(new).data["placements"]], ["Helse"])

    def test_the_token_is_not_in_the_publish_reply_or_the_log_of_publications(self):
        reply, sent = self.publish_inline(self.admin)
        token = sent[0]["link"].split("#", 1)[1]
        self.assertNotIn(token, str(reply.data))
        self.assertNotIn(token, str(list(self.event.placement_publications.values())))

    @override_settings(RESEND_API_KEY="test-key", RESEND_FROM_EMAIL="Jul <jul@example.com>")
    def test_the_e_mail_has_the_link_and_it_is_escaped(self):
        bodies = []

        def urlopen(request, timeout=None):
            bodies.append(json.loads(request.data))
            return mock.MagicMock(__enter__=lambda s: mock.Mock(status=200), __exit__=lambda *a: None)

        message = {"to": "a@example.com", "first_name": "A", "lines": ["x"], "kinds": {"new"}, "link": 'https://w.example.com/min-plan.html#a"><script>'}
        with mock.patch("urllib.request.urlopen", side_effect=urlopen):
            send_placement_emails([message, {**message, "to": "b@example.com", "link": None}])
        with_link, without = bodies[0][0]["html"], bodies[0][1]["html"]
        self.assertIn("Se planen din og send oss en melding", with_link)
        self.assertNotIn("<script>", with_link)
        self.assertIn("&quot;&gt;&lt;script&gt;", with_link)
        self.assertNotIn("Se planen din", without)
