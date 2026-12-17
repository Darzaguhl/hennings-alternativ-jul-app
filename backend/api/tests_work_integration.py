import datetime

from django.utils import timezone

from .models import PublishedPlacement, WorkPackage
from .tests_plan import PlanBase
from .tests_work import WorkBase


class OnOversikt(WorkBase):
    def todo(self, who):
        return self.api(who).get(f"/api/events/{self.event.pk}/todo/").data

    def items(self, who):
        return {i["key"]: i for i in self.todo(who)["items"]}

    def past_vakt(self):
        return self.vakt("Vakt 1", self.today - datetime.timedelta(days=3))

    def test_a_package_that_is_late_is_urgent_and_comes_first(self):
        self.package(shifts=[self.past_vakt()], tasks=["a"])
        self.package(skill=self.vertskap.pk, title="Ufordelt", shifts=[self.shift])
        self.hosting.leaders.clear()
        data = self.todo(self.admin)["items"]
        self.assertEqual((data[0]["key"], data[0]["severity"], data[0]["count"]), ("work_late", "urgent", 1))

    def test_a_done_package_is_not_counted(self):
        package = self.package(shifts=[self.past_vakt()], tasks=["a", "b"])
        self.assertIn("work_late", self.items(self.admin))
        package.tasks.update(done_at=timezone.now())
        self.assertNotIn("work_late", self.items(self.admin))

    def test_nobody_answering_for_a_coming_package_is_staffs_to_see(self):
        self.hosting.leaders.clear()
        self.package(skill=self.vertskap.pk, title="Pynte", shifts=[self.shift])
        for who in (self.admin, self.door):
            item = self.items(who)["work_unowned"]
            self.assertEqual((item["count"], item["severity"]), (1, "normal"), who.first_name)
        self.assertNotIn("work_unowned", self.items(self.leader))  # not theirs to chase, and not on their oppgave
        owned = self.package(skill=self.vertskap.pk, title="Pynte mer", shifts=[self.shift], owner=self.door.pk)
        self.assertEqual(self.items(self.admin)["work_unowned"]["count"], 1)
        self.assertEqual(owned.owner, self.door)

    def test_a_late_package_on_a_past_vakt_is_not_also_counted_as_unowned(self):
        self.hosting.leaders.clear()
        self.package(skill=self.vertskap.pk, title="Gammel", shifts=[self.past_vakt()])
        items = self.items(self.admin)
        self.assertIn("work_late", items)
        self.assertNotIn("work_unowned", items)

    def test_a_leader_sees_only_their_own_oppgaves_late_packages(self):
        past = self.past_vakt()
        from .tests import make_slot

        make_slot(past, skill_name="Kjøkken").leaders.add(self.leader)  # the oppgave, and its leader, were on that vakt
        make = lambda **kw: self.package(shifts=[past], **kw)  # noqa: E731
        make(title="Mitt")
        make(title="Andres", skill=self.vertskap.pk)
        self.assertEqual(self.items(self.leader)["work_late"]["count"], 1)
        self.assertEqual(self.items(self.admin)["work_late"]["count"], 2)

    def test_each_vakt_says_how_many_packages_run_over_it_and_how_many_are_open(self):
        package = self.package(shifts=[self.shift, self.next_shift], tasks=["a", "b"])
        rows = {v["id"]: v for v in self.todo(self.admin)["vakter"]}
        for shift in (self.shift, self.next_shift):
            self.assertEqual((rows[shift.pk]["work_open"], rows[shift.pk]["work_total"]), (1, 1))
        package.tasks.update(done_at=timezone.now())
        rows = {v["id"]: v for v in self.todo(self.admin)["vakter"]}
        self.assertEqual((rows[self.shift.pk]["work_open"], rows[self.shift.pk]["work_total"]), (0, 1))

    def test_a_leaders_vakt_counts_cover_only_what_they_may_read(self):
        self.package(shifts=[self.shift])
        self.package(skill=self.vertskap.pk, title="Andres", shifts=[self.shift])
        row = next(v for v in self.todo(self.leader)["vakter"] if v["id"] == self.shift.pk)
        self.assertEqual(row["work_total"], 1)
        row = next(v for v in self.todo(self.admin)["vakter"] if v["id"] == self.shift.pk)
        self.assertEqual(row["work_total"], 2)

    def test_the_checklist_notes_whether_any_package_exists(self):
        def line():
            data = self.api(self.admin).get(f"/api/events/{self.event.pk}/ready/").data
            return next(i for i in data["items"] if i["key"] == "work")

        self.assertEqual((line()["status"], line()["required"]), ("info", False))
        self.package()
        self.assertEqual(line()["status"], "ok")


class OnMinPlan(PlanBase):
    def setUp(self):
        super().setUp()
        self.vertskap = self.hosting.skill
        self.kjokken = self.kitchen.skill
        self.next_shift = self.vakt("Vakt 9", self.later + datetime.timedelta(days=1))

    def pkg(self, skill, title, shifts=None, tasks=(), **extra):
        package = WorkPackage.objects.create(event=self.event, skill=skill, title=title, **extra)
        package.shifts.set(shifts or [self.shift])
        for position, task in enumerate(tasks):
            title_, instructions, done = task if isinstance(task, tuple) else (task, "", False)
            package.tasks.create(title=title_, instructions=instructions, position=position, done_at=timezone.now() if done else None)
        return package

    def plan(self, who=None):
        who = who or self.kari
        PublishedPlacement.objects.get_or_create(
            user=who, shift=self.kitchen.shift, defaults={"event": self.event, "oppgave_slot": self.kitchen}
        )
        return self.get(self.link(who)).data["placements"]

    def test_the_volunteer_sees_the_packages_for_their_oppgave_with_tasks_instructions_and_progress(self):
        self.pkg(self.kjokken, "Opprigg av matservering", tasks=[("Sette ut bord", "20 stk, ved vinduet", True), "Sette ut stoler"], area="Mat", description="Før åpning", due_time=datetime.time(12))
        work = self.plan()[0]["work"]
        self.assertEqual(len(work), 1)
        package = work[0]
        self.assertEqual((package["title"], package["area"], package["description"], package["due_time"]), ("Opprigg av matservering", "Mat", "Før åpning", datetime.time(12)))
        self.assertEqual(package["tasks"], [{"title": "Sette ut bord", "instructions": "20 stk, ved vinduet", "done": True}, {"title": "Sette ut stoler", "instructions": "", "done": False}])
        self.assertEqual((package["done_count"], package["task_count"], package["whole_vakt"]), (1, 2, False))

    def test_only_their_oppgave_the_whole_vakt_and_this_vakt(self):
        self.pkg(self.kjokken, "Mitt")
        self.pkg(None, "Hele vakten")
        self.pkg(self.vertskap, "Andres oppgave")
        self.pkg(self.kjokken, "Annen vakt", shifts=[self.next_shift])
        titles = [p["title"] for p in self.plan()[0]["work"]]
        self.assertEqual(sorted(titles), ["Hele vakten", "Mitt"])
        self.assertTrue(next(p for p in self.plan()[0]["work"] if p["title"] == "Hele vakten")["whole_vakt"])

    def test_a_package_over_several_vakter_says_so(self):
        self.pkg(self.kjokken, "Over to dager", shifts=[self.next_shift, self.shift])
        self.assertEqual(self.plan()[0]["work"][0]["vakter"], ["Vakt 8", "Vakt 9"])

    def test_it_follows_the_placement_that_was_told_not_the_draft(self):
        self.pkg(self.kjokken, "Mitt")
        self.place(self.kari, self.kitchen)  # planned, but not told
        self.assertEqual(self.get(self.link(self.kari)).data["placements"], [])
        PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=self.kari, oppgave_slot=self.kitchen)
        self.assertEqual(len(self.get(self.link(self.kari)).data["placements"][0]["work"]), 1)

    def test_someone_placed_elsewhere_sees_none_of_it(self):
        self.pkg(self.kjokken, "Kjøkkenjobb")
        self.tell(self.ola, self.hosting)
        self.assertEqual(self.get(self.link(self.ola)).data["placements"][0]["work"], [])

    def test_nothing_about_who_owns_or_leads_it(self):
        leader2 = self.person("leader2")
        self.hosting.leaders.add(leader2)
        self.pkg(self.kjokken, "Mitt", owner=leader2)
        text = str(self.plan())
        for private in ("Leader", "leader@example.com", "leader2", "Leader2", "owner"):
            self.assertNotIn(private, text)

    def test_a_package_with_no_tasks_still_shows(self):
        self.pkg(self.kjokken, "Bare en beskrivelse", description="Møt opp i god tid")
        package = self.plan()[0]["work"][0]
        self.assertEqual((package["tasks"], package["task_count"], package["description"]), ([], 0, "Møt opp i god tid"))

    def test_my_schedule_for_the_app_keeps_working(self):
        self.pkg(self.kjokken, "Mitt")
        self.tell(self.kari, self.kitchen)
        client = self.api_client(self.kari)
        planned = client.get(f"/api/events/{self.event.pk}/my-schedule/").data["planned"]
        self.assertEqual(planned[0]["skill_name"], "Kjøkken")
        self.assertEqual(planned[0]["skill"], self.kjokken.pk)

    def api_client(self, who):
        from rest_framework.test import APIClient

        client = APIClient()
        client.force_authenticate(user=who)
        return client
