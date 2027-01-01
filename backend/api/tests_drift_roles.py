"""Who may act on the oppgaver on the night: eier, admin and koordinator on all of them, a leder only on the
ones they lead (they see the rest)."""

import datetime

from django.utils import timezone

from .models import Assignment, FloorRequest, HelpRequest, Membership
from .tests_floor import FloorBase


class RolesBase(FloorBase):
    def setUp(self):
        super().setUp()
        # Runs the event, leads no oppgave.
        self.onlooker = self.member("onlooker", Membership.ROLE_LEDER)
        self.bo = self.person("bo")
        self.arrive(self.bo, self.kitchen)

    def member(self, name, role):
        user = self.person(name)
        Membership.objects.create(event=self.event, user=user, role=role)
        return user

    def post(self, who, path, data=None):
        self.client.force_authenticate(user=who)
        return self.client.post(path, data or {}, format="json")

    def event_url(self, tail):
        return f"/api/events/{self.event.id}/{tail}"

    def place(self, who, user, slot):
        return self.post(who, f"/api/shifts/{self.shift.id}/place/", {"user_ids": [user.id], "slot": slot and slot.id})


class ALederLooksOnTests(RolesBase):
    def test_sees_everyone_and_every_request_but_may_not_answer(self):
        self.want(self.anne)
        shown = self.live(self.onlooker)
        self.assertEqual((shown["sees_all"], shown["staff"]), (True, False))
        self.assertTrue(all("people" in s and not s["mine"] for s in shown["stations"]))
        self.assertEqual([r["can_answer"] for r in shown["requests"]], [False])

    def test_is_refused_everywhere_an_oppgave_is_changed(self):
        asked = self.want(self.anne).data["id"]
        help_id = self.ask(self.leader).data["id"]
        walk_in = self.person("walkin")
        self.arrive(walk_in)
        for reply in (
            self.do(self.onlooker, asked, "approve"),
            self.post(self.onlooker, self.event_url("floor/"), {"shift": self.shift.id, "kind": "pause", "user_id": self.bo.id}),
            self.ask(self.onlooker, self.hosting),
            self.post(self.onlooker, self.event_url(f"help/{help_id}/send/"), {"user_id": self.crowd[0].id}),
            self.post(self.onlooker, self.event_url(f"help/{help_id}/close/")),
            self.post(self.onlooker, self.event_url("assign/"), {"user_id": walk_in.id, "oppgave_slot_id": self.hosting.id}),
            self.place(self.onlooker, walk_in, self.hosting),
            self.place(self.onlooker, self.bo, self.hosting),
            self.place(self.onlooker, self.bo, None),
            self.post(self.onlooker, f"/api/shifts/{self.shift.id}/apply-suggestion/",
                      {"placements": [{"user_id": walk_in.id, "slot": self.hosting.id}]}),
        ):
            self.assertEqual(reply.status_code, 403, reply.data)
        self.client.force_authenticate(user=self.onlooker)
        self.assertEqual(self.client.get(f"/api/shifts/{self.shift.id}/suggest/").status_code, 403)
        self.assertEqual(FloorRequest.objects.get().status, "waiting")
        self.assertIsNone(HelpRequest.objects.get().closed_at)
        self.assertEqual(Assignment.objects.get(user=self.bo).oppgave_slot, self.kitchen)

    def test_may_not_mark_others_at_their_station(self):
        self.event.station_checkin = True
        self.event.save()
        reply = self.post(self.onlooker, f"/api/shifts/{self.shift.id}/on-station/", {"user_ids": [self.bo.id]})
        self.assertEqual(reply.status_code, 403)

    def test_still_checks_people_in_and_reports_hendelser(self):
        late = self.person("late")
        self.assertIn(self.post(self.onlooker, self.event_url("checkin/"), {"user_id": late.id}).status_code, (200, 201, 202))
        reply = self.post(
            self.onlooker, self.event_url("incidents/"), {"shift": self.shift.id, "kind": "other", "text": "Vått gulv"}
        )
        self.assertEqual(reply.status_code, 201, reply.data)

    def test_the_event_says_which_role_one_has(self):
        for who, expected in ((self.onlooker, {"leder"}), (self.leader, {"shift_leader"}), (self.door, {"checkin_staff"}),
                              (self.admin, {"admin", "owner"})):
            self.client.force_authenticate(user=who)
            self.assertIn(self.client.get(self.event_url("")).data["viewer_role"], expected, who)


class ALederWithAnOppgaveTests(RolesBase):
    """«leader» leads Kjøkken; Vertskap is led by «other»."""

    def test_answers_and_moves_their_own_only(self):
        asked = self.want(self.anne).data["id"]
        self.assertTrue(self.live(self.leader)["requests"][0]["can_answer"])
        self.assertEqual(self.do(self.leader, asked, "approve").status_code, 200)
        self.assertEqual(self.place(self.leader, self.bo, None).status_code, 200)
        self.assertEqual(self.place(self.leader, self.crowd[0], None).status_code, 403)
        self.assertEqual(self.ask(self.leader, self.hosting).status_code, 403)


class EierAdminAndKoordinatorTests(RolesBase):
    def test_act_on_any_oppgave(self):
        for who in (self.admin, self.door):
            shown = self.live(who)
            self.assertEqual((shown["sees_all"], shown["staff"]), (True, True))
            self.assertEqual(self.place(who, self.bo, self.hosting).status_code, 200)
            self.assertEqual(self.place(who, self.bo, self.kitchen).status_code, 200)

    def test_a_leder_who_is_also_koordinator_acts_too(self):
        Membership.objects.create(event=self.event, user=self.onlooker, role=Membership.ROLE_CHECKIN_STAFF)
        self.assertEqual(self.place(self.onlooker, self.bo, self.hosting).status_code, 200)


class PlanningBeforehandTests(RolesBase):
    def setUp(self):
        super().setUp()
        self.shift.date = timezone.localdate() + datetime.timedelta(days=7)
        self.shift.save()

    def board(self, who):
        self.client.force_authenticate(user=who)
        return self.client.get(f"/api/shifts/{self.shift.id}/board/")

    def test_a_leder_plans_only_their_own_oppgave(self):
        self.assertEqual(self.board(self.onlooker).status_code, 403)  # leads nothing
        self.assertEqual(self.place(self.onlooker, self.bo, self.hosting).status_code, 403)
        self.assertFalse(self.board(self.leader).data["can_place_anyone"])
        self.assertTrue(self.board(self.door).data["can_place_anyone"])

    def test_only_those_who_run_the_event_publish(self):
        self.assertEqual(self.post(self.onlooker, self.event_url("placements/publish/")).status_code, 403)
        self.assertNotEqual(self.post(self.door, self.event_url("placements/publish/")).status_code, 403)
