import datetime

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Assignment, Event, EventCheckIn, Membership, ShiftSignup, User
from .placement import attended
from .tests import make_event, make_slot


class PlanningBase(TestCase):
    def person(self, name, **extra):
        return User.objects.create_user(
            username=f"{name}@example.com", email=f"{name}@example.com", password="pw",
            first_name=name.title(), **extra,
        )

    def setUp(self):
        self.admin = self.person("boss")
        self.door = self.person("door")
        self.leader = self.person("leader")
        self.kari = self.person("kari", phone="99911122")
        self.ola = self.person("ola")
        self.stranger = self.person("stranger")
        self.event = make_event(title="Jul", created_by=self.admin)
        Membership.objects.create(event=self.event, user=self.door, role=Membership.ROLE_CHECKIN_STAFF)
        self.later = timezone.localdate() + datetime.timedelta(days=10)
        self.today = timezone.localdate()
        self.shift = self.vakt("Vakt 8", self.later)
        self.kitchen = make_slot(self.shift, skill_name="Kjøkken", capacity=1, min_count=1)
        self.hosting = make_slot(self.shift, skill_name="Vertskap")
        self.kitchen.leaders.add(self.leader)
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.kari)
        ShiftSignup.objects.create(oppgave_slot=self.hosting, user=self.kari)
        ShiftSignup.objects.create(oppgave_slot=self.hosting, user=self.ola)
        self.client = APIClient()

    def vakt(self, title, date):
        return self.event.shifts.create(
            title=title, date=date, start_time=datetime.time(8), end_time=datetime.time(16), created_by=self.admin
        )

    def board(self, who, shift=None):
        self.client.force_authenticate(user=who)
        return self.client.get(f"/api/shifts/{(shift or self.shift).id}/board/")

    def place(self, who, people, slot, shift=None):
        self.client.force_authenticate(user=who)
        return self.client.post(
            f"/api/shifts/{(shift or self.shift).id}/place/",
            {"user_ids": [p.id for p in people], "slot": slot.id if slot else None}, format="json",
        )

    def where(self, person):
        row = Assignment.objects.filter(user=person, shift=self.shift).first()
        return row.oppgave_slot if row else None


class BoardTests(PlanningBase):
    def test_lists_signups_with_their_wishes(self):
        data = self.board(self.admin).data
        self.assertEqual((data["total"], data["unplaced"]), (2, 2))
        kari = next(p for p in data["people"] if p["name"] == "Kari")
        self.assertEqual((kari["wishes"], kari["slot"], kari["checked_in"]), (["Kjøkken", "Vertskap"], None, False))
        kitchen = next(s for s in data["slots"] if s["name"] == "Kjøkken")
        self.assertEqual((kitchen["min"], kitchen["max"], kitchen["placed"]), (1, 1, 0))
        self.assertNotIn("99911122", str(data))
        self.assertNotIn("kari@example.com", str(data))

    def test_earlier_years_count_as_experience(self):
        old = make_event(title="Jul 2024", created_by=self.admin, is_active=False)
        shift = old.shifts.create(
            title="Gammel", date=self.later - datetime.timedelta(days=730),
            start_time=datetime.time(8), end_time=datetime.time(9), created_by=self.admin,
        )
        slot = make_slot(shift, skill_name="Oppvask")
        Assignment.objects.create(oppgave_slot=slot, user=self.kari, confirmed_by=self.admin)
        EventCheckIn.objects.create(user=self.kari, shift=shift)
        kari = next(p for p in self.board(self.admin).data["people"] if p["name"] == "Kari")
        self.assertEqual((kari["years"], kari["last"]), (1, "Oppvask"))

    def test_volunteers_cannot_open_or_change_it(self):
        self.assertEqual(self.board(self.stranger).status_code, 403)
        self.assertEqual(self.place(self.kari, [self.kari], self.hosting).status_code, 403)


class PlaceTests(PlanningBase):
    def test_staff_place_move_and_release_before_anyone_arrives(self):
        for who in (self.admin, self.door):
            self.assertEqual(self.place(who, [self.kari, self.ola], self.hosting).status_code, 200)
            self.assertEqual(self.where(self.ola), self.hosting)
            self.assertEqual(self.place(who, [self.kari], self.kitchen).status_code, 200)
            self.assertEqual(self.where(self.kari), self.kitchen)
            self.assertEqual(self.place(who, [self.kari, self.ola], None).status_code, 200)
            self.assertIsNone(self.where(self.ola))

    def test_the_maximum_holds_and_nobody_is_moved_when_it_is_exceeded(self):
        response = self.place(self.admin, [self.kari, self.ola], self.kitchen)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "Det er bare plass til 1 til på Kjøkken.")
        self.assertFalse(Assignment.objects.exists())

    def test_only_people_on_the_vakt_can_be_placed(self):
        self.assertEqual(self.place(self.admin, [self.stranger], self.hosting).status_code, 400)

    def test_a_leader_takes_unplaced_people_into_their_own_oppgave_only(self):
        self.assertEqual(self.place(self.leader, [self.kari], self.hosting).status_code, 403)
        self.assertEqual(self.place(self.leader, [self.kari], self.kitchen).status_code, 200)
        self.assertEqual(self.place(self.leader, [self.kari], None).status_code, 200)
        self.place(self.admin, [self.ola], self.hosting)
        self.assertEqual(self.place(self.leader, [self.ola], self.kitchen).status_code, 403)
        self.assertEqual(self.place(self.leader, [self.ola], None).status_code, 403)
        self.assertEqual(self.where(self.ola), self.hosting)

    def test_a_leader_sees_the_unplaced_and_their_own_team(self):
        self.place(self.admin, [self.ola], self.hosting)
        data = self.board(self.leader).data
        self.assertEqual([p["name"] for p in data["people"]], ["Kari"])
        self.assertEqual((data["total"], data["unplaced"], data["can_place_anyone"]), (2, 1, False))
        self.assertEqual(next(s for s in data["slots"] if s["name"] == "Vertskap")["placed"], 1)


class PlannedIsNotAttendedTests(PlanningBase):
    def setUp(self):
        super().setUp()
        self.now = self.vakt("I dag", self.today)
        self.slot_now = make_slot(self.now, skill_name="Oppvask")
        self.other_now = make_slot(self.now, skill_name="Garderobe")
        ShiftSignup.objects.create(oppgave_slot=self.other_now, user=self.kari)
        self.place(self.admin, [self.kari], self.slot_now, shift=self.now)

    def check_in(self):
        self.client.force_authenticate(user=self.admin)
        return self.client.post(
            f"/api/events/{self.event.id}/checkin/", {"user_id": self.kari.id, "shift_id": self.now.id}, format="json"
        )

    def test_check_in_says_where_to_go(self):
        first, second = self.check_in(), self.check_in()
        self.assertEqual((first.status_code, second.status_code), (201, 200))
        self.assertEqual(first.data["message"], "Sjekket inn til I dag. Skal til Oppvask.")
        self.assertEqual(second.data["oppgave"], "Oppvask")

    def test_a_plan_is_not_participation_until_they_arrive(self):
        self.assertEqual(attended(Assignment.objects.filter(user=self.kari)).count(), 0)
        self.check_in()
        self.assertEqual(attended(Assignment.objects.filter(user=self.kari)).count(), 1)

    def test_the_volunteer_sees_their_placement_on_arrival(self):
        def mine():
            self.client.force_authenticate(user=self.kari)
            return self.client.get(f"/api/events/{self.event.id}/my-schedule/").data["assignments"]

        self.assertEqual(mine(), [])
        self.check_in()
        self.assertEqual([a["skill_name"] for a in mine()], ["Oppvask"])

    def test_withdrawing_takes_the_plan_with_it(self):
        Event.objects.update(cancel_needs_approval=False)  # leaving on their own
        self.client.force_authenticate(user=self.kari)
        response = self.client.post(f"/api/oppgave-slots/{self.other_now.id}/withdraw/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Assignment.objects.filter(user=self.kari, shift=self.now).exists())


class OverviewTests(PlanningBase):
    def overview(self, who):
        self.client.force_authenticate(user=who)
        return self.client.get(f"/api/events/{self.event.id}/planning/")

    def row(self):
        return next(r for r in self.overview(self.admin).data if r["shift"] == self.shift.id)

    def test_counts_fall_as_people_are_placed(self):
        self.assertEqual(self.row(), {"shift": self.shift.id, "profile": "medium", "people": 2, "unplaced": 2, "short": 1, "short_critical": 0, "level": "short", "unpublished": 0})
        self.place(self.admin, [self.ola], self.hosting)
        self.assertEqual((self.row()["unplaced"], self.row()["short"]), (1, 1))
        self.place(self.admin, [self.kari], self.kitchen)
        self.assertEqual((self.row()["unplaced"], self.row()["short"]), (0, 0))

    def test_leaders_and_door_staff_may_see_it_volunteers_may_not(self):
        self.assertEqual(self.overview(self.leader).status_code, 200)
        self.assertEqual(self.overview(self.door).status_code, 200)
        self.assertEqual(self.overview(self.stranger).status_code, 403)


class SuggestTests(PlanningBase):
    def suggestion(self, who=None):
        self.client.force_authenticate(user=who or self.admin)
        return self.client.get(f"/api/shifts/{self.shift.id}/suggest/")

    def apply(self, placements, who=None):
        self.client.force_authenticate(user=who or self.admin)
        return self.client.post(
            f"/api/shifts/{self.shift.id}/apply-suggestion/",
            {"placements": [{"user_id": u.id, "slot": s.id} for u, s in placements]}, format="json",
        )

    def mapping(self, data):
        return {p["name"]: p["slot_name"] for p in data["placements"]}

    def flexible(self, user):
        slot = make_slot(self.shift, skill_name="Hva som helst")
        slot.skill.is_flexible = True
        slot.skill.save()
        ShiftSignup.objects.create(oppgave_slot=slot, user=user)

    def test_fills_the_minimum_then_follows_wishes(self):
        data = self.suggestion().data
        # The kitchen needs one: Kari, who signed up for it. Ola wanted hosting.
        self.assertEqual(self.mapping(data), {"Kari": "Kjøkken", "Ola": "Vertskap"})
        self.assertEqual((data["left"], data["short"]), ([], []))
        self.assertEqual(Assignment.objects.count(), 0)

    def test_critical_oppgaver_take_people_who_did_not_ask(self):
        security = make_slot(self.shift, skill_name="Sikkerhet", min_count=1)
        security.skill.priority = "critical"
        security.skill.save()
        data = self.suggestion().data
        # Nobody asked for security. Someone is placed there anyway, and it is
        # the person Vertskap could spare, not the one the kitchen needs.
        by_why = {p["slot_name"]: p["why"] for p in data["placements"]}
        self.assertEqual(by_why["Sikkerhet"], "ikke ønsket")
        self.assertEqual(data["short"], [])

    def test_a_critical_oppgave_prefers_those_who_do_not_mind(self):
        security = make_slot(self.shift, skill_name="Sikkerhet", min_count=1)
        security.skill.priority = "critical"
        security.skill.save()
        anyone = self.person("anyone")
        self.flexible(anyone)
        data = self.suggestion().data
        self.assertEqual(self.mapping(data)["Anyone"], "Sikkerhet")
        self.assertEqual(next(p for p in data["placements"] if p["name"] == "Anyone")["why"], "hva som helst")

    def test_an_ordinary_oppgave_is_not_filled_with_unwilling_people(self):
        nurse = make_slot(self.shift, skill_name="Helse", min_count=2)
        data = self.suggestion().data
        self.assertNotIn("Helse", self.mapping(data).values())
        self.assertEqual(data["short"], [{"slot": nurse.pk, "name": "Helse", "missing": 2}])

    def test_experience_decides_between_equals(self):
        old = make_event(title="Jul 2024", created_by=self.admin, is_active=False)
        shift = old.shifts.create(
            title="Gammel", date=self.later - datetime.timedelta(days=730),
            start_time=datetime.time(8), end_time=datetime.time(9), created_by=self.admin,
        )
        Assignment.objects.create(oppgave_slot=make_slot(shift, skill_name="Kjøkken"), user=self.ola, confirmed_by=self.admin)
        ShiftSignup.objects.filter(user=self.ola).delete()
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.ola)
        # Kari and Ola both have the kitchen as first choice, with room for one: Ola has done it.
        self.assertEqual(self.mapping(self.suggestion().data)["Ola"], "Kjøkken")

    def test_a_first_choice_counts_for_more_than_having_done_it_before(self):
        old = make_event(title="Jul 2024", created_by=self.admin, is_active=False)
        shift = old.shifts.create(
            title="Gammel", date=self.later - datetime.timedelta(days=730),
            start_time=datetime.time(8), end_time=datetime.time(9), created_by=self.admin,
        )
        Assignment.objects.create(oppgave_slot=make_slot(shift, skill_name="Kjøkken"), user=self.ola, confirmed_by=self.admin)
        ShiftSignup.objects.create(oppgave_slot=self.kitchen, user=self.ola)  # Ola's second choice, Kari's first
        self.assertEqual(self.mapping(self.suggestion().data)["Kari"], "Kjøkken")

    def test_full_oppgaver_leave_people_unplaced(self):
        self.hosting.capacity = 1
        self.hosting.save()
        ShiftSignup.objects.create(oppgave_slot=self.hosting, user=self.stranger)
        data = self.suggestion().data
        self.assertEqual(sum(1 for p in data["placements"] if p["slot_name"] == "Vertskap"), 1)
        self.assertEqual(len(data["left"]), 1)

    def test_people_already_placed_are_left_alone(self):
        self.place(self.admin, [self.ola], self.kitchen)
        data = self.suggestion().data
        self.assertEqual(self.mapping(data), {"Kari": "Vertskap"})

    def test_only_staff_may_ask_or_accept(self):
        for who in (self.leader, self.stranger, self.kari):
            self.assertEqual(self.suggestion(who).status_code, 403)
            self.assertEqual(self.apply([(self.kari, self.hosting)], who).status_code, 403)
        self.assertEqual(self.suggestion(self.door).status_code, 200)

    def test_accepting_places_everyone_at_once(self):
        self.assertEqual(self.apply([(self.kari, self.kitchen), (self.ola, self.hosting)], self.door).status_code, 200)
        self.assertEqual((self.where(self.kari), self.where(self.ola)), (self.kitchen, self.hosting))

    def test_a_changed_board_refuses_the_whole_suggestion(self):
        self.place(self.admin, [self.ola], self.hosting)
        response = self.apply([(self.kari, self.kitchen), (self.ola, self.kitchen)])
        self.assertEqual(response.status_code, 409)
        self.assertIsNone(self.where(self.kari))
        full = self.apply([(self.kari, self.kitchen), (self.stranger, self.kitchen)])
        self.assertEqual(full.status_code, 409)
        self.assertEqual(Assignment.objects.count(), 1)


class TagColourTests(PlanningBase):
    def test_the_board_carries_each_oppgaves_name_tag_colour(self):
        self.hosting.skill.color = "hvit"
        self.hosting.skill.save()
        slots = {s["name"]: s["color"] for s in self.board(self.admin).data["slots"]}
        self.assertEqual(slots, {"Kjøkken": "", "Vertskap": "hvit"})

    def test_only_the_listed_colours_are_accepted(self):
        self.client.force_authenticate(user=self.admin)
        url = f"/api/skills/{self.hosting.skill_id}/"
        self.assertEqual(self.client.patch(url, {"color": "gul"}, format="json").status_code, 200)
        self.assertEqual(self.client.patch(url, {"color": "neon"}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(url, {"color": ""}, format="json").status_code, 200)
