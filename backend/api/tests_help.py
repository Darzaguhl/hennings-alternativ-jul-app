from django.utils import timezone

from .models import Assignment, EventCheckIn, HelpMove, HelpRequest
from .tests import make_slot
from .tests_staffing import StaffingBase


class HelpBase(StaffingBase):
    """Vakt today. Kjøkken (leader: leader) asks; Vertskap (leader: other) has people to spare."""

    def setUp(self):
        super().setUp()
        self.shift.date = timezone.localdate()
        self.shift.save()
        self.other = self.person("other")
        self.hosting.leaders.add(self.other)
        self.kitchen.capacity = None
        self.kitchen.min_count = 2
        self.kitchen.save()
        self.hosting.skill.priority = "reducible"
        self.hosting.skill.save()
        self.crowd = [self.person(f"gjest{i}") for i in range(3)]
        for user in self.crowd:
            self.arrive(user, self.hosting)

    def arrive(self, user, slot=None):
        EventCheckIn.objects.create(event=self.event, shift=self.shift, user=user, date=self.shift.date)
        if slot:
            Assignment.objects.create(event=self.event, shift=self.shift, oppgave_slot=slot, user=user)

    def ask(self, who, slot=None, needed=2, **extra):
        self.client.force_authenticate(user=who)
        return self.client.post(
            f"/api/events/{self.event.id}/help/", {"slot": (slot or self.kitchen).id, "needed": needed, **extra}, format="json"
        )

    def send(self, who, request, user):
        self.client.force_authenticate(user=who)
        return self.client.post(f"/api/events/{self.event.id}/help/{request.id}/send/", {"user_id": user.id}, format="json")

    def live(self, who):
        self.client.force_authenticate(user=who)
        return self.client.get(f"/api/events/{self.event.id}/live/?shift={self.shift.id}").data["live"]


class AskingTests(HelpBase):
    def test_a_leader_asks_for_their_own_oppgave(self):
        reply = self.ask(self.leader, needed=2, note="Kø ved inngangen")
        self.assertEqual(reply.status_code, 201)
        ask = HelpRequest.objects.get()
        self.assertEqual((ask.oppgave_slot, ask.needed, ask.note, ask.requested_by), (self.kitchen, 2, "Kø ved inngangen", self.leader))

    def test_staff_may_ask_for_any_oppgave_but_another_leader_may_not(self):
        self.assertEqual(self.ask(self.other, self.kitchen).status_code, 403)
        self.assertEqual(self.ask(self.stranger, self.kitchen).status_code, 403)
        self.assertEqual(self.ask(self.door, self.kitchen).status_code, 201)

    def test_the_number_must_make_sense(self):
        for bad in (0, -1, 51, "mange", None):
            self.assertEqual(self.ask(self.leader, needed=bad).status_code, 400, bad)
        self.assertEqual(HelpRequest.objects.count(), 0)

    def test_hva_som_helst_cannot_ask(self):
        flexible = make_slot(self.shift, skill_name="Hva som helst")
        flexible.skill.is_flexible = True
        flexible.skill.save()
        self.assertEqual(self.ask(self.admin, flexible).status_code, 400)

    def test_asking_again_changes_the_open_request_and_counts_those_already_sent(self):
        self.ask(self.leader, needed=1)
        ask = HelpRequest.objects.get()
        # Sending one closes a request for one; asking again opens a new one.
        self.assertEqual(self.send(self.other, ask, self.crowd[0]).status_code, 200)
        self.assertFalse(HelpRequest.objects.get().is_open)
        self.ask(self.leader, needed=2)
        self.assertEqual(HelpRequest.objects.count(), 2)
        again = self.ask(self.leader, needed=3, note="Mer")
        self.assertEqual(again.status_code, 201)
        self.assertEqual(HelpRequest.objects.count(), 2)
        self.assertEqual(HelpRequest.objects.filter(closed_at__isnull=True).get().needed, 3)


class SuggestionTests(HelpBase):
    def test_the_live_view_lists_requests_with_who_can_be_spared(self):
        self.ask(self.leader, needed=2)
        live = self.live(self.leader)
        [ask] = live["help"]
        self.assertEqual((ask["name"], ask["needed"], ask["left"], ask["mine"]), ("Kjøkken", 2, 2, True))
        # Vertskap has three there and no minimum on it: all three could go.
        [vertskap] = ask["suggestions"]["stations"]
        self.assertEqual((vertskap["name"], vertskap["spare"], vertskap["below_minimum"]), ("Vertskap", 3, False))
        self.assertEqual(ask["suggestions"]["waiting"], 0)
        self.assertTrue(next(s for s in live["stations"] if s["name"] == "Kjøkken")["asking"])

    def test_waiting_arrivals_are_counted(self):
        self.arrive(self.person("venter"))
        self.ask(self.leader)
        self.assertEqual(self.live(self.admin)["help"][0]["suggestions"]["waiting"], 1)

    def test_least_important_first_and_below_minimum_only_from_less_important_oppgaver(self):
        nurse = make_slot(self.shift, skill_name="Helse")
        nurse.skill.priority = "critical"
        nurse.skill.save()
        self.standard(nurse, minimum=2, target=3)
        security = make_slot(self.shift, skill_name="Sikkerhet", min_count=2)
        for slot, n in ((nurse, 2), (security, 3)):
            for i in range(n):
                self.arrive(self.person(f"{slot.skill.name}{i}".lower()), slot)
        self.hosting.min_count = 3  # Vertskap at its minimum: nothing to spare, but it is reducible
        self.hosting.save()
        self.ask(self.leader)
        names = [(s["name"], s["spare"], s["below_minimum"]) for s in self.live(self.admin)["help"][0]["suggestions"]["stations"]]
        # Sikkerhet (viktig, 1 over minimum) can spare one; Helse (critical, at minimum) is not asked;
        # Vertskap (reducible, at minimum) can be dipped into, flagged.
        self.assertEqual(names, [("Sikkerhet", 1, False), ("Vertskap", 0, True)])

    def test_someone_who_cannot_see_the_vakt_sees_no_requests(self):
        self.ask(self.leader)
        self.client.force_authenticate(user=self.stranger)
        self.assertEqual(self.client.get(f"/api/events/{self.event.id}/live/").status_code, 403)


class SendingTests(HelpBase):
    def setUp(self):
        super().setUp()
        self.ask(self.leader, needed=2)
        self.request = HelpRequest.objects.get()

    def where(self, user):
        return Assignment.objects.get(shift=self.shift, user=user).oppgave_slot

    def test_the_donors_leader_sends_a_person_across(self):
        reply = self.send(self.other, self.request, self.crowd[0])
        self.assertEqual((reply.status_code, reply.data), (200, {"sent": 1, "open": True}))
        self.assertEqual(self.where(self.crowd[0]), self.kitchen)
        move = HelpMove.objects.get()
        self.assertEqual((move.user, move.from_slot, move.sent_by), (self.crowd[0], self.hosting, self.other))

    def test_the_request_closes_when_enough_have_come(self):
        self.send(self.other, self.request, self.crowd[0])
        reply = self.send(self.other, self.request, self.crowd[1])
        self.assertEqual(reply.data, {"sent": 2, "open": False})
        self.assertEqual(self.send(self.other, self.request, self.crowd[2]).status_code, 400)
        self.assertEqual(self.live(self.admin)["help"], [])

    def test_a_leader_cannot_send_people_from_an_oppgave_they_do_not_lead(self):
        stranger_slot = make_slot(self.shift, skill_name="Oppvask")
        guest = self.person("oppvasker")
        self.arrive(guest, stranger_slot)
        self.assertEqual(self.send(self.other, self.request, guest).status_code, 403)
        self.assertEqual(self.where(guest), stranger_slot)
        # An admin can.
        self.assertEqual(self.send(self.admin, self.request, guest).status_code, 200)

    def test_only_staff_send_those_waiting_with_no_oppgave(self):
        waiting = self.person("venter")
        self.arrive(waiting)
        self.assertEqual(self.send(self.other, self.request, waiting).status_code, 403)
        self.assertEqual(self.send(self.door, self.request, waiting).status_code, 200)
        self.assertEqual(self.where(waiting), self.kitchen)
        self.assertEqual(HelpMove.objects.get().from_slot, None)

    def test_someone_who_has_not_arrived_cannot_be_sent(self):
        late = self.person("sen")
        Assignment.objects.create(event=self.event, shift=self.shift, oppgave_slot=self.hosting, user=late)
        self.assertEqual(self.send(self.other, self.request, late).status_code, 400)
        self.assertEqual(self.send(self.door, self.request, self.person("aldri")).status_code, 400)

    def test_not_to_a_full_oppgave_nor_to_the_one_they_are_already_on(self):
        self.kitchen.capacity = 1
        self.kitchen.save()
        kitchen_hand = self.person("kokk")
        self.arrive(kitchen_hand, self.kitchen)
        self.assertEqual(self.send(self.other, self.request, self.crowd[0]).status_code, 400)
        self.assertEqual(self.send(self.leader, self.request, kitchen_hand).status_code, 400)

    def test_a_stranger_cannot_answer_and_a_closed_request_stays_closed(self):
        self.assertEqual(self.send(self.stranger, self.request, self.crowd[0]).status_code, 403)
        self.client.force_authenticate(user=self.leader)
        self.client.post(f"/api/events/{self.event.id}/help/{self.request.id}/close/")
        self.assertEqual(self.send(self.other, self.request, self.crowd[0]).status_code, 400)

    def test_when_the_event_asks_for_station_check_in_they_must_say_they_are_there_again(self):
        self.event.station_checkin = True
        self.event.save()
        Assignment.objects.filter(user=self.crowd[0]).update(on_station_at=timezone.now())
        self.send(self.other, self.request, self.crowd[0])
        self.assertIsNone(Assignment.objects.get(user=self.crowd[0]).on_station_at)


class ClosingTests(HelpBase):
    def test_who_may_close(self):
        self.ask(self.leader)
        ask = HelpRequest.objects.get()
        for who in (self.other, self.stranger):
            self.client.force_authenticate(user=who)
            self.assertEqual(self.client.post(f"/api/events/{self.event.id}/help/{ask.id}/close/").status_code, 403)
        self.client.force_authenticate(user=self.leader)
        self.assertEqual(self.client.post(f"/api/events/{self.event.id}/help/{ask.id}/close/").status_code, 200)
        self.assertFalse(HelpRequest.objects.get().is_open)


class RankTests(HelpBase):
    def test_within_a_level_the_higher_rank_number_gives_first(self):
        # Garderobe and Vertskap are both reducible and both have people above their minimum.
        gardrobe = make_slot(self.shift, skill_name="Garderobe", min_count=1)
        gardrobe.skill.priority, gardrobe.skill.rank = "reducible", 5
        gardrobe.skill.save()
        self.hosting.skill.rank = 6
        self.hosting.skill.save()
        for name in ("g1", "g2"):
            self.arrive(self.person(name), gardrobe)
        self.ask(self.leader)
        names = [s["name"] for s in self.live(self.admin)["help"][0]["suggestions"]["stations"]]
        self.assertEqual(names[:2], ["Vertskap", "Garderobe"])
        self.hosting.skill.rank = 4
        self.hosting.skill.save()
        names = [s["name"] for s in self.live(self.admin)["help"][0]["suggestions"]["stations"]]
        self.assertEqual(names[:2], ["Garderobe", "Vertskap"])
