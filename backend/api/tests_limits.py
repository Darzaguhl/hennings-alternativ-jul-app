"""Request limits that follow the event's dates, and the guards against two requests at once."""
import datetime
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from . import matserv
from .models import Event, FoodOrder, Membership, Shift, User
from .serializers import RegisterSerializer
from .throttling import (LoginRateThrottle, PasswordSetupConfirmRateThrottle, PasswordSetupRequestRateThrottle,
                         PlanLinkRateThrottle, RegisterRateThrottle, event_time, signup_time)

PASSWORD = "correct horse battery staple"


def vakt(event, days_from_today):
    who, _ = User.objects.get_or_create(username="planner", email="planner@example.test")
    return Shift.objects.create(
        event=event, created_by=who, title="Vakt", date=timezone.localdate() + datetime.timedelta(days=days_from_today),
        start_time=datetime.time(10), end_time=datetime.time(14),
    )


class EventTimeTests(TestCase):
    def setUp(self):
        self.event = Event.objects.create(title="Jul", is_active=True)

    def on(self, *days):
        Shift.objects.all().delete()
        for day in days:
            vakt(self.event, day)
        return event_time()

    def test_from_three_days_before_the_first_vakt_to_the_day_after_the_last(self):
        self.assertFalse(self.on(4))
        self.assertTrue(self.on(3))
        self.assertTrue(self.on(0))
        self.assertTrue(self.on(-1))
        self.assertFalse(self.on(-2))
        self.assertTrue(self.on(-5, 5))  # between the first and the last

    def test_no_vakter_or_no_active_event_is_an_ordinary_day(self):
        self.assertFalse(self.on())
        vakt(self.event, 0)
        Event.objects.filter(pk=self.event.pk).update(is_active=False)
        self.assertFalse(event_time())

    def test_address_limits_open_up_on_the_event_days(self):
        classes = (LoginRateThrottle, PasswordSetupRequestRateThrottle, PasswordSetupConfirmRateThrottle)
        self.assertEqual([c().rate for c in classes], ["60/hour", "20/hour", "20/hour"])
        vakt(self.event, 0)
        self.assertEqual([c().rate for c in classes], ["600/hour", "200/hour", "200/hour"])
        self.assertEqual(PlanLinkRateThrottle().rate, "2400/hour")

    def test_registration_follows_the_signup_period(self):
        self.event.signup_closes_at = timezone.now() - datetime.timedelta(days=1)
        self.event.save()
        self.assertFalse(signup_time())
        self.assertEqual(RegisterRateThrottle().rate, "10/hour")
        self.event.signup_closes_at = timezone.now() + datetime.timedelta(days=1)
        self.event.save()
        self.assertEqual(RegisterRateThrottle().rate, "60/hour")


class SharedAddressTests(TestCase):
    """Everyone at the venue is behind one address: one person's attempts must not lock out the rest."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.event = Event.objects.create(title="Jul", is_active=True)
        for i in range(30):
            User.objects.create_user(username=f"v{i}@example.test", email=f"v{i}@example.test", password=PASSWORD)

    def login(self, email, password=PASSWORD, address="10.0.0.1"):
        return self.client.post("/api/token/", {"email": email, "password": password}, format="json",
                                REMOTE_ADDR=address).status_code

    def test_thirty_volunteers_can_log_in_from_the_venue(self):
        vakt(self.event, 0)
        self.assertEqual({self.login(f"v{i}@example.test") for i in range(30)}, {200})

    def test_guessing_one_account_stops_after_ten_and_only_there(self):
        for _ in range(10):
            self.assertEqual(self.login("v1@example.test", "wrong"), 401)
        self.assertEqual(self.login("V1@example.test ", "wrong"), 429)  # the same account
        self.assertEqual(self.login("v2@example.test"), 200)  # others at the same address
        self.assertEqual(self.login("v1@example.test", address="10.0.0.2"), 200)  # the owner elsewhere

    def test_password_links_are_counted_per_email_wherever_they_are_asked_for(self):
        def ask(email, address):
            return self.client.post("/api/password-setup/request/", {"email": email}, format="json",
                                    REMOTE_ADDR=address).status_code

        self.assertEqual([ask("v1@example.test", f"10.0.1.{i}") for i in range(6)], [200] * 5 + [429])
        self.assertEqual(ask("v2@example.test", "10.0.1.1"), 200)


class ClientAddressTests(TestCase):
    """Behind the host's relays the forwarded-for chain changes between requests; the visitor's address doesn't."""

    def setUp(self):
        cache.clear()
        self.client = APIClient()
        Event.objects.create(title="Jul", is_active=True)

    def guess(self, visitor, relay, email="someone@example.test"):
        headers = {"HTTP_X_FORWARDED_FOR": f"{visitor}, {relay}"} if visitor else {}
        if visitor:
            headers["HTTP_CF_CONNECTING_IP"] = visitor
        return self.client.post("/api/token/", {"email": email, "password": "wrong"}, format="json", **headers).status_code

    def test_one_visitor_is_counted_once_however_the_request_was_relayed(self):
        codes = [self.guess("198.51.100.7", f"10.0.0.{i}") for i in range(11)]
        self.assertEqual(codes, [401] * 10 + [429])

    def test_two_visitors_are_counted_apart(self):
        for i in range(11):
            self.guess("198.51.100.7", f"10.0.0.{i}")
        self.assertEqual(self.guess("198.51.100.8", "10.0.0.1"), 401)

    def test_the_address_limit_holds_across_relays(self):
        codes = [self.guess("198.51.100.7", f"10.0.0.{i}", email=f"u{i}@example.test") for i in range(61)]
        self.assertEqual((codes.count(401), codes[-1]), (60, 429))


class TwiceAtOnceTests(TestCase):
    """What the second of two requests meets when the first got in between its check and its save."""

    def setUp(self):
        self.event = Event.objects.create(title="Jul", is_active=True)
        owner = User.objects.create_user(username="owner", email="owner@example.test")
        Membership.objects.create(event=self.event, user=owner, role=Membership.ROLE_OWNER)
        matserv.load_demo(self.event)
        link = self.event.serving_stations.first().station_dishes.first()
        self.station, self.dish = link.station, link.dish

    def test_the_same_dish_asked_for_twice_gives_one_order(self):
        first = matserv.place(self.station, self.dish)
        with mock.patch.object(FoodOrder.objects, "select_for_update", return_value=FoodOrder.objects.none()):
            second = matserv.place(self.station, self.dish)
        self.assertEqual(second.pk, first.pk)
        self.assertEqual(FoodOrder.objects.count(), 1)

    def test_a_late_cancel_does_not_undo_what_the_kitchen_just_did(self):
        stale = matserv.place(self.station, self.dish)
        matserv.mark_ready(FoodOrder.objects.get(pk=stale.pk))
        with self.assertRaises(matserv.MatError):
            matserv.cancel(stale)
        self.assertEqual(FoodOrder.objects.get(pk=stale.pk).status, FoodOrder.STATUS_READY)

    def test_the_same_registration_sent_twice_is_refused_not_a_crash(self):
        User.objects.create_user(username="twice@example.test", email="twice@example.test")
        body = {"email": "twice@example.test", "password": PASSWORD, "first_name": "Kari", "last_name": "Nordmann",
                "phone": "12345678", "address": "Testveien 1", "birthdate": "1990-05-15"}
        cache.clear()
        with mock.patch.object(RegisterSerializer, "validate_email", lambda self, value: value):
            reply = APIClient().post("/api/register/", body, format="json")
        self.assertEqual(reply.status_code, 400)
        self.assertIn("email", reply.json())
