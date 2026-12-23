"""Rooms for people: what they see on their profile, what they are told, and what erasing them leaves."""
import datetime
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from . import erasure, plan_link
from .models import Artist, ArtistContact, Donor, HotelBooking, HotelRequest, Membership, Shift, ShiftSignup, User
from .tests import make_slot
from .tests import make_event


class Base(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="eier", email="eier@example.test")
        self.leder = User.objects.create_user(username="leder", email="leder@example.test")
        self.kari = User.objects.create_user(username="kari", email="kari@example.test", first_name="Kari", last_name="Test")
        self.ola = User.objects.create_user(username="ola", email="ola@example.test", first_name="Ola")
        self.event = make_event(title="Jul", created_by=self.owner)
        Membership.objects.create(event=self.event, user=self.leder, role=Membership.ROLE_LEDER)
        self.hotel = Donor.objects.create(name="Testhotell", kind="hotel")
        self.soon = timezone.localdate() + datetime.timedelta(days=3)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def body(self, **extra):
        return {"guest": self.kari.id, "hotel": self.hotel.id, "check_in": str(self.soon), "check_out": str(self.soon + datetime.timedelta(days=2)),
                "status": "bekreftet", "price": "900", "notes": "Hemmelig merknad", **extra}

    def change(self, method, url, data=None):
        with mock.patch("api.hotel.notices._tell") as tell:
            reply = getattr(self.client, method)(url, data, format="json")
        return reply, [(call.args[1], call.args[2][0]) for call in tell.call_args_list]

    def as_person(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client


class AssigningTests(Base):
    def test_the_name_comes_from_the_person_and_a_room_needs_a_person_or_a_name(self):
        reply, _ = self.change("post", "/api/hotel-bookings/", self.body(guest_name="Noe annet"))
        self.assertEqual((reply.status_code, reply.data["guest_name"]), (201, "Kari Test"))
        for bad in ({"guest": None}, {"guest_type": "artist"}):
            reply, _ = self.change("post", "/api/hotel-bookings/", self.body(**bad))
            self.assertEqual(reply.status_code, 400, bad)
        reply, told = self.change("post", "/api/hotel-bookings/", self.body(guest=None, guest_name="Gjest"))
        self.assertEqual((reply.status_code, told), (201, []))

    def test_exactly_what_the_dashboard_sends_is_accepted(self):
        sent = self.body(guest_name="", guest_type="volunteer", artist=None, hotel=None, rooms=1, status="bekreftet", cancel_by=None,
                         payment="ukjent", price=None, sponsor=None, notes="")
        reply, _ = self.change("post", "/api/hotel-bookings/", sent)
        self.assertEqual((reply.status_code, reply.data["guest_name"]), (201, "Kari Test"))
        reply, _ = self.change("post", "/api/hotel-bookings/", {**sent, "guest": None})
        self.assertEqual(reply.status_code, 400)
        self.assertIn("Skriv hvem", str(reply.data))

    def test_they_are_told_when_a_room_is_confirmed_changed_and_taken_away(self):
        reply, told = self.change("post", "/api/hotel-bookings/", self.body(status="forespurt"))
        url = f"/api/hotel-bookings/{reply.data['id']}/"
        self.assertEqual(told, [])  # a request still open is not news
        _, told = self.change("patch", url, {"status": "bekreftet"})
        self.assertEqual([(people, line.split(":")[0]) for people, line in told], [([self.kari], "Du har fått hotellrom")])
        _, told = self.change("patch", url, {"notes": "bare et notat", "price": "1000"})
        self.assertEqual(told, [])
        _, told = self.change("patch", url, {"rooms": 2})
        self.assertIn("er endret: Testhotell", told[0][1])
        self.assertIn("2 rom", told[0][1])
        _, told = self.change("patch", url, {"status": "avbestilt"})
        self.assertIn("ikke lenger bekreftet", told[0][1])
        _, told = self.change("delete", url)
        self.assertEqual(told, [])  # already told it was off

    def test_moving_the_room_to_someone_else_tells_both(self):
        reply, _ = self.change("post", "/api/hotel-bookings/", self.body())
        _, told = self.change("patch", f"/api/hotel-bookings/{reply.data['id']}/", {"guest": self.ola.id})
        self.assertEqual([(people[0], line.split(":")[0]) for people, line in told],
                         [(self.kari, "Hotellrommet ditt er ikke lenger bekreftet"), (self.ola, "Du har fått hotellrom")])

    def test_a_stay_that_is_over_is_not_announced(self):
        old = self.soon - datetime.timedelta(days=30)
        _, told = self.change("post", "/api/hotel-bookings/", self.body(check_in=str(old), check_out=str(old + datetime.timedelta(days=1))))
        self.assertEqual(told, [])


class OwnViewTests(Base):
    def setUp(self):
        super().setUp()
        self.change("post", "/api/hotel-bookings/", self.body())

    def test_the_person_sees_their_room_without_price_or_notes(self):
        rows = self.as_person(self.kari).get("/api/my-hotel/").data
        self.assertEqual([(r["hotel"], r["confirmed"], r["rooms"]) for r in rows], [("Testhotell", True, 1)])
        self.assertEqual(set(rows[0]), {"id", "hotel", "check_in", "check_out", "rooms", "confirmed"})
        self.assertEqual(self.as_person(self.ola).get("/api/my-hotel/").data, [])
        self.assertIn(APIClient().get("/api/my-hotel/").status_code, (401, 403))

    def test_it_is_on_min_plan_and_on_the_profile_for_them_and_admins_only(self):
        token = plan_link.issue(self.event, self.kari).split("#")[-1].split("=")[-1]
        plan = APIClient().get("/api/plan/", HTTP_AUTHORIZATION=f"PlanLink {token}")
        self.assertEqual([r["hotel"] for r in plan.data["hotel"]], ["Testhotell"])
        url = f"/api/users/{self.kari.id}/profile/"
        self.assertEqual(len(self.client.get(url).data["hotel"]), 1)
        self.assertEqual(len(self.as_person(self.kari).get(url).data["hotel"]), 1)
        self.assertEqual(self.as_person(self.leder).get(url).data.get("hotel", []), [])

    def test_a_cancelled_room_is_not_shown(self):
        HotelBooking.objects.update(status="avbestilt")
        self.assertEqual(self.as_person(self.kari).get("/api/my-hotel/").data, [])

    def test_erasing_the_person_keeps_the_room_without_their_name(self):
        erasure.erase_user(self.kari)
        booking = HotelBooking.objects.get()
        self.assertEqual((booking.guest, booking.guest_name, booking.notes), (None, "Slettet bruker", ""))


class ArtistMailTests(Base):
    def setUp(self):
        super().setUp()
        self.trio = Artist.objects.create(name="Trio")
        ArtistContact.objects.create(artist=self.trio, name="Bass", email="bass@example.test")
        ArtistContact.objects.create(artist=self.trio, name="Ada", email="ada@example.test", is_primary=True)

    def book(self, **extra):
        return self.body(guest=None, guest_name="Trio", guest_type="artist", artist=self.trio.id, **extra)

    def send(self, method, url, data=None, went=True):
        with mock.patch("api.hotel.send_hotel_email", return_value=went) as mail, mock.patch("api.hotel.close_old_connections"), \
                mock.patch("api.hotel.threading.Thread") as thread:
            thread.side_effect = lambda target, daemon: mock.Mock(start=target)
            with self.captureOnCommitCallbacks(execute=True):
                reply = getattr(self.client, method)(url, data, format="json")
        return reply, [(c.args[0], c.args[3]) for c in mail.call_args_list]

    def test_the_acts_main_contact_is_mailed_when_confirmed_changed_and_withdrawn(self):
        reply, mails = self.send("post", "/api/hotel-bookings/", self.book(status="forespurt"))
        self.assertEqual((mails, reply.data["artist_email"]), ([], "ada@example.test"))
        url = f"/api/hotel-bookings/{reply.data['id']}/"
        _, mails = self.send("patch", url, {"status": "bekreftet"})
        self.assertEqual(mails[0][0], "ada@example.test")
        self.assertIn("Vi har bestilt hotellrom til Trio: Testhotell", mails[0][1])
        self.assertNotIn("900", mails[0][1])
        self.assertIsNotNone(HotelBooking.objects.get().told_at)
        _, mails = self.send("patch", url, {"rooms": 3})
        self.assertIn("er endret", mails[0][1])
        _, mails = self.send("patch", url, {"status": "avbestilt"})
        self.assertIn("ikke lenger bekreftet", mails[0][1])

    def test_a_mail_that_did_not_go_is_not_marked_as_sent_and_can_be_sent_again(self):
        reply, _ = self.send("post", "/api/hotel-bookings/", self.book(), went=False)
        self.assertIsNone(HotelBooking.objects.get().told_at)
        url = f"/api/hotel-bookings/{reply.data['id']}/send/"
        self.assertEqual(self.send("post", url, went=False)[0].status_code, 502)
        reply, mails = self.send("post", url)
        self.assertEqual((reply.status_code, bool(reply.data["told_at"]), len(mails)), (200, True, 1))

    def test_without_a_key_nothing_counts_as_sent(self):
        from .email import send_hotel_email

        with override_settings(RESEND_API_KEY=""):
            self.assertFalse(send_hotel_email("ada@example.no", "Ada", "s", "l"))


class AskingTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        today = timezone.localdate()
        self.shifts = [
            Shift.objects.create(event=self.event, title=f"Vakt {n}", date=today + datetime.timedelta(days=n), start_time=datetime.time(10),
                                 end_time=datetime.time(14), created_by=self.owner)
            for n in (3, 5)
        ]
        ShiftSignup.objects.create(oppgave_slot=make_slot(self.shifts[0]), user=self.kari)
        self.nights = [(today + datetime.timedelta(days=n)).isoformat() for n in (2, 3, 4, 5)]
        self.kari_client = self.as_person(self.kari)

    def ask(self, nights, client=None, url="/api/my-hotel-request/", **extra):
        return (client or self.kari_client).put(url, {"nights": nights, **extra}, format="json")

    def test_someone_taking_part_chooses_nights_from_the_events_own(self):
        state = self.kari_client.get("/api/my-hotel-request/").data
        self.assertEqual((state["can_ask"], state["nights"], state["request"]), (True, self.nights, None))
        reply = self.ask(self.nights[1:3], note=" Kommer fra Bergen ")
        self.assertEqual((reply.data["request"]["status"], reply.data["request"]["note"]), ("waiting", "Kommer fra Bergen"))
        asked = HotelRequest.objects.get()
        self.assertEqual((asked.check_in.isoformat(), (asked.check_out - asked.check_in).days), (self.nights[1], 2))
        self.ask(self.nights[:1])
        self.assertEqual(HotelRequest.objects.count(), 1)
        self.assertIsNone(self.kari_client.delete("/api/my-hotel-request/").data["request"])

    def test_nonsense_and_gaps_are_refused(self):
        for bad in ([], ["2000-01-01"], ["x"], [self.nights[0], self.nights[2]], None):
            self.assertEqual(self.ask(bad).status_code, 400, bad)
        self.assertEqual(HotelRequest.objects.count(), 0)

    def test_someone_not_taking_part_cannot_ask(self):
        stranger = self.as_person(self.ola)
        self.assertFalse(stranger.get("/api/my-hotel-request/").data["can_ask"])
        self.assertEqual(self.ask(self.nights[:1], client=stranger).status_code, 400)
        self.assertTrue(self.as_person(self.leder).get("/api/my-hotel-request/").data["can_ask"])

    def test_the_same_from_min_plan_with_the_persons_link(self):
        token = plan_link.issue(self.event, self.kari).split("#")[-1].split("=")[-1]
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"PlanLink {token}")
        self.assertEqual(self.ask(self.nights[:2], client=client, url="/api/plan/hotel-request/").data["request"]["status"], "waiting")
        self.assertEqual(HotelRequest.objects.get().user, self.kari)
        self.assertEqual(APIClient().get("/api/plan/hotel-request/").status_code, 401)

    def test_planners_see_who_asked_booking_answers_it_and_so_does_a_no(self):
        self.ask(self.nights[1:3])
        (row,) = self.client.get("/api/hotel-requests/").data
        self.assertEqual((row["name"], row["status"]), ("Kari Test", "waiting"))
        made, _ = self.change("post", "/api/hotel-bookings/", self.body(check_in=row["check_in"], check_out=row["check_out"], status="forespurt"))
        self.assertEqual(self.client.get("/api/hotel-requests/").data[0]["status"], "pending")  # not «you have a room» yet
        self.change("patch", f"/api/hotel-bookings/{made.data['id']}/", {"status": "bekreftet"})
        self.assertEqual(self.client.get("/api/hotel-requests/").data[0]["status"], "booked")
        HotelBooking.objects.all().delete()
        reply, told = self.change("post", f"/api/hotel-requests/{row['id']}/decline/")
        self.assertEqual(reply.data["status"], "declined")
        self.assertIn("ikke tilby hotellrom", told[0][1])
        self.assertEqual(self.as_person(self.leder).get("/api/hotel-requests/").status_code, 403)

    def test_erasing_the_person_removes_what_they_asked(self):
        self.ask(self.nights[:1])
        erasure.erase_user(self.kari)
        self.assertEqual(HotelRequest.objects.count(), 0)

