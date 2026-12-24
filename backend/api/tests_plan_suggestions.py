"""What a mail from a giver suggests for the food plan, and applying it."""
import datetime

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from . import plan_suggestions
from .ai.tasks import TASKS
from .models import Donor, DonorMessage, Event, FoodItem, Membership, PlanLine
from .tests_donor_inbox import SORTED, person


YEAR = timezone.localdate().year  # suggestions are only made for this Christmas and later
PICKUP = f"{YEAR}-12-23"


class SuggestionBase(TestCase):
    def setUp(self):
        self.admin = person("boss", first_name="Bo")
        self.event = Event.objects.create(title="Jul", created_by=self.admin)
        Membership.objects.create(event=self.event, user=self.admin, role=Membership.ROLE_ADMIN)
        self.donor = Donor.objects.create(name="Bakeriet")
        self.received = timezone.make_aware(datetime.datetime(YEAR, 12, 10, 12))
        self.cake = self.line("Bløtkake", "stk", quantity_requested=150)
        self.bread = self.line("Brød", "stk", quantity_requested=400, status=PlanLine.STATUS_ASKED)
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def line(self, name, unit, **extra):
        item, _ = FoodItem.objects.get_or_create(name=name)
        return PlanLine.objects.create(year=YEAR, item=item, donor=self.donor, unit=unit, **extra)

    def mail(self, *items, answer="ja", category="svar", pickup=None, received=None):
        return DonorMessage.objects.create(
            donor=self.donor, source=DonorMessage.SOURCE_FEED, body="x", received_at=received or self.received,
            ai_status=DonorMessage.AI_DONE, ai_category=category,
            ai_extracted={"answer": answer, "items": list(items), "pickup": pickup or {}},
        )

    def item(self, line, answer="ja", quantity=None, unit=None):
        return {"what": line.item.name if line else "Noe nytt", "line_id": line.pk if line else None,
                "answer": answer, "quantity": quantity, "unit": unit}

    def found(self, message):
        return {s["line"]: s for s in plan_suggestions.suggestions(message)}

    def post(self, message, what, line):
        return self.client.post(f"/api/donor-messages/{message.pk}/{what}/", {"line": line}, format="json")


class WhatIsSuggested(SuggestionBase):
    def test_a_yes_confirms_with_the_amount_and_the_pickup(self):
        message = self.mail(
            self.item(self.cake, quantity=140.0, unit="stk."),
            pickup={"date": PICKUP, "time": "10:00", "address": "Storgata 1", "needs_cold": True},
        )
        found = self.found(message)
        self.assertEqual(list(found), [self.cake.pk])  # the bread is not mentioned
        changes = found[self.cake.pk]["changes"]
        self.assertEqual(
            (changes["status"], changes["quantity_confirmed"], changes["pickup_address"], changes["needs_cold"]),
            ("confirmed", "140", "Storgata 1", True),
        )
        self.assertTrue(changes["pickup_from"].startswith(f"{PICKUP}T10:00"))

    def test_a_day_without_a_time_is_a_delivery_date(self):
        message = self.mail(self.item(self.cake), pickup={"date": PICKUP, "time": None})
        self.assertEqual(self.found(message)[self.cake.pk]["changes"]["delivery_date"], PICKUP)

    def test_a_no_and_a_maybe(self):
        message = self.mail(self.item(self.cake, "nei"), self.item(self.bread, "uklart"), self.item(None))
        found = self.found(message)
        self.assertEqual(found[self.cake.pk]["changes"], {"status": "declined"})
        self.assertEqual(found[self.bread.pk]["changes"], {"status": "discussing"})
        self.assertEqual(plan_suggestions.unmatched(message), ["Noe nytt"])

    def test_an_amount_in_another_unit_is_not_copied(self):
        found = self.found(self.mail(self.item(self.cake, quantity=3.0, unit="kasser")))
        self.assertNotIn("quantity_confirmed", found[self.cake.pk]["changes"])
        self.assertIn("kasser", found[self.cake.pk]["warning"])

    def test_no_goods_named(self):
        # A plain yes does not say which of two lines; a plain no covers both.
        self.assertEqual(self.found(self.mail(answer="ja")), {})
        self.assertEqual(set(self.found(self.mail(answer="nei", category="avslag"))), {self.cake.pk, self.bread.pk})
        self.bread.delete()
        self.assertEqual(set(self.found(self.mail(answer="ja"))), {self.cake.pk})

    def test_nothing_from_an_unsorted_sent_or_dismissed_mail(self):
        message = self.mail(self.item(self.cake))
        for field, value in (("ai_status", "pending"), ("direction", DonorMessage.DIR_OUT),
                             ("status", DonorMessage.STATUS_DISMISSED), ("donor", None)):
            was = getattr(message, field)
            setattr(message, field, value)
            self.assertEqual(plan_suggestions.suggestions(message), [], field)
            setattr(message, field, was)

    def test_an_older_mail_says_that_a_newer_one_exists(self):
        old = self.mail(self.item(self.cake, quantity=100.0))
        self.mail(self.item(self.cake, quantity=150.0), received=self.received + datetime.timedelta(days=1))
        self.assertIn("nyere", self.found(old)[self.cake.pk]["warning"])

    def test_nothing_from_an_earlier_years_mail(self):
        PlanLine.objects.filter(pk=self.cake.pk).update(year=YEAR - 1)
        earlier = self.received.replace(year=YEAR - 1)
        self.assertEqual(self.found(self.mail(self.item(self.cake), received=earlier)), {})

    def test_after_the_26th_it_is_about_next_christmas(self):
        day = lambda d: timezone.make_aware(datetime.datetime(2026, 12, d, 12))
        self.assertEqual((plan_suggestions.plan_year_of(day(26)), plan_suggestions.plan_year_of(day(27))), (2026, 2027))


class ApplyingAndUndoing(SuggestionBase):
    def test_nothing_changes_until_applied_and_it_can_be_taken_back(self):
        message = self.mail(
            self.item(self.cake, quantity=140.0),
            pickup={"date": PICKUP, "time": "10:00", "expiry_date": f"{YEAR}-12-27"},
        )
        self.cake.refresh_from_db()
        self.assertEqual(self.cake.status, "planned")
        applied = self.post(message, "apply-plan", self.cake.pk)
        self.assertEqual(applied.status_code, 200, applied.data)
        self.cake.refresh_from_db()
        self.assertEqual((self.cake.status, self.cake.quantity_confirmed), ("confirmed", 140))
        self.assertIsNotNone(self.cake.pickup_from)
        self.assertEqual(applied.data["plan_suggestions"][0]["applied"]["by"], "Bo")
        self.assertEqual(self.post(message, "apply-plan", self.cake.pk).status_code, 400)  # once

        undone = self.post(message, "undo-plan", self.cake.pk)
        self.assertEqual(undone.status_code, 200, undone.data)
        self.cake.refresh_from_db()
        self.assertEqual(
            (self.cake.status, self.cake.quantity_confirmed, self.cake.pickup_from, self.cake.expiry_date),
            ("planned", None, None, None),
        )
        self.assertIsNone(undone.data["plan_suggestions"][0]["applied"])

    def test_no_undo_over_a_later_edit(self):
        message = self.mail(self.item(self.cake))
        self.post(message, "apply-plan", self.cake.pk)
        PlanLine.objects.filter(pk=self.cake.pk).update(status=PlanLine.STATUS_DELIVERED)
        refused = self.post(message, "undo-plan", self.cake.pk)
        self.assertEqual(refused.status_code, 400)
        self.cake.refresh_from_db()
        self.assertEqual(self.cake.status, "delivered")

    def test_only_a_suggested_line_and_only_for_admins(self):
        message = self.mail(self.item(self.cake))
        self.assertEqual(self.post(message, "apply-plan", self.bread.pk).status_code, 400)
        self.client.force_authenticate(user=person("someone"))
        self.assertEqual(self.post(message, "apply-plan", self.cake.pk).status_code, 403)

    def test_it_shows_in_the_givers_history(self):
        self.mail(self.item(self.cake))
        events = self.client.get(f"/api/donors/{self.donor.pk}/history/").data["events"]
        message = next(e for e in events if e["type"] == "message")
        self.assertEqual(message["plan_suggestions"][0]["line"], self.cake.pk)


class WhatTheAIMayPointAt(SuggestionBase):
    def test_the_planned_lines_are_listed_and_a_number_becomes_that_line(self):
        message = self.mail()
        lines = plan_suggestions.lines_for_ai(message)
        self.assertEqual([l["text"] for l in lines], ["Bløtkake (150 stk)", "Brød (400 stk)"])
        task = TASKS["sort_donor_message"]
        context = {"today": "2026-12-10", "donor": "Bakeriet", "history": "", "subject": "", "body": "Ja", "lines": lines}
        self.assertIn("2. Brød (400 stk)", task.user(context))
        raw = {**SORTED, "answer": "ja", "items": [
            {"what": "brødene", "quantity": None, "unit": None, "estimated_value_nok": None, "line": 2, "answer": "ja"},
            {"what": "kaffe", "quantity": None, "unit": None, "estimated_value_nok": None, "line": 9, "answer": "kanskje"},
        ], "pickup": {**SORTED["pickup"], "time": "kl ti"}}
        data = task.clean(raw, context)
        self.assertEqual([(i["line_id"], i["answer"]) for i in data["items"]], [(self.bread.pk, "ja"), (None, "uklart")])
        self.assertIsNone(data["pickup"]["time"])
