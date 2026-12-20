"""The «Leder» role, the limit of two eiere, and that roles run out with their arrangement."""
import datetime
from importlib import import_module

from django.apps import apps
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Invite, Membership, User
from .tests import make_event, make_slot


def person(name, **extra):
    return User.objects.create_user(username=name, email=f"{name}@example.test", first_name=name.title(), **extra)


class Base(TestCase):
    def setUp(self):
        self.owner = person("eier")
        self.leder = person("leder")
        self.volunteer = person("frivillig", phone="90000000", address="Testveien 1", birthdate=datetime.date(1990, 1, 1))
        self.event = make_event(title="Jul", created_by=self.owner)
        Membership.objects.create(event=self.event, user=self.leder, role=Membership.ROLE_LEDER)
        self.shift = self.event.shifts.create(
            title="Vakt", date=timezone.localdate(), start_time=datetime.time(10), end_time=datetime.time(15), created_by=self.owner
        )
        self.slot = make_slot(self.shift, skill_name="Kjøkken")
        self.client = APIClient()

    def as_(self, user):
        self.client.force_authenticate(user=user)
        return self.client

    def grant(self, user, role, by=None):
        return self.as_(by or self.owner).post(f"/api/events/{self.event.id}/memberships/", {"user_id": user.id, "role": role}, format="json")

    def remove(self, user, role, by=None):
        membership = Membership.objects.get(event=self.event, user=user, role=role)
        return self.as_(by or self.owner).post(f"/api/events/{self.event.id}/remove-membership/", {"membership_id": membership.id}, format="json")


class LederAccessTests(Base):
    def test_runs_the_event(self):
        client = self.as_(self.leder)
        e = f"/api/events/{self.event.id}"
        for path in (f"{e}/planning/", f"{e}/live/", f"{e}/arrivals/", f"{e}/attendance/", f"{e}/matserv/", f"{e}/leader-grid/",
                     f"/api/shifts/{self.shift.id}/board/", f"/api/shifts/{self.shift.id}/assignments/"):
            self.assertEqual(client.get(path).status_code, 200, path)
        self.assertEqual(client.get(f"{e}/").data["viewer_role"], "leder")

    def test_changes_no_setup_and_sends_nothing_to_everyone(self):
        client = self.as_(self.leder)
        e = f"/api/events/{self.event.id}"
        refused = [
            client.patch(f"{e}/", {"title": "Ny"}, format="json"),
            client.patch(f"/api/shifts/{self.shift.id}/", {"title": "Ny"}, format="json"),
            client.delete(f"/api/shifts/{self.shift.id}/"),
            client.patch(f"/api/oppgave-slots/{self.slot.id}/", {"leader_ids": [self.leder.id]}, format="json"),
            client.post("/api/skills/", {"name": "Ny oppgave"}, format="json"),
            client.get(f"{e}/memberships/"),
            client.post(f"{e}/invites/", {"email": "x@example.test", "role": "checkin_staff"}, format="json"),
            client.post(f"{e}/placements/publish/"),
            client.get(f"{e}/ai/"),
            client.post("/api/events/", {"title": "Neste år"}, format="json"),
            client.get("/api/donors/"),
            client.get(f"/api/users/{self.volunteer.id}/notes/"),
            client.post(f"/api/users/{self.volunteer.id}/erase/"),
        ]
        self.assertEqual([r.status_code for r in refused], [403] * len(refused))

    def test_sees_how_to_reach_people_but_not_where_they_live(self):
        row = self.as_(self.leder).get(f"/api/users/{self.volunteer.id}/").data
        self.assertEqual((row["phone"], row["email"]), ("90000000", "frivillig@example.test"))
        self.assertEqual((row["address"], row["birthdate"]), ("", None))
        self.assertEqual(self.as_(self.owner).get(f"/api/users/{self.volunteer.id}/").data["address"], "Testveien 1")

    def test_a_koordinator_can_still_publish(self):
        door = person("dor")
        self.grant(door, "checkin_staff")
        self.assertNotEqual(self.as_(door).post(f"/api/events/{self.event.id}/placements/publish/").status_code, 403)


class OppgavelederTests(Base):
    def lead(self, user):
        return self.as_(self.owner).patch(f"/api/oppgave-slots/{self.slot.id}/", {"leader_ids": [user.id]}, format="json")

    def test_only_ledere_admins_and_eiere_can_be_made_oppgaveleder(self):
        reply = self.lead(self.volunteer)
        self.assertEqual(reply.status_code, 400)
        self.assertIn("Leder", reply.data["leader_ids"][0])
        self.assertEqual(self.lead(self.leder).status_code, 200)
        self.assertEqual(self.lead(self.owner).status_code, 200)

    def test_losing_the_role_ends_the_leadership(self):
        self.lead(self.leder)
        self.assertEqual(self.remove(self.leder, "leder").status_code, 204)
        self.assertFalse(self.slot.leaders.exists())

    def test_those_who_already_led_get_the_role(self):
        self.slot.leaders.add(self.volunteer, self.owner)
        import_module("api.migrations.0065_oppgaveledere_become_ledere").give_the_role(apps, None)
        self.assertEqual(list(Membership.objects.filter(user=self.volunteer).values_list("role", flat=True)), ["leder"])
        self.assertEqual(list(Membership.objects.filter(user=self.owner).values_list("role", flat=True)), ["owner"])


class TwoOwnersTests(Base):
    def test_a_third_eier_is_refused_however_it_is_tried(self):
        second, third = person("to"), person("tre")
        self.assertEqual(self.grant(second, "owner").status_code, 201)
        self.assertEqual(self.grant(third, "owner").status_code, 400)
        invite = self.as_(self.owner).post(f"/api/events/{self.event.id}/invites/", {"email": "ny@example.test", "role": "owner"}, format="json")
        self.assertEqual(invite.status_code, 400)
        self.assertEqual(self.remove(second, "owner").status_code, 204)  # one eier removes the other
        self.assertEqual(self.grant(third, "owner").status_code, 201)

    def test_an_owner_invite_accepted_when_both_places_are_taken_is_refused(self):
        invite = Invite.objects.create(event=self.event, email="sen@example.test", role="owner", invited_by=self.owner)
        self.grant(person("to"), "owner")
        reply = self.as_(None).post("/api/invites/accept/", {"token": invite.token, "password": "en lang testfrase 42"}, format="json")
        self.assertEqual(reply.status_code, 400)

    def test_only_an_eier_makes_an_eier(self):
        admin = person("adm")
        self.grant(admin, "admin")
        self.assertEqual(self.grant(person("x"), "owner", by=admin).status_code, 403)


class RolesRunOutTests(Base):
    def age_the_event(self, days):
        self.event.is_active = False
        self.event.save()
        self.event.shifts.update(date=timezone.localdate() - datetime.timedelta(days=days))

    def test_a_role_from_an_old_arrangement_shows_nothing_but_an_eier_keeps_access(self):
        self.age_the_event(200)
        self.assertEqual(self.as_(self.leder).get(f"/api/users/{self.volunteer.id}/").status_code, 404)
        self.assertEqual(self.as_(self.owner).get(f"/api/users/{self.volunteer.id}/").status_code, 200)

    def test_it_lasts_a_while_after_the_event(self):
        self.age_the_event(30)
        self.assertEqual(self.as_(self.leder).get(f"/api/users/{self.volunteer.id}/").status_code, 200)
