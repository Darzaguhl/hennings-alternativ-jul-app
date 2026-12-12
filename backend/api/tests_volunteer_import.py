import datetime
import io

import openpyxl
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import EventCheckIn, Membership, OppgaveSlot, ShiftSignup, Skill, User, X1Signup
from .tests import make_event, make_slot

TITLES = ["Personalia", "Alder", "Kvalifikasjoner", "Vakter", "Oppgaver",
          "Melding fra frivillig", "Intern kommentar", "Status"]


def person(name, email, vakter, oppgaver, status="Godkjent", **extra):
    return [f"{name}\n{email}\n900 00 000", extra.get("age", "40 år"), extra.get("quals", ""),
            vakter, oppgaver, extra.get("message", ""), extra.get("internal", ""), status]


def xlsx(rows, titles=TITLES, above=("Godkjente påmeldinger",)):
    book = openpyxl.Workbook()
    sheet = book.active
    for title in above:
        sheet.append([title])
    sheet.append(titles)
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return SimpleUploadedFile("liste.xlsx", buffer.getvalue())


class ImportSetup(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username="admin", email="admin@example.com", password="pw")
        self.volunteer = User.objects.create_user(username="v", email="v@example.com", password="pw")
        self.event = make_event(title="Alternativ Jul", created_by=self.admin)
        self.today = timezone.localdate()
        self.eight = self.event.shifts.create(
            title="Vakt 8", date=self.today, start_time=datetime.time(8), end_time=datetime.time(12),
            vakt_number=8, min_capacity=5, created_by=self.admin,
        )
        self.prep = self.event.shifts.create(
            title="Vakt 1.F – Pepperkakeby og prepping", date=self.today, start_time=datetime.time(13), end_time=datetime.time(17),
            created_by=self.admin,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def run_import(self, upload, dry_run=False):
        return self.client.post(
            f"/api/events/{self.event.id}/import-volunteers/",
            {"file": upload, "dry_run": "true" if dry_run else "false"}, format="multipart",
        )


class VolunteerImportTests(ImportSetup):
    def test_reads_the_printed_list_layout(self):
        response = self.run_import(xlsx([
            person("Kari Nordmann", "Kari@Example.com", "Vakt 8\nVakt 1.F", "Oppvask",
                   age="73 år", quals="Hjelpepleier", message="Hei", internal="Ring først"),
        ]))
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["people_new"], 1)
        self.assertEqual(response.data["signups_created"], 2)
        user = User.objects.get(email="kari@example.com")
        self.assertEqual((user.first_name, user.last_name, user.phone), ("Kari", "Nordmann", "90000000"))
        self.assertEqual(user.experience_notes, "Hjelpepleier")
        self.assertIn("Alder ved import: 73", user.admin_notes)
        self.assertIn("Ring først", user.admin_notes)
        self.assertFalse(user.has_usable_password())
        self.assertEqual(mail.outbox, [])
        # One oppgave: signed up for it directly, on both vakter.
        self.assertEqual(
            sorted(ShiftSignup.objects.filter(user=user).values_list("oppgave_slot__skill__name", flat=True)),
            ["Oppvask", "Oppvask"],
        )

    def test_several_oppgaver_become_hva_som_helst_with_wishes(self):
        self.run_import(xlsx([person("Ola N", "ola@example.com", "Vakt 8", "Vertskap\nOppvask\nRydding")]))
        user = User.objects.get(email="ola@example.com")
        signup = ShiftSignup.objects.get(user=user)
        self.assertTrue(signup.oppgave_slot.skill.is_flexible)
        self.assertEqual(sorted(s.name for s in user.skills.all()), ["Oppvask", "Rydding", "Vertskap"])

    def test_preview_saves_nothing(self):
        upload = xlsx([person("Ola N", "ola@example.com", "Vakt 8\nX1", "Oppvask")])
        response = self.run_import(upload, dry_run=True)
        self.assertEqual(response.data["people_new"], 1)
        self.assertEqual(response.data["new_oppgaver"], ["Oppvask"])
        self.assertEqual(response.data["slots_created"], 1)
        self.assertEqual(response.data["x1_created"], 1)
        self.assertFalse(User.objects.filter(email="ola@example.com").exists())
        self.assertFalse(Skill.objects.exists())
        self.assertFalse(OppgaveSlot.objects.exists())
        self.assertFalse(X1Signup.objects.exists())

    def test_importing_twice_adds_nothing(self):
        rows = [person("Ola N", "ola@example.com", "Vakt 8", "Oppvask", internal="Sen")]
        self.run_import(xlsx(rows))
        second = self.run_import(xlsx(rows))
        self.assertEqual((second.data["people_new"], second.data["people_existing"]), (0, 1))
        self.assertEqual((second.data["signups_created"], second.data["signups_existing"]), (0, 1))
        self.assertEqual(User.objects.get(email="ola@example.com").admin_notes.count("Sen"), 1)

    def test_existing_profile_is_not_overwritten(self):
        self.volunteer.first_name = "Vera"
        self.volunteer.save()
        self.run_import(xlsx([person("Someone Else", "V@example.com", "Vakt 8", "Oppvask")]))
        self.volunteer.refresh_from_db()
        self.assertEqual(self.volunteer.first_name, "Vera")
        self.assertTrue(self.volunteer.has_usable_password())
        self.assertEqual(ShiftSignup.objects.filter(user=self.volunteer).count(), 1)

    def test_rows_that_cannot_or_should_not_come_in_are_reported(self):
        response = self.run_import(xlsx([
            person("No Mail", "", "Vakt 8", "Oppvask"),
            person("Gone", "gone@example.com", "Vakt 8", "Oppvask", status="Kansellert"),
            person("Lost", "lost@example.com", "Vakt 99", "Oppvask"),
        ]))
        self.assertEqual([s["row"] for s in response.data["skipped"]], [3, 4])
        self.assertEqual(response.data["unknown_vakter"], {"Vakt 99": 1})
        self.assertFalse(User.objects.filter(email="gone@example.com").exists())

    def test_csv_with_one_row_per_vakt_is_merged(self):
        csv = ("Navn - Alder;E-post;Vakt;Oppgave\n"
               "Ole Testesen - 55 år;ole@example.com;Vakt 8 - Oppmøtt;Vertskap\n"
               "Ole Testesen - 55 år;ole@example.com;1.F;Vertskap\n")
        response = self.run_import(SimpleUploadedFile("liste.csv", csv.encode("cp1252")))
        self.assertEqual(response.data["people_new"], 1, response.data)
        self.assertEqual(response.data["signups_created"], 2)
        self.assertEqual(User.objects.get(email="ole@example.com").last_name, "Testesen")

    def test_a_file_without_an_email_column_is_refused(self):
        response = self.run_import(xlsx([["a", "b"]], titles=["Navn", "Vakter"]))
        self.assertEqual(response.status_code, 400)
        self.assertIn("e-post", response.data["file"])

    def test_broken_and_wrong_files_are_refused(self):
        self.assertEqual(self.run_import(SimpleUploadedFile("x.xlsx", b"nonsense")).status_code, 400)
        self.assertEqual(self.run_import(SimpleUploadedFile("x.pdf", b"nonsense")).status_code, 400)

    def test_only_an_admin_may_import(self):
        Membership.objects.create(event=self.event, user=self.volunteer, role=Membership.ROLE_CHECKIN_STAFF)
        self.client.force_authenticate(user=self.volunteer)
        response = self.run_import(xlsx([]))
        self.assertEqual(response.status_code, 403)


class ArrivalsTests(ImportSetup):
    def setUp(self):
        super().setUp()
        self.slot = make_slot(self.eight, skill_name="Oppvask")
        self.other = User.objects.create_user(
            username="o", email="o@example.com", password="pw", first_name="Anne", last_name="Berg"
        )
        ShiftSignup.objects.create(oppgave_slot=self.slot, user=self.volunteer)
        ShiftSignup.objects.create(oppgave_slot=self.slot, user=self.other)
        EventCheckIn.objects.create(user=self.volunteer, shift=self.eight)

    def test_shows_expected_arrived_and_missing_per_vakt(self):
        data = self.client.get(f"/api/events/{self.event.id}/arrivals/").data
        eight = data["vakter"][0]
        self.assertEqual((eight["title"], eight["expected"], eight["arrived"], eight["min_capacity"]),
                         ("Vakt 8", 2, 1, 5))
        self.assertEqual([(p["name"], p["oppgaver"]) for p in eight["missing"]], [("Anne Berg", ["Oppvask"])])
        self.assertEqual((data["vakter"][1]["title"], data["vakter"][1]["expected"]), ("Vakt 1.F – Pepperkakeby og prepping", 0))

    def test_volunteers_cannot_see_it(self):
        self.client.force_authenticate(user=self.other)
        self.assertEqual(self.client.get(f"/api/events/{self.event.id}/arrivals/").status_code, 403)

    def test_pool_shows_wishes(self):
        self.volunteer.skills.add(Skill.objects.get(name="Oppvask"))
        pool = self.client.get(f"/api/events/{self.event.id}/pool/").data
        self.assertEqual(pool[0]["wishes"], ["Oppvask"])
