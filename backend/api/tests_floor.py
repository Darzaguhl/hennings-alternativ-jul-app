"""«Pause» and «Bytte oppgave» while a vakt is running."""

import datetime
from unittest import mock

from django.utils import timezone

from .erasure import erase_user
from .models import Assignment, FloorRequest, MapItem
from .tests_help import HelpBase


class FloorBase(HelpBase):
    """The vakt is on now. Anne is a volunteer on Kjøkken (leader: leader); Vertskap is led by other."""

    def setUp(self):
        super().setUp()
        now = timezone.localtime()
        self.shift.date = now.date()
        self.shift.start_time, self.shift.end_time = datetime.time(0, 0), datetime.time(23, 59)
        self.shift.save()
        self.hosting.capacity = None
        self.hosting.save()
        self.anne = self.person("anne")
        self.arrive(self.anne, self.kitchen)

    def url(self, tail=""):
        return f"/api/events/{self.event.id}/floor/{tail}"

    def mine(self, who):
        self.client.force_authenticate(user=who)
        return self.client.get(self.url()).data["vakter"]

    def want(self, who, kind="pause", **extra):
        self.client.force_authenticate(user=who)
        return self.client.post(self.url(), {"shift": self.shift.id, "kind": kind, **extra}, format="json")

    def do(self, who, request_id, what):
        self.client.force_authenticate(user=who)
        return self.client.post(self.url(f"{request_id}/{what}/"), format="json")

    def station(self, who, slot):
        return next(s for s in self.live(who)["stations"] if s["id"] == slot.id)


class AskingForAPauseTests(FloorBase):
    def test_the_card_knows_the_oppgave_the_leader_and_where_one_could_move(self):
        vakt = self.mine(self.anne)[0]
        self.assertEqual((vakt["slot"], vakt["skill_name"]), (self.kitchen.id, self.kitchen.skill.name))
        self.assertEqual([t["slot"] for t in vakt["targets"]], [self.hosting.id])
        self.assertIsNone(vakt["request"])

    def test_ask_wait_and_yes(self):
        reply = self.want(self.anne)
        self.assertEqual(reply.status_code, 201)
        asked = reply.data["id"]
        self.assertEqual([r["id"] for r in self.live(self.leader)["requests"]], [asked])
        self.assertEqual(self.do(self.leader, asked, "later").status_code, 200)
        self.assertEqual(self.mine(self.anne)[0]["request"]["status"], "later")
        self.assertEqual(self.station(self.leader, self.kitchen)["on_station"], 1)
        self.assertEqual(self.do(self.leader, asked, "approve").status_code, 200)
        request = self.mine(self.anne)[0]["request"]
        self.assertEqual(request["status"], "approved")
        self.assertIsNotNone(request["back_by"])

    def test_someone_on_pause_does_not_count_until_they_are_back(self):
        asked = self.want(self.anne).data["id"]
        self.do(self.leader, asked, "approve")
        station = self.station(self.leader, self.kitchen)
        self.assertEqual((station["on_station"], station["resting"]), (0, 1))
        self.assertEqual([p["pause_id"] for p in station["people"]], [asked])
        self.assertEqual(self.do(self.anne, asked, "end").status_code, 200)
        station = self.station(self.leader, self.kitchen)
        self.assertEqual((station["on_station"], station["resting"]), (1, 0))
        self.assertIsNone(self.mine(self.anne)[0]["request"])

    def test_taking_it_back(self):
        asked = self.want(self.anne).data["id"]
        self.assertEqual(self.do(self.anne, asked, "end").data["status"], "cancelled")
        self.assertEqual(self.live(self.leader)["requests"], [])
        self.assertEqual(self.do(self.leader, asked, "approve").status_code, 400)

    def test_asking_again_at_once_does_not_alert_the_leader_twice(self):
        with mock.patch("api.floor.push.notify") as notify:
            first = self.want(self.anne).data["id"]
            self.do(self.anne, first, "end")
            self.want(self.anne)
        self.assertEqual([[u.pk for u in call.args[0]] for call in notify.call_args_list], [[self.leader.pk], []])

    def test_only_one_at_a_time(self):
        self.want(self.anne)
        self.assertEqual(self.want(self.anne).status_code, 400)

    def test_only_someone_who_is_at_the_vakt_with_an_oppgave(self):
        self.assertEqual(self.want(self.stranger).status_code, 400)
        late = self.person("late")
        # Put on the vakt, but not there yet.
        Assignment.objects.create(event=self.event, shift=self.shift, oppgave_slot=self.kitchen, user=late)
        self.assertEqual(self.want(late).status_code, 400)
        self.assertEqual(self.mine(late), [])

    def test_not_when_the_vakt_is_not_on(self):
        self.shift.date = timezone.localdate() - datetime.timedelta(days=2)
        self.shift.save()
        self.assertEqual(self.want(self.anne).status_code, 400)
        self.assertEqual(self.mine(self.anne), [])


class WhoAnswersTests(FloorBase):
    def test_the_oppgaves_leader_and_door_staff_may_but_not_another_leader_or_the_volunteer(self):
        asked = self.want(self.anne).data["id"]
        for who in (self.other, self.stranger, self.anne):
            self.assertEqual(self.do(who, asked, "approve").status_code, 403, who)
        self.assertEqual(self.do(self.door, asked, "approve").status_code, 200)

    def test_only_those_who_may_answer_see_it_on_live(self):
        self.want(self.anne, note="")
        self.assertEqual(len(self.live(self.leader)["requests"]), 1)
        self.assertEqual(len(self.live(self.door)["requests"]), 1)
        self.assertEqual(self.live(self.other)["requests"], [])

    def test_a_leader_sets_a_pause_without_being_asked(self):
        reply = self.want(self.leader, user_id=self.anne.id)
        self.assertEqual(reply.status_code, 201)
        self.assertEqual(reply.data["status"], "approved")
        self.assertTrue(self.mine(self.anne)[0]["request"]["by_leader"])
        self.assertEqual(self.do(self.leader, reply.data["id"], "end").status_code, 200)
        self.assertEqual(self.station(self.leader, self.kitchen)["resting"], 0)

    def test_not_a_leader_of_another_oppgave_or_a_volunteer(self):
        for who in (self.other, self.stranger, self.anne):
            self.assertEqual(self.want(who, user_id=self.anne.id).status_code, 403, who)
        self.assertEqual(FloorRequest.objects.count(), 0)

    def test_a_leader_can_not_end_a_request_that_is_not_a_pause(self):
        asked = self.want(self.anne).data["id"]
        self.assertEqual(self.do(self.leader, asked, "end").status_code, 403)

    def test_a_request_from_another_event_is_not_found(self):
        asked = self.want(self.anne).data["id"]
        FloorRequest.objects.filter(pk=asked).update(event=self.other_event())
        self.assertEqual(self.do(self.leader, asked, "approve").status_code, 404)

    def other_event(self):
        from .tests import make_event

        return make_event(created_by=self.leader, title="Annet")


class SwappingTests(FloorBase):
    def test_approving_moves_them_and_ends_the_request(self):
        asked = self.want(self.anne, "swap", to_slot=self.hosting.id, note="  Står tungt  ").data["id"]
        shown = self.live(self.leader)["requests"][0]
        self.assertEqual((shown["to_slot"], shown["note"]), (self.hosting.id, "Står tungt"))
        self.assertEqual(self.do(self.leader, asked, "approve").status_code, 200)
        placement = Assignment.objects.get(shift=self.shift, user=self.anne)
        self.assertEqual((placement.oppgave_slot, placement.confirmed_by), (self.hosting, self.leader))
        vakt = self.mine(self.anne)[0]
        self.assertEqual((vakt["slot"], vakt["moved"], vakt["request"]), (self.hosting.id, True, None))
        # Having moved, they can ask the new leader for a pause.
        self.assertEqual(self.want(self.anne).status_code, 201)
        self.assertEqual(len(self.live(self.other)["requests"]), 1)

    def test_no_is_shown_until_read_and_does_not_block_a_new_request(self):
        asked = self.want(self.anne, "swap", to_slot=self.hosting.id).data["id"]
        self.assertEqual(self.do(self.leader, asked, "deny").status_code, 200)
        self.assertEqual(self.mine(self.anne)[0]["request"]["status"], "denied")
        self.assertEqual(self.want(self.anne).status_code, 201)
        self.assertEqual(FloorRequest.objects.get(pk=asked).status, "denied")

    def test_only_another_oppgave_on_the_vakt_with_room(self):
        self.assertEqual(self.want(self.anne, "swap", to_slot=self.kitchen.id).status_code, 400)
        self.assertEqual(self.want(self.anne, "swap").status_code, 400)
        self.hosting.capacity = 3
        self.hosting.save()
        self.assertEqual(self.mine(self.anne)[0]["targets"], [])
        self.assertEqual(self.want(self.anne, "swap", to_slot=self.hosting.id).status_code, 400)

    def test_full_by_the_time_the_leader_answers(self):
        asked = self.want(self.anne, "swap", to_slot=self.hosting.id).data["id"]
        self.hosting.capacity = 3
        self.hosting.save()
        reply = self.do(self.leader, asked, "approve")
        self.assertEqual(reply.status_code, 400)
        self.assertIn("full", reply.data["detail"])
        self.assertEqual(Assignment.objects.get(shift=self.shift, user=self.anne).oppgave_slot, self.kitchen)

    def test_wait_is_for_pauses_and_no_for_swaps(self):
        swap = self.want(self.anne, "swap", to_slot=self.hosting.id).data["id"]
        self.assertEqual(self.do(self.leader, swap, "later").status_code, 400)
        self.do(self.anne, swap, "end")
        pause = self.want(self.anne).data["id"]
        self.assertEqual(self.do(self.leader, pause, "deny").status_code, 400)


class ChangingSpotTests(FloorBase):
    def test_ask_yes_and_nothing_moves(self):
        asked = self.want(self.anne, "rotate", note="  Tørking  ").data["id"]
        shown = self.live(self.leader)["requests"][0]
        self.assertEqual((shown["kind"], shown["note"], shown["to_slot"]), ("rotate", "Tørking", None))
        self.assertEqual(self.do(self.leader, asked, "approve").status_code, 200)
        request = self.mine(self.anne)[0]["request"]
        self.assertEqual((request["status"], request["note"], request["back_by"]), ("approved", "Tørking", None))
        self.assertEqual(Assignment.objects.get(shift=self.shift, user=self.anne).oppgave_slot, self.kitchen)
        station = self.station(self.leader, self.kitchen)
        self.assertEqual((station["on_station"], station["resting"]), (1, 0))
        self.assertEqual(self.do(self.anne, asked, "end").data["status"], "approved")
        self.assertIsNone(self.mine(self.anne)[0]["request"])

    def test_wait_and_no(self):
        asked = self.want(self.anne, "rotate").data["id"]
        self.assertEqual(self.do(self.leader, asked, "later").data["status"], "later")
        self.assertEqual(self.do(self.leader, asked, "deny").data["status"], "denied")

    def test_an_unread_yes_does_not_block_and_stays_a_yes(self):
        asked = self.want(self.anne, "rotate").data["id"]
        self.do(self.leader, asked, "approve")
        self.assertEqual(self.want(self.leader, user_id=self.anne.id).status_code, 201)
        self.assertEqual(FloorRequest.objects.get(pk=asked).status, "approved")

    def test_only_the_oppgaves_leader_or_staff(self):
        asked = self.want(self.anne, "rotate").data["id"]
        self.assertEqual(self.do(self.other, asked, "approve").status_code, 403)


class ChangingWithSomeoneTests(FloorBase):
    """Bo stands on «Kaffe»; Anne wants it."""

    def setUp(self):
        super().setUp()
        self.kitchen.capacity = None
        self.kitchen.save()
        self.bo = self.person("bo")
        self.arrive(self.bo, self.kitchen)
        for key, name in (("a", "Kaffe"), ("b", "Varm mat")):
            MapItem.objects.create(
                event=self.event, kind="places", key=key,
                data={"kind": "vakt", "name": name, "oppgave": self.kitchen.skill.name},
            )

    def swap_with_bo(self):
        return self.want(self.anne, "rotate", note="Kaffe", mate=self.bo.id)

    def test_the_spots_are_the_maps_and_the_teammates_those_on_the_oppgave(self):
        vakt = self.mine(self.anne)[0]
        self.assertEqual(vakt["spots"], ["Kaffe", "Varm mat"])
        self.assertEqual([m["id"] for m in vakt["teammates"]], [self.bo.id])

    def test_only_a_spot_on_the_map_and_only_a_teammate(self):
        self.assertEqual(self.want(self.anne, "rotate", note="Taket").status_code, 400)
        self.assertEqual(self.want(self.anne, "rotate", note="Kaffe", mate=self.crowd[0].id).status_code, 400)
        self.assertEqual(self.want(self.anne, "rotate", note="Kaffe", mate=self.anne.id).status_code, 400)

    def test_the_other_one_first_then_the_leader(self):
        reply = self.swap_with_bo()
        self.assertEqual((reply.status_code, reply.data["status"]), (201, "mate"))
        asked = reply.data["id"]
        self.assertEqual(self.mine(self.bo)[0]["with_me"]["status"], "mate")
        self.assertEqual(self.do(self.leader, asked, "approve").status_code, 400)
        shown = self.live(self.leader)["requests"][0]
        self.assertEqual((shown["status"], shown["note"], bool(shown["mate"])), ("mate", "Kaffe", True))
        self.assertEqual(self.do(self.bo, asked, "yes").data["status"], "waiting")
        self.assertEqual(self.mine(self.bo)[0]["with_me"]["status"], "waiting")
        self.assertEqual(self.do(self.leader, asked, "approve").status_code, 200)
        self.assertEqual(self.mine(self.anne)[0]["request"]["status"], "approved")
        # Anne closing hers doesn't hide it from Bo before Bo has read it.
        self.do(self.anne, asked, "end")
        self.assertEqual(self.mine(self.bo)[0]["with_me"]["status"], "approved")
        self.assertEqual(self.do(self.bo, asked, "seen").status_code, 200)
        self.assertIsNone(self.mine(self.bo)[0]["with_me"])

    def test_only_the_one_asked_may_say_yes(self):
        asked = self.swap_with_bo().data["id"]
        for who in (self.anne, self.leader, self.stranger):
            self.assertEqual(self.do(who, asked, "yes").status_code, 403, who)

    def test_the_other_one_says_no(self):
        asked = self.swap_with_bo().data["id"]
        self.assertEqual(self.do(self.bo, asked, "no").data["status"], "denied")
        request = self.mine(self.anne)[0]["request"]
        self.assertTrue(request["mate_said_no"])
        self.assertIsNone(self.mine(self.bo)[0]["with_me"])
        self.assertEqual(self.do(self.leader, asked, "approve").status_code, 400)

    def test_the_leader_may_say_no_without_waiting(self):
        asked = self.swap_with_bo().data["id"]
        self.assertEqual(self.do(self.leader, asked, "deny").data["status"], "denied")
        self.assertIsNone(self.mine(self.bo)[0]["with_me"])

    def test_one_question_at_a_time_to_the_same_person(self):
        self.swap_with_bo()
        cy = self.person("cy")
        self.arrive(cy, self.kitchen)
        self.assertEqual(self.want(cy, "rotate", note="Kaffe", mate=self.bo.id).status_code, 400)

    def test_erasing_the_one_asked_removes_the_request(self):
        self.swap_with_bo()
        erase_user(self.bo)
        self.assertEqual(FloorRequest.objects.count(), 0)


class WithTheRestTests(FloorBase):
    def test_hent_hjelp_does_not_move_someone_on_pause(self):
        self.client.force_authenticate(user=self.leader)
        asking = self.ask(self.leader, needed=2)
        self.assertEqual(asking.status_code, 201)
        from .models import HelpRequest

        resting = self.crowd[0]
        self.want(self.other, user_id=resting.id)
        reply = self.send(self.door, HelpRequest.objects.get(), resting)
        self.assertEqual(reply.status_code, 400)
        self.assertIn("pause", reply.data["detail"])

    def test_erasing_someone_removes_what_they_asked(self):
        self.want(self.anne, "swap", to_slot=self.hosting.id, note="Privat")
        erase_user(self.anne)
        self.assertEqual(FloorRequest.objects.count(), 0)
