"""Rooms for people: what they see on their profile, what they are told, and what erasing them leaves."""
import datetime
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from . import erasure, plan_link
from .models import Donor, HotelBooking, Membership, User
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
