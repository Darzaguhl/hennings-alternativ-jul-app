"""Instruction text per oppgave: what the volunteers placed on it should know and do. Written by an admin, shown to
the people placed on that oppgave on «Min plan», and never on the public signup catalogue."""

from rest_framework.test import APIClient

from .tests_plan import PlanBase


class Instructions(PlanBase):
    def setUp(self):
        super().setUp()
        self.kitchen.skill.instructions = "Møt opp ved bakdøren. Ta med egne sko."
        self.kitchen.skill.save()
        self.hosting.skill.instructions = "Ønsk gjestene velkommen ved inngangen."
        self.hosting.skill.save()
        self.tell(self.kari, self.kitchen)

    def test_an_admin_can_write_them_and_a_plain_volunteer_cannot(self):
        skill = self.kitchen.skill
        self.client.force_authenticate(user=self.admin)
        reply = self.client.patch(f"/api/skills/{skill.pk}/", {"instructions": "Ny tekst"}, format="json")
        self.assertEqual(reply.status_code, 200, reply.content)
        skill.refresh_from_db()
        self.assertEqual(skill.instructions, "Ny tekst")
        self.client.force_authenticate(user=self.kari)
        self.assertEqual(self.client.patch(f"/api/skills/{skill.pk}/", {"instructions": "Hacket"}, format="json").status_code, 403)
        skill.refresh_from_db()
        self.assertEqual(skill.instructions, "Ny tekst")

    def test_there_is_a_limit_on_how_long_they_are(self):
        self.client.force_authenticate(user=self.admin)
        reply = self.client.patch(f"/api/skills/{self.kitchen.skill.pk}/", {"instructions": "x" * 2001}, format="json")
        self.assertEqual(reply.status_code, 400)

    def test_the_public_catalogue_never_carries_them(self):
        reply = APIClient().get("/api/public/skills/")
        self.assertEqual(reply.status_code, 200)
        self.assertTrue(reply.data)
        self.assertTrue(all("instructions" not in skill for skill in reply.data))
        self.assertNotIn("bakdøren", reply.content.decode())

    def test_the_signed_in_catalogue_carries_them(self):
        self.client.force_authenticate(user=self.admin)
        names = {s["name"]: s["instructions"] for s in self.client.get("/api/skills/").data}
        self.assertIn("bakdøren", names[self.kitchen.skill.name])

    def test_min_plan_shows_the_instructions_of_the_oppgave_the_person_was_told(self):
        reply = self.get(self.link())
        self.assertEqual(reply.status_code, 200)
        placement = reply.data["placements"][0]
        self.assertEqual(placement["skill_name"], self.kitchen.skill.name)
        self.assertEqual(placement["instructions"], "Møt opp ved bakdøren. Ta med egne sko.")

    def test_min_plan_does_not_show_another_oppgaves_instructions(self):
        body = self.get(self.link()).content.decode()
        self.assertNotIn("Ønsk gjestene velkommen", body)

    def test_an_oppgave_without_instructions_says_so_with_an_empty_text(self):
        self.helse.skill.instructions = ""
        self.helse.skill.save()
        self.tell(self.ola, self.helse)
        placement = self.get(self.link(user=self.ola)).data["placements"][0]
        self.assertEqual(placement["instructions"], "")
