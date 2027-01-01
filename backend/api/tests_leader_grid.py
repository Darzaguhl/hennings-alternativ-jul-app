import datetime

from .models import OppgaveSlot, Skill
from .tests import make_slot
from .tests_planning import PlanningBase


class LeaderGridTests(PlanningBase):
    def setUp(self):
        super().setUp()
        # The leader leads Kjøkken on four vakter in a row (Vakt 8 and three more).
        self.vakter = [self.shift]
        for n in range(1, 4):
            self.vakter.append(self.vakt(f"Vakt {8 + n}", self.later + datetime.timedelta(days=n)))
        self.slots = [self.kitchen]
        for shift in self.vakter[1:]:
            self.slots.append(make_slot(shift, skill_name="Kjøkken"))
        for slot in self.slots[1:]:
            slot.leaders.add(self.leader)

    def get(self, who):
        self.client.force_authenticate(user=who)
        return self.client.get(f"/api/events/{self.event.id}/leader-grid/")

    def test_a_row_per_oppgave_a_column_per_vakt_leaders_in_the_cells(self):
        data = self.get(self.admin).data
        self.assertEqual([v["title"] for v in data["vakter"]], ["Vakt 8", "Vakt 9", "Vakt 10", "Vakt 11"])
        kitchen = next(r for r in data["oppgaver"] if r["skill"]["name"] == "Kjøkken")
        self.assertEqual([[l["name"] for l in c["leaders"]] for c in kitchen["cells"]], [["Leader"]] * 4)
        # Vertskap only exists on the first vakt, and nobody leads it.
        hosting = next(r for r in data["oppgaver"] if r["skill"]["name"] == "Vertskap")
        self.assertEqual([c and c["leaders"] for c in hosting["cells"]], [[], None, None, None])

    def test_the_catch_all_oppgave_has_no_row(self):
        Skill.objects.create(name="Hva som helst", is_flexible=True)
        OppgaveSlot.objects.create(shift=self.shift, skill=Skill.objects.get(name="Hva som helst"))
        names = [r["skill"]["name"] for r in self.get(self.admin).data["oppgaver"]]
        self.assertNotIn("Hva som helst", names)

    def test_each_leaders_stretch_of_vakter_in_a_row(self):
        data = self.get(self.admin).data
        leader = next(l for l in data["leaders"] if l["name"] == "Leader")
        self.assertEqual((leader["vakter"], leader["longest_run"], leader["longest_span"]), (4, 4, "Vakt 8–Vakt 11"))
        self.assertEqual([c["run"] for c in leader["cells"]], [4, 4, 4, 4])
        kitchen = next(r for r in data["oppgaver"] if r["skill"]["name"] == "Kjøkken")
        self.assertEqual([c["leaders"][0]["run"] for c in kitchen["cells"]], [4, 4, 4, 4])

    def test_a_gap_ends_the_stretch(self):
        self.slots[2].leaders.remove(self.leader)
        leader = next(l for l in self.get(self.admin).data["leaders"] if l["name"] == "Leader")
        self.assertEqual((leader["vakter"], leader["longest_run"]), (3, 2))
        self.assertEqual([c["run"] for c in leader["cells"]], [2, 2, 0, 1])

    def test_leading_two_oppgaver_on_one_vakt_is_pointed_out(self):
        self.hosting.leaders.add(self.leader)
        leader = next(l for l in self.get(self.admin).data["leaders"] if l["name"] == "Leader")
        self.assertEqual(leader["doubled"], ["Vakt 8"])

    def test_the_warning_limit_comes_with_it_and_defaults_to_three(self):
        self.assertEqual(self.get(self.admin).data["warn_in_a_row"], 3)

    def test_those_who_run_the_event_edit_and_a_leader_can_look(self):
        self.assertTrue(self.get(self.admin).data["can_edit"])
        self.assertTrue(self.get(self.door).data["can_edit"])
        response = self.get(self.leader)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["can_edit"])

    def test_no_contact_details_and_nothing_for_outsiders(self):
        self.assertNotIn("@example.com", str(self.get(self.leader).data))
        self.assertEqual(self.get(self.stranger).status_code, 403)

    def test_an_admin_can_set_the_warning_limit(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.patch(f"/api/events/{self.event.id}/", {"warn_consecutive_shifts": 4}, format="json")
        self.assertEqual(response.status_code, 200)
        self.event.refresh_from_db()
        self.assertEqual(self.event.warn_consecutive_shifts, 4)
