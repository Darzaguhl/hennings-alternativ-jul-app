import datetime

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (
    Assignment,
    EventCheckIn,
    InventoryCategory,
    InventoryItem,
    Membership,
    ShiftSignup,
    User,
)
from .tests import make_event, make_slot


class PrivacyBase(TestCase):
    def person(self, email, **extra):
        return User.objects.create_user(username=email, email=email, password="pw", **extra)

    def setUp(self):
        self.admin = self.person("boss@example.com")
        self.door = self.person("door@example.com")
        self.leader = self.person("leader@example.com")
        self.mate = self.person(
            "mate@example.com", first_name="Mate", phone="99911122", address="Hemmelig vei 1",
            birthdate=datetime.date(1990, 1, 1), experience_notes="Kokk", about="Om meg",
        )
        self.other = self.person("other@example.com", first_name="Other", experience_notes="HEMMELIG", phone="44455566")
        self.stranger = self.person("stranger@example.com")
        self.event = make_event(title="Alternativ Jul", created_by=self.admin)
        Membership.objects.create(event=self.event, user=self.door, role=Membership.ROLE_CHECKIN_STAFF)
        self.today = timezone.localdate()
        self.shift = self.event.shifts.create(
            title="Vakt 8", date=self.today, start_time=datetime.time(8), end_time=datetime.time(12),
            created_by=self.admin,
        )
        self.kitchen = make_slot(self.shift, skill_name="Kjøkken")
        self.hosting = make_slot(self.shift, skill_name="Vertskap")
        self.kitchen.leaders.add(self.leader)
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.mate)
        ShiftSignup.objects.create(oppgave_slot=self.hosting, user=self.other)
        InventoryItem.objects.create(
            event=self.event, category=InventoryCategory.objects.create(name="Mat"), logged_by=self.mate
        )
        self.client = APIClient()

    def get(self, who, url):
        self.client.force_authenticate(user=who)
        return self.client.get(url)


class NewAccountSeesNobodyTests(PrivacyBase):
    """Anyone can make an account on the website, so this is the public."""

    def test_no_endpoint_gives_away_another_persons_details(self):
        e = self.event.id
        urls = [
            "/api/users/", f"/api/users/{self.mate.id}/", "/api/events/", f"/api/events/{e}/", "/api/shifts/",
            f"/api/shifts/{self.shift.id}/", "/api/oppgave-slots/", "/api/inventory-items/", "/api/x1-signups/",
            "/api/commendations/", "/api/ratings/", f"/api/events/{e}/pool/", f"/api/events/{e}/arrivals/",
            f"/api/events/{e}/my-schedule/",
        ]
        secrets = ["mate@example.com", "other@example.com", "leader@example.com", "boss@example.com",
                   "99911122", "44455566", "Hemmelig vei", "HEMMELIG", "1990-01-01"]
        for url in urls:
            body = self.get(self.stranger, url).content.decode()
            self.assertEqual([s for s in secrets if s in body], [], url)

    def test_leader_names_are_still_shown(self):
        self.leader.first_name = "Lise"
        self.leader.save()
        slots = self.get(self.stranger, "/api/oppgave-slots/").data
        kitchen = next(s for s in slots if s["skill_name"] == "Kjøkken")
        self.assertEqual((kitchen["leaders"][0]["first_name"], kitchen["leaders"][0]["email"]), ("Lise", ""))

    def test_my_own_details_are_intact(self):
        data = self.get(self.mate, "/api/users/me/").data
        self.assertEqual((data["address"], data["birthdate"]), ("Hemmelig vei 1", "1990-01-01"))
        shift = self.get(self.mate, f"/api/shifts/{self.shift.id}/").data
        self.assertEqual([p["email"] for p in shift["participants"]], ["mate@example.com"])


class LeaderSeesOwnTeamTests(PrivacyBase):
    def test_the_list_holds_only_the_team(self):
        rows = self.get(self.leader, "/api/users/").data
        self.assertEqual(sorted(r["email"] for r in rows), ["leader@example.com", "mate@example.com"])
        self.assertEqual(self.get(self.leader, f"/api/users/{self.other.id}/").status_code, 404)

    def test_team_members_can_be_reached_but_not_visited(self):
        data = self.get(self.leader, f"/api/users/{self.mate.id}/").data
        self.assertEqual((data["phone"], data["experience_notes"]), ("99911122", "Kokk"))
        self.assertEqual((data["address"], data["birthdate"], data["about"]), ("", None, ""))

    def test_vakt_participants_are_the_team(self):
        shift = self.get(self.leader, f"/api/shifts/{self.shift.id}/").data
        self.assertEqual([p["email"] for p in shift["participants"]], ["mate@example.com"])
        self.assertEqual(shift["signup_count"], 2)

    def test_last_years_team_is_not_kept(self):
        self.event.is_active = False
        self.event.save()
        rows = self.get(self.leader, "/api/users/").data
        self.assertEqual([r["email"] for r in rows], ["leader@example.com"])

    def test_placing_someone_adds_them_to_the_team(self):
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.other, confirmed_by=self.admin)
        self.assertEqual(self.get(self.leader, f"/api/users/{self.other.id}/").status_code, 200)

    def test_the_pool_holds_only_those_the_leader_can_place(self):
        for person in (self.mate, self.other):
            EventCheckIn.objects.create(event=self.event, user=person, date=self.today)
        pool = self.get(self.leader, f"/api/events/{self.event.id}/pool/").data
        self.assertEqual([p["user"]["email"] for p in pool], ["mate@example.com"])
        self.assertEqual(len(self.get(self.door, f"/api/events/{self.event.id}/pool/").data), 2)


class StaffTests(PrivacyBase):
    def test_admin_and_check_in_staff_still_see_everyone(self):
        for who in (self.admin, self.door):
            rows = self.get(who, "/api/users/").data
            self.assertEqual(len(rows), 6, who.email)
            mate = next(r for r in rows if r["email"] == "mate@example.com")
            self.assertEqual(mate["address"], "Hemmelig vei 1")

    def assign(self, who, person, slot):
        self.client.force_authenticate(user=who)
        return self.client.post(
            f"/api/events/{self.event.id}/assign/",
            {"user_id": person.id, "oppgave_slot_id": slot.id}, format="json",
        )

    def test_check_in_staff_can_place_people(self):
        EventCheckIn.objects.create(event=self.event, user=self.other, date=self.today)
        self.assertEqual(self.assign(self.door, self.other, self.hosting).status_code, 201)

    def test_a_volunteer_still_cannot(self):
        EventCheckIn.objects.create(event=self.event, user=self.other, date=self.today)
        self.assertEqual(self.assign(self.stranger, self.other, self.hosting).status_code, 403)
