"""Everyone's signups: where each came from, what was taken back, and who may read it."""
from django.db import connection
from django.test.utils import CaptureQueriesContext

from . import signup_log, signup_mail
from .models import Event, Membership, ShiftSignup, SignupLog, User
from .tests import SignupRuleBase


class SignupLogTests(SignupRuleBase):
    def post(self, slot, action="signup", user=None, **body):
        self.client.force_authenticate(user=user or self.volunteer)
        return self.client.post(f"/api/oppgave-slots/{slot.id}/{action}/", body, format="json")

    def overview(self, user=None):
        self.client.force_authenticate(user=user or self.admin)
        return self.client.get(f"/api/signups/?event={self.event.id}")

    def test_web_and_app_signups_and_withdrawals_are_kept_with_where_they_came_from(self):
        buffet, kitchen = self.slot(1, "Buffet"), self.slot(1, "Kjøkken")
        self.post(buffet, via="web")
        self.post(kitchen)
        self.post(buffet, "withdraw")
        rows = list(SignupLog.objects.order_by("id").values_list("action", "source"))
        self.assertEqual(rows, [("signup", "web"), ("signup", "app"), ("withdraw", "app")])
        (person,) = self.overview().data
        self.assertEqual(person["sources"], ["app", "web"])
        self.assertEqual([c["name"] for v in person["vakter"] for c in v["choices"]], ["Kjøkken"])
        self.assertEqual([h["action"] for h in person["history"]], ["withdraw", "signup", "signup"])
        self.assertIn("Buffet", person["history"][0]["label"])

    def test_a_refused_signup_is_not_logged(self):
        buffet = self.slot(1, "Buffet")
        self.post(buffet)
        self.assertEqual(self.post(buffet).status_code, 400)
        self.assertEqual(SignupLog.objects.count(), 1)

    def test_the_wishes_are_ranked_with_the_fallback_apart(self):
        for slot in (self.slot(1, "Vertskap"), self.flex(1), self.slot(1, "Buffet"), self.slot(3, "Oppvask")):
            self.post(slot)
        (person,) = self.overview().data
        first, second = person["vakter"]
        self.assertEqual(([(c["choice"], c["name"]) for c in first["choices"]], first["fallback"]), ([(1, "Vertskap"), (2, "Buffet")], True))
        self.assertEqual(([(c["choice"], c["name"]) for c in second["choices"]], second["fallback"]), ([(1, "Oppvask")], False))

    def test_someone_who_withdrew_everything_is_still_listed_with_their_history(self):
        Event.objects.update(cancel_needs_approval=False)  # leaving on their own
        buffet = self.slot(1, "Buffet")
        self.post(buffet)
        self.post(buffet, "withdraw")
        (person,) = self.overview().data
        self.assertEqual((person["vakter"], len(person["history"])), ([], 2))

    def test_changes_from_email_are_logged_as_email(self):
        self.post(self.slot(1, "Buffet"))
        signup_mail._withdraw(self.volunteer, ShiftSignup.objects.get().oppgave_slot_id)
        signup_mail._signup(self.volunteer, self.slot(3, "Oppvask").id)
        self.assertEqual(list(SignupLog.objects.order_by("id").values_list("source", flat=True)), ["app", "email", "email"])

    def test_who_did_something_last_comes_first_and_the_reads_do_not_grow_with_people(self):
        slot = self.slot(1, "Buffet")
        self.post(slot)
        with CaptureQueriesContext(connection) as one:
            signup_log.everyone(self.event)
        for n in range(6):
            self.post(slot, user=User.objects.create_user(username=f"v{n}", email=f"v{n}@example.test"))
        with CaptureQueriesContext(connection) as many:
            people = signup_log.everyone(self.event)
        self.assertEqual((len(one), len(people), people[0]["email"]), (len(many), 7, "v5@example.test"))

    def test_only_admins_read_everyone_and_a_person_sees_their_own_history(self):
        self.post(self.slot(1, "Buffet"))
        leder = User.objects.create_user(username="leder", email="leder@example.test")
        Membership.objects.create(event=self.event, user=leder, role=Membership.ROLE_LEDER)
        self.assertEqual(self.overview(leder).status_code, 403)
        self.assertEqual(self.overview(self.volunteer).status_code, 403)
        url = f"/api/users/{self.volunteer.id}/profile/"
        self.client.force_authenticate(user=self.volunteer)
        self.assertEqual(len(self.client.get(url).data["signup_history"]), 1)
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(len(self.client.get(url).data["signup_history"]), 1)

    def test_the_first_signup_is_kept_apart_from_the_latest_change(self):
        buffet = self.slot(1, "Buffet")
        self.post(buffet)
        first = SignupLog.objects.get().created_at
        self.post(self.slot(1, "Kjøkken"))
        self.post(buffet, "withdraw")
        (person,) = self.overview().data
        self.assertEqual(person["first_at"], first)
        self.assertEqual(person["last_at"], SignupLog.objects.order_by("-id").first().created_at)
        self.assertGreater(person["last_at"], person["first_at"])

