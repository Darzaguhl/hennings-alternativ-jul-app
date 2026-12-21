"""The donor inbox: cleaning, matching, sorting, drafting, and who may use it."""
import datetime
from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from . import donor_inbox
from .ai import AIError
from .ai.service import TaskResult
from .models import Donor, DonorContact, DonorMessage, Event, FoodItem, Membership, PlanLine, User

SORTED = {
    "category": "tilbud", "urgency": "haster", "summary": "Tilbyr 200 kg poteter, kan hentes fredag.",
    "items": [{"what": "Poteter", "quantity": 200.0, "unit": "kg", "estimated_value_nok": None},
              {"what": "  ", "quantity": 1.0, "unit": None, "estimated_value_nok": None}],
    "pickup": {"date": "2026-12-25", "time_window": "09-11", "address": "Storgata 1", "needs_cold": False, "expiry_date": "not a date"},
    "next_action": "Bekreft hentetid", "next_action_date": "2026-12-23",
}


def person(name, **extra):
    return User.objects.create_user(username=name, email=f"{name}@example.test", **extra)


class CleaningTests(TestCase):
    def test_a_pasted_mail_loses_its_header_signature_and_quotes(self):
        text = ("Fra: Ola Nordmann\nSendt: 20. desember 2026\nTil: post@alternativjul.no\nEmne: Gave\n\n"
                "Hei!\nVi vil gi 200 kg poteter.\n\n> Tidligere melding fra dere\n\n-- \nOla, Mat AS 90000000\n\n"
                "Fra: post@alternativjul.no\nSendt: i går\nSiste mail")
        self.assertEqual(donor_inbox.clean_body(text), "Hei!\nVi vil gi 200 kg poteter.")

    def test_it_cuts_where_the_mail_it_answers_begins(self):
        text = "Ja, fredag passer.\n\nDen 19. des. 2026 kl. 10:00 skrev Hennings Alternativ Jul:\nKan dere hente?"
        self.assertEqual(donor_inbox.clean_body(text), "Ja, fredag passer.")


class SortedAnswerTests(TestCase):
    def test_what_the_ai_got_wrong_is_dropped_or_trimmed(self):
        from .ai.tasks import TASKS

        data = TASKS["sort_donor_message"].clean({**SORTED, "next_action_date": "i morgen"}, {})
        self.assertEqual([i["what"] for i in data["items"]], ["Poteter"])  # the empty one is dropped
        self.assertIsNone(data["pickup"]["expiry_date"])  # not a date
        self.assertEqual((data["pickup"]["date"], data["next_action_date"]), ("2026-12-25", None))

    def test_absurd_numbers_become_unknown(self):
        from .ai.tasks import TASKS

        item = {"what": "Kaffe", "quantity": -5.0, "unit": "kg", "estimated_value_nok": 1e12}
        data = TASKS["sort_donor_message"].clean({**SORTED, "items": [item]}, {})
        self.assertEqual((data["items"][0]["quantity"], data["items"][0]["estimated_value_nok"]), (None, None))


class MatchingTests(TestCase):
    def setUp(self):
        self.mat = Donor.objects.create(name="Mat AS")
        DonorContact.objects.create(donor=self.mat, name="Ola", email="ola@matas.no")
        self.other = Donor.objects.create(name="Annen AS")

    def test_a_known_address_then_the_companys_domain_then_the_name(self):
        self.assertEqual(donor_inbox.match_donor("OLA@matas.no"), self.mat)
        self.assertEqual(donor_inbox.match_donor("kari@matas.no"), self.mat)
        self.assertIsNone(donor_inbox.match_donor("kari@gmail.com"))
        self.assertEqual(donor_inbox.match_donor("x@ukjent.no", "annen as"), self.other)

    def test_a_free_mail_domain_never_matches_a_company(self):
        DonorContact.objects.create(donor=self.other, email="privat@gmail.com")
        self.assertIsNone(donor_inbox.match_donor("noen.andre@gmail.com"))

    def test_two_donors_on_one_domain_is_not_a_match(self):
        DonorContact.objects.create(donor=self.other, email="b@matas.no")
        self.assertIsNone(donor_inbox.match_donor("ny@matas.no"))


class InboxApiTests(TestCase):
    def setUp(self):
        self.owner = person("eier")
        self.leder = person("leder")
        self.event = Event.objects.create(title="Jul", is_active=True, ai_provider="anthropic")
        Membership.objects.create(event=self.event, user=self.owner, role=Membership.ROLE_OWNER)
        Membership.objects.create(event=self.event, user=self.leder, role=Membership.ROLE_LEDER)
        self.mat = Donor.objects.create(name="Mat AS")
        DonorContact.objects.create(donor=self.mat, email="ola@matas.no")
        item = FoodItem.objects.create(name="Poteter")
        PlanLine.objects.create(year=datetime.date.today().year, item=item, donor=self.mat, status=PlanLine.STATUS_DELIVERED, unit="kg", quantity_received=150)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def paste(self, **extra):
        body = {"from_email": "ola@matas.no", "subject": "Gave", "body": "Hei! Vi vil gi 200 kg poteter. Fredag?", **extra}
        with mock.patch("api.donor_inbox.threading.Thread") as thread, mock.patch("api.donor_inbox.run_task") as run:
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            run.return_value = TaskResult(dict(SORTED), "test-model")
            with self.captureOnCommitCallbacks(execute=True):
                reply = self.client.post("/api/donor-messages/", body, format="json")
        return reply, run

    def test_a_pasted_message_is_matched_sorted_and_cleaned_of_what_the_ai_got_wrong(self):
        reply, run = self.paste()
        self.assertEqual(reply.status_code, 201, reply.data)
        message = DonorMessage.objects.get(pk=reply.data["id"])
        self.assertEqual((message.donor, message.ai_status, message.ai_category), (self.mat, "done", "tilbud"))
        self.assertEqual(message.ai_summary, SORTED["summary"])
        sent = run.call_args[0][2]
        self.assertEqual(sent["donor"], "Mat AS")
        self.assertIn("Poteter 150 kg", sent["history"])
        self.assertNotIn("ola@matas.no", str(sent))  # the address is never sent

    def test_an_ai_that_is_off_leaves_the_message_unsorted_but_kept(self):
        with mock.patch("api.donor_inbox.threading.Thread") as thread, mock.patch("api.donor_inbox.run_task", side_effect=AIError("disabled", "av")):
            thread.side_effect = lambda target, args, daemon: mock.Mock(start=lambda: target(*args))
            with self.captureOnCommitCallbacks(execute=True):
                reply = self.client.post("/api/donor-messages/", {"body": "Hei", "from_email": "x@y.no"}, format="json")
        self.assertEqual((reply.status_code, DonorMessage.objects.get().ai_status), (201, "off"))

    def test_a_reply_is_drafted_on_request_from_what_the_person_asks(self):
        message = self.paste()[0].data["id"]
        with mock.patch("api.donor_inbox.run_task") as run:
            run.return_value = TaskResult({"subject": "Re: Gave", "body": "Hei, takk! Hva passer for henting?"}, "m")
            reply = self.client.post(f"/api/donor-messages/{message}/draft/", {"instruction": "Takk, spør om tid"}, format="json")
        self.assertEqual((reply.status_code, reply.data["draft_subject"]), (200, "Re: Gave"))
        sent = run.call_args[0][2]
        self.assertEqual(sent["instruction"], "Takk, spør om tid")
        self.assertNotIn("ola@matas.no", str(sent))
        with mock.patch("api.donor_inbox.run_task", side_effect=AIError("not_configured", "Nøkkelen mangler")):
            self.assertEqual(self.client.post(f"/api/donor-messages/{message}/draft/", {}, format="json").status_code, 503)

    def test_marking_it_handled_records_who_and_when_and_nothing_is_sent(self):
        message = self.paste()[0].data["id"]
        with mock.patch("api.email.urllib.request.urlopen") as out:
            reply = self.client.patch(f"/api/donor-messages/{message}/", {"status": "handled"}, format="json")
        self.assertEqual(reply.status_code, 200)
        done = DonorMessage.objects.get(pk=message)
        self.assertEqual((done.handled_by, bool(done.handled_at)), (self.owner, True))
        out.assert_not_called()

    def test_only_admins_and_eiere_may_use_it(self):
        self.client.force_authenticate(self.leder)
        self.assertEqual(self.client.get("/api/donor-messages/").status_code, 403)
        self.assertEqual(self.client.post("/api/donor-messages/", {"body": "x"}, format="json").status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get("/api/donor-messages/").status_code, (401, 403))
