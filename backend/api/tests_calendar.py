"""The programme and the hotel bookings."""
import datetime

from django.test import TestCase
from rest_framework.test import APIClient

from .models import Artist, HotelBooking, Membership, ProgrammeSlot, User
from .tests import make_event


class Base(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="eier", email="eier@example.test")
        self.leder = User.objects.create_user(username="leder", email="leder@example.test")
        event = make_event(title="Jul", created_by=self.owner)
        Membership.objects.create(event=event, user=self.leder, role=Membership.ROLE_LEDER)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.trio, self.kor = Artist.objects.create(name="Trio"), Artist.objects.create(name="Kor")


class ProgrammeTests(Base):
    def slot(self, artist, start, end, stage="Salen", date="2026-12-24"):
        return self.client.post("/api/programme/", {"artist": artist.id, "date": date, "start_time": start, "end_time": end, "stage": stage}, format="json")

    def clashes(self):
        return {(row["artist_name"], row["start_time"][:5]): len(row["clashes"]) for row in self.client.get("/api/programme/").data}

    def test_two_on_one_stage_at_once_are_warned_about_and_back_to_back_is_not(self):
        self.assertEqual(self.slot(self.trio, "18:00", "19:00").status_code, 201)
        self.assertEqual(self.slot(self.kor, "19:00", "20:00").status_code, 201)
        self.assertEqual(set(self.clashes().values()), {0})
        made = self.slot(self.kor, "18:30", "18:45", stage="salen")
        self.assertEqual(made.data["clashes"], ["Trio er på salen 18:00–19:00"])

    def test_one_act_in_two_places_is_warned_about_and_other_stages_are_fine(self):
        self.slot(self.trio, "18:00", "19:00")
        self.slot(self.kor, "18:00", "19:00", stage="Kafeen")
        self.assertEqual(set(self.clashes().values()), {0})
        self.slot(self.trio, "18:30", "19:30", stage="Kafeen")
        self.assertEqual(self.clashes()[("Trio", "18:00")], 1)

    def test_a_set_past_midnight_overlaps_the_next_day(self):
        self.slot(self.trio, "23:30", "00:30")
        self.slot(self.kor, "00:00", "01:00", date="2026-12-25")
        self.assertEqual(set(self.clashes().values()), {1})

    def test_it_needs_a_length_and_an_act(self):
        self.assertEqual(self.slot(self.trio, "18:00", "18:00").status_code, 400)
        self.assertEqual(self.client.post("/api/programme/", {"date": "2026-12-24"}, format="json").status_code, 400)


class HotelTests(Base):
    def book(self, **extra):
        return self.client.post("/api/hotel-bookings/", {"guest_name": "Ada", "check_in": "2026-12-24", "check_out": "2026-12-26", **extra}, format="json")

    def test_a_booking_can_be_made_and_followed_up(self):
        made = self.book(guest_type="artist", artist=self.trio.id, hotel="Hotellet", cancel_by="2026-12-20", payment="sponset", price="2400.00")
        self.assertEqual((made.status_code, made.data["status"], made.data["artist_name"]), (201, "forespurt", "Trio"))
        done = self.client.patch(f"/api/hotel-bookings/{made.data['id']}/", {"status": "bekreftet"}, format="json")
        self.assertEqual(done.data["status"], "bekreftet")

    def test_checkout_is_after_checkin_and_a_stay_is_not_endless(self):
        for bad in ({"check_out": "2026-12-24"}, {"check_out": "2026-12-23"}, {"check_out": "2027-06-01"}, {"rooms": 0}, {"guest_name": ""}):
            self.assertEqual(self.book(**bad).status_code, 400, bad)
        self.assertEqual(HotelBooking.objects.count(), 0)


class TogetherTests(Base):
    def test_the_acts_history_shows_its_sets_and_rooms_and_merging_moves_them(self):
        ProgrammeSlot.objects.create(artist=self.kor, date=datetime.date(2026, 12, 24), start_time=datetime.time(18), end_time=datetime.time(19))
        HotelBooking.objects.create(guest_name="Ada", artist=self.kor, check_in=datetime.date(2026, 12, 24), check_out=datetime.date(2026, 12, 25))
        self.client.post(f"/api/artists/{self.kor.id}/merge/", {"into": self.trio.id}, format="json")
        events = self.client.get(f"/api/artists/{self.trio.id}/history/").data["events"]
        self.assertEqual(sorted(e["type"] for e in events), ["hotel", "slot"])

    def test_removing_an_act_takes_its_sets_but_keeps_the_room_booking(self):
        ProgrammeSlot.objects.create(artist=self.trio, date=datetime.date(2026, 12, 24), start_time=datetime.time(18), end_time=datetime.time(19))
        HotelBooking.objects.create(guest_name="Ada", artist=self.trio, check_in=datetime.date(2026, 12, 24), check_out=datetime.date(2026, 12, 25))
        self.client.delete(f"/api/artists/{self.trio.id}/")
        self.assertEqual((ProgrammeSlot.objects.count(), HotelBooking.objects.get().artist), (0, None))

    def test_only_admin_and_eier(self):
        self.client.force_authenticate(self.leder)
        for url in ("/api/programme/", "/api/hotel-bookings/"):
            self.assertEqual(self.client.get(url).status_code, 403, url)
