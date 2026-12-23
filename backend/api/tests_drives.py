"""Kjørelister: generated from agreed pickups and deliveries, put on people, and ticked off."""
import datetime
from unittest.mock import patch

from django.utils import timezone

from . import plan_link
from .erasure import erase_user
from .models import Donor, DonorContact, DriveRun, DriveStop, FoodItem, PlanLine, User
from .tests import SignupRuleBase


class DriveTests(SignupRuleBase):
    def setUp(self):
        super().setUp()
        sent = patch("api.drives._say", side_effect=lambda event, users, lines, body: len(users))
        self.said = sent.start()
        self.addCleanup(sent.stop)
        self.date = timezone.localdate() + datetime.timedelta(days=3)
        self.donor = Donor.objects.create(name="Mat AS")
        DonorContact.objects.create(donor=self.donor, name="Kari", phone="99999999")

    def at(self, hour, minute=0, date=None):
        return timezone.make_aware(datetime.datetime.combine(date or self.date, datetime.time(hour, minute)))

    def line(self, item, donor=None, **fields):
        fields.setdefault("delivery_mode", PlanLine.MODE_PICKUP)
        return PlanLine.objects.create(
            year=self.date.year, item=FoodItem.objects.create(name=item), donor=donor or self.donor, **fields
        )

    def call(self, method, path, data=None, user=None):
        self.client.force_authenticate(user=user or self.admin)
        return getattr(self.client, method)(f"/api/{path}", data, format="json")

    def generate(self):
        return self.call("post", "drive-runs/generate/", {"event": self.event.id, "date": str(self.date)}).data["added"]

    def run_(self, **fields):
        body = {"event": self.event.id, "date": str(self.date), "title": "Henting", **fields}
        reply = self.call("post", "drive-runs/", body)
        self.assertEqual(reply.status_code, 201, reply.data)
        return DriveRun.objects.get(pk=reply.data["id"])

    def view(self, run):
        return next(r for r in self.call("get", f"drive-runs/?event={self.event.id}").data if r["id"] == run.pk)

    def stop(self, run, **fields):
        reply = self.call("post", f"drive-runs/{run.pk}/stops/", {"place": "Bakeriet", **fields})
        self.assertEqual(reply.status_code, 201, reply.data)
        return DriveStop.objects.get(pk=reply.data["stops"][-1]["id"])

    def plan(self, user):
        token = plan_link.issue(self.event, user).split("#")[1]
        self.client.force_authenticate(user=None)
        return self.client.get("/api/plan/", HTTP_AUTHORIZATION=f"PlanLink {token}").data, token

    def test_generating_makes_a_list_per_vehicle_and_one_for_deliveries_once(self):
        self.line("Poteter", pickup_from=self.at(11), pickup_to=self.at(12), pickup_address="Gata 1",
                  pickup_vehicle="Lastebil", quantity_confirmed=2, unit="paller", pickup_driver="Jo")
        self.line("Løk", pickup_from=self.at(11), pickup_to=self.at(12), pickup_address="Gata 1", pickup_vehicle="Lastebil")
        self.line("Kaffe", pickup_from=self.at(10, 45), pickup_vehicle="Varebil")
        self.line("Brød", delivery_mode=PlanLine.MODE_DELIVERY, delivery_date=self.date)
        self.line("Melk", pickup_from=self.at(9, date=self.date + datetime.timedelta(days=1)))
        self.line("Saft", pickup_from=self.at(9), status=PlanLine.STATUS_CANCELLED)
        self.line("Te", delivery_mode=PlanLine.MODE_UNKNOWN, delivery_date=self.date)
        waiting = self.call("get", f"drive-runs/generate/?event={self.event.id}&date={self.date}").data["waiting"]
        self.assertEqual((waiting, self.generate(), self.generate()), (4, 4, 0))
        self.assertEqual(
            list(DriveRun.objects.values_list("title", flat=True)),
            ["Henting · Lastebil", "Henting · Varebil", "Leveringer til oss"],
        )
        (stop,) = DriveRun.objects.get(vehicle="Lastebil").stops.all()
        self.assertEqual((stop.place, stop.address, stop.load, stop.contact), ("Mat AS", "Gata 1", "2 paller Poteter, Løk", "Kari · 99999999"))
        self.assertIn("Jo", DriveRun.objects.get(vehicle="Lastebil").note)
        self.assertEqual(DriveRun.objects.get(title="Leveringer til oss").stops.get().kind, "delivery")

    def test_a_moved_or_cancelled_gift_is_flagged(self):
        line = self.line("Kaffe", pickup_from=self.at(10))
        self.generate()
        run = DriveRun.objects.get()
        self.assertFalse(self.view(run)["stops"][0]["outdated"])
        line.pickup_from = self.at(10, date=self.date + datetime.timedelta(days=1))
        line.save()
        self.assertTrue(self.view(run)["stops"][0]["outdated"])

    def test_only_admins_make_them_and_only_people_on_the_event_can_be_put_on(self):
        self.assertEqual(self.call("get", f"drive-runs/?event={self.event.id}", user=self.volunteer).status_code, 403)
        stranger = User.objects.create_user(username="stranger", email="s@example.test", password="x")
        body = {"event": self.event.id, "date": str(self.date), "title": "Henting", "driver": stranger.id}
        self.assertEqual(self.call("post", "drive-runs/", body).status_code, 400)
        ids = [p["id"] for p in self.call("get", f"drive-runs/people/?event={self.event.id}&date={self.date}").data]
        self.assertIn(self.admin.id, ids)
        self.assertNotIn(stranger.id, ids)

    def test_people_see_a_list_once_sent_and_are_told_about_changes_and_removal(self):
        run = self.run_(driver=self.admin.id)
        self.stop(run, time_from="10:00", load="30 kg")
        self.assertEqual(self.plan(self.admin)[0]["drives"], [])
        self.assertEqual(self.call("post", f"drive-runs/{run.pk}/send/").data["told"], 1)
        (mine,) = self.plan(self.admin)[0]["drives"]
        self.assertEqual((mine["driver"], mine["stops"][0]["load"]), (True, "30 kg"))
        self.assertFalse(self.view(run)["needs_sending"])

        self.stop(run, time_from="12:00")
        self.assertTrue(self.view(run)["needs_sending"])
        self.said.reset_mock()
        self.call("post", f"drive-runs/{run.pk}/send/")
        self.assertIn("er endret", self.said.call_args_list[0].args[2][0])

        other = User.objects.create_user(username="other", email="o@example.test", password="x")
        run.helpers.add(other)
        self.assertTrue(self.view(run)["needs_sending"])
        self.assertEqual(self.plan(other)[0]["drives"], [])  # not before they are told
        self.said.reset_mock()
        self.call("patch", f"drive-runs/{run.pk}/", {"driver": None, "helpers": [other.id]})
        self.call("post", f"drive-runs/{run.pk}/send/")
        told = {call.args[1][0].id: call.args[2][0] for call in self.said.call_args_list if call.args[1]}
        self.assertIn("Du er tatt av", told[self.admin.id])
        self.assertTrue(told[other.id].startswith("Kjøreliste: "))
        self.assertEqual(self.plan(self.admin)[0]["drives"], [])

    def test_those_on_the_list_tick_stops_off_and_nobody_else(self):
        run = self.run_(helpers=[self.admin.id])
        stop = self.stop(run)
        run.helpers.set([self.volunteer])
        self.call("post", f"drive-runs/{run.pk}/send/")
        _, token = self.plan(self.volunteer)
        reply = self.client.post("/api/plan/drive-stop/", {"stop": stop.id, "done": True}, format="json",
                                 HTTP_AUTHORIZATION=f"PlanLink {token}")
        self.assertEqual((reply.status_code, reply.data["done"]), (200, True))
        self.assertEqual(self.call("patch", f"drive-stops/{stop.id}/", {"done": False}, user=self.volunteer).data["done"], False)
        self.assertEqual(self.call("patch", f"drive-stops/{stop.id}/", {"place": "X"}, user=self.volunteer).status_code, 403)
        other = User.objects.create_user(username="other", email="o@example.test", password="x")
        _, token = self.plan(other)
        reply = self.client.post("/api/plan/drive-stop/", {"stop": stop.id, "done": True}, format="json",
                                 HTTP_AUTHORIZATION=f"PlanLink {token}")
        self.assertEqual(reply.status_code, 404)

    def test_deleting_a_sent_list_tells_the_people_and_erasing_takes_them_off(self):
        run = self.run_()
        run.driver = self.volunteer
        run.save()
        self.call("post", f"drive-runs/{run.pk}/send/")
        self.said.reset_mock()
        self.call("delete", f"drive-runs/{run.pk}/")
        self.assertIn("avlyst", self.said.call_args.args[2][0])

        run = self.run_()
        run.helpers.add(self.volunteer)
        run.told.add(self.volunteer)
        erase_user(self.volunteer)
        self.assertEqual((run.helpers.count(), run.told.count()), (0, 0))
