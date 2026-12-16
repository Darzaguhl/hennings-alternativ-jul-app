import datetime

from . import tests_planning, tests_volunteer_import as imports
from .models import ShiftConflict, ShiftSignup
from .tests import make_slot

# The base classes are reached through their modules, so they aren't collected
# and run a second time from here.
person, xlsx = imports.person, imports.xlsx


class InARowOnTheBoardTests(tests_planning.PlanningBase):
    def sign_up(self, who, title, days):
        shift = self.vakt(title, self.later + datetime.timedelta(days=days))
        ShiftSignup.objects.create(oppgave_slot=make_slot(shift, skill_name="Vertskap"), user=who)
        return shift

    def entry(self, name):
        data = self.board(self.admin).data
        return data["max_in_a_row"], next(p for p in data["people"] if p["name"] == name)

    def test_counts_the_stretch_the_vakt_is_part_of(self):
        self.sign_up(self.kari, "Etter", 1)
        self.sign_up(self.kari, "Etter 2", 2)
        limit, kari = self.entry("Kari")
        self.assertEqual((limit, kari["in_a_row"], kari["clashes"]), (2, 3, []))
        self.assertEqual(self.entry("Ola")[1]["in_a_row"], 1)

    def test_a_gap_ends_the_stretch(self):
        self.vakt("Mellom", self.later + datetime.timedelta(days=1))  # Kari isn't on it
        self.sign_up(self.kari, "Etter", 2)
        self.assertEqual(self.entry("Kari")[1]["in_a_row"], 1)

    def test_names_the_vakter_that_clash(self):
        other = self.sign_up(self.kari, "Vakt 9 – Natt", 1)
        ShiftConflict.objects.create(event=self.event, shift_a=self.shift, shift_b=other)
        self.assertEqual(self.entry("Kari")[1]["clashes"], ["Vakt 9"])
        self.assertEqual(self.entry("Ola")[1]["clashes"], [])


class InARowInTheImportTests(imports.ImportSetup):
    def setUp(self):
        super().setUp()
        self.nine = self.event.shifts.create(
            title="Vakt 9", date=self.today + datetime.timedelta(days=1), start_time=datetime.time(8),
            end_time=datetime.time(12), created_by=self.admin,
        )
        self.ten = self.event.shifts.create(
            title="Vakt 10", date=self.today + datetime.timedelta(days=2), start_time=datetime.time(8),
            end_time=datetime.time(12), created_by=self.admin,
        )

    def test_the_preview_names_who_is_on_too_many_in_a_row(self):
        response = self.run_import(xlsx([
            person("Kari Nordmann", "kari@example.com", "Vakt 8\nVakt 1.F\nVakt 9", "Oppvask"),
            person("Ola Nordmann", "ola@example.com", "Vakt 8\nVakt 1.F", "Oppvask"),
            person("Per Nordmann", "per@example.com", "Vakt 8\nVakt 9", "Oppvask"),  # a gap: 1.F between
        ]), dry_run=True)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["rule_breaks_total"], 1)
        self.assertEqual(
            response.data["rule_breaks"], [{"name": "Kari Nordmann", "reason": "3 vakter på rad (Vakt 8–Vakt 9)"}]
        )

    def test_it_is_a_warning_only_and_they_are_still_imported(self):
        response = self.run_import(xlsx([person("Kari Nordmann", "kari@example.com", "Vakt 8\nVakt 1.F\nVakt 9", "Oppvask")]))
        self.assertEqual((response.data["signups_created"], response.data["rule_breaks_total"]), (3, 1))

    def test_clashing_vakter_are_named_too(self):
        ShiftConflict.objects.create(event=self.event, shift_a=self.eight, shift_b=self.ten)
        response = self.run_import(xlsx([person("Kari Nordmann", "kari@example.com", "Vakt 8\nVakt 10", "Oppvask")]), dry_run=True)
        self.assertEqual(response.data["rule_breaks"][0]["reason"], "Vakt 8 og Vakt 10 kan ikke kombineres")
