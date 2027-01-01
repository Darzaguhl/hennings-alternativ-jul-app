"""MatServ: refills of food while it is served. The tests that matter most are about the screens: a tablet holds a
secret link for one role, and must not be able to do anything else, or touch another station's or kitchen's orders."""

import datetime

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from . import matserv
from .models import Event, FoodOrder, MatScreen, Membership, User


def user(name):
    return User.objects.create_user(username=f"{name}@example.test", email=f"{name}@example.test", password="x")


class Base(TestCase):
    def setUp(self):
        self.admin = user("admin")
        self.staff = user("door")
        self.stranger = user("stranger")
        self.event = Event.objects.create(title="Ekte", is_active=True)
        Membership.objects.create(event=self.event, user=self.admin, role=Membership.ROLE_OWNER)
        Membership.objects.create(event=self.event, user=self.staff, role=Membership.ROLE_CHECKIN_STAFF)
        matserv.load_demo(self.event)
        self.stations = list(self.event.serving_stations.all())
        self.kitchens = list(self.event.kitchens.all())
        self.dish = {d.name: d for d in self.event.dishes.all()}
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def screen(self, role, **kw):
        screen, raw = matserv.create_screen(self.event, self.admin, role, **kw)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"MatScreen {raw}")
        return screen, client, raw

    def serving(self, index=0):
        return self.screen(MatScreen.ROLE_SERVING, station=self.stations[index])

    def kitchen(self, index=0):
        return self.screen(MatScreen.ROLE_KITCHEN, kitchen=self.kitchens[index])

    def runner(self):
        return self.screen(MatScreen.ROLE_RUNNER)


class LayoutTests(Base):
    def test_demo_fills_an_empty_layout_and_only_once(self):
        fresh = Event.objects.create(title="Ny")
        Membership.objects.create(event=fresh, user=self.admin, role=Membership.ROLE_OWNER)
        reply = self.api.post(f"/api/events/{fresh.pk}/matserv/demo/")
        self.assertEqual(reply.status_code, 201)
        self.assertEqual(len(reply.data["stations"]), 3)
        self.assertEqual(len(reply.data["kitchens"]), 2)
        self.assertEqual(self.api.post(f"/api/events/{fresh.pk}/matserv/demo/").status_code, 409)

    def test_every_dish_is_made_at_a_kitchen_that_exists(self):
        data = matserv.layout(self.event)
        kitchen_ids = {k["id"] for k in data["kitchens"]}
        self.assertTrue(all(d["kitchen"] in kitchen_ids for d in data["dishes"]))

    def test_saving_adds_renames_and_orders(self):
        data = matserv.layout(self.event)
        data["kitchens"].append({"id": "new-k", "name": "Bakeriet"})
        data["dishes"].append({"id": "new-d", "name": "Lefse", "kitchen": "new-k"})
        data["stations"][0]["dishes"].append("new-d")
        data["stations"][0]["name"] = "Salen"
        reply = self.api.put(f"/api/events/{self.event.pk}/matserv/layout/", data, format="json")
        self.assertEqual(reply.status_code, 200, reply.content)
        saved = {d["name"]: d for d in reply.data["dishes"]}
        self.assertEqual(saved["Lefse"]["kitchen"], next(k["id"] for k in reply.data["kitchens"] if k["name"] == "Bakeriet"))
        self.assertEqual(reply.data["stations"][0]["name"], "Salen")
        self.assertEqual(reply.data["stations"][0]["dishes"][-1], saved["Lefse"]["id"])

    def test_a_dish_without_a_kitchen_is_refused(self):
        data = matserv.layout(self.event)
        data["dishes"].append({"id": "new-d", "name": "Lefse", "kitchen": "nope"})
        reply = self.api.put(f"/api/events/{self.event.pk}/matserv/layout/", data, format="json")
        self.assertEqual(reply.status_code, 400)
        self.assertFalse(self.event.dishes.filter(name="Lefse").exists())

    def test_an_empty_name_is_refused(self):
        data = matserv.layout(self.event)
        data["kitchens"][0]["name"] = "  "
        self.assertEqual(self.api.put(f"/api/events/{self.event.pk}/matserv/layout/", data, format="json").status_code, 400)

    def test_what_has_open_orders_cannot_be_removed(self):
        matserv.place(self.stations[0], self.dish["Ribbe"])
        data = matserv.layout(self.event)
        data["stations"] = data["stations"][1:]
        reply = self.api.put(f"/api/events/{self.event.pk}/matserv/layout/", data, format="json")
        self.assertEqual(reply.status_code, 400)
        self.assertEqual(self.event.serving_stations.count(), 3)

    def test_without_open_orders_it_can_be_removed(self):
        data = matserv.layout(self.event)
        data["stations"] = data["stations"][1:]
        self.assertEqual(self.api.put(f"/api/events/{self.event.pk}/matserv/layout/", data, format="json").status_code, 200)
        self.assertEqual(self.event.serving_stations.count(), 2)

    def test_a_leder_does_not_change_the_layout(self):
        Membership.objects.filter(user=self.staff).update(role=Membership.ROLE_LEDER)
        door = APIClient()
        door.force_authenticate(self.staff)
        self.assertEqual(door.put(f"/api/events/{self.event.pk}/matserv/layout/", matserv.layout(self.event), format="json").status_code, 403)
        self.assertEqual(door.post(f"/api/events/{self.event.pk}/matserv/demo/").status_code, 403)

    def test_a_stranger_sees_nothing(self):
        other = APIClient()
        other.force_authenticate(self.stranger)
        self.assertIn(other.get(f"/api/events/{self.event.pk}/matserv/").status_code, (403, 404))

    def test_door_staff_can_see_it(self):
        door = APIClient()
        door.force_authenticate(self.staff)
        reply = door.get(f"/api/events/{self.event.pk}/matserv/")
        self.assertEqual(reply.status_code, 200)
        self.assertIn("layout", reply.data)
        self.assertIn("open", reply.data)


class OrderFlowTests(Base):
    def test_asking_makes_an_order_and_asking_again_makes_it_urgent_without_a_second(self):
        a = matserv.place(self.stations[0], self.dish["Ribbe"])
        self.assertEqual(a.status, "ordered")
        self.assertFalse(a.urgent)
        b = matserv.place(self.stations[0], self.dish["Ribbe"])
        self.assertEqual(a.pk, b.pk)
        b.refresh_from_db()
        self.assertTrue(b.urgent)
        self.assertEqual(FoodOrder.objects.count(), 1)

    def test_the_same_dish_at_two_stations_is_two_orders(self):
        matserv.place(self.stations[0], self.dish["Ribbe"])
        matserv.place(self.stations[2], self.dish["Ribbe"])
        self.assertEqual(FoodOrder.objects.count(), 2)

    def test_a_dish_that_the_station_does_not_serve_is_refused(self):
        with self.assertRaises(matserv.MatError):
            matserv.place(self.stations[1], self.dish["Ribbe"])  # Koldtbord has no ribbe

    def test_ready_then_delivered_and_a_new_order_can_follow(self):
        order = matserv.place(self.stations[0], self.dish["Ribbe"])
        matserv.mark_ready(order)
        self.assertIsNotNone(order.ready_at)
        matserv.deliver(order)
        self.assertEqual(order.status, "delivered")
        self.assertIsNotNone(order.delivered_at)
        again = matserv.place(self.stations[0], self.dish["Ribbe"])
        self.assertNotEqual(again.pk, order.pk)

    def test_it_cannot_be_delivered_before_it_is_ready(self):
        order = matserv.place(self.stations[0], self.dish["Ribbe"])
        with self.assertRaises(matserv.MatError):
            matserv.deliver(order)

    def test_only_an_order_not_yet_on_its_way_can_be_cancelled(self):
        order = matserv.place(self.stations[0], self.dish["Ribbe"])
        matserv.mark_ready(order)
        with self.assertRaises(matserv.MatError):
            matserv.cancel(order)
        other = matserv.place(self.stations[0], self.dish["Poteter"])
        matserv.cancel(other)
        self.assertEqual(other.status, "cancelled")
        self.assertEqual(matserv.place(self.stations[0], self.dish["Poteter"]).status, "ordered")

    def test_staff_can_correct_an_order_from_the_dashboard(self):
        order = matserv.place(self.stations[0], self.dish["Ribbe"])
        door = APIClient()
        door.force_authenticate(self.staff)
        self.assertEqual(door.post(f"/api/events/{self.event.pk}/matserv/orders/{order.pk}/ready/").status_code, 200)
        self.assertEqual(door.post(f"/api/events/{self.event.pk}/matserv/orders/{order.pk}/deliver/").status_code, 200)
        self.assertEqual(door.post(f"/api/events/{self.event.pk}/matserv/orders/{order.pk}/cancel/").status_code, 409)
        stranger = APIClient()
        stranger.force_authenticate(self.stranger)
        self.assertIn(stranger.post(f"/api/events/{self.event.pk}/matserv/orders/{order.pk}/ready/").status_code, (403, 404))


class ScreenTests(Base):
    def test_no_link_or_a_wrong_one_is_refused(self):
        client = APIClient()
        self.assertEqual(client.get("/api/matserv/screen/").status_code, 401)
        client.credentials(HTTP_AUTHORIZATION="MatScreen " + "x" * 43)
        self.assertEqual(client.get("/api/matserv/screen/").status_code, 401)
        client.credentials(HTTP_AUTHORIZATION="DoorScreen " + "x" * 43)
        self.assertEqual(client.get("/api/matserv/screen/").status_code, 401)

    def test_the_token_itself_is_not_kept(self):
        screen, _, raw = self.serving()
        self.assertNotIn(raw, screen.token_hash)
        self.assertNotEqual(raw, screen.token_hash)

    def test_an_expired_or_cut_off_screen_stops_working(self):
        screen, client, _ = self.serving()
        self.assertEqual(client.get("/api/matserv/screen/").status_code, 200)
        screen.expires_at = timezone.now() - datetime.timedelta(minutes=1)
        screen.save()
        self.assertEqual(client.get("/api/matserv/screen/").status_code, 401)
        screen.expires_at = timezone.now() + datetime.timedelta(hours=1)
        screen.revoked_at = timezone.now()
        screen.save()
        self.assertEqual(client.get("/api/matserv/screen/").status_code, 401)

    def test_staff_can_make_and_cut_off_a_screen(self):
        reply = self.api.post(
            f"/api/events/{self.event.pk}/matserv/screens/", {"role": "serving", "station": self.stations[0].pk, "hours": 12}, format="json"
        )
        self.assertEqual(reply.status_code, 201, reply.content)
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"MatScreen {reply.data['token']}")
        self.assertEqual(client.get("/api/matserv/screen/").status_code, 200)
        self.assertEqual(self.api.delete(f"/api/events/{self.event.pk}/matserv/screens/{reply.data['id']}/").status_code, 204)
        self.assertEqual(client.get("/api/matserv/screen/").status_code, 401)

    def test_a_serving_screen_needs_a_station_and_a_kitchen_screen_a_kitchen(self):
        for body in ({"role": "serving"}, {"role": "kitchen"}, {"role": "bogus"}, {"role": "runner", "hours": 500}):
            self.assertEqual(self.api.post(f"/api/events/{self.event.pk}/matserv/screens/", body, format="json").status_code, 400)

    def test_the_serving_screen_lists_its_dishes_in_order_with_open_orders(self):
        _, client, _ = self.serving()
        matserv.place(self.stations[0], self.dish["Poteter"])
        feed = client.get("/api/matserv/screen/").data
        self.assertEqual(feed["role"], "serving")
        self.assertEqual(feed["dishes"][0]["name"], "Ribbe")
        ordered = {d["name"]: d["order"] for d in feed["dishes"]}
        self.assertEqual(ordered["Poteter"]["status"], "ordered")
        self.assertIsNone(ordered["Ribbe"])

    def test_a_serving_screen_orders_and_cancels_its_own(self):
        _, client, _ = self.serving()
        reply = client.post("/api/matserv/screen/order/", {"dish": self.dish["Ribbe"].pk}, format="json")
        self.assertEqual(reply.status_code, 200, reply.content)
        order = FoodOrder.objects.get()
        self.assertEqual(order.station, self.stations[0])
        self.assertEqual(client.post(f"/api/matserv/screen/orders/{order.pk}/cancel/").status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, "cancelled")

    def test_a_serving_screen_cannot_order_what_its_station_does_not_serve(self):
        _, client, _ = self.serving(1)  # Koldtbord
        self.assertEqual(client.post("/api/matserv/screen/order/", {"dish": self.dish["Ribbe"].pk}, format="json").status_code, 400)
        self.assertEqual(FoodOrder.objects.count(), 0)

    def test_a_station_cannot_touch_another_stations_order(self):
        order = matserv.place(self.stations[2], self.dish["Ribbe"])
        _, client, _ = self.serving(0)
        self.assertEqual(client.post(f"/api/matserv/screen/orders/{order.pk}/cancel/").status_code, 404)
        order.refresh_from_db()
        self.assertEqual(order.status, "ordered")

    def test_each_role_can_only_do_its_own_tap(self):
        order = matserv.place(self.stations[0], self.dish["Ribbe"])
        _, serving, _ = self.serving()
        _, kitchen, _ = self.kitchen()
        _, runner, _ = self.runner()
        self.assertEqual(serving.post(f"/api/matserv/screen/orders/{order.pk}/ready/").status_code, 403)
        self.assertEqual(serving.post(f"/api/matserv/screen/orders/{order.pk}/deliver/").status_code, 403)
        self.assertEqual(kitchen.post("/api/matserv/screen/order/", {"dish": self.dish["Ribbe"].pk}, format="json").status_code, 403)
        self.assertEqual(kitchen.post(f"/api/matserv/screen/orders/{order.pk}/deliver/").status_code, 403)
        self.assertEqual(kitchen.post(f"/api/matserv/screen/orders/{order.pk}/cancel/").status_code, 403)
        self.assertEqual(runner.post(f"/api/matserv/screen/orders/{order.pk}/ready/").status_code, 403)
        self.assertEqual(runner.post("/api/matserv/screen/order/", {"dish": self.dish["Ribbe"].pk}, format="json").status_code, 403)
        order.refresh_from_db()
        self.assertEqual(order.status, "ordered")

    def test_the_kitchen_sees_only_its_dishes_and_marks_them_ready(self):
        mine = matserv.place(self.stations[0], self.dish["Ribbe"])  # Hovedkjøkken
        other = matserv.place(self.stations[0], self.dish["Rosenkål"])  # Kjøkken Restaurant
        _, main, _ = self.kitchen(0)
        feed = main.get("/api/matserv/screen/").data
        self.assertEqual([o["dish"] for o in feed["orders"]], ["Ribbe"])
        self.assertEqual(main.post(f"/api/matserv/screen/orders/{other.pk}/ready/").status_code, 404)
        self.assertEqual(main.post(f"/api/matserv/screen/orders/{mine.pk}/ready/").status_code, 200)
        mine.refresh_from_db()
        self.assertEqual(mine.status, "ready")

    def test_urgent_orders_come_first_for_the_kitchen(self):
        matserv.place(self.stations[0], self.dish["Ribbe"])
        matserv.place(self.stations[0], self.dish["Poteter"])
        matserv.place(self.stations[0], self.dish["Poteter"])  # urgent
        _, main, _ = self.kitchen(0)
        self.assertEqual([o["dish"] for o in main.get("/api/matserv/screen/").data["orders"]][0], "Poteter")

    def test_the_runner_sees_ready_orders_and_delivers_them(self):
        a = matserv.place(self.stations[0], self.dish["Ribbe"])
        matserv.place(self.stations[0], self.dish["Poteter"])  # not ready: only counted
        matserv.mark_ready(a)
        _, runner, _ = self.runner()
        feed = runner.get("/api/matserv/screen/").data
        self.assertEqual([o["dish"] for o in feed["orders"]], ["Ribbe"])
        self.assertEqual(feed["coming"], 1)
        self.assertEqual(runner.post(f"/api/matserv/screen/orders/{a.pk}/deliver/").status_code, 200)
        self.assertEqual(runner.get("/api/matserv/screen/").data["orders"], [])

    def test_the_runner_cannot_deliver_what_is_not_ready(self):
        a = matserv.place(self.stations[0], self.dish["Ribbe"])
        _, runner, _ = self.runner()
        self.assertEqual(runner.post(f"/api/matserv/screen/orders/{a.pk}/deliver/").status_code, 409)

    def test_a_screen_cannot_reach_another_events_orders(self):
        other = Event.objects.create(title="Annet")
        matserv.load_demo(other)
        theirs = matserv.place(other.serving_stations.first(), other.dishes.get(name="Ribbe"))
        _, runner, _ = self.runner()
        matserv.mark_ready(theirs)
        self.assertEqual(runner.post(f"/api/matserv/screen/orders/{theirs.pk}/deliver/").status_code, 404)
        self.assertEqual(runner.get("/api/matserv/screen/").data["orders"], [])
