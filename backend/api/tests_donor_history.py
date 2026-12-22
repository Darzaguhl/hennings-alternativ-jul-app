"""A donor's history: messages, notes about contact and gift lines in one timeline, and that merging keeps it."""
import datetime

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Donor, DonorMessage, DonorNote, Event, FoodItem, Membership, PlanLine, User


def line(donor, name="Poteter", year=2026, **fields):
    item, _ = FoodItem.objects.get_or_create(name=name)
    return PlanLine.objects.create(year=year, item=item, donor=donor, **fields)


class HistoryTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="eier", email="eier@example.test", first_name="Eva", last_name="Eier")
        self.leder = User.objects.create_user(username="leder", email="leder@example.test")
        event = Event.objects.create(title="Jul", is_active=True)
        Membership.objects.create(event=event, user=self.owner, role=Membership.ROLE_OWNER)
        Membership.objects.create(event=event, user=self.leder, role=Membership.ROLE_LEDER)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.donor = Donor.objects.create(name="Mat AS")

    def test_a_note_is_added_with_who_wrote_it_and_moves_last_contacted_forward(self):
        reply = self.client.post("/api/donor-notes/", {"donor": self.donor.id, "kind": "call", "text": "  Ringte, de tenker på 300 kg  ", "occurred_on": "2026-12-20"}, format="json")
        self.assertEqual(reply.status_code, 201, reply.data)
        self.assertEqual((reply.data["text"], reply.data["created_by_name"]), ("Ringte, de tenker på 300 kg", "Eva Eier"))
        self.donor.refresh_from_db()
        self.assertEqual(self.donor.last_contacted_on, datetime.date(2026, 12, 20))

    def test_an_older_note_does_not_move_the_date_back_and_a_future_one_does_not_move_it_at_all(self):
        self.donor.last_contacted_on = datetime.date(2026, 12, 18)
        self.donor.save()
        self.client.post("/api/donor-notes/", {"donor": self.donor.id, "text": "Gammelt", "occurred_on": "2026-11-01"}, format="json")
        future = (timezone.localdate() + datetime.timedelta(days=30)).isoformat()
        self.client.post("/api/donor-notes/", {"donor": self.donor.id, "text": "Avtalt møte", "occurred_on": future}, format="json")
        self.donor.refresh_from_db()
        self.assertEqual(self.donor.last_contacted_on, datetime.date(2026, 12, 18))

    def test_an_empty_note_is_refused_and_a_note_cannot_move_to_another_donor(self):
        self.assertEqual(self.client.post("/api/donor-notes/", {"donor": self.donor.id, "text": "   "}, format="json").status_code, 400)
        note = DonorNote.objects.create(donor=self.donor, text="x")
        other = Donor.objects.create(name="Annen")
        self.assertEqual(self.client.patch(f"/api/donor-notes/{note.id}/", {"donor": other.id}, format="json").status_code, 400)

    def test_the_timeline_mixes_messages_notes_and_lines_newest_first_with_year_totals(self):
        DonorMessage.objects.create(donor=self.donor, subject="Poteter", body="Hei", ai_summary="Tilbyr poteter", ai_category="tilbud",
                                    received_at=timezone.make_aware(datetime.datetime(2026, 12, 10, 12, 0)))
        DonorNote.objects.create(donor=self.donor, kind="call", text="Ringte", occurred_on=datetime.date(2026, 12, 15))
        line(self.donor, "Poteter", status="delivered", unit="kg", quantity_received=200, estimated_value=4000, delivery_date=datetime.date(2026, 12, 22))
        line(self.donor, "Løk", status="delivered", unit="kg", quantity_confirmed=50, estimated_value=500, delivery_date=datetime.date(2026, 12, 5))
        line(self.donor, "Kaffe", status="declined", delivery_date=datetime.date(2026, 12, 1))
        line(self.donor, "Te", status="cancelled", delivery_date=datetime.date(2026, 12, 2))
        line(self.donor, "Eple", year=2025, status="delivered", unit="stk", quantity_received=10, delivery_date=datetime.date(2025, 12, 20))

        data = self.client.get(f"/api/donors/{self.donor.id}/history/").data
        dates = [e["date"] for e in data["events"]]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertEqual({e["type"] for e in data["events"]}, {"message", "note", "line"})
        self.assertEqual(data["events"][0]["item_name"], "Poteter")  # the 22nd is newest
        first, second = data["years"]
        self.assertEqual((first["year"], first["lines"], first["delivered"], first["declined"]), (2026, 2, 2, 1))  # declined and cancelled are not counted as lines
        self.assertEqual((str(first["value_received"]), str(first["kg_received"])), ("4500.00", "250.00"))
        self.assertEqual((second["year"], str(second["kg_received"])), (2025, "0"))  # stk is not kg

    def test_merging_donors_keeps_the_messages_and_notes_and_the_new_line_fields(self):
        keep = Donor.objects.create(name="Bama Dagligvare")
        DonorMessage.objects.create(donor=self.donor, body="Hei")
        DonorNote.objects.create(donor=self.donor, text="Ringte")
        item = FoodItem.objects.create(name="Agurk")
        PlanLine.objects.create(year=2026, item=item, donor=keep)
        PlanLine.objects.create(year=2026, item=item, donor=self.donor, thanked_on=datetime.date(2026, 12, 24), next_action="Ring", estimated_value=900)
        self.assertEqual(self.client.post(f"/api/donors/{self.donor.id}/merge/", {"into": keep.id}, format="json").status_code, 200)
        self.assertEqual((keep.messages.count(), keep.contact_notes.count()), (1, 1))
        merged = PlanLine.objects.get(donor=keep, item=item)
        self.assertEqual((merged.thanked_on, merged.next_action, merged.estimated_value), (datetime.date(2026, 12, 24), "Ring", 900))

    def test_leder_has_no_access(self):
        self.client.force_authenticate(self.leder)
        self.assertEqual(self.client.get(f"/api/donors/{self.donor.id}/history/").status_code, 403)
        self.assertEqual(self.client.post("/api/donor-notes/", {"donor": self.donor.id, "text": "x"}, format="json").status_code, 403)
