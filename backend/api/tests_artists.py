"""Artist applications and the mailbox a mail came to."""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from . import donor_inbox
from .ai.service import TaskResult
from .models import Artist, ArtistApplication, ArtistContact, ArtistRating, Donor, DonorContact, DonorMessage, Membership, User
from .tests import make_event

TOKEN = "a-long-random-test-token-0123456789"
FORM = {"name": "Trio Test", "contact_name": "Ada Test", "email": "ada@example.test", "description": "Vi spiller julesanger.",
        "links": "https://example.test/trio", "preferred_days": "24. des.", "needs_hotel": True, "consent": True, "website": ""}


def person(name):
    return User.objects.create_user(username=name, email=f"{name}@example.test", first_name=name.title())


def act(name="Trio", email="", **application):
    artist = Artist.objects.create(name=name)
    if email:
        ArtistContact.objects.create(artist=artist, email=email)
    ArtistApplication.objects.create(artist=artist, name=name, email=email, **application)
    return artist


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


class ProfileTests(Base):
    def test_each_person_has_one_rating_that_can_be_changed_or_removed_and_the_average_follows(self):
        a = act().applications.get()
        url = f"/api/artist-applications/{a.id}/rate/"
        self.client.post(url, {"stars": 5, "comment": "Fine"}, format="json")
        self.client.post(url, {"stars": 3}, format="json")
        self.client.force_authenticate(self.other)
        data = self.client.post(url, {"stars": 4}, format="json").data
        self.assertEqual((ArtistRating.objects.count(), data["average"]), (2, 3.5))
        self.client.post(url, {"stars": 0}, format="json")
        self.assertEqual(ArtistRating.objects.count(), 1)
        for bad in (6, "mange", None):
            self.assertEqual(self.client.post(url, {"stars": bad}, format="json").status_code, 400)

    def test_an_act_added_by_hand_gets_this_years_application_and_one_per_year(self):
        made = self.client.post("/api/artists/", {"name": "Koret", "genre": "Kor"}, format="json")
        self.assertEqual(made.status_code, 201, made.data)
        (application,) = made.data["applications"]
        self.assertEqual((application["status"], application["source"]), ("ny", "manual"))
        self.client.patch(f"/api/artist-applications/{application['id']}/", {"status": "bekreftet"}, format="json")
        again = self.client.post("/api/artist-applications/", {"artist": made.data["id"]}, format="json")
        self.assertEqual(again.status_code, 400)
        earlier = self.client.post("/api/artist-applications/", {"artist": made.data["id"], "year": 2020}, format="json")
        self.assertEqual(earlier.status_code, 201)
        listed = self.client.get("/api/artists/").data[0]["applications"]
        self.assertEqual([x["status"] for x in listed], ["bekreftet", "ny"])

    def test_history_holds_applications_mail_and_notes_newest_first(self):
        artist = act(email="ada@example.test")
        message = self.arrive()
        self.client.post("/api/artist-notes/", {"artist": artist.id, "kind": "call", "text": "Ringte", "occurred_on": "2020-01-01"}, format="json")
        events = self.client.get(f"/api/artists/{artist.id}/history/").data["events"]
        self.assertEqual({e["type"] for e in events}, {"application", "message", "note"})
        self.assertEqual(events[-1]["type"], "note")
        self.assertIn(message.body, [e.get("body") for e in events])

    def test_a_new_contact_address_pulls_in_earlier_mail_that_belongs_to_nobody(self):
        artist = act()
        early = self.arrive(from_email="manager@byraa.no")
        donors = self.arrive(from_email="ola@matas.no")
        DonorMessage.objects.filter(pk=donors.pk).update(donor=Donor.objects.create(name="Mat AS"))
        for email in ("Manager@byraa.no", "ola@matas.no"):
            reply = self.client.post("/api/artist-contacts/", {"artist": artist.id, "email": email}, format="json")
            self.assertEqual(reply.status_code, 201, reply.data)
        early.refresh_from_db()
        donors.refresh_from_db()
        self.assertEqual((early.topic, early.artist, donors.topic), ("artist", artist, "donor"))
        self.assertEqual(self.client.post("/api/artist-contacts/", {"artist": artist.id}, format="json").status_code, 400)

    def test_any_contact_and_a_domain_only_one_act_uses_file_mail_on_the_profile(self):
        artist = act(email="ada@example.test")
        ArtistContact.objects.create(artist=artist, email="booking@trio.no", role="Manager")
        self.assertEqual(self.arrive(from_email="booking@trio.no").artist, artist)
        self.assertEqual(self.arrive(from_email="annen@trio.no").artist, artist)
        act("Kvartett", "sjef@trio.no")  # two acts on the domain: it says nothing any more
        self.assertIsNone(self.arrive(from_email="tredje@trio.no").artist)

    def test_two_profiles_for_one_act_can_be_merged(self):
        keep, dupe = act(email="ada@example.test"), act("Trio 2", "band@example.test")
        dupe.links = "https://example.test/x"
        dupe.save()
        message = self.arrive(from_email="band@example.test")
        self.assertEqual(self.client.post(f"/api/artists/{dupe.id}/merge/", {"into": keep.id}, format="json").status_code, 200)
        message.refresh_from_db()
        keep.refresh_from_db()
        self.assertEqual((message.artist, keep.contacts.count(), keep.applications.count(), keep.links), (keep, 2, 2, "https://example.test/x"))
        self.assertEqual(self.client.post(f"/api/artists/{keep.id}/merge/", {"into": keep.id}, format="json").status_code, 400)

    def test_deleting_an_act_takes_its_mail_with_it(self):
        message = self.arrive("artist")
        self.assertEqual(self.client.delete(f"/api/artists/{message.artist_id}/").status_code, 204)
        self.assertEqual((Artist.objects.count(), ArtistApplication.objects.count(), DonorMessage.objects.count()), (0, 0, 0))

    def test_only_admin_and_eier(self):
        artist = act()
        a = artist.applications.get()
        self.client.force_authenticate(self.leder)
        for url in ("/api/artists/", f"/api/artists/{artist.id}/history/", "/api/artist-contacts/", "/api/artist-notes/"):
            self.assertEqual(self.client.get(url).status_code, 403, url)
        self.assertEqual(self.client.post(f"/api/artist-applications/{a.id}/rate/", {"stars": 5}, format="json").status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get("/api/artists/").status_code, (401, 403))


class MailTests(Base):
    def test_the_ai_recognises_a_new_act_and_starts_a_profile_from_the_mail(self):
        message = self.arrive("artist")
        artist = Artist.objects.get()
        self.assertEqual((message.topic, message.artist, message.donor), ("artist", artist, None))
        self.assertEqual((artist.name, artist.links, artist.contacts.get().email), ("Ada Test", "https://example.test/a", "ada@example.test"))
        self.assertEqual(artist.applications.get().source, "mail")
        self.assertEqual(self.client.get("/api/donor-messages/?topic=donor").data, [])

    def test_a_follow_up_from_a_known_act_lands_on_the_same_profile_even_without_ai(self):
        artist = act(email="Ada@example.test")
        message = self.arrive()
        self.assertEqual((message.topic, message.artist), ("artist", artist))
        self.assertEqual(self.arrive("tilbud").artist, artist)  # «we can play» reads like an offer
        self.assertEqual((Artist.objects.count(), ArtistApplication.objects.count()), (1, 1))

    def test_a_returning_act_asking_to_play_gets_this_years_application(self):
        artist = act(email="ada@example.test", year=2020)
        self.arrive("takk")
        self.assertEqual(artist.applications.count(), 1)  # nothing about playing
        self.arrive("artist")
        self.arrive("artist")
        self.assertEqual(artist.applications.count(), 2)

    def test_the_same_act_using_the_form_again_stays_one_profile(self):
        def post(**extra):
            return APIClient().post("/api/public/artist-application/", {**FORM, **extra}, format="json")

        post()
        post()
        post(name="Et annet band")
        self.assertEqual((Artist.objects.count(), ArtistApplication.objects.count()), (2, 3))

    def test_a_donor_contact_who_also_plays_stays_with_the_donors_until_the_ai_says_artist(self):
        act(email="ada@example.test")
        donor = Donor.objects.create(name="Musikk AS")
        DonorContact.objects.create(donor=donor, email="ada@example.test")
        self.assertEqual(self.arrive().topic, "donor")
        self.assertEqual(self.arrive("artist").topic, "artist")

    def test_a_mail_can_be_moved_to_the_artists_by_hand(self):
        message = self.arrive()
        self.assertEqual(message.topic, "donor")
        reply = self.client.post(f"/api/donor-messages/{message.id}/to-artists/")
        self.assertEqual((reply.status_code, reply.data["topic"]), (200, "artist"))
        self.client.post(f"/api/donor-messages/{message.id}/to-artists/")
        self.assertEqual((Artist.objects.count(), ArtistApplication.objects.count()), (1, 1))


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
        a = act(email="ada@example.test")
        reply = self.send(direction="out", from_email="post@alternativjul.no", to_email="ada@example.test", mailbox="post@alternativjul.no")
        self.assertEqual(reply.status_code, 201, reply.data)
        message = DonorMessage.objects.get()
        self.assertEqual((message.topic, message.artist, message.direction, message.status), ("artist", a, "out", "handled"))
