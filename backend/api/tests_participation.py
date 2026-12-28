"""Who counts as having taken part. Placements are made before the event, so being
placed is not the same as having been there (see placement.attended)."""

import datetime

from django.utils import timezone
from rest_framework.test import APITestCase

from .models import Assignment, EventCheckIn, Shift, User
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
        return make_event(title=title, created_by=self.admin, **{"is_active": False, **extra})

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


class NoCheckInTests(ParticipationBase):
    """A placement alone is never enough, however old it is or whether check-in was run at all."""

    def test_an_old_vakt_where_nobody_checked_in_counts_for_nobody(self):
        then = self.vakt(self.event("Jul uten innsjekk"))
        self.place(self.kari, make_slot(then))
        self.assertEqual(self.years(self.kari), [])

    def test_the_active_arrangement_needs_a_check_in(self):
        then = self.vakt(self.event("I år", is_active=True), days=-1)
        self.place(self.kari, make_slot(then))
        self.assertEqual(self.years(self.kari), [])


class NotYetHappenedTests(ParticipationBase):
    """Next year's arrangement is inactive while it is being set up and planned."""

    def setUp(self):
        super().setUp()
        self.next = self.event("Neste jul")
        later = self.vakt(self.next, days=300)
        self.place(self.kari, make_slot(later, skill_name="Kjøkken"))

    def test_a_placement_on_a_coming_vakt_is_not_participation(self):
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
