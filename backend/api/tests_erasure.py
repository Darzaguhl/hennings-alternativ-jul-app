import datetime

from django.utils import timezone
from rest_framework.test import APIClient, APITestCase
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken

from .models import (
    AbsenceExcuse, Assignment, Commendation, EventCheckIn, Invite, Membership, PasswordSetupToken,
    PushDevice, Rating, ShiftSignup, SocialIdentity, StandingOverride, User, X1Signup,
)
from .tests_planning import PlanningBase


class ErasureBase(PlanningBase):
    def setUp(self):
        super().setUp()
        self.kari.about = "Jeg liker å lage mat"
        self.kari.address = "Gate 1"
        self.kari.birthdate = datetime.date(1990, 1, 1)
        self.kari.experience_notes = "Sykepleier"
        self.kari.admin_notes = "Vanskelig i fjor"
        self.kari.skills.add(self.kitchen.skill)
        self.kari.save()
        self.shift.date = timezone.localdate()
        self.shift.save()
        self.placed = Assignment.objects.create(event=self.event, shift=self.shift, oppgave_slot=self.kitchen, user=self.kari)
        self.arrival = EventCheckIn.objects.create(event=self.event, shift=self.shift, user=self.kari, date=self.shift.date)
        self.signup = ShiftSignup.objects.get(user=self.kari, oppgave_slot=self.kitchen)
        self.signup.experience_notes, self.signup.has_relevant_experience = "Kokk i 5 år", True
        self.signup.save()
        SocialIdentity.objects.create(user=self.kari, provider="entra", subject="g-1", email="kari@example.com")
        PushDevice.objects.create(user=self.kari, token="ExponentPushToken[abc]")
        PasswordSetupToken.objects.create(user=self.kari)
        X1Signup.objects.create(event=self.event, user=self.kari)
        Commendation.objects.create(event=self.event, user=self.kari, shift=self.shift, oppgave_slot=self.kitchen, flagged_by=self.leader)
        Rating.objects.create(event=self.event, user=self.kari, shift=self.shift, oppgave_slot=self.kitchen, rated_by=self.leader, level="concern", note="Kom for sent")
        StandingOverride.objects.create(user=self.kari, level="concern", note="Intern", set_by=self.admin)
        AbsenceExcuse.objects.create(event=self.event, user=self.kari, shift=self.shift, date=self.shift.date, excused_by=self.admin)
        Invite.objects.create(event=self.event, email="kari@example.com", role=Membership.ROLE_CHECKIN_STAFF, invited_by=self.admin)
        self.rated_by_kari = Rating.objects.create(
            event=self.event, user=self.ola, shift=self.shift, oppgave_slot=self.kitchen, rated_by=self.kari, level="good", note="Fin"
        )
        self.refresh = RefreshToken.for_user(self.kari)

    def erase_me(self, who, confirm="SLETT"):
        self.client.force_authenticate(user=who)
        return self.client.post("/api/users/me/delete/", {"confirm": confirm}, format="json")


class EraseMyselfTests(ErasureBase):
    def test_the_details_go_and_the_account_is_an_anonymous_trace(self):
        self.assertEqual(self.erase_me(self.kari).status_code, 204)
        kari = User.objects.get(pk=self.kari.pk)
        self.assertEqual((kari.first_name, kari.last_name), ("Slettet", "bruker"))
        self.assertEqual(
            (kari.email, kari.username, kari.phone, kari.address, kari.birthdate, kari.about, kari.experience_notes, kari.admin_notes),
            ("", f"slettet-{kari.pk}", None, "", None, "", "", ""),
        )
        self.assertFalse(kari.is_active)
        self.assertFalse(kari.has_usable_password())
        self.assertIsNotNone(kari.deleted_at)
        self.assertEqual(kari.skills.count(), 0)

    def test_what_happened_still_counts_and_what_is_about_the_person_is_gone(self):
        self.erase_me(self.kari)
        # Attendance and placement stay, pointing at the anonymous account.
        self.assertEqual(Assignment.objects.get(pk=self.placed.pk).user, self.kari)
        self.assertEqual(EventCheckIn.objects.filter(pk=self.arrival.pk).count(), 1)
        self.signup.refresh_from_db()
        self.assertEqual((self.signup.experience_notes, self.signup.has_relevant_experience), ("", None))
        # Notes, ratings and the like are not kept.
        for model in (Commendation, Rating, StandingOverride, AbsenceExcuse, SocialIdentity, PushDevice, PasswordSetupToken, X1Signup):
            self.assertEqual(model.objects.filter(user=self.kari).count(), 0, model.__name__)
        self.assertEqual(Invite.objects.filter(email__iexact="kari@example.com").count(), 0)
        # What they wrote about other people is about those people, and stays.
        self.assertEqual(Rating.objects.filter(pk=self.rated_by_kari.pk).count(), 1)

    def test_nothing_signed_in_survives_and_nobody_can_sign_in_again(self):
        self.erase_me(self.kari)
        self.assertTrue(BlacklistedToken.objects.filter(token__user=self.kari).exists())
        client = APIClient()
        self.assertEqual(client.post("/api/token/refresh/", {"refresh": str(self.refresh)}, format="json").status_code, 401)
        self.assertEqual(client.post("/api/token/", {"email": "kari@example.com", "password": "pw"}, format="json").status_code, 401)

    def test_the_address_is_free_to_sign_up_with_again_as_someone_new(self):
        self.erase_me(self.kari)
        again = User.objects.create_user(username="kari@example.com", email="kari@example.com", password="pw")
        self.assertNotEqual(again.pk, self.kari.pk)
        self.assertEqual(Assignment.objects.filter(user=again).count(), 0)

    def test_the_word_must_be_typed(self):
        for wrong in ("", "slett", None, "JA"):
            self.assertEqual(self.erase_me(self.kari, wrong).status_code, 400, wrong)
        self.assertIsNone(User.objects.get(pk=self.kari.pk).deleted_at)

    def test_it_needs_a_login_and_an_admin_or_owner_must_hand_over_first(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.post("/api/users/me/delete/", {"confirm": "SLETT"}, format="json").status_code, 401)
        reply = self.erase_me(self.admin)
        self.assertEqual(reply.status_code, 400)
        self.assertIn("Roller", reply.data["detail"])
        self.assertIsNone(User.objects.get(pk=self.admin.pk).deleted_at)

    def test_door_staff_lose_the_access_with_the_account(self):
        self.assertEqual(self.erase_me(self.door).status_code, 204)
        self.assertFalse(Membership.objects.filter(user=self.door).exists())

    def test_erasing_twice_is_harmless_and_the_roster_no_longer_lists_them(self):
        self.erase_me(self.kari)
        first = User.objects.get(pk=self.kari.pk).deleted_at
        self.assertEqual(self.erase_me(self.kari).status_code, 204)
        self.assertEqual(User.objects.get(pk=self.kari.pk).deleted_at, first)
        self.client.force_authenticate(user=self.admin)
        ids = [u["id"] for u in self.client.get("/api/users/").data]
        self.assertNotIn(self.kari.pk, ids)
        self.assertIn(self.ola.pk, ids)


class AdminErasureTests(ErasureBase):
    def erase(self, who, person):
        self.client.force_authenticate(user=who)
        return self.client.post(f"/api/users/{person.pk}/erase/")

    def test_an_admin_can_erase_a_volunteer(self):
        self.assertEqual(self.erase(self.admin, self.kari).status_code, 204)
        self.assertIsNotNone(User.objects.get(pk=self.kari.pk).deleted_at)
        self.assertEqual(Assignment.objects.filter(pk=self.placed.pk).count(), 1)

    def test_nobody_else_can(self):
        for who in (self.leader, self.door, self.ola, self.stranger):
            self.assertEqual(self.erase(who, self.kari).status_code, 403, who)
        self.assertIsNone(User.objects.get(pk=self.kari.pk).deleted_at)

    def test_an_admin_cannot_be_erased_that_way_either(self):
        self.assertEqual(self.erase(self.admin, self.admin).status_code, 400)

    def test_an_unknown_person_is_a_404(self):
        self.assertEqual(self.erase(self.admin, User(pk=999999)).status_code, 404)


class RemovedAccountTests(APITestCase):
    def test_renewing_the_login_of_an_account_that_is_gone_says_not_signed_in(self):
        """Not «Slett konto», which keeps the row: the row itself removed, as from Django admin."""
        user = User.objects.create_user(username="borte@example.com", email="borte@example.com", password="pw")
        refresh = RefreshToken.for_user(user)
        user.delete()

        response = APIClient().post("/api/token/refresh/", {"refresh": str(refresh)}, format="json")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["code"], "no_active_account")
