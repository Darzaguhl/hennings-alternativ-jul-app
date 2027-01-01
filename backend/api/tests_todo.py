import datetime
from unittest import mock

from django.utils import timezone

from .models import Assignment, Donor, HelpRequest, PlacementFeedback, PublishedPlacement, Skill
from .tests import make_slot
from .tests_planning import PlanningBase


class TodoBase(PlanningBase):
    def todo(self, who):
        self.client.force_authenticate(user=who)
        return self.client.get(f"/api/events/{self.event.id}/todo/")

    def items(self, who):
        return {i["key"]: i for i in self.todo(who).data["items"]}

    def put(self, user, slot):
        Assignment.objects.update_or_create(
            user=user, shift=slot.shift, defaults={"oppgave_slot": slot, "event": self.event, "date": slot.shift.date}
        )


class WhoMaySeeIt(TodoBase):
    def test_staff_and_leaders_yes_volunteers_no(self):
        for who in (self.admin, self.door, self.leader):
            self.assertEqual(self.todo(who).status_code, 200, who.first_name)
        for who in (self.kari, self.stranger):
            self.assertEqual(self.todo(who).status_code, 403, who.first_name)
        self.client.force_authenticate(user=None)
        self.assertIn(self.client.get(f"/api/events/{self.event.id}/todo/").status_code, (401, 403))


class StaffItems(TodoBase):
    def test_people_signed_up_but_not_placed(self):
        item = self.items(self.admin)["unplaced"]
        self.assertEqual((item["count"], item["severity"], item["vakt"]), (2, "normal", self.shift.pk))
        self.put(self.kari, self.kitchen)
        self.assertEqual(self.items(self.admin)["unplaced"]["count"], 1)
        self.put(self.ola, self.hosting)
        self.assertNotIn("unplaced", self.items(self.admin))

    def test_unpublished_counts_people_and_clears_after_publishing(self):
        self.assertNotIn("unpublished", self.items(self.admin))
        self.put(self.kari, self.kitchen)
        self.put(self.ola, self.hosting)
        self.assertEqual(self.items(self.admin)["unpublished"]["count"], 2)
        for who, slot in ((self.kari, self.kitchen), (self.ola, self.hosting)):
            PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=who, oppgave_slot=slot)
        self.assertNotIn("unpublished", self.items(self.admin))

    def test_a_critical_oppgave_below_its_minimum_is_urgent_and_comes_first(self):
        Skill.objects.filter(name="Kjøkken").update(priority=Skill.PRIORITY_CRITICAL)
        data = self.todo(self.admin).data
        self.assertEqual(data["items"][0]["key"], "short_critical")
        self.assertEqual((data["items"][0]["severity"], data["items"][0]["count"]), ("urgent", 1))
        self.assertEqual(data["vakter"][0]["level"], "critical")
        self.put(self.kari, self.kitchen)
        self.assertNotIn("short_critical", self.items(self.admin))

    def test_a_shortage_that_is_not_critical_is_normal(self):
        Skill.objects.filter(name="Kjøkken").update(priority=Skill.PRIORITY_IMPORTANT)
        item = self.items(self.admin)["short"]
        self.assertEqual((item["severity"], item["count"]), ("normal", 1))

    def test_an_oppgave_that_is_wanted_but_has_no_leader(self):
        # Kjøkken has a leader, Vertskap is wanted (placed) but has none.
        self.put(self.ola, self.hosting)
        self.assertEqual(self.items(self.admin)["no_leader"]["count"], 1)
        self.hosting.leaders.add(self.leader)
        self.assertNotIn("no_leader", self.items(self.admin))

    def test_a_giver_to_contact_again_shows_for_admins_from_the_day(self):
        today = timezone.localdate()
        Donor.objects.create(name="Senere", next_contact_on=today + datetime.timedelta(days=1))
        Donor.objects.create(name="Sluttet", next_contact_on=today, is_active=False)
        self.assertNotIn("followups", self.items(self.admin))
        due = Donor.objects.create(name="I dag", next_contact_on=today)
        item = self.items(self.admin)["followups"]
        self.assertEqual((item["count"], item["severity"], item["donor"]), (1, "normal", due.pk))
        Donor.objects.create(name="Forfalt", next_contact_on=today - datetime.timedelta(days=30))
        item = self.items(self.admin)["followups"]
        self.assertEqual((item["count"], "donor" in item), (2, False))
        self.assertIn("followups", self.items(self.door))
        for who in (self.leader,):
            self.assertNotIn("followups", self.items(who), who.first_name)

    def test_nothing_to_do_gives_an_empty_list(self):
        self.put(self.kari, self.kitchen)
        self.put(self.ola, self.hosting)
        self.hosting.leaders.add(self.leader)
        PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=self.kari, oppgave_slot=self.kitchen)
        PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=self.ola, oppgave_slot=self.hosting)
        self.assertEqual(self.todo(self.admin).data["items"], [])

    def test_feedback_is_urgent_only_when_the_ai_says_so(self):
        note = PlacementFeedback.objects.create(event=self.event, user=self.kari, shift=self.shift, oppgave_slot=self.kitchen, message="hei")
        self.assertEqual(self.items(self.admin)["feedback"]["severity"], "normal")
        note.ai_urgency = "haster"
        note.save()
        self.assertEqual(self.items(self.admin)["feedback"]["severity"], "urgent")
        note.status = "handled"
        note.save()
        self.assertNotIn("feedback", self.items(self.admin))

    def test_open_help_requests_are_urgent(self):
        HelpRequest.objects.create(event=self.event, shift=self.shift, oppgave_slot=self.kitchen, needed=2)
        item = self.items(self.admin)["help"]
        self.assertEqual((item["count"], item["severity"]), (1, "urgent"))
        self.assertEqual(self.todo(self.admin).data["vakter"][0]["open_help"], 1)
        HelpRequest.objects.update(closed_at=timezone.now())
        self.assertNotIn("help", self.items(self.admin))


class VaktList(TodoBase):
    def test_numbers_per_coming_vakt_in_order_and_past_ones_left_out(self):
        past = self.vakt("Vakt 1", self.today - datetime.timedelta(days=3))
        make_slot(past, skill_name="Kjøkken", min_count=1)
        earlier = self.vakt("Vakt 7", self.later - datetime.timedelta(days=2))
        self.put(self.kari, self.kitchen)
        vakter = self.todo(self.admin).data["vakter"]
        self.assertEqual([v["title"] for v in vakter], ["Vakt 7", "Vakt 8"])
        row = vakter[1]
        self.assertEqual((row["placed"], row["minimum"], row["unplaced"], row["unpublished"]), (1, 1, 1, 1))
        self.assertGreaterEqual(row["target"], row["minimum"])
        self.assertEqual(vakter[0]["id"], earlier.pk)  # a vakt with no oppgaver still shows up for staff

    def test_a_vakt_leaves_the_list_when_it_ends_not_at_midnight(self):
        day = self.today
        done = self.vakt("Vakt 4", day)  # 08-16
        self.put(self.kari, make_slot(done, skill_name="Frokost", min_count=2))
        night = self.event.shifts.create(
            title="Nattevakt", date=day, start_time=datetime.time(22), end_time=datetime.time(9), created_by=self.admin
        )
        for when, expected in (
            ((day, 15, 59), ["Vakt 4", "Nattevakt", "Vakt 8"]),
            ((day, 16, 1), ["Nattevakt", "Vakt 8"]),
            ((day + datetime.timedelta(days=1), 2, 0), ["Nattevakt", "Vakt 8"]),
            ((day + datetime.timedelta(days=1), 9, 1), ["Vakt 8"]),
        ):
            moment = timezone.make_aware(datetime.datetime.combine(when[0], datetime.time(*when[1:])))
            with mock.patch("django.utils.timezone.now", return_value=moment):
                data = self.todo(self.admin).data
            self.assertEqual([v["title"] for v in data["vakter"]], expected, when)
        self.assertNotIn(night.pk, [i["vakt"] for i in data["items"]])
        self.assertNotIn(done.pk, [i["vakt"] for i in data["items"]])

    def test_no_names_or_contact_details(self):
        text = str(self.todo(self.admin).data)
        for private in ("Kari", "kari@example.com", "99911122"):
            self.assertNotIn(private, text)


class LeaderView(TodoBase):
    def test_a_leader_sees_only_their_own_oppgave(self):
        PlacementFeedback.objects.create(event=self.event, user=self.kari, shift=self.shift, oppgave_slot=self.kitchen, message="a")
        PlacementFeedback.objects.create(event=self.event, user=self.ola, shift=self.shift, oppgave_slot=self.hosting, message="b")
        HelpRequest.objects.create(event=self.event, shift=self.shift, oppgave_slot=self.kitchen, needed=1)
        elsewhere = make_slot(self.shift, skill_name="Oppvask")
        HelpRequest.objects.create(event=self.event, shift=self.shift, oppgave_slot=elsewhere, needed=1)
        data = self.todo(self.leader).data
        self.assertEqual(data["scope"], "own")
        keys = {i["key"]: i for i in data["items"]}
        self.assertEqual((keys["feedback"]["count"], keys["help"]["count"]), (1, 1))
        for staff_only in ("unplaced", "unpublished", "no_leader", "short"):
            self.assertNotIn(staff_only, keys)
        self.assertEqual(len(data["vakter"]), 1)
        self.assertEqual((data["vakter"][0]["unplaced"], data["vakter"][0]["unpublished"]), (0, 0))

    def test_a_leader_does_not_see_vakter_they_do_not_lead_on(self):
        other = self.vakt("Vakt 9", self.later + datetime.timedelta(days=1))
        make_slot(other, skill_name="Kjøkken", min_count=1)
        self.assertEqual([v["title"] for v in self.todo(self.leader).data["vakter"]], ["Vakt 8"])
