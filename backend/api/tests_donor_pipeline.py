"""The donor pipeline: the new statuses, the working lists, and how declined lines are treated."""
import datetime
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .ai import AIError
from .ai.tasks import DraftDonorThanks
from .crm import pipeline_queryset, suggest_for_line
from .models import Donor, DonorContact, Event, FoodItem, Membership, PlanLine, User


def line(item_name="Poteter", year=2026, donor=None, **fields):
    item, _ = FoodItem.objects.get_or_create(name=item_name)
    return PlanLine.objects.create(year=year, item=item, donor=donor, **fields)


class WorkingListTests(TestCase):
    def setUp(self):
        self.today = datetime.date(2026, 12, 21)
        self.donor = Donor.objects.create(name="Mat AS")

    def names(self, view):
        return sorted(pipeline_queryset(view, PlanLine.objects.all(), self.today).values_list("item__name", flat=True))

    def test_pickups_today_are_the_ones_we_fetch_today_that_have_not_arrived(self):
        at = timezone.make_aware(datetime.datetime(2026, 12, 21, 9, 30))
        line("Poteter", status="pickup_booked", pickup_from=at, pickup_to=at + datetime.timedelta(hours=2))
        line("Gulrøtter", status="pickup_booked", pickup_from=at + datetime.timedelta(days=1))
        line("Løk", status="delivered", pickup_from=at)  # already arrived
        line("Eple", status="confirmed", delivery_date=self.today, delivery_mode="pickup")
        line("Pære", status="confirmed", delivery_date=self.today, delivery_mode="delivery")  # they bring it
        self.assertEqual(self.names("pickups_today"), ["Eple", "Poteter"])

    def test_a_pickup_window_late_in_the_evening_counts_for_the_local_day(self):
        line("Sent", status="pickup_booked", pickup_from=timezone.make_aware(datetime.datetime(2026, 12, 21, 23, 30)))
        self.assertEqual(self.names("pickups_today"), ["Sent"])

    def test_no_next_step_finds_where_a_gift_has_gone_quiet(self):
        line("Stille", status="asked")
        line("Dialog", status="discussing")
        line("Med steg", status="asked", next_action="Ring på mandag")
        line("Med dato", status="discussing", next_action_on=self.today)
        line("Med henting", status="pickup_booked", pickup_from=timezone.now())
        line("Ikke spurt", status="planned")  # the plan view shows these
        line("Mottatt", status="delivered")
        line("Nei", status="declined")
        self.assertEqual(self.names("no_next_step"), ["Dialog", "Stille"])

    def test_to_thank_and_to_account_follow_what_has_arrived(self):
        line("A", status="delivered")
        line("B", status="delivered", thanked_on=self.today)
        line("C", status="delivered", accounted_on=self.today)
        line("D", status="confirmed")
        self.assertEqual(self.names("to_thank"), ["A", "C"])
        self.assertEqual(self.names("to_account"), ["A", "B"])


class DeclinedTests(TestCase):
    def test_a_declined_line_is_not_a_dropped_one(self):
        no = line("Kaffe", year=2025, status="declined", quantity_requested=50, unit="kg")
        gone = line("Te", year=2025, status="cancelled", quantity_requested=50, unit="kg")
        self.assertEqual(suggest_for_line(no).quantity, 50)  # ask again next year
        self.assertEqual(suggest_for_line(gone).quantity, 0)


class PipelineApiTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="eier", email="eier@example.test")
        self.leder = User.objects.create_user(username="leder", email="leder@example.test")
        event = Event.objects.create(title="Jul", is_active=True)
        Membership.objects.create(event=event, user=self.owner, role=Membership.ROLE_OWNER)
        Membership.objects.create(event=event, user=self.leder, role=Membership.ROLE_LEDER)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.donor = Donor.objects.create(name="Mat AS")

    def test_the_new_fields_are_saved_and_a_line_can_go_through_the_whole_way(self):
        item = FoodItem.objects.create(name="Poteter")
        created = self.client.post("/api/plan-lines/", {
            "year": 2026, "item": item.id, "donor": self.donor.id, "status": "discussing", "kind": "goods",
            "estimated_value": "4000.00", "needs_cold": True, "expiry_date": "2026-12-30",
            "next_action": "Bekreft hentetid", "next_action_on": "2026-12-22",
        }, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        url = f"/api/plan-lines/{created.data['id']}/"
        booked = self.client.patch(url, {
            "status": "pickup_booked", "pickup_from": "2026-12-23T09:00:00+01:00", "pickup_to": "2026-12-23T11:00:00+01:00",
            "pickup_address": "Storgata 1", "pickup_driver": "Per", "pickup_vehicle": "Varebil",
        }, format="json")
        self.assertEqual((booked.status_code, booked.data["status"], booked.data["pickup_driver"]), (200, "pickup_booked", "Per"))
        done = self.client.patch(url, {"status": "delivered", "accounted_on": "2026-12-24", "thanked_on": "2026-12-24"}, format="json")
        self.assertEqual((done.status_code, done.data["thanked_on"]), (200, "2026-12-24"))

    def test_a_pickup_window_cannot_end_before_it_starts(self):
        item = FoodItem.objects.create(name="Poteter")
        bad = self.client.post("/api/plan-lines/", {
            "year": 2026, "item": item.id, "pickup_from": "2026-12-23T11:00:00+01:00", "pickup_to": "2026-12-23T09:00:00+01:00",
        }, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertIn("pickup_to", bad.data)

    def test_the_lists_and_their_counts(self):
        line("Stille", status="asked", donor=self.donor)
        line("Mottatt", status="delivered", donor=self.donor)
        with mock.patch("api.crm.timezone.localdate", return_value=datetime.date(2026, 12, 21)):
            quiet = self.client.get("/api/plan-lines/?view=no_next_step&year=2026")
            summary = self.client.get("/api/crm/summary/?year=2026")
        self.assertEqual([row["item_name"] for row in quiet.data], ["Stille"])
        self.assertEqual(summary.data["pipeline"], {"pickups_today": 0, "no_next_step": 1, "to_thank": 1, "to_account": 1})
        self.assertEqual(self.client.get("/api/plan-lines/?view=nonsense").status_code, 400)

    def test_declined_lines_are_left_out_of_the_years_numbers_and_the_donors_record(self):
        line("Ja", status="delivered", donor=self.donor)
        line("Nei", status="declined", donor=self.donor)
        summary = self.client.get("/api/crm/summary/?year=2026")
        self.assertEqual((summary.data["lines"], summary.data["by_status"]), (1, {"delivered": 1}))
        donor = self.client.get(f"/api/donors/{self.donor.id}/")
        self.assertEqual(donor.data["years"][0]["lines"], 1)

    def test_a_booked_pickup_counts_as_promised_and_missing_if_the_year_is_over(self):
        line("Ute", year=2020, status="pickup_booked", donor=self.donor)
        years = self.client.get(f"/api/donors/{self.donor.id}/").data["years"]
        self.assertEqual((years[0]["confirmed"], years[0]["missing"]), (1, ["Ute"]))

    def test_leder_still_has_no_access(self):
        self.client.force_authenticate(self.leder)
        self.assertEqual(self.client.get("/api/plan-lines/?view=to_thank").status_code, 403)


class ThankTheGiverTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="eier", email="eier@example.test")
        event = Event.objects.create(title="Jul", is_active=True)
        Membership.objects.create(event=event, user=self.owner, role=Membership.ROLE_OWNER)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.donor = Donor.objects.create(name="Mat AS", last_contacted_on=datetime.date(2026, 1, 5))
        self.url = f"/api/donors/{self.donor.id}/thank/"

    def test_one_thank_you_marks_every_line_that_arrived_that_year(self):
        bread = line("Brød", donor=self.donor, status="delivered")
        cake = line("Kake", donor=self.donor, status="delivered")
        earlier = line("Melk", donor=self.donor, status="delivered", thanked_on=datetime.date(2026, 12, 1))
        waiting = line("Ost", donor=self.donor, status="confirmed")
        last_year = line("Brød", year=2025, donor=self.donor, status="delivered")
        other = line("Smør", donor=Donor.objects.create(name="Annen"), status="delivered")
        today = timezone.localdate()

        response = self.client.post(self.url, {"year": 2026}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(sorted(response.data["thanked"]), sorted([bread.id, cake.id]))
        self.assertEqual(response.data["previous_last_contacted_on"], datetime.date(2026, 1, 5))
        for row in (bread, cake, earlier, waiting, last_year, other):
            row.refresh_from_db()
        self.assertEqual((bread.thanked_on, cake.thanked_on), (today, today))
        self.assertEqual(earlier.thanked_on, datetime.date(2026, 12, 1))  # keeps the day it was done
        self.assertEqual((waiting.thanked_on, last_year.thanked_on, other.thanked_on), (None, None, None))
        self.donor.refresh_from_db()
        self.assertEqual(self.donor.last_contacted_on, today)

    def test_nothing_to_thank_for_changes_nothing(self):
        line("Ost", donor=self.donor, status="confirmed")
        response = self.client.post(self.url, {"year": 2026}, format="json")
        self.assertEqual(response.data["thanked"], [])
        self.donor.refresh_from_db()
        self.assertEqual(self.donor.last_contacted_on, datetime.date(2026, 1, 5))

    def test_a_year_is_required(self):
        self.assertEqual(self.client.post(self.url, {}, format="json").status_code, 400)

    def test_only_admins_may_thank(self):
        row = line("Brød", donor=self.donor, status="delivered")
        self.client.force_authenticate(User.objects.create_user(username="friv", email="friv@example.test"))
        self.assertEqual(self.client.post(self.url, {"year": 2026}, format="json").status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post(self.url, {"year": 2026}, format="json").status_code, 401)
        row.refresh_from_db()
        self.assertIsNone(row.thanked_on)


class ThankDraftTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="eier", email="eier@example.test")
        self.event = Event.objects.create(title="Jul", is_active=True)
        Membership.objects.create(event=self.event, user=self.owner, role=Membership.ROLE_OWNER)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.donor = Donor.objects.create(name="Mat AS")
        DonorContact.objects.create(donor=self.donor, name="Kari Nordmann", email="kari@example.test", is_primary=True)
        self.url = f"/api/donors/{self.donor.id}/thank-draft/"
        line("Brød", donor=self.donor, status="delivered", quantity_confirmed=50, unit="stk")
        line("Poteter", donor=self.donor, status="delivered", quantity_confirmed=200, quantity_received=Decimal("80.5"), unit="kg")
        line("Kake", donor=self.donor, status="delivered", quantity_confirmed=10, quantity_received=0)
        line("Ost", donor=self.donor, status="confirmed", quantity_confirmed=5)

    def test_without_ai_the_template_names_only_what_arrived(self):
        with mock.patch("api.donor_inbox.run_task") as run:
            run.side_effect = AIError("disabled", "AI er slått av for arrangementet.")
            data = self.client.post(self.url, {"year": 2026}, format="json").data
        self.assertEqual((data["ai"], data["ai_message"], data["email"]), (False, "", "kari@example.test"))
        self.assertIn("Hei Kari,", data["body"])
        self.assertIn("- Brød (50 stk)\n- Poteter (80,5 kg)\n", data["body"])
        self.assertNotIn("Kake", data["body"])
        self.assertNotIn("Ost", data["body"])

    def test_with_ai_it_gets_the_facts_and_nothing_is_saved(self):
        drafted = mock.Mock(data={"subject": "Tusen takk", "body": "Hei Kari, takk!"})
        with mock.patch("api.donor_inbox.run_task", return_value=drafted) as run:
            data = self.client.post(self.url, {"year": 2026, "instruction": "Nevn at vi sees"}, format="json").data
        self.assertEqual((data["ai"], data["subject"], data["body"]), (True, "Tusen takk", "Hei Kari, takk!"))
        _, task, context = run.call_args.args
        self.assertEqual(task, "draft_donor_thanks")
        self.assertEqual(context["given"], ["Brød (50 stk)", "Poteter (80,5 kg)"])
        self.assertEqual((context["first_name"], context["instruction"]), ("Kari", "Nevn at vi sees"))
        self.assertNotIn("kari@example.test", DraftDonorThanks().user(context))
        self.assertFalse(PlanLine.objects.filter(thanked_on__isnull=False).exists())

    def test_when_the_ai_fails_the_template_comes_with_the_reason(self):
        with mock.patch("api.donor_inbox.run_task", side_effect=AIError("provider_error", "Noe gikk galt.")):
            data = self.client.post(self.url, {"year": 2026}, format="json").data
        self.assertEqual((data["ai"], data["ai_message"]), (False, "Noe gikk galt."))
        self.assertIn("Brød", data["body"])

    def test_nothing_arrived_nothing_to_draft(self):
        response = self.client.post(self.url, {"year": 2025}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_only_admins(self):
        self.client.force_authenticate(User.objects.create_user(username="friv", email="friv@example.test"))
        self.assertEqual(self.client.post(self.url, {"year": 2026}, format="json").status_code, 403)
