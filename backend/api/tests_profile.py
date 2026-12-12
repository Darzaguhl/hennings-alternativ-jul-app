import datetime

from django.utils import timezone

from .models import Assignment, Commendation, Event, EventCheckIn, Rating, ShiftSignup, X1Signup
from .tests import make_event, make_slot
from .tests_privacy import PrivacyBase


class ProfileBase(PrivacyBase):
    def setUp(self):
        super().setUp()
        self.yesterday = self.today - datetime.timedelta(days=1)
        past = self.event.shifts.create(
            title="Vakt 7", date=self.yesterday, start_time=datetime.time(8), end_time=datetime.time(12),
            created_by=self.admin,
        )
        ShiftSignup.objects.create(oppgave_slot=make_slot(past, skill_name="Oppvask"), user=self.mate)
        Assignment.objects.create(oppgave_slot=self.kitchen, user=self.mate, confirmed_by=self.admin)
        EventCheckIn.objects.create(user=self.mate, shift=self.shift)
        X1Signup.objects.create(event=self.event, user=self.mate)
        common = {"event": self.event, "user": self.mate, "shift": self.shift, "oppgave_slot": self.kitchen}
        Rating.objects.create(rated_by=self.admin, level="god", note="Fra sjefen", **common)
        Rating.objects.create(rated_by=self.leader, level="ok", note="Fra lederen", **common)
        Commendation.objects.create(flagged_by=self.leader, note="Kan mer", **common)

        old = make_event(title="Jul 2024", created_by=self.admin, is_active=False)
        Event.objects.filter(pk=old.pk).update(date=timezone.now() - datetime.timedelta(days=730))
        old_shift = old.shifts.create(
            title="Gammel vakt", date=self.today - datetime.timedelta(days=730),
            start_time=datetime.time(8), end_time=datetime.time(12), created_by=self.admin,
        )
        ShiftSignup.objects.create(oppgave_slot=make_slot(old_shift, skill_name="Rydding"), user=self.mate)

    def profile(self, who, person=None):
        return self.get(who, f"/api/users/{(person or self.mate).id}/profile/")


class ProfileTests(ProfileBase):
    def test_admin_sees_the_whole_history(self):
        data = self.profile(self.admin).data
        self.assertEqual(data["user"]["address"], "Hemmelig vei 1")
        now, old = data["events"]
        self.assertEqual((now["title"], old["title"]), ("Alternativ Jul", "Jul 2024"))
        self.assertTrue(now["x1"])
        yesterday, today = now["days"]
        self.assertEqual(
            (yesterday["vakter"][0]["status"], today["vakter"][0]["status"]), ("no_show", "attended")
        )
        self.assertEqual(yesterday["vakter"][0]["oppgaver"], ["Oppvask"])
        self.assertEqual((today["vakter"][0]["oppgaver"], today["vakter"][0]["assigned"]), (["Kjøkken"], "Kjøkken"))
        self.assertEqual(sorted(r["note"] for r in now["ratings"]), ["Fra lederen", "Fra sjefen"])
        self.assertEqual(now["commendations"][0]["note"], "Kan mer")

    def test_leader_sees_this_year_and_only_their_own_judgements(self):
        data = self.profile(self.leader).data
        self.assertEqual(data["user"]["address"], "")
        self.assertEqual([e["title"] for e in data["events"]], ["Alternativ Jul"])
        now = data["events"][0]
        self.assertEqual({v["status"] for d in now["days"] for v in d["vakter"]}, {None})
        self.assertEqual([r["note"] for r in now["ratings"]], ["Fra lederen"])

    def test_check_in_staff_see_signups_but_no_judgements(self):
        data = self.profile(self.door).data
        self.assertEqual(len(data["events"]), 2)
        self.assertEqual(data["events"][0]["ratings"], [])
        self.assertEqual({v["status"] for d in data["events"][0]["days"] for v in d["vakter"]}, {None})

    def test_you_see_your_own_attendance_but_no_judgement_of_you(self):
        data = self.profile(self.mate).data
        now = data["events"][0]
        self.assertEqual((now["ratings"], now["commendations"]), ([], []))
        self.assertEqual([v["status"] for d in now["days"] for v in d["vakter"]], ["no_show", "attended"])

    def test_others_cannot_open_it(self):
        self.assertEqual(self.profile(self.stranger).status_code, 404)
        self.assertEqual(self.profile(self.leader, self.other).status_code, 404)
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.get(f"/api/users/{self.mate.id}/profile/").status_code, 401)
