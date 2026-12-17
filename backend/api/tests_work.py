import datetime

from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from .models import Membership, OppgaveSlot, Skill, WorkPackage
from .tests import make_event, make_slot
from .tests_planning import PlanningBase


class WorkBase(PlanningBase):
    def setUp(self):
        super().setUp()
        self.vertskap = self.hosting.skill
        self.kjokken = self.kitchen.skill
        # A second leader, of Vertskap only, and a second vakt that offers both oppgaver.
        self.leader2 = self.person("leader2")
        self.hosting.leaders.add(self.leader2)
        self.next_shift = self.vakt("Vakt 9", self.later + datetime.timedelta(days=1))
        self.next_kitchen = make_slot(self.next_shift, skill_name="Kjøkken")
        self.next_kitchen.leaders.add(self.leader)

    def api(self, who):
        client = APIClient()
        client.force_authenticate(user=who)
        return client

    def make(self, who=None, shifts=None, **extra):
        body = {"shift_ids": [s.pk for s in (shifts or [self.shift])], "skill": self.kjokken.pk, "title": "Opprigg av matservering", **extra}
        return self.api(who or self.admin).post("/api/work-packages/", body, format="json")

    def package(self, **extra):
        reply = self.make(**extra)
        assert reply.status_code == 201, reply.data
        return WorkPackage.objects.get(pk=reply.data["id"])

    def list(self, who, **params):
        query = "&".join(f"{k}={v}" for k, v in {"event": self.event.pk, **params}.items())
        return self.api(who).get(f"/api/work-packages/?{query}")


class Creating(WorkBase):
    def test_staff_makes_a_package_with_tasks_that_spans_two_vakter(self):
        reply = self.make(shifts=[self.next_shift, self.shift], area="Matservering", tasks=["Sette ut bord", {"title": "Dekke bord", "instructions": "To tallerkener per plass"}])
        self.assertEqual(reply.status_code, 201)
        data = reply.data
        self.assertEqual([s["title"] for s in data["shifts"]], ["Vakt 8", "Vakt 9"])  # soonest first, whatever order was sent
        self.assertEqual((data["status"], data["done_count"], data["task_count"], data["area"]), ("open", 0, 2, "Matservering"))
        self.assertEqual([t["title"] for t in data["tasks"]], ["Sette ut bord", "Dekke bord"])
        self.assertEqual(data["tasks"][1]["instructions"], "To tallerkener per plass")
        self.assertEqual(WorkPackage.objects.get().event, self.event)

    def test_it_shows_up_on_each_vakt_it_spans(self):
        self.package(shifts=[self.shift, self.next_shift])
        for shift in (self.shift, self.next_shift):
            self.assertEqual(len(self.list(self.admin, shift=shift.pk).data), 1)
        other = self.vakt("Vakt 10", self.later + datetime.timedelta(days=2))
        self.assertEqual(self.list(self.admin, shift=other.pk).data, [])

    def test_it_needs_a_title_and_a_vakt_in_one_event(self):
        self.assertEqual(self.make(title="  ").status_code, 400)
        self.assertEqual(self.api(self.admin).post("/api/work-packages/", {"title": "x"}, format="json").status_code, 400)
        elsewhere = make_event(title="Annet", created_by=self.admin, is_active=False)
        far = elsewhere.shifts.create(title="Vakt 1", date=self.later, start_time=datetime.time(8), end_time=datetime.time(9), created_by=self.admin)
        self.assertEqual(self.make(shifts=[self.shift, far]).status_code, 400)
        self.assertEqual(WorkPackage.objects.count(), 0)

    def test_an_owner_must_be_a_leader_or_run_the_door(self):
        self.assertEqual(self.make(owner=self.kari.pk).status_code, 400)
        self.assertEqual(self.make(owner=self.leader2.pk).status_code, 201)
        self.assertEqual(self.make(owner=self.door.pk).status_code, 201)

    def test_a_leader_may_make_one_for_their_own_oppgave_only(self):
        self.assertEqual(self.make(who=self.leader).status_code, 201)
        self.assertEqual(self.make(who=self.leader, skill=self.vertskap.pk).status_code, 403)
        whole = self.api(self.leader).post("/api/work-packages/", {"shift_ids": [self.shift.pk], "title": "Hele vakten"}, format="json")
        self.assertEqual(whole.status_code, 403)  # a whole-vakt package is staff's
        for who in (self.kari, self.stranger):
            self.assertEqual(self.make(who=who).status_code, 403, who.first_name)


class Seeing(WorkBase):
    def test_a_leader_sees_their_oppgaves_packages_and_nobody_elses(self):
        mine = self.package()
        self.package(skill=self.vertskap.pk, title="Pynte bordene")
        ids = [p["id"] for p in self.list(self.leader).data]
        self.assertEqual(ids, [mine.pk])
        self.assertEqual(len(self.list(self.admin).data), 2)
        self.assertEqual(len(self.list(self.door).data), 2)

    def test_a_leader_sees_a_whole_vakt_package_on_a_vakt_they_lead(self):
        reply = self.api(self.admin).post("/api/work-packages/", {"shift_ids": [self.shift.pk], "title": "Hele vakten"}, format="json")
        self.assertEqual([p["id"] for p in self.list(self.leader).data], [reply.data["id"]])
        self.assertEqual(self.list(self.leader2).data[0]["id"], reply.data["id"])  # leads Vertskap on that vakt

    def test_volunteers_see_nothing_and_cannot_read_one_by_id(self):
        package = self.package()
        self.assertEqual(self.list(self.kari).data, [])
        self.assertEqual(self.api(self.kari).get(f"/api/work-packages/{package.pk}/").status_code, 404)
        self.assertEqual(self.api(self.leader2).get(f"/api/work-packages/{package.pk}/").status_code, 404)  # not their oppgave

    def test_the_list_asks_for_an_event(self):
        self.assertEqual(self.api(self.admin).get("/api/work-packages/").status_code, 404)

    def test_no_contact_details_in_the_reply(self):
        self.package(owner=self.leader2.pk)
        text = str(self.list(self.admin).data)
        for private in ("leader2@example.com", "kari@example.com", "99911122"):
            self.assertNotIn(private, text)

    def test_listing_does_not_ask_the_database_per_package(self):
        for n in range(10):
            self.package(shifts=[self.shift, self.next_shift], title=f"Pakke {n}", tasks=["a", "b", "c"])
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(len(self.list(self.admin).data), 10)
        self.assertLess(len(queries), 12)  # a handful, not one per package


class Ticking(WorkBase):
    def test_ticking_gives_progress_and_who_did_it_and_unticking_takes_it_back(self):
        package = self.package(tasks=["Sette ut bord", "Dekke bord"])
        first, second = [t["id"] for t in self.api(self.admin).get(f"/api/work-packages/{package.pk}/").data["tasks"]]
        reply = self.api(self.leader).patch(f"/api/work-tasks/{first}/", {"done": True}, format="json")
        self.assertEqual((reply.status_code, reply.data["done"], reply.data["done_by_name"]), (200, True, "Leader"))
        self.assertEqual(self.api(self.leader).get(f"/api/work-packages/{package.pk}/").data["status"], "in_progress")
        self.api(self.leader).patch(f"/api/work-tasks/{second}/", {"done": True}, format="json")
        data = self.api(self.leader).get(f"/api/work-packages/{package.pk}/").data
        self.assertEqual((data["status"], data["done_count"], data["task_count"]), ("done", 2, 2))
        reply = self.api(self.leader).patch(f"/api/work-tasks/{second}/", {"done": False}, format="json")
        self.assertEqual((reply.data["done"], reply.data["done_by_name"]), (False, None))

    def test_who_may_tick_and_who_may_edit(self):
        package = self.package(tasks=["Sette ut bord"], owner=self.leader2.pk)  # owner leads another oppgave
        task = package.tasks.get()
        url = f"/api/work-tasks/{task.pk}/"
        self.assertEqual(self.api(self.leader2).patch(url, {"done": True}, format="json").status_code, 200)  # the owner may tick
        self.assertEqual(self.api(self.leader2).patch(url, {"title": "Annet"}, format="json").status_code, 403)  # but not edit
        self.assertEqual(self.api(self.leader2).delete(url).status_code, 403)
        self.assertEqual(self.api(self.leader).patch(url, {"title": "Sette ut 20 bord"}, format="json").status_code, 200)
        for who in (self.kari, self.stranger):
            self.assertEqual(self.api(who).patch(url, {"done": False}, format="json").status_code, 404, who.first_name)
        self.assertEqual(self.api(self.leader).delete(url).status_code, 204)

    def test_a_leader_of_another_oppgave_cannot_tick_it_unless_it_is_a_whole_vakt_package(self):
        package = self.package(tasks=["x"])
        self.assertEqual(self.api(self.leader2).patch(f"/api/work-tasks/{package.tasks.get().pk}/", {"done": True}, format="json").status_code, 404)
        whole = self.api(self.admin).post("/api/work-packages/", {"shift_ids": [self.shift.pk], "title": "Hele vakten", "tasks": ["y"]}, format="json")
        task = WorkPackage.objects.get(pk=whole.data["id"]).tasks.get()
        self.assertEqual(self.api(self.leader2).patch(f"/api/work-tasks/{task.pk}/", {"done": True}, format="json").status_code, 200)

    def test_adding_tasks(self):
        package = self.package(tasks=["a"])
        reply = self.api(self.leader).post(f"/api/work-packages/{package.pk}/tasks/", {"title": "b", "instructions": "se bildet"}, format="json")
        self.assertEqual((reply.status_code, reply.data["position"]), (201, 1))
        self.assertEqual(self.api(self.leader).post(f"/api/work-packages/{package.pk}/tasks/", {"title": " "}, format="json").status_code, 400)
        self.assertEqual(self.api(self.leader2).post(f"/api/work-packages/{package.pk}/tasks/", {"title": "c"}, format="json").status_code, 404)


class Changing(WorkBase):
    def test_carrying_it_over_to_the_next_vakt_is_adding_a_vakt(self):
        package = self.package()
        reply = self.api(self.leader).patch(f"/api/work-packages/{package.pk}/", {"shift_ids": [self.shift.pk, self.next_shift.pk]}, format="json")
        self.assertEqual((reply.status_code, [s["title"] for s in reply.data["shifts"]]), (200, ["Vakt 8", "Vakt 9"]))
        self.assertEqual(self.api(self.leader).patch(f"/api/work-packages/{package.pk}/", {"shift_ids": []}, format="json").status_code, 400)

    def test_a_leader_cannot_hand_a_package_to_an_oppgave_they_do_not_lead(self):
        package = self.package()
        reply = self.api(self.leader).patch(f"/api/work-packages/{package.pk}/", {"skill": self.vertskap.pk}, format="json")
        self.assertEqual(reply.status_code, 403)
        package.refresh_from_db()
        self.assertEqual(package.skill, self.kjokken)
        self.assertEqual(self.api(self.leader).patch(f"/api/work-packages/{package.pk}/", {"title": "Nytt navn"}, format="json").status_code, 200)

    def test_deleting(self):
        package = self.package()
        self.assertEqual(self.api(self.leader2).delete(f"/api/work-packages/{package.pk}/").status_code, 404)
        self.assertEqual(self.api(self.leader).delete(f"/api/work-packages/{package.pk}/").status_code, 204)
        self.assertEqual(WorkPackage.objects.count(), 0)


class State(WorkBase):
    def test_late_when_the_last_vakt_is_over_and_it_is_not_done(self):
        past = self.vakt("Vakt 1", self.today - datetime.timedelta(days=3))
        package = self.package(shifts=[past], tasks=["a"])
        self.assertTrue(self.api(self.admin).get(f"/api/work-packages/{package.pk}/").data["late"])
        package.tasks.update(done_at=datetime.datetime.now(datetime.timezone.utc))
        self.assertFalse(self.api(self.admin).get(f"/api/work-packages/{package.pk}/").data["late"])
        coming = self.package(title="Senere", tasks=["a"])
        self.assertFalse(self.api(self.admin).get(f"/api/work-packages/{coming.pk}/").data["late"])

    def test_a_deadline_before_an_ordinary_vakt_starts_is_that_same_day(self):
        # «Ferdig innen 12:00» on a 13:00-18:00 vakt: done before it opens, not «after midnight».
        yesterday = self.vakt("Vakt 2", self.today - datetime.timedelta(days=1))
        yesterday.start_time, yesterday.end_time = datetime.time(13), datetime.time(18)
        yesterday.save()
        package = self.package(shifts=[yesterday], due_time="12:00", tasks=["a"])
        due = self.api(self.admin).get(f"/api/work-packages/{package.pk}/").data["due_at"]
        self.assertEqual((due.date(), due.hour), (yesterday.date, 12))
        self.assertTrue(self.api(self.admin).get(f"/api/work-packages/{package.pk}/").data["late"])

    def test_a_deadline_after_midnight_on_a_vakt_that_runs_past_midnight_is_the_next_day(self):
        night = self.vakt("Nattvakt", self.later)
        night.start_time, night.end_time = datetime.time(18), datetime.time(2)
        night.save()
        package = self.package(shifts=[night], due_time="01:00", tasks=["a"])
        due = self.api(self.admin).get(f"/api/work-packages/{package.pk}/").data["due_at"]
        self.assertEqual((due.date(), due.hour), (self.later + datetime.timedelta(days=1), 1))
        self.assertFalse(self.api(self.admin).get(f"/api/work-packages/{package.pk}/").data["late"])

    def test_a_package_spanning_a_coming_vakt_is_not_late_even_if_its_first_vakt_is_over(self):
        past = self.vakt("Vakt 1", self.today - datetime.timedelta(days=3))
        package = self.package(shifts=[past, self.shift], tasks=["a"])
        self.assertFalse(self.api(self.admin).get(f"/api/work-packages/{package.pk}/").data["late"])

    def test_nobody_answers_for_it_when_there_is_no_owner_and_no_leader(self):
        led = self.package()
        self.assertFalse(self.api(self.admin).get(f"/api/work-packages/{led.pk}/").data["unowned"])
        unled = self.package(skill=self.vertskap.pk, title="Pynte")
        self.hosting.leaders.clear()
        self.assertTrue(self.api(self.admin).get(f"/api/work-packages/{unled.pk}/").data["unowned"])
        owned = self.package(skill=self.vertskap.pk, title="Pynte mer", owner=self.door.pk)
        self.assertFalse(self.api(self.admin).get(f"/api/work-packages/{owned.pk}/").data["unowned"])

    def test_responsible_is_the_owner_else_the_oppgaves_leaders(self):
        package = self.package(shifts=[self.shift, self.next_shift])
        names = [p["name"] for p in self.api(self.admin).get(f"/api/work-packages/{package.pk}/").data["responsible"]]
        self.assertEqual(names, ["Leader"])  # the same leader on both vakter, listed once
        package.owner = self.door
        package.save()
        names = [p["name"] for p in self.api(self.admin).get(f"/api/work-packages/{package.pk}/").data["responsible"]]
        self.assertEqual(names, ["Door"])


class CopyingFromLastYear(WorkBase):
    def setUp(self):
        super().setUp()
        self.old = make_event(title="Jul 2025", created_by=self.admin, is_active=False)
        self.old_shift = self.old.shifts.create(title="Vakt 8", date=self.later - datetime.timedelta(days=365), start_time=datetime.time(8), end_time=datetime.time(16), created_by=self.admin)
        self.old_gone = self.old.shifts.create(title="Vakt 99", date=self.later - datetime.timedelta(days=364), start_time=datetime.time(8), end_time=datetime.time(16), created_by=self.admin)
        old = WorkPackage.objects.create(event=self.old, skill=self.kjokken, title="Opprigg", area="Mat", owner=self.leader2, due_time=datetime.time(12))
        old.shifts.set([self.old_shift])
        old.tasks.create(title="Sette ut bord", instructions="20 stk", position=0, done_at=datetime.datetime.now(datetime.timezone.utc), done_by=self.leader)
        lost = WorkPackage.objects.create(event=self.old, title="Bare i fjor")
        lost.shifts.set([self.old_gone])

    def copy(self, who=None, source=None):
        return self.api(who or self.admin).post(f"/api/events/{self.event.pk}/work-packages/copy/", {"from_event": (source or self.old).pk}, format="json")

    def test_copies_onto_vakter_with_the_same_title_without_progress_or_owner(self):
        reply = self.copy()
        self.assertEqual((reply.status_code, reply.data), (200, {"copied": 1, "skipped": 1}))
        new = WorkPackage.objects.get(event=self.event)
        self.assertEqual((new.title, new.area, new.skill, new.due_time, new.owner), ("Opprigg", "Mat", self.kjokken, datetime.time(12), None))
        self.assertEqual(list(new.shifts.all()), [self.shift])
        task = new.tasks.get()
        self.assertEqual((task.title, task.instructions, task.done_at, task.done_by), ("Sette ut bord", "20 stk", None, None))
        self.assertEqual(WorkPackage.objects.filter(event=self.old).count(), 2)  # last year's are untouched

    def test_copying_twice_adds_nothing(self):
        self.copy()
        self.assertEqual(self.copy().data, {"copied": 0, "skipped": 2})
        self.assertEqual(WorkPackage.objects.filter(event=self.event).count(), 1)

    def test_admins_only_and_from_another_event(self):
        self.assertEqual(self.copy(who=self.door).status_code, 403)  # Koordinator runs the door but is not an admin
        self.assertEqual(self.copy(who=self.leader).status_code, 403)
        self.assertEqual(self.copy(source=self.event).status_code, 400)
        self.assertEqual(self.api(self.admin).post(f"/api/events/{self.event.pk}/work-packages/copy/", {"from_event": 99999}, format="json").status_code, 404)
