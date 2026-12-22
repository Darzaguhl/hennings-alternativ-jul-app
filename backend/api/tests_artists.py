"""Artist applications and the mailbox a mail came to."""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from . import donor_inbox
from .ai.service import TaskResult
from .models import ArtistApplication, ArtistRating, Donor, DonorContact, DonorMessage, Membership, User
from .tests import make_event

TOKEN = "a-long-random-test-token-0123456789"
FORM = {"name": "Trio Test", "contact_name": "Ada Test", "email": "ada@example.test", "description": "Vi spiller julesanger.",
        "links": "https://example.test/trio", "preferred_days": "24. des.", "needs_hotel": True, "consent": True, "website": ""}


def person(name):
    return User.objects.create_user(username=name, email=f"{name}@example.test", first_name=name.title())


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.other, self.leder = person("eier"), person("admin"), person("leder")
        self.event = make_event(title="Jul", created_by=self.owner, ai_provider="anthropic")
        Membership.objects.create(event=self.event, user=self.other, role=Membership.ROLE_ADMIN)
        Membership.objects.create(event=self.event, user=self.leder, role=Membership.ROLE_LEDER)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def arrive(self, category=None, from_email="ada@example.test", body="Vi vil spille. Hør oss: https://example.test/a.", **extra):
        with mock.patch("api.donor_inbox.start_sorting"):
            message = donor_inbox.intake("feed", body=body, subject="Opptreden", from_email=from_email, from_name="Ada Test", **extra)
        if category:
            sorted_ = {"category": category, "urgency": "vanlig", "summary": "Vil opptre.", "items": [], "next_action": "", "next_action_date": None,
                       "pickup": {"date": None, "time_window": None, "address": None, "needs_cold": None, "expiry_date": None}}
            with mock.patch("api.donor_inbox.run_task", return_value=TaskResult(sorted_, "m")):
                donor_inbox.sort(message.id)
        message.refresh_from_db()
        return message


class FormTests(Base):
    def post(self, **extra):
        client = APIClient()
        return client.post("/api/public/artist-application/", {**FORM, **extra}, format="json")

    def test_the_form_becomes_an_application_and_sends_nothing(self):
        with mock.patch("api.email.urllib.request.urlopen") as out:
            self.assertEqual(self.post().status_code, 201)
        a = ArtistApplication.objects.get()
        self.assertEqual((a.name, a.source, a.status, a.needs_hotel), ("Trio Test", "form", "ny", True))
        out.assert_not_called()

    def test_consent_and_the_basics_are_required_and_the_trap_saves_nothing(self):
        for bad in ({"consent": False}, {"name": ""}, {"email": "nei"}, {"description": ""}, {"members": 0}):
            cache.clear()
            self.assertEqual(self.post(**bad).status_code, 400, bad)
        self.assertEqual(self.post(website="http://spam.example").status_code, 201)
        self.assertEqual(ArtistApplication.objects.count(), 0)

    def test_one_address_can_send_only_a_few_a_day(self):
        self.assertEqual([self.post().status_code for _ in range(4)], [201, 201, 201, 429])


class ListTests(Base):
    def test_each_person_has_one_rating_that_can_be_changed_or_removed_and_the_average_follows(self):
        a = ArtistApplication.objects.create(name="Trio")
        url = f"/api/artists/{a.id}/rate/"
        self.client.post(url, {"stars": 5, "comment": "Fine"}, format="json")
        self.client.post(url, {"stars": 3}, format="json")
        self.client.force_authenticate(self.other)
        data = self.client.post(url, {"stars": 4}, format="json").data
        self.assertEqual((ArtistRating.objects.count(), data["average"]), (2, 3.5))
        self.assertEqual([r["mine"] for r in data["ratings"]], [True, False])
        self.assertIsNone(self.client.post(url, {"stars": 0}, format="json").data["ratings"][0].get("x"))
        self.assertEqual(ArtistRating.objects.count(), 1)
        for bad in (6, "mange", None):
            self.assertEqual(self.client.post(url, {"stars": bad}, format="json").status_code, 400)

    def test_an_application_can_be_added_moved_along_and_filtered(self):
        made = self.client.post("/api/artists/", {"name": "Koret", "genre": "Kor"}, format="json")
        self.assertEqual((made.status_code, made.data["source"]), (201, "manual"))
        self.client.patch(f"/api/artists/{made.data['id']}/", {"status": "bekreftet"}, format="json")
        self.assertEqual([x["name"] for x in self.client.get("/api/artists/?status=bekreftet").data], ["Koret"])
        self.assertEqual(self.client.get("/api/artists/?status=ny").data, [])

    def test_deleting_an_application_takes_its_mail_with_it(self):
        message = self.arrive("artist")
        self.assertEqual(self.client.delete(f"/api/artists/{message.artist_id}/").status_code, 204)
        self.assertEqual((ArtistApplication.objects.count(), DonorMessage.objects.count()), (0, 0))

    def test_only_admin_and_eier(self):
        a = ArtistApplication.objects.create(name="Trio")
        self.client.force_authenticate(self.leder)
        self.assertEqual(self.client.get("/api/artists/").status_code, 403)
        self.assertEqual(self.client.post(f"/api/artists/{a.id}/rate/", {"stars": 5}, format="json").status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get("/api/artists/").status_code, (401, 403))


class MailTests(Base):
    def test_the_ai_recognises_an_artist_and_starts_an_application_from_the_mail(self):
        message = self.arrive("artist")
        a = ArtistApplication.objects.get()
        self.assertEqual((message.topic, message.artist, message.donor), ("artist", a, None))
        self.assertEqual((a.source, a.name, a.email, a.links), ("mail", "Ada Test", "ada@example.test", "https://example.test/a"))
        self.assertEqual(self.client.get("/api/donor-messages/?topic=donor").data, [])

    def test_a_follow_up_from_a_known_artist_lands_on_the_same_application_even_without_ai(self):
        a = ArtistApplication.objects.create(name="Trio", email="Ada@example.test")
        message = self.arrive()
        self.assertEqual((message.topic, message.artist), ("artist", a))
        self.assertEqual(self.arrive("tilbud").artist, a)  # «we can play» reads like an offer
        self.assertEqual(ArtistApplication.objects.count(), 1)

    def test_a_donor_contact_who_also_applied_stays_with_the_donors_until_the_ai_says_artist(self):
        ArtistApplication.objects.create(name="Trio", email="ada@example.test")
        donor = Donor.objects.create(name="Musikk AS")
        DonorContact.objects.create(donor=donor, email="ada@example.test")
        self.assertEqual(self.arrive().topic, "donor")
        self.assertEqual(self.arrive("artist").topic, "artist")

    def test_a_mail_can_be_moved_to_the_artists_by_hand(self):
        message = self.arrive()
        self.assertEqual(message.topic, "donor")
        reply = self.client.post(f"/api/donor-messages/{message.id}/to-artists/")
        self.assertEqual((reply.status_code, reply.data["topic"]), (200, "artist"))
        self.assertEqual(ArtistApplication.objects.get().name, "Ada Test")
        self.client.post(f"/api/donor-messages/{message.id}/to-artists/")
        self.assertEqual(ArtistApplication.objects.count(), 1)


@override_settings(DONOR_INBOX_INGEST_TOKEN=TOKEN, DONOR_INBOX_OWN_DOMAINS=["alternativjul.no"])
class MailboxTests(Base):
    def send(self, **extra):
        mail = {"message_id": "m1", "from_email": "x@annet.no", "subject": "Hei", "body": "Hei", **extra}
        with mock.patch("api.donor_inbox.start_sorting"):
            return APIClient().post("/api/crm/inbox/ingest/", mail, format="json", HTTP_AUTHORIZATION=f"Bearer {TOKEN}")

    def test_the_mailbox_is_kept_listed_and_filtered_on(self):
        self.send(mailbox="Sponsor@AlternativJul.no")
        self.send(message_id="m2", mailbox="post@alternativjul.no")
        self.send(message_id="m3")
        self.assertEqual(self.client.get("/api/donor-messages/mailboxes/").data, ["post@alternativjul.no", "sponsor@alternativjul.no"])
        found = self.client.get("/api/donor-messages/?mailbox=sponsor@alternativjul.no").data
        self.assertEqual([m["mailbox"] for m in found], ["sponsor@alternativjul.no"])

    def test_mail_we_send_to_a_known_artist_is_kept_on_their_application(self):
        a = ArtistApplication.objects.create(name="Trio", email="ada@example.test")
        reply = self.send(direction="out", from_email="post@alternativjul.no", to_email="ada@example.test", mailbox="post@alternativjul.no")
        self.assertEqual(reply.status_code, 201, reply.data)
        message = DonorMessage.objects.get()
        self.assertEqual((message.topic, message.artist, message.direction, message.status), ("artist", a, "out", "handled"))
