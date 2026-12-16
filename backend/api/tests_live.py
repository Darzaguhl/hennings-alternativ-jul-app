import datetime

from django.utils import timezone

from .live import current_shift
from .models import Assignment, EventCheckIn, ShiftSignup
from .tests import make_slot
from .tests_planning import PlanningBase


class CurrentShiftTests(PlanningBase):
    def at(self, shift, hour, minute=0, days=0):
        day = shift.date + datetime.timedelta(days=days)
        return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour, minute)))

    def test_the_running_vakt_else_the_next_else_none(self):
        morning = self.shift  # 08:00-16:00
        night = self.vakt("Nattevakt", self.later)
        night.start_time, night.end_time = datetime.time(22), datetime.time(9)
        night.save()
        shifts = [morning, night]
        self.assertEqual(current_shift(shifts, self.at(morning, 7)), morning)  # next
        self.assertEqual(current_shift(shifts, self.at(morning, 10)), morning)  # running
        self.assertEqual(current_shift(shifts, self.at(night, 23)), night)
        self.assertEqual(current_shift(shifts, self.at(night, 3, days=1)), night)  # past midnight
        self.assertIsNone(current_shift(shifts, self.at(night, 12, days=1)))

    def test_when_two_overlap_the_one_that_started_last_wins(self):
        late = self.vakt("Sen", self.later)
        late.start_time, late.end_time = datetime.time(12), datetime.time(20)
        late.save()
        self.assertEqual(current_shift([self.shift, late], self.at(late, 13)), late)


class LiveTests(PlanningBase):
    def setUp(self):
        super().setUp()
        self.place(self.admin, [self.kari], self.kitchen)
        self.place(self.admin, [self.ola], self.hosting)

    def arrive(self, person):
        EventCheckIn.objects.create(user=person, shift=self.shift)

    def live(self, who, **params):
        self.client.force_authenticate(user=who)
        return self.client.get(f"/api/events/{self.event.id}/live/", {"shift": self.shift.id, **params})

    def station(self, data, name):
        return next(s for s in data["live"]["stations"] if s["name"] == name)

    def mark(self, who, people=None, on=True):
        self.client.force_authenticate(user=who)
        body = {"on": on}
        if people is not None:
            body["user_ids"] = [p.id for p in people]
        return self.client.post(f"/api/shifts/{self.shift.id}/on-station/", body, format="json")

    def explicit(self):
        self.event.station_checkin = True
        self.event.save()

    def test_arriving_is_enough_by_default(self):
        self.arrive(self.kari)
        data = self.live(self.admin).data["live"]
        self.assertFalse(data["explicit"])
        kitchen = next(s for s in data["stations"] if s["name"] == "Kjøkken")
        self.assertEqual((kitchen["planned"], kitchen["arrived"], kitchen["on_station"]), (1, 1, 1))
        self.assertEqual([(p["name"], p["arrived"], p["on_station"]) for p in kitchen["people"]], [("Kari", True, True)])
        hosting = next(s for s in data["stations"] if s["name"] == "Vertskap")
        self.assertEqual((hosting["arrived"], hosting["on_station"]), (0, 0))
        self.assertEqual((data["expected"], data["arrived"], data["on_station"]), (2, 1, 1))

    def test_with_the_setting_on_arriving_is_not_enough(self):
        self.explicit()
        self.arrive(self.kari)
        data = self.live(self.admin).data["live"]
        self.assertTrue(data["explicit"])
        kitchen = next(s for s in data["stations"] if s["name"] == "Kjøkken")
        self.assertEqual((kitchen["arrived"], kitchen["on_station"]), (1, 0))
        self.assertEqual(self.mark(self.kari).status_code, 200)  # on her honor
        kitchen = next(s for s in self.live(self.admin).data["live"]["stations"] if s["name"] == "Kjøkken")
        self.assertEqual(kitchen["on_station"], 1)
        self.assertEqual(self.mark(self.kari, on=False).status_code, 200)
        self.assertEqual(Assignment.objects.get(user=self.kari).on_station_at, None)

    def test_marking_is_refused_while_the_setting_is_off(self):
        self.arrive(self.kari)
        self.assertEqual(self.mark(self.kari).status_code, 403)
        self.assertEqual(self.mark(self.admin, [self.kari]).status_code, 403)

    def test_you_can_only_say_it_yourself_once_checked_in_and_placed(self):
        self.explicit()
        self.assertEqual(self.mark(self.kari).status_code, 400)  # not checked in
        self.arrive(self.stranger)
        self.assertEqual(self.mark(self.stranger).status_code, 400)  # not placed

    def test_staff_mark_anyone_and_a_leader_only_their_own(self):
        self.explicit()
        self.assertEqual(self.mark(self.door, [self.kari, self.ola]).status_code, 200)
        self.assertEqual(self.mark(self.leader, [self.kari], on=False).status_code, 200)
        self.assertEqual(self.mark(self.leader, [self.ola]).status_code, 400)  # leads the kitchen, not Vertskap
        self.assertEqual(self.mark(self.leader, [self.kari, self.ola]).status_code, 400)
        self.assertEqual(self.mark(self.stranger, [self.kari]).status_code, 403)

    def test_a_leader_sees_their_own_people_and_numbers_for_the_rest(self):
        self.arrive(self.ola)
        self.arrive(self.stranger)  # arrived, not placed
        data = self.live(self.leader).data
        kitchen, hosting = self.station(data, "Kjøkken"), self.station(data, "Vertskap")
        self.assertEqual([p["name"] for p in kitchen["people"]], ["Kari"])
        self.assertNotIn("people", hosting)
        self.assertEqual((hosting["planned"], hosting["arrived"]), (1, 1))
        self.assertEqual([p["name"] for p in data["live"]["unplaced_arrived"]], ["Stranger"])
        self.assertNotIn("@example.com", str(data))

    def test_who_may_open_it(self):
        self.assertEqual(self.live(self.stranger).status_code, 403)
        self.assertEqual(self.live(self.kari).status_code, 403)
        self.assertEqual(self.live(self.door).status_code, 200)
        self.assertEqual(self.live(self.admin, shift=999999).status_code, 404)

    def test_with_no_shift_asked_for_it_opens_on_the_running_one(self):
        now = timezone.localtime()
        start = now - datetime.timedelta(hours=1)
        running = self.vakt("Pågår", start.date())
        running.start_time, running.end_time = start.time(), (now + datetime.timedelta(hours=1)).time()
        running.save()
        self.client.force_authenticate(user=self.admin)
        data = self.client.get(f"/api/events/{self.event.id}/live/").data
        self.assertEqual(data["live"]["shift"]["id"], running.id)
        self.assertEqual(len(data["shifts"]), 2)

    def test_my_schedule_tells_a_volunteer_where_they_stand(self):
        self.arrive(self.kari)
        self.client.force_authenticate(user=self.kari)
        url = f"/api/events/{self.event.id}/my-schedule/"
        first = self.client.get(url).data
        self.assertEqual((first["station_checkin"], first["assignments"][0]["on_station"]), (False, True))
        self.explicit()
        again = self.client.get(url).data
        self.assertEqual((again["station_checkin"], again["assignments"][0]["on_station"]), (True, False))
        self.mark(self.kari)
        self.assertTrue(self.client.get(url).data["assignments"][0]["on_station"])

    def test_the_leader_is_told_only_after_checking_in(self):
        self.client.force_authenticate(user=self.kari)
        url = f"/api/events/{self.event.id}/my-schedule/"
        before = self.client.get(url).data
        self.assertEqual(before["assignments"], [])
        self.assertNotIn("Leader", str(before))
        self.arrive(self.kari)
        after = self.client.get(url).data
        self.assertEqual(after["assignments"][0]["leaders"], ["Leader"])
        self.assertTrue(all("leaders" not in s for s in after["signups"]))

    def test_every_leader_is_named_but_never_yourself_or_their_contact_details(self):
        self.kitchen.leaders.add(self.ola)
        self.arrive(self.kari)
        self.client.force_authenticate(user=self.kari)
        data = self.client.get(f"/api/events/{self.event.id}/my-schedule/").data
        self.assertEqual(data["assignments"][0]["leaders"], ["Leader", "Ola"])
        self.assertNotIn("@example.com", str(data))
        # A leader who is placed on their own oppgave isn't told they lead themselves.
        self.kitchen.leaders.add(self.kari)
        self.assertEqual(self.client.get(f"/api/events/{self.event.id}/my-schedule/").data["assignments"][0]["leaders"], ["Leader", "Ola"])

    def test_the_live_page_says_who_is_on_a_long_stretch(self):
        later = self.vakt("Etter", self.later + datetime.timedelta(days=1))
        ShiftSignup.objects.create(oppgave_slot=make_slot(later, skill_name="Vertskap"), user=self.kari)
        data = self.live(self.admin).data
        kari = self.station(data, "Kjøkken")["people"][0]
        self.assertEqual((data["live"]["max_in_a_row"], kari["in_a_row"], kari["clashes"]), (2, 2, []))
