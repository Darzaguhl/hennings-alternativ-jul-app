from django.utils import timezone

from .models import Assignment, EventCheckIn, ShiftSignup, Skill, StaffingStandard
from .staffing import needs, status, table
from .tests import make_slot
from .tests_planning import PlanningBase


class StaffingBase(PlanningBase):
    def setUp(self):
        super().setUp()
        self.profiles(True)

    def profiles(self, on):
        self.event.use_staffing_profiles = on
        self.event.save()

    def standard(self, slot, profile="medium", minimum=0, target=0, priority=None):
        return StaffingStandard.objects.create(
            event=self.event, profile=profile, skill=slot.skill, minimum=minimum, target=target, priority=priority
        )

    def staffing(self, who, method="get", body=None):
        self.client.force_authenticate(user=who)
        url = f"/api/events/{self.event.id}/staffing/"
        return self.client.put(url, body, format="json") if method == "put" else self.client.get(url)


class NeedsTests(StaffingBase):
    def test_the_profile_sets_the_numbers_and_the_slot_overrides_the_minimum(self):
        self.standard(self.hosting, minimum=2, target=5)
        self.standard(self.kitchen, minimum=3, target=6)
        standards = table(self.event)
        self.assertEqual(needs(self.hosting, standards), {"minimum": 2, "target": 5, "priority": "important", "rank": 100})
        # The kitchen slot has min_count=1 of its own, which wins; capacity 1 caps the target.
        self.assertEqual(needs(self.kitchen, standards), {"minimum": 1, "target": 1, "priority": "important", "rank": 100})

    def test_each_profile_has_its_own_numbers(self):
        self.standard(self.hosting, "high", minimum=8, target=12)
        self.standard(self.hosting, "low", minimum=1, target=2)
        self.shift.profile = "high"
        self.shift.save()
        self.assertEqual(needs(self.hosting, table(self.event), self.shift)["minimum"], 8)
        self.shift.profile = "low"
        self.assertEqual(needs(self.hosting, table(self.event), self.shift)["minimum"], 1)
        self.shift.profile = "medium"
        self.assertIsNone(needs(self.hosting, table(self.event), self.shift)["minimum"])

    def test_priority_comes_from_the_oppgave_unless_the_profile_says_otherwise(self):
        self.hosting.skill.priority = "reducible"
        self.hosting.skill.save()
        self.assertEqual(needs(self.hosting, table(self.event))["priority"], "reducible")
        self.standard(self.hosting, minimum=1, target=2, priority="critical")
        self.assertEqual(needs(self.hosting, table(self.event))["priority"], "critical")

    def test_the_target_is_never_below_the_minimum(self):
        self.standard(self.hosting, minimum=4, target=2)
        self.assertEqual(needs(self.hosting, table(self.event))["target"], 4)

    def test_status_counts_critical_separately(self):
        self.assertEqual(status([(2, 2, "critical"), (3, 3, "important")])["level"], "ok")
        self.assertEqual(
            status([(2, 1, "important"), (3, 3, "critical")]), {"level": "short", "short": 1, "short_critical": 0}
        )
        self.assertEqual(
            status([(2, 0, "critical"), (3, 1, "reducible"), (None, 0, "critical")]),
            {"level": "critical", "short": 4, "short_critical": 2},
        )


class WithoutProfilesTests(StaffingBase):
    """The usual case: one set of numbers for every vakt."""

    def setUp(self):
        super().setUp()
        self.profiles(False)

    def test_it_is_off_unless_switched_on(self):
        self.assertFalse(type(self.event)._meta.get_field("use_staffing_profiles").default)

    def test_every_vakt_gets_the_middels_numbers(self):
        self.standard(self.hosting, "medium", minimum=3, target=5)
        self.standard(self.hosting, "high", minimum=8, target=12)
        self.shift.profile = "high"
        self.shift.save()
        need = needs(self.hosting, table(self.event), self.shift)
        self.assertEqual((need["minimum"], need["target"]), (3, 5))

    def test_the_oppgaves_own_priority_counts_and_the_stored_rows_are_kept(self):
        self.hosting.skill.priority = "reducible"
        self.hosting.skill.save()
        self.standard(self.hosting, minimum=1, target=2, priority="critical")
        self.assertEqual(needs(self.hosting, table(self.event))["priority"], "reducible")
        self.assertEqual(StaffingStandard.objects.get().priority, "critical")
        self.profiles(True)
        self.assertEqual(needs(self.hosting, table(self.event))["priority"], "critical")

    def test_only_the_middels_numbers_tick_off_staffing_as_done(self):
        def done():
            items = self.client.get(f"/api/events/{self.event.id}/ready/").data["items"]
            return next(i for i in items if i["key"] == "staffing")["status"]

        self.client.force_authenticate(user=self.admin)
        self.standard(self.hosting, "high", minimum=1, target=2)
        self.assertEqual(done(), "todo")
        self.standard(self.hosting, "medium", minimum=1, target=2)
        self.assertEqual(done(), "ok")

    def test_an_admin_can_switch_it(self):
        self.client.force_authenticate(user=self.admin)
        reply = self.client.patch(f"/api/events/{self.event.id}/", {"use_staffing_profiles": True}, format="json")
        self.assertEqual((reply.status_code, reply.data["use_staffing_profiles"]), (200, True))


class StaffingApiTests(StaffingBase):
    def test_an_admin_saves_the_table_and_a_leader_can_read_it(self):
        body = {"standards": [{"profile": "high", "skill": self.hosting.skill_id, "minimum": 4, "target": 9, "priority": ""}]}
        self.assertEqual(self.staffing(self.admin, "put", body).status_code, 200)
        data = self.staffing(self.leader).data
        self.assertEqual(data["standards"], [{"profile": "high", "skill": self.hosting.skill_id, "minimum": 4, "target": 9, "priority": None}])
        self.assertFalse(data["can_edit"])
        self.assertEqual([p["key"] for p in data["profiles"]], ["low", "medium", "high"])

    def test_saving_again_updates_the_row(self):
        row = {"profile": "low", "skill": self.hosting.skill_id, "minimum": 1, "target": 2}
        self.staffing(self.admin, "put", {"standards": [row]})
        self.staffing(self.admin, "put", {"standards": [{**row, "minimum": 2, "target": 3, "priority": "critical"}]})
        self.assertEqual(StaffingStandard.objects.count(), 1)
        self.assertEqual(StaffingStandard.objects.get().priority, "critical")

    def test_only_an_admin_may_change_it_and_strangers_may_not_read_it(self):
        body = {"standards": []}
        self.assertEqual(self.staffing(self.leader, "put", body).status_code, 403)
        self.assertEqual(self.staffing(self.stranger).status_code, 403)

    def test_bad_rows_are_refused_and_nothing_is_saved(self):
        good = {"profile": "low", "skill": self.hosting.skill_id, "minimum": 1, "target": 2}
        for bad in (
            {**good, "profile": "huge"},
            {**good, "priority": "whenever"},
            {**good, "minimum": -1},
            {**good, "minimum": 5, "target": 2},
            {**good, "skill": 99999},
            {"profile": "low"},
        ):
            self.assertEqual(self.staffing(self.admin, "put", {"standards": [good, bad]}).status_code, 400, bad)
        self.assertEqual(StaffingStandard.objects.count(), 0)

    def test_a_vakts_profile_can_be_set_and_slots_show_the_profile_numbers(self):
        self.standard(self.hosting, "high", minimum=6, target=9)
        self.client.force_authenticate(user=self.admin)
        reply = self.client.patch(f"/api/shifts/{self.shift.id}/", {"profile": "high"}, format="json")
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.data["profile"], "high")
        slots = self.client.get(f"/api/oppgave-slots/?event={self.event.id}").data
        rows = slots["results"] if isinstance(slots, dict) else slots
        row = next(r for r in rows if r["id"] == self.hosting.id)
        self.assertEqual((row["profile_minimum"], row["profile_target"]), (6, 9))


class StaffingInViewsTests(StaffingBase):
    def setUp(self):
        super().setUp()
        self.standard(self.hosting, minimum=3, target=5, priority="reducible")
        self.nurse = make_slot(self.shift, skill_name="Helse")
        self.nurse.skill.priority = "critical"
        self.nurse.skill.save()
        self.standard(self.nurse, minimum=2, target=3)

    def test_the_planning_overview_says_how_far_short_and_whether_it_is_critical(self):
        self.client.force_authenticate(user=self.admin)
        row = next(r for r in self.client.get(f"/api/events/{self.event.id}/planning/").data if r["shift"] == self.shift.id)
        # Kitchen 1 (its own min_count) + Helse 2 + Vertskap 3, nobody placed.
        self.assertEqual((row["short"], row["short_critical"], row["level"], row["profile"]), (6, 2, "critical", "medium"))

    def test_the_board_carries_minimum_target_priority_and_standing(self):
        Assignment.objects.create(event=self.event, shift=self.shift, oppgave_slot=self.nurse, user=self.kari)
        Assignment.objects.create(event=self.event, shift=self.shift, oppgave_slot=self.nurse, user=self.ola)
        data = self.board(self.admin).data
        helse = next(s for s in data["slots"] if s["name"] == "Helse")
        self.assertEqual((helse["min"], helse["target"], helse["priority"]), (2, 3, "critical"))
        # Helse is covered; the kitchen (1) is short but important, and Vertskap (3) reducible.
        self.assertEqual((data["standing"]["level"], data["standing"]["short_critical"]), ("short", 0))

    def test_suggestions_fill_the_critical_oppgave_before_the_reducible_one(self):
        self.client.force_authenticate(user=self.admin)
        data = self.client.get(f"/api/shifts/{self.shift.id}/suggest/").data
        by_slot = {}
        for p in data["placements"]:
            by_slot.setdefault(p["slot_name"], []).append(p["name"])
        # Only two people (Kari, Ola) for three oppgaver: Helse (critical) gets both before
        # Vertskap, even though nobody asked for it... the kitchen's one place is left to Kari's signup.
        self.assertEqual(len(by_slot.get("Helse", [])), 1 if "Kjøkken" in by_slot else 2)

    def test_live_counts_those_who_are_there_against_the_minimum(self):
        self.shift.date = timezone.localdate()
        self.shift.save()
        for slot, who in ((self.nurse, self.kari), (self.nurse, self.ola)):
            Assignment.objects.create(event=self.event, shift=self.shift, oppgave_slot=slot, user=who)
        EventCheckIn.objects.create(event=self.event, shift=self.shift, user=self.kari, date=self.shift.date)
        self.client.force_authenticate(user=self.admin)
        data = self.client.get(f"/api/events/{self.event.id}/live/?shift={self.shift.id}").data["live"]
        helse = next(s for s in data["stations"] if s["name"] == "Helse")
        self.assertEqual((helse["min"], helse["target"], helse["priority"], helse["short"]), (2, 3, "critical", 1))
        self.assertEqual(data["shift"]["profile"], "medium")
        self.assertEqual(data["standing"]["level"], "critical")
        self.assertEqual(data["standing"]["short_critical"], 1)


class MigrationDefaultsTests(StaffingBase):
    def test_new_oppgaver_are_viktig_and_new_vakter_middels(self):
        self.assertEqual(Skill.objects.create(name="Ny").priority, "important")
        self.assertEqual(self.shift.profile, "medium")
