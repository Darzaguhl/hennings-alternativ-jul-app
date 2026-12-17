import datetime

from django.test import override_settings
from django.utils import timezone

from .models import Assignment, DoorScreen, Membership, PublishedPlacement, Skill, StaffingStandard
from .tests import make_slot
from .tests_planning import PlanningBase

REAL_MAIL = {"RESEND_API_KEY": "k", "RESEND_FROM_EMAIL": "Alternativ Jul <hei@alternativjul.no>"}


class ReadyBase(PlanningBase):
    def ready(self, who=None):
        self.client.force_authenticate(user=who or self.admin)
        return self.client.get(f"/api/events/{self.event.id}/ready/")

    def item(self, key, who=None):
        return next(i for i in self.ready(who).data["items"] if i["key"] == key)

    def put(self, user, slot):
        Assignment.objects.update_or_create(
            user=user, shift=slot.shift, defaults={"oppgave_slot": slot, "event": self.event, "date": slot.shift.date}
        )


class WhoMaySeeIt(ReadyBase):
    def test_only_admins(self):
        self.assertEqual(self.ready(self.admin).status_code, 200)
        for who in (self.door, self.leader, self.kari):
            self.assertEqual(self.ready(who).status_code, 403, who.first_name)


class Checks(ReadyBase):
    def test_active(self):
        self.assertEqual(self.item("active")["status"], "ok")
        self.event.is_active = False
        self.event.save()
        self.assertEqual(self.item("active")["status"], "todo")

    def test_vakter_need_oppgaver(self):
        self.assertEqual(self.item("vakter")["status"], "ok")
        self.vakt("Tom vakt", self.later)
        item = self.item("vakter")
        self.assertEqual((item["status"], item["count"], item["without_oppgaver"]), ("todo", 2, 1))

    def test_no_coming_vakter_is_not_ready(self):
        self.event.shifts.all().delete()
        self.assertEqual(self.item("vakter")["status"], "todo")
        self.assertFalse(self.ready().data["over"])  # nothing was ever planned: not «over»

    def test_staffing_profiles_must_be_set(self):
        self.assertEqual(self.item("staffing")["status"], "todo")
        skill = Skill.objects.get(name="Kjøkken")
        StaffingStandard.objects.create(event=self.event, profile="medium", skill=skill, minimum=1, target=2)
        self.assertEqual(self.item("staffing")["status"], "ok")

    def test_leaders(self):
        self.put(self.ola, self.hosting)
        item = self.item("leaders")
        self.assertEqual((item["status"], item["count"]), ("todo", 1))
        self.hosting.leaders.add(self.leader)
        self.assertEqual(self.item("leaders")["status"], "ok")

    def test_placed_and_published(self):
        self.assertEqual(self.item("placed")["status"], "todo")  # nobody placed yet
        self.assertFalse(self.item("placed")["any_placed"])
        self.put(self.kari, self.kitchen)
        item = self.item("placed")
        self.assertEqual((item["status"], item["unplaced"]), ("todo", 1))  # Ola still unplaced
        self.put(self.ola, self.hosting)
        self.assertEqual(self.item("placed")["status"], "ok")
        published = self.item("published")
        self.assertEqual((published["status"], published["people"]), ("todo", 2))
        for who, slot in ((self.kari, self.kitchen), (self.ola, self.hosting)):
            PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=who, oppgave_slot=slot)
        self.assertEqual(self.item("published")["status"], "ok")

    @override_settings(RESEND_API_KEY="", RESEND_FROM_EMAIL="Alternativ Jul <hei@alternativjul.no>")
    def test_email_needs_a_key(self):
        item = self.item("email")
        self.assertEqual((item["status"], item["has_key"]), ("todo", False))

    @override_settings(RESEND_API_KEY="k", RESEND_FROM_EMAIL="Hennings <onboarding@resend.dev>")
    def test_email_from_resends_test_sender_does_not_count(self):
        item = self.item("email")
        self.assertEqual((item["status"], item["test_sender"]), ("todo", True))

    @override_settings(**REAL_MAIL)
    def test_email_ok_with_a_key_and_a_real_sender(self):
        self.assertEqual(self.item("email")["status"], "ok")

    def test_optional_ones_are_information_until_set(self):
        for key in ("door", "ai"):
            self.assertEqual(self.item(key)["status"], "info", key)
        self.assertEqual(self.item("coordinator")["status"], "ok")  # the setup has a Koordinator
        self.assertFalse(any(i["required"] for i in self.ready().data["items"] if i["key"] in ("signup", "coordinator", "door", "ai")))

    def test_coordinator_and_door_screen(self):
        Membership.objects.filter(user=self.door).delete()
        self.assertEqual(self.item("coordinator")["status"], "info")
        Membership.objects.create(event=self.event, user=self.door, role=Membership.ROLE_CHECKIN_STAFF)
        self.assertEqual(self.item("coordinator")["status"], "ok")
        DoorScreen.objects.create(event=self.event, token_hash="h" * 64, expires_at=timezone.now() + datetime.timedelta(hours=5))
        self.assertEqual(self.item("door")["status"], "ok")
        DoorScreen.objects.update(revoked_at=timezone.now())
        self.assertEqual(self.item("door")["status"], "info")

    def test_ai_is_off_fine_or_warns_when_chosen_without_a_key(self):
        self.assertEqual(self.item("ai")["status"], "info")
        self.event.ai_provider = "anthropic"
        self.event.save()
        with override_settings(ANTHROPIC_API_KEY=""):
            self.assertEqual(self.item("ai")["status"], "warn")
        with override_settings(ANTHROPIC_API_KEY="k"):
            self.assertEqual(self.item("ai")["status"], "ok")


class Summary(ReadyBase):
    @override_settings(**REAL_MAIL)
    def test_ready_counts_only_the_required_ones(self):
        data = self.ready().data
        self.assertEqual(data["required_total"], 7)
        before = data["required_done"]
        self.put(self.kari, self.kitchen)
        self.put(self.ola, self.hosting)
        self.hosting.leaders.add(self.leader)
        StaffingStandard.objects.create(event=self.event, profile="medium", skill=Skill.objects.get(name="Kjøkken"), minimum=1, target=1)
        for who, slot in ((self.kari, self.kitchen), (self.ola, self.hosting)):
            PublishedPlacement.objects.create(event=self.event, shift=self.shift, user=who, oppgave_slot=slot)
        data = self.ready().data
        self.assertGreater(data["required_done"], before)
        self.assertEqual(data["required_done"], data["required_total"])

    def test_over_when_every_vakt_is_past(self):
        self.event.shifts.update(date=self.today - datetime.timedelta(days=2))
        self.assertTrue(self.ready().data["over"])

    def test_no_names_or_contact_details(self):
        self.put(self.kari, self.kitchen)
        text = str(self.ready().data)
        for private in ("Kari", "kari@example.com", "99911122"):
            self.assertNotIn(private, text)
