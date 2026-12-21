"""The public donation form and the mail feed into the donor inbox."""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .ai import AIError
from .models import Donor, DonorContact, DonorMessage, Event, Membership, User

TOKEN = "a-long-random-test-token-0123456789"
FORM = {"name": "Kari Test", "email": "kari@matas.no", "organisation": "Mat AS", "phone": "90000000",
        "what": "Vi vil gi 200 kg poteter.", "consent": True, "website": ""}


class DonorOfferTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Event.objects.create(title="Jul", is_active=True)
        self.donor = Donor.objects.create(name="Mat AS")
        DonorContact.objects.create(donor=self.donor, email="kari@matas.no")

    def post(self, **extra):
        # The AI is not asked here: this is about what the form accepts.
        with mock.patch("api.donor_inbox.run_task", side_effect=AIError("disabled", "av")):
            return self.client.post("/api/public/donor-offer/", {**FORM, **extra}, format="json")

    def test_an_offer_becomes_a_message_matched_to_the_donor_and_nothing_is_sent_back(self):
        with mock.patch("api.email.urllib.request.urlopen") as out:
            reply = self.post()
        self.assertEqual(reply.status_code, 201)
        message = DonorMessage.objects.get()
        self.assertEqual((message.source, message.donor, message.from_email, message.phone), ("form", self.donor, "kari@matas.no", "90000000"))
        self.assertIn("poteter", message.body)
        out.assert_not_called()

    def test_consent_is_required(self):
        for bad in ({"consent": False}, {"consent": "nei"}):
            self.assertEqual(self.post(**bad).status_code, 400)
        self.assertEqual(DonorMessage.objects.count(), 0)

    def test_what_name_and_a_real_email_are_required(self):
        for bad in ({"what": "   "}, {"name": ""}, {"email": "ikke-en-adresse"}):
            self.assertEqual(self.post(**bad).status_code, 400)

    def test_the_trap_field_looks_like_success_but_saves_nothing(self):
        self.assertEqual(self.post(website="http://spam.example").status_code, 201)
        self.assertEqual(DonorMessage.objects.count(), 0)

    def test_one_email_address_can_send_only_a_few_a_day(self):
        codes = [self.post().status_code for _ in range(4)]
        self.assertEqual(codes, [201, 201, 201, 429])

    def test_one_network_address_is_limited_too(self):
        codes = [self.post(email=f"n{i}@example.test").status_code for i in range(11)]
        self.assertEqual(codes[-2:], [201, 429])


@override_settings(DONOR_INBOX_INGEST_TOKEN=TOKEN, DONOR_INBOX_OWN_DOMAINS=["alternativjul.no"])
class IngestTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Event.objects.create(title="Jul", is_active=True)
        self.mail = {"message_id": "AAMk-1", "from_email": "Kari@Matas.no", "from_name": "Kari", "subject": "Poteter",
                     "body": "Hei, vi vil gi poteter.", "received_at": "2026-12-20T10:00:00+01:00"}

    def send(self, token=TOKEN, **extra):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token is not None else {}
        with mock.patch("api.donor_inbox.run_task", side_effect=AIError("disabled", "av")):
            return self.client.post("/api/crm/inbox/ingest/", {**self.mail, **extra}, format="json", **headers)

    def test_a_mail_is_added_once_however_many_times_it_is_sent(self):
        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(self.send().data, {"duplicate": True})
        message = DonorMessage.objects.get()
        self.assertEqual((message.source, message.external_id, message.subject), ("feed", "AAMk-1", "Poteter"))
        self.assertEqual(message.received_at.isoformat(), "2026-12-20T09:00:00+00:00")

    def test_the_wrong_or_missing_token_is_refused_and_nothing_is_saved(self):
        self.assertEqual(self.send(token="wrong").status_code, 401)
        self.assertEqual(self.send(token=None).status_code, 401)
        self.assertEqual(DonorMessage.objects.count(), 0)

    @override_settings(DONOR_INBOX_INGEST_TOKEN="")
    def test_it_is_off_until_a_token_is_set_even_for_an_empty_token(self):
        self.assertEqual(self.send(token="").status_code, 404)

    def test_our_own_mail_and_automatic_replies_are_left_out(self):
        self.assertEqual(self.send(from_email="post@alternativjul.no").data, {"ignored": "own"})
        self.assertEqual(self.send(message_id="2", subject="Automatisk svar: Poteter").data, {"ignored": "automatic"})
        self.assertEqual(self.send(message_id="3", body="").data, {"ignored": "empty"})
        self.assertEqual(DonorMessage.objects.count(), 0)

    def test_an_html_mail_is_read_as_text(self):
        reply = self.send(body="", body_html="<div>Hei<br>Vi gir <b>200&nbsp;kg</b> poteter</div><p>Mvh Kari</p>")
        self.assertEqual(reply.status_code, 201)
        text = DonorMessage.objects.get().body
        self.assertIn("Hei\nVi gir", text)
        self.assertNotIn("<", text)

    def test_the_sender_is_matched_to_a_donor_by_address(self):
        donor = Donor.objects.create(name="Mat AS")
        DonorContact.objects.create(donor=donor, email="kari@matas.no")
        self.send()
        self.assertEqual(DonorMessage.objects.get().donor, donor)

    def test_a_form_encoded_post_works_as_power_automate_sends_it(self):
        from urllib.parse import quote

        body = "&".join(f"{k}={quote(v, safe='')}" for k, v in {
            "message_id": "<AAMk+1=@x.prod.outlook.com>", "from_email": "kari@matas.no", "subject": 'Tilbud "poteter"',
            "body_html": '<p>Hei,<br>vi gir "200 kg" & mer</p>', "received_at": "2026-12-20T10:00:00Z",
        }.items())
        with mock.patch("api.donor_inbox.run_task", side_effect=AIError("disabled", "av")):
            reply = self.client.post("/api/crm/inbox/ingest/", body, content_type="application/x-www-form-urlencoded",
                                     HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.assertEqual(reply.status_code, 201, reply.data)
        message = DonorMessage.objects.get()
        self.assertEqual((message.external_id, message.subject), ("<AAMk+1=@x.prod.outlook.com>", 'Tilbud "poteter"'))
        self.assertIn('vi gir "200 kg" & mer', message.body)

    def test_a_sender_written_with_a_display_name_is_split_into_address_and_name(self):
        donor = Donor.objects.create(name="Mat AS")
        DonorContact.objects.create(donor=donor, email="kari@matas.no")
        self.send(from_email="Kari Test <Kari@Matas.no>", from_name="")
        message = DonorMessage.objects.get()
        self.assertEqual((message.from_email, message.from_name, message.donor), ("Kari@Matas.no", "Kari Test", donor))

    def test_our_own_address_is_found_even_with_a_display_name(self):
        self.assertEqual(self.send(from_email="Post <post@alternativjul.no>").data, {"ignored": "own"})



@override_settings(DONOR_INBOX_INGEST_TOKEN=TOKEN, DONOR_INBOX_OWN_DOMAINS=["alternativjul.no"])
class SentMailTests(TestCase):
    """Mail we sent to a donor is kept as history on that donor, and nothing else is."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Event.objects.create(title="Jul", is_active=True)
        self.donor = Donor.objects.create(name="Mat AS")
        DonorContact.objects.create(donor=self.donor, email="kari@matas.no")
        self.mail = {"message_id": "SENT-1", "direction": "out", "from_email": "post@alternativjul.no",
                     "to_email": "Kari Test <Kari@Matas.no>; intern@alternativjul.no", "subject": "Re: Poteter",
                     "body": "Hei Kari, takk! Passer torsdag kl. 10?", "received_at": "2026-12-20T11:00:00+01:00"}

    def send(self, **extra):
        with mock.patch("api.donor_inbox.run_task") as run:
            reply = self.client.post("/api/crm/inbox/ingest/", {**self.mail, **extra}, format="json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.run = run
        return reply

    def test_mail_to_a_known_donor_is_kept_as_sent_history_and_never_sorted(self):
        self.assertEqual(self.send().status_code, 201)
        message = DonorMessage.objects.get()
        self.assertEqual((message.direction, message.donor, message.to_email, message.status, message.ai_status),
                         ("out", self.donor, "kari@matas.no", "handled", "off"))
        self.assertEqual(message.from_email, "post@alternativjul.no")  # our own address is fine on mail we sent
        self.run.assert_not_called()  # nothing about it goes to the AI

    def test_mail_to_nobody_we_know_or_only_to_ourselves_is_not_kept(self):
        self.assertEqual(self.send(message_id="2", to_email="ukjent@annet.no").data, {"ignored": "no_donor"})
        self.assertEqual(self.send(message_id="3", to_email="kollega@alternativjul.no").data, {"ignored": "no_donor"})
        self.assertEqual(DonorMessage.objects.count(), 0)

    def test_a_sent_mail_is_added_once(self):
        self.send()
        self.assertEqual(self.send().data, {"duplicate": True})

    def test_it_shows_in_the_donors_history_as_sent_and_not_in_the_new_inbox(self):
        self.send()
        owner = User.objects.create_user(username="eier", email="eier@example.test")
        Membership.objects.create(event=Event.objects.get(), user=owner, role=Membership.ROLE_OWNER)
        self.client.force_authenticate(owner)
        events = self.client.get(f"/api/donors/{self.donor.id}/history/").data["events"]
        self.assertEqual([(e["type"], e["direction"], e["to_email"]) for e in events], [("message", "out", "kari@matas.no")])
        self.assertEqual(self.client.get("/api/donor-messages/?status=new").data, [])
        sent = DonorMessage.objects.get()
        self.assertEqual(self.client.post(f"/api/donor-messages/{sent.id}/draft/", {}, format="json").status_code, 400)
        self.assertEqual(self.client.post(f"/api/donor-messages/{sent.id}/sort/", format="json").status_code, 400)

    def test_incoming_mail_is_unchanged_by_all_this(self):
        with mock.patch("api.donor_inbox.run_task", side_effect=AIError("disabled", "av")):
            reply = self.client.post("/api/crm/inbox/ingest/", {"message_id": "IN-1", "from_email": "kari@matas.no", "subject": "Hei", "body": "Hei"},
                                     format="json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        message = DonorMessage.objects.get()
        self.assertEqual((reply.status_code, message.direction, message.status, message.donor), (201, "in", "new", self.donor))
