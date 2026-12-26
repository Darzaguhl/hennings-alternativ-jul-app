"""Mail from volunteers about their signup: what the AI proposes, what a click does, and when it acts alone."""
import datetime
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from . import signup_mail
from .ai import AIError
from .ai.service import TaskResult
from .ai.tasks import TASKS
from .models import Assignment, DonorMessage, Event, Membership, Shift, ShiftConflict, ShiftSignup, User
from .tests import make_event, make_slot


def plan_data(intent="avmelding", confidence="hoy", actions=(), unclear=""):
    return {"intent": intent, "confidence": confidence, "summary": "Vil melde seg av.", "unclear": unclear,
            "actions": [{"action": a, "slot_id": s, "reason": "Fordi e-posten sier det."} for a, s in actions]}


class Base(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="admin", email="admin@example.test")
        self.leder = User.objects.create_user(username="leder", email="leder@example.test")
        self.kari = User.objects.create_user(username="kari", email="kari@example.test", first_name="Kari", last_name="Test")
        self.event = make_event(title="Jul", created_by=self.admin, ai_provider="anthropic")
        Membership.objects.create(event=self.event, user=self.leder, role=Membership.ROLE_LEDER)
        self.today = timezone.localdate()
        self.vakt1 = self.vakt("Vakt 1", 3)
        self.vakt2 = self.vakt("Vakt 2", 5)
        self.vakt3 = self.vakt("Vakt 3", 7)
        self.kjokken = make_slot(self.vakt1, skill_name="Kjøkken")
        self.servering = make_slot(self.vakt2, skill_name="Servering", capacity=1)
        self.oppvask = make_slot(self.vakt3, skill_name="Oppvask")
        ShiftSignup.objects.create(oppgave_slot=self.kjokken, user=self.kari)
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def vakt(self, title, days):
        return Shift.objects.create(event=self.event, title=title, date=self.today + datetime.timedelta(days=days),
                                    start_time=datetime.time(10), end_time=datetime.time(14), created_by=self.admin)

    def mail(self, from_email="kari@example.test", body="Hei, jeg kan ikke komme på kjøkken likevel."):
        return DonorMessage.objects.create(source="feed", from_email=from_email, from_name="Kari Test", subject="Avmelding",
                                           body=body, volunteer=signup_mail.match_volunteer(from_email), topic="volunteer")

    def planned(self, data, mode="assisted", **mail):
        self.event.signup_mail_mode = mode
        self.event.save()
        message = self.mail(**mail)
        with mock.patch("api.signup_mail.run_task", return_value=TaskResult(data, "m")), \
                mock.patch("api.signup_mail.notices._tell") as tell:
            signup_mail.plan(message, self.event)
        message.refresh_from_db()
        return message, tell


class MatchingAndCleaningTests(Base):
    def test_a_sender_matches_only_when_exactly_one_registered_person_has_that_address(self):
        self.assertEqual(signup_mail.match_volunteer("KARI@example.test"), self.kari)
        self.assertIsNone(signup_mail.match_volunteer("ukjent@example.test"))
        self.assertIsNone(signup_mail.match_volunteer(""))
        # The database allows an address on only one person, so "exactly one" only ever meets zero or one.
        self.kari.deleted_at = timezone.now()
        self.kari.save()
        self.assertIsNone(signup_mail.match_volunteer("kari@example.test"))  # an erased person is not matched

    def test_the_ai_can_only_point_at_slots_from_the_right_list(self):
        ctx = signup_mail.build_context(self.mail(), self.event, self.kari)
        self.assertEqual(ctx["current_ids"], {self.kjokken.id})
        self.assertNotIn(self.kjokken.id, ctx["available_ids"] - {self.kjokken.id})
        data = TASKS["plan_signup_message"].clean(plan_data(actions=[
            ("withdraw", self.kjokken.id), ("withdraw", self.oppvask.id),  # not signed up for that one
            ("signup", 99999),  # no such oppgave
            ("signup", self.oppvask.id), ("signup", self.oppvask.id),  # twice
        ]), ctx)
        self.assertEqual([(a["action"], a["slot_id"]) for a in data["actions"]], [("withdraw", self.kjokken.id), ("signup", self.oppvask.id)])

    def test_the_list_of_open_oppgaver_leaves_out_full_ones_and_past_vakter(self):
        ShiftSignup.objects.create(oppgave_slot=self.servering, user=User.objects.create_user(username="x", email="x@example.test"))
        old = make_slot(self.vakt("Gammel", -2), skill_name="Gammel")
        ctx = signup_mail.build_context(self.mail(), self.event, self.kari)
        self.assertNotIn(self.servering.id, ctx["available_ids"])
        self.assertNotIn(old.id, ctx["available_ids"])
        self.assertIn(self.oppvask.id, ctx["available_ids"])
        self.assertNotIn("kari", ctx["current"] + ctx["available"])  # no name or address goes to the AI


class AssistedTests(Base):
    def test_the_plan_is_kept_with_readable_labels_and_nothing_is_done_yet(self):
        message, tell = self.planned(plan_data(actions=[("withdraw", self.kjokken.id)]))
        self.assertEqual(message.signup_plan["actions"][0]["label"], f"Vakt 1 · {self.vakt1.date.day}. {signup_mail.MONTHS[self.vakt1.date.month - 1]} 10:00–14:00 · Kjøkken")
        self.assertTrue(ShiftSignup.objects.filter(oppgave_slot=self.kjokken, user=self.kari).exists())
        self.assertEqual((message.status, message.signup_result), ("new", {}))
        tell.assert_not_called()

    def test_one_click_does_it_tells_the_volunteer_and_marks_the_mail_handled(self):
        message, _ = self.planned(plan_data(actions=[("withdraw", self.kjokken.id)]))
        with mock.patch("api.signup_mail.notices._tell") as tell:
            reply = self.client.post(f"/api/donor-messages/{message.id}/apply/", {"actions": [0]}, format="json")
        self.assertEqual(reply.status_code, 200, reply.data)
        self.assertFalse(ShiftSignup.objects.filter(user=self.kari).exists())
        message.refresh_from_db()
        self.assertEqual((message.status, message.handled_by, message.signup_result["auto"]), ("handled", self.admin, False))
        lines = tell.call_args[0][2]
        self.assertTrue(lines[0].startswith("Du er meldt av: Vakt 1"))
        self.assertIn("post@alternativjul.no", lines[-1])

    def test_withdrawing_the_last_signup_on_a_vakt_also_drops_the_placement(self):
        Assignment.objects.create(oppgave_slot=self.kjokken, user=self.kari, confirmed_by=self.admin)
        message, _ = self.planned(plan_data(actions=[("withdraw", self.kjokken.id)]))
        with mock.patch("api.signup_mail.notices._tell"):
            signup_mail.apply(message, [0], actor=self.admin)
        self.assertFalse(Assignment.objects.filter(user=self.kari).exists())

    def test_a_change_is_all_or_nothing_when_the_new_oppgave_has_filled_up(self):
        message, _ = self.planned(plan_data("endring", actions=[("withdraw", self.kjokken.id), ("signup", self.servering.id)]))
        ShiftSignup.objects.create(oppgave_slot=self.servering, user=User.objects.create_user(username="y", email="y@example.test"))
        reply = self.client.post(f"/api/donor-messages/{message.id}/apply/", {"actions": [0, 1]}, format="json")
        self.assertEqual(reply.status_code, 400)
        self.assertIn("Full", str(reply.data))
        self.assertTrue(ShiftSignup.objects.filter(oppgave_slot=self.kjokken, user=self.kari).exists())  # still signed up
        message.refresh_from_db()
        self.assertEqual((message.status, message.signup_result), ("new", {}))

    def test_a_signup_meets_the_same_rules_as_one_the_volunteer_makes(self):
        ShiftConflict.objects.create(event=self.event, shift_a=self.vakt1, shift_b=self.vakt2)
        message, _ = self.planned(plan_data("ny_paamelding", confidence="middels", actions=[("signup", self.servering.id)]))
        reply = self.client.post(f"/api/donor-messages/{message.id}/apply/", {"actions": [0]}, format="json")
        self.assertEqual(reply.status_code, 400)
        self.assertIn("Kan ikke kombineres", str(reply.data))
        self.assertFalse(ShiftSignup.objects.filter(oppgave_slot=self.servering).exists())

    def test_an_unregistered_sender_gets_a_plan_to_read_but_nothing_can_be_done(self):
        message, _ = self.planned(plan_data("ny_paamelding", actions=[("signup", self.oppvask.id)]), from_email="ukjent@example.test")
        self.assertIsNone(message.volunteer)
        reply = self.client.post(f"/api/donor-messages/{message.id}/apply/", {"actions": [0]}, format="json")
        self.assertEqual(reply.status_code, 400)
        self.assertIn("ikke en registrert frivillig", str(reply.data))

    def test_it_cannot_be_done_twice_and_can_be_undone(self):
        message, _ = self.planned(plan_data(actions=[("withdraw", self.kjokken.id)]))
        with mock.patch("api.signup_mail.notices._tell") as tell:
            self.client.post(f"/api/donor-messages/{message.id}/apply/", {"actions": [0]}, format="json")
            again = self.client.post(f"/api/donor-messages/{message.id}/apply/", {"actions": [0]}, format="json")
            self.assertEqual(again.status_code, 400)
            undone = self.client.post(f"/api/donor-messages/{message.id}/undo/", format="json")
        self.assertEqual(undone.status_code, 200, undone.data)
        self.assertTrue(ShiftSignup.objects.filter(oppgave_slot=self.kjokken, user=self.kari).exists())
        message.refresh_from_db()
        self.assertEqual((message.status, message.signup_result["undone"]), ("new", True))
        self.assertIn("tilbakeført", tell.call_args[0][3])

    def test_only_admins_may_do_it(self):
        message, _ = self.planned(plan_data(actions=[("withdraw", self.kjokken.id)]))
        self.client.force_authenticate(self.leder)
        self.assertEqual(self.client.post(f"/api/donor-messages/{message.id}/apply/", {"actions": [0]}, format="json").status_code, 403)
        self.assertEqual(self.client.post(f"/api/donor-messages/{message.id}/undo/", format="json").status_code, 403)

    def test_when_the_mode_is_off_nothing_is_planned(self):
        self.event.signup_mail_mode = "off"
        self.event.save()
        message = self.mail()
        with mock.patch("api.signup_mail.run_task") as run:
            signup_mail.route(message, self.event)
        run.assert_not_called()
        self.assertEqual(message.signup_plan, {})


class AutonomousTests(Base):
    def auto(self, data, **mail):
        message, tell = self.planned(data, mode="autonomous", **mail)
        return message, tell

    def test_a_clear_avmelding_from_a_known_address_is_done_alone_and_the_volunteer_is_told(self):
        Event.objects.update(cancel_needs_approval=False)  # leaving on their own
        self.event.refresh_from_db()  # the helper saves this object again
        message, tell = self.auto(plan_data(actions=[("withdraw", self.kjokken.id)]))
        self.assertFalse(ShiftSignup.objects.filter(user=self.kari).exists())
        self.assertEqual((message.status, message.signup_result["auto"], message.handled_by), ("handled", True, None))
        tell.assert_called_once()

    def test_a_simple_change_is_done_alone(self):
        Event.objects.update(cancel_needs_approval=False)  # leaving on their own
        self.event.refresh_from_db()  # the helper saves this object again
        message, _ = self.auto(plan_data("endring", actions=[("withdraw", self.kjokken.id), ("signup", self.oppvask.id)]))
        self.assertEqual(list(ShiftSignup.objects.filter(user=self.kari).values_list("oppgave_slot", flat=True)), [self.oppvask.id])
        self.assertTrue(message.signup_result["auto"])

    def test_where_a_signup_is_binding_the_avmelding_waits_for_a_planner(self):
        message, tell = self.auto(plan_data(actions=[("withdraw", self.kjokken.id)]))
        self.assertTrue(ShiftSignup.objects.filter(user=self.kari).exists())
        self.assertEqual((message.status, message.signup_result), ("new", {}))
        self.assertIn("bindende", message.signup_plan["auto_refused"])
        tell.assert_not_called()

    def test_it_waits_for_a_click_when_the_mail_is_not_clear_enough(self):
        message, tell = self.auto(plan_data(confidence="middels", actions=[("withdraw", self.kjokken.id)]))
        self.assertEqual((message.status, message.signup_result), ("new", {}))
        self.assertTrue(ShiftSignup.objects.filter(user=self.kari).exists())
        tell.assert_not_called()

    def test_a_new_signup_never_waits_for_no_one(self):
        message, _ = self.auto(plan_data("ny_paamelding", actions=[("signup", self.oppvask.id)]))
        self.assertEqual(message.signup_result, {})
        message, _ = self.auto(plan_data("endring", actions=[("signup", self.oppvask.id)]))  # a change that withdraws nothing
        self.assertEqual(message.signup_result, {})

    def test_an_unknown_address_is_never_acted_on(self):
        message, _ = self.auto(plan_data(actions=[("withdraw", self.kjokken.id)]), from_email="ukjent@example.test")
        self.assertEqual(message.signup_result, {})
        self.assertTrue(ShiftSignup.objects.filter(oppgave_slot=self.kjokken).exists())

    def test_a_vakt_today_or_tomorrow_is_left_to_a_person_only_later_ones_are_automatic(self):
        soon = make_slot(self.vakt("I dag", 0), skill_name="Natt")
        ShiftSignup.objects.create(oppgave_slot=soon, user=self.kari)
        message, _ = self.auto(plan_data(actions=[("withdraw", soon.id)]))
        self.assertEqual(message.signup_result, {})
        self.assertTrue(ShiftSignup.objects.filter(oppgave_slot=soon, user=self.kari).exists())

    def test_a_change_the_rules_refuse_is_not_half_done_and_says_why(self):
        ShiftSignup.objects.create(oppgave_slot=self.servering, user=User.objects.create_user(username="z", email="z@example.test"))
        message, _ = self.auto(plan_data("endring", actions=[("withdraw", self.kjokken.id), ("signup", self.servering.id)]))
        self.assertTrue(ShiftSignup.objects.filter(oppgave_slot=self.kjokken, user=self.kari).exists())
        self.assertIn("Full", message.signup_plan["auto_refused"])
        self.assertEqual(message.status, "new")

    def test_assisted_mode_never_acts_alone(self):
        message, _ = self.planned(plan_data(actions=[("withdraw", self.kjokken.id)]), mode="assisted")
        self.assertEqual(message.signup_result, {})


class RoutingTests(Base):
    def sort(self, category, **mail):
        message = DonorMessage.objects.create(source="feed", from_email="kari@example.test", subject="Hei", body="Hei", **mail)
        sorted_ = {"category": category, "urgency": "vanlig", "summary": "S", "items": [], "next_action": "", "next_action_date": None,
                   "pickup": {"date": None, "time_window": None, "address": None, "needs_cold": None, "expiry_date": None}}
        from . import donor_inbox
        with mock.patch("api.donor_inbox.run_task", return_value=TaskResult(sorted_, "m")), \
                mock.patch("api.signup_mail.run_task", return_value=TaskResult(plan_data(actions=[("withdraw", self.kjokken.id)]), "m")):
            donor_inbox.sort(message.id)
        message.refresh_from_db()
        return message

    def test_a_mail_the_ai_calls_frivillig_goes_to_the_signup_list_and_is_matched_and_planned(self):
        from .models import Donor, DonorContact

        donor = Donor.objects.create(name="Kari AS")
        DonorContact.objects.create(donor=donor, email="kari@example.test")
        message = self.sort("frivillig", donor=donor)
        self.assertEqual((message.topic, message.donor, message.volunteer), ("volunteer", None, self.kari))
        self.assertEqual(len(message.signup_plan["actions"]), 1)
        listed = lambda topic: [m["id"] for m in self.client.get(f"/api/donor-messages/?topic={topic}").data]
        self.assertEqual((listed("volunteer"), listed("donor")), ([message.id], []))

    def test_a_donor_mail_stays_with_the_donors_and_gets_no_signup_plan(self):
        message = self.sort("tilbud")
        self.assertEqual((message.topic, message.signup_plan), ("donor", {}))

    def test_a_reply_draft_for_a_volunteer_uses_the_volunteer_prompt(self):
        message = self.mail()
        with mock.patch("api.donor_inbox.run_task", return_value=TaskResult({"subject": "Re: Avmelding", "body": "Hei Kari, takk."}, "m")) as run:
            reply = self.client.post(f"/api/donor-messages/{message.id}/draft/", {"instruction": "Takk"}, format="json")
        self.assertEqual(reply.status_code, 200, reply.data)
        self.assertEqual(run.call_args[0][1], "draft_volunteer_reply")
        self.assertEqual(set(run.call_args[0][2]), {"first_name", "summary", "subject", "body", "instruction"})  # no donor data


class SettingTests(Base):
    def test_the_mode_is_set_with_the_ai_settings_by_an_admin_only(self):
        url = f"/api/events/{self.event.id}/ai/"
        self.assertEqual(self.client.get(url).data["signup_mail_mode"], "assisted")
        self.assertEqual(self.client.put(url, {"signup_mail_mode": "autonomous"}, format="json").data["signup_mail_mode"], "autonomous")
        self.assertEqual(self.client.put(url, {"signup_mail_mode": "alt"}, format="json").status_code, 400)
        self.client.force_authenticate(self.leder)
        self.assertEqual(self.client.put(url, {"signup_mail_mode": "off"}, format="json").status_code, 403)
        self.event.refresh_from_db()
        self.assertEqual(self.event.signup_mail_mode, "autonomous")


class ByAddressTests(Base):
    """Who it is from decides the side without any AI; the AI only catches new people and the doubtful ones."""

    def arrive(self, category=None, from_email="kari@example.test", source="feed"):
        from . import donor_inbox

        with mock.patch("api.donor_inbox.start_sorting"):
            message = donor_inbox.intake(source, body="Hei", subject="Hei", from_email=from_email)
        if category:
            sorted_ = {"category": category, "urgency": "vanlig", "summary": "S", "items": [], "next_action": "", "next_action_date": None,
                       "pickup": {"date": None, "time_window": None, "address": None, "needs_cold": None, "expiry_date": None}}
            with mock.patch("api.donor_inbox.run_task", return_value=TaskResult(sorted_, "m")), \
                    mock.patch("api.signup_mail.run_task", return_value=TaskResult(plan_data(), "m")):
                donor_inbox.sort(message.id)
        message.refresh_from_db()
        return message

    def donor_with(self, email):
        from .models import Donor, DonorContact

        donor = Donor.objects.create(name="Mat AS")
        DonorContact.objects.create(donor=donor, email=email)
        return donor

    def test_without_ai_a_known_volunteers_mail_goes_to_the_signup_list(self):
        message = self.arrive()
        self.assertEqual((message.topic, message.volunteer, message.donor), ("volunteer", self.kari, None))

    def test_without_ai_a_known_donor_and_a_stranger_stay_with_the_donors(self):
        donor = self.donor_with("ola@matas.no")
        message = self.arrive(from_email="ola@matas.no")
        self.assertEqual((message.topic, message.donor), ("donor", donor))
        self.assertEqual(self.arrive(from_email="ny@ukjent.no").topic, "donor")

    def test_an_address_that_is_both_stays_with_the_donors_until_the_ai_says_otherwise(self):
        donor = self.donor_with("kari@example.test")
        message = self.arrive()
        self.assertEqual((message.topic, message.donor), ("donor", donor))
        self.assertEqual(self.arrive("sporsmal").topic, "donor")
        self.assertEqual(self.arrive("frivillig").topic, "volunteer")

    def test_a_shared_company_domain_does_not_outweigh_being_the_volunteer(self):
        self.donor_with("sjef@example.test")  # same domain as Kari, another person
        message = self.arrive()
        self.assertEqual((message.topic, message.volunteer, message.donor), ("volunteer", self.kari, None))

    def test_the_ai_catches_a_new_volunteer(self):
        message = self.arrive("frivillig", from_email="ny@ukjent.no")
        self.assertEqual((message.topic, message.volunteer), ("volunteer", None))

    def test_a_volunteers_question_stays_a_volunteers_but_an_offer_goes_to_the_donors(self):
        self.assertEqual(self.arrive("sporsmal").topic, "volunteer")
        offer = self.arrive("tilbud")
        self.assertEqual((offer.topic, offer.volunteer, offer.signup_plan), ("donor", None, {}))

    def test_the_gift_form_is_for_gifts_whoever_fills_it_in(self):
        self.assertEqual(self.arrive(source="form").topic, "donor")

    def test_a_second_reading_does_not_wipe_or_repeat_what_was_done(self):
        message = self.mail()
        message.signup_result = {"applied_at": "2026-12-22T10:00:00+00:00", "undone": True, "actions": []}
        message.save()
        with mock.patch("api.signup_mail.run_task") as run:
            signup_mail.plan(message, self.event)
        run.assert_not_called()
        self.assertTrue(message.signup_result["undone"])

