"""The switch that opens and closes registration, beside the two times."""
from datetime import timedelta

from django.utils import timezone

from .models import Membership
from .tests_planning import PlanningBase


class SignupSwitchTests(PlanningBase):
    def setUp(self):
        super().setUp()
        Membership.objects.get_or_create(event=self.event, user=self.admin, defaults={"role": Membership.ROLE_ADMIN})

    def change(self, who=None, **data):
        self.client.force_authenticate(user=who or self.admin)
        return self.client.patch(f"/api/events/{self.event.id}/", data, format="json")

    def is_open(self):
        self.event.refresh_from_db()
        return self.event.signups_open

    def days(self, n):
        return timezone.now() + timedelta(days=n)

    def pressed(self, days_ago):
        """As if the switch had been used that long ago."""
        type(self.event).objects.filter(pk=self.event.pk).update(signups_manual_at=self.days(-days_ago))

    def test_closes_and_opens_without_any_times(self):
        self.assertTrue(self.is_open())
        answered = self.change(set_signups_open=False)
        self.assertEqual((answered.status_code, answered.data["signups_open"]), (200, False), answered.data)
        self.assertFalse(self.is_open())
        self.assertTrue(self.change(set_signups_open=True).data["signups_open"])

    def test_opened_early_and_still_closes_on_the_closing_date(self):
        self.change(signup_opens_at=self.days(5), signup_closes_at=self.days(30))
        self.change(set_signups_open=True)
        self.assertTrue(self.is_open())
        # The closing time has since been reached.
        type(self.event).objects.filter(pk=self.event.pk).update(signup_closes_at=self.days(-1))
        self.pressed(days_ago=3)
        self.assertFalse(self.is_open())

    def test_closed_by_hand_still_opens_on_the_opening_date(self):
        self.change(signup_opens_at=self.days(5))
        self.change(set_signups_open=False)
        type(self.event).objects.filter(pk=self.event.pk).update(signup_opens_at=self.days(-1))
        self.pressed(days_ago=3)
        self.assertTrue(self.is_open())

    def test_closed_in_the_window_stays_closed(self):
        self.change(signup_opens_at=self.days(-5), signup_closes_at=self.days(5))
        self.change(set_signups_open=False)
        self.pressed(days_ago=2)
        self.assertFalse(self.is_open())

    def test_new_times_take_over_and_the_same_times_do_not(self):
        closes = self.days(5).replace(microsecond=0)
        self.change(signup_closes_at=closes)
        self.change(set_signups_open=False)
        self.change(signup_closes_at=closes, title="Jul")
        self.assertFalse(self.is_open())
        self.change(signup_closes_at=self.days(9))
        self.assertTrue(self.is_open())
        self.assertIsNone(self.event.signups_manual)

    def over(self, days_ago):
        """The whole event, its vakter too, lies that far back."""
        day = (self.days(-days_ago)).date()
        type(self.event).objects.filter(pk=self.event.pk).update(date=self.days(-days_ago))
        self.event.shifts.update(date=day)

    def test_without_a_closing_date_it_closes_when_the_event_is_over(self):
        self.over(2)
        self.assertFalse(self.is_open())
        # Opened again by hand, nothing later closes it.
        self.assertTrue(self.change(set_signups_open=True).data["signups_open"])

    def test_the_last_vakt_counts_when_it_is_after_the_event_date(self):
        type(self.event).objects.filter(pk=self.event.pk).update(date=self.days(-5))
        self.event.shifts.update(date=self.days(2).date())
        self.assertTrue(self.is_open())
        self.assertEqual(timezone.localtime(self.event.signups_end_at).date(), self.days(2).date())

    def test_a_chosen_closing_date_goes_before_the_event(self):
        self.change(signup_closes_at=self.days(3))
        self.assertEqual(self.event.__class__.objects.get(pk=self.event.pk).signups_end_at, self.event.__class__.objects.get(pk=self.event.pk).signup_closes_at)

    def test_only_an_admin_can_use_it(self):
        self.assertEqual(self.change(who=self.kari, set_signups_open=False).status_code, 403)
        self.assertTrue(self.is_open())
