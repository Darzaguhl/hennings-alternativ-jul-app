"""Who counts as having taken part. Placements are made before the event, so being
placed is not the same as having been there (see placement.attended)."""

import datetime

from django.utils import timezone
from rest_framework.test import APITestCase

from .models import AbsenceExcuse, Assignment, Event, EventCheckIn, Membership, Shift, User
from .placement import attended, taken_part
from .tests import make_event, make_slot


class ParticipationBase(APITestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.admin = self.person("admin", is_staff=True)
        self.kari = self.person("Kari")
        self.ola = self.person("Ola")

    def person(self, name, **extra):
        return User.objects.create_user(
            username=f"{name.lower()}@example.test", email=f"{name.lower()}@example.test", first_name=name, **extra
        )

    def event(self, title, **extra):
        event = make_event(title=title, created_by=self.admin, **{"is_active": False, **extra})
        return event

    def vakt(self, event, title="Vakt", days=-365):
        return Shift.objects.create(
            event=event, title=title, created_by=self.admin, date=self.today + datetime.timedelta(days=days),
            start_time=datetime.time(10), end_time=datetime.time(14),
        )

    def place(self, person, slot):
        return Assignment.objects.create(oppgave_slot=slot, user=person, confirmed_by=self.admin)

    def arrive(self, person, shift):
        return EventCheckIn.objects.create(user=person, shift=shift)

    def years(self, person):
        """What the person is told about themselves, and what staff see in the list: always the same."""
        self.client.force_authenticate(user=person)
        own = self.client.get("/api/users/me/").data["participation_years"]
        self.client.force_authenticate(user=self.admin)
        listed = next(p for p in self.client.get("/api/users/").data if p["id"] == person.id)
        self.assertEqual(listed["participation_years"], own)
        return own


class NoShowTests(ParticipationBase):
    """A past arrangement where check-in was in use: Ola came, Kari did not."""

    def setUp(self):
        super().setUp()
        self.old = self.event("Jul i fjor")
        self.then = self.vakt(self.old)
        self.slot = make_slot(self.then, skill_name="Kjøkken")
        self.place(self.kari, self.slot)
        self.place(self.ola, self.slot)
        self.arrive(self.ola, self.then)

    def test_someone_placed_who_never_came_has_not_taken_part(self):
        self.assertEqual(self.years(self.kari), [])
        self.assertEqual(self.years(self.ola), ["Jul i fjor"])

    def test_the_oppgave_history_counts_only_those_who_came(self):
        self.client.force_authenticate(user=self.admin)
        kitchen = next(r for r in self.client.get("/api/metrics/oppgave-history/").data if r["title"] == "Kjøkken")
        self.assertEqual(kitchen["total_assigned"], 1)

    def test_the_planning_board_does_not_credit_them_with_the_oppgave(self):
        now = self.vakt(self.event("I år", is_active=True), days=1)
        slot = make_slot(now, skill_name="Oppvask")
        self.place(self.kari, slot)
        self.place(self.ola, slot)
        self.client.force_authenticate(user=self.admin)
        people = {p["name"]: p for p in self.client.get(f"/api/shifts/{now.id}/board/").data["people"]}
        self.assertIsNone(people["Kari"]["last"])
        self.assertEqual(people["Ola"]["last"], "Kjøkken")


class NoCheckInDataTests(ParticipationBase):
    """With nobody checked in to a vakt there is nothing to say who was missing."""

    def test_an_old_vakt_without_any_check_in_counts_the_placements(self):
        then = self.vakt(self.event("Jul før innsjekk"))
        self.place(self.kari, make_slot(then))
        self.assertEqual(self.years(self.kari), ["Jul før innsjekk"])

    def test_it_is_judged_vakt_by_vakt(self):
        old = self.event("Halv innsjekk")
        run, not_run = self.vakt(old, "Med innsjekk"), self.vakt(old, "Uten innsjekk", days=-364)
        slot = make_slot(run)
        self.place(self.kari, slot)
        self.place(self.ola, slot)
        self.arrive(self.ola, run)
        self.place(self.kari, make_slot(not_run))
        self.assertEqual([a.shift for a in attended(Assignment.objects.filter(user=self.kari))], [not_run])

    def test_excusing_everyone_because_check_in_was_not_run_takes_nothing_away(self):
        old = self.event("Jul uten innsjekk")
        then = self.vakt(old)
        self.place(self.kari, make_slot(then))
        AbsenceExcuse.objects.create(event=old, user=self.kari, shift=then, date=then.date, excused_by=self.admin)
        self.assertEqual(self.years(self.kari), ["Jul uten innsjekk"])

    def test_the_active_arrangement_still_needs_a_check_in(self):
        then = self.vakt(self.event("I år", is_active=True), days=-1)
        self.place(self.kari, make_slot(then))
        self.assertEqual(self.years(self.kari), [])


class NotYetHappenedTests(ParticipationBase):
    """Next year's arrangement is inactive while it is being set up and planned."""

    def setUp(self):
        super().setUp()
        self.next = self.event("Neste jul")
        self.later = self.vakt(self.next, days=300)
        self.place(self.kari, make_slot(self.later, skill_name="Kjøkken"))

    def test_a_placement_on_a_coming_vakt_is_not_participation(self):
        self.assertEqual(self.years(self.kari), [])

    def test_nor_is_one_on_todays_vakt(self):
        self.later.date = self.today
        self.later.save()
        Assignment.objects.get(user=self.kari).save()  # the placement's date follows the vakt
        self.assertEqual(self.years(self.kari), [])

    def test_the_volunteer_does_not_see_the_unpublished_plan_in_their_profile(self):
        self.client.force_authenticate(user=self.kari)
        events = self.client.get(f"/api/users/{self.kari.id}/profile/").data["events"]
        self.assertEqual([v["assigned"] for e in events for d in e["days"] for v in d["vakter"]], [])


class RehearsalTests(ParticipationBase):
    """An øvelse is not a Christmas, even for someone who checked in at it."""

    def setUp(self):
        super().setUp()
        self.practice = self.event("Øvelse", is_rehearsal=True)
        self.then = self.vakt(self.practice, days=-1)
        self.place(self.kari, make_slot(self.then, skill_name="Kjøkken"))
        self.place(self.ola, make_slot(self.then, skill_name="Oppvask"))
        self.arrive(self.kari, self.then)

    def test_it_is_in_nobodys_history(self):
        self.assertEqual(self.years(self.kari), [])
        self.assertEqual(self.years(self.ola), [])
        self.assertEqual(taken_part(Assignment.objects.all()).count(), 0)
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.get("/api/metrics/oppgave-history/").data, [])

    def test_within_it_arriving_still_counts(self):
        self.assertEqual([a.user for a in attended(Assignment.objects.all())], [self.kari])
