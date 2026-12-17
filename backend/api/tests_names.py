"""Short names for name tags and printed lists (api/names.py)."""

from django.test import SimpleTestCase

from .models import ShiftSignup, User
from .names import short_names
from .tests_planning import PlanningBase


def names(*people):
    """people: (first, last) pairs; returns their short names in the same order."""
    rows = [(i + 1, first, last) for i, (first, last) in enumerate(people)]
    out = short_names(rows)
    return [out[i + 1] for i in range(len(rows))]


class Rule(SimpleTestCase):
    def test_a_first_name_nobody_shares_still_shows_the_first_letter_of_the_last_name(self):
        self.assertEqual(names(("Kari", "Hansen"), ("Ola", "Berg")), ["Kari H", "Ola B"])

    def test_only_as_many_letters_as_it_takes(self):
        self.assertEqual(names(("Johan", "Hansen"), ("Johan", "Berg")), ["Johan H", "Johan B"])

    def test_everyone_in_a_clash_gets_the_same_number_of_letters(self):
        # Andersson and Ansen share «An»: both need three, so «Johan And» and «Johan Ans», never «Johan An».
        self.assertEqual(names(("Johan", "Andersson"), ("Johan", "Ansen")), ["Johan And", "Johan Ans"])

    def test_a_third_person_in_the_group_gets_the_same_length_even_when_one_letter_would_do(self):
        self.assertEqual(
            names(("Johan", "Andersson"), ("Johan", "Ansen"), ("Johan", "Berg")), ["Johan And", "Johan Ans", "Johan Ber"]
        )

    def test_a_last_name_that_starts_another_stays_whole_and_the_longer_gets_one_more_letter(self):
        self.assertEqual(names(("Per", "Berg"), ("Per", "Bergersen")), ["Per Berg", "Per Berge"])

    def test_the_same_name_twice_is_numbered(self):
        self.assertEqual(names(("Kari", "Hansen"), ("Kari", "Hansen")), ["Kari H (1)", "Kari H (2)"])

    def test_the_numbering_follows_the_account_not_the_order_given(self):
        out = short_names([(9, "Kari", "Hansen"), (2, "Kari", "Hansen")])
        self.assertEqual(out[2], "Kari H (1)")
        self.assertEqual(out[9], "Kari H (2)")

    def test_case_and_spaces_do_not_matter_for_telling_names_apart(self):
        self.assertEqual(names(("johan", "andersson"), ("Johan ", " Ansen")), ["johan and", "Johan Ans"])

    def test_different_first_names_never_clash(self):
        self.assertEqual(names(("Johan", "Hansen"), ("Johanne", "Hansen")), ["Johan H", "Johanne H"])

    def test_no_last_name_is_just_the_first_name(self):
        self.assertEqual(names(("Kari", ""), ("Ola", "Berg")), ["Kari", "Ola B"])

    def test_no_name_at_all_gives_nothing(self):
        self.assertEqual(names(("", "")), [None])

    def test_norwegian_letters_are_their_own_letters(self):
        self.assertEqual(names(("Eva", "Østby"), ("Eva", "Ostby")), ["Eva Ø", "Eva O"])

    def test_it_always_ends(self):
        people = [("Ann", "a" * n) for n in range(1, 30)]
        self.assertEqual(len(set(names(*people))), len(people))


class OnTheBoard(PlanningBase):
    def setUp(self):
        super().setUp()
        self.kari.last_name = "Hansen"
        self.kari.save()

    def short(self, who, shift=None):
        return {p["id"]: p["short_name"] for p in self.board(who, shift).data["people"]}

    def test_the_board_carries_the_short_name(self):
        self.assertEqual(self.short(self.admin)[self.kari.id], "Kari H")

    def test_it_is_worked_out_across_the_whole_event_so_a_name_is_the_same_on_every_list(self):
        # A namesake on another vakt makes «Kari H» ambiguous on the whole event, so it changes here too.
        other = self.vakt("Vakt 9", self.later)
        from .tests import make_slot

        slot = make_slot(other, skill_name="Oppvask")
        twin = User.objects.create_user(username="k2@example.com", email="k2@example.com", password="x", first_name="Kari", last_name="Hagen")
        ShiftSignup.objects.create(oppgave_slot=slot, user=twin)
        on_first = self.short(self.admin)
        self.assertEqual(on_first[self.kari.id], "Kari Han")
        self.assertEqual(self.short(self.admin, other)[twin.id], "Kari Hag")

    def test_a_leader_gets_short_names_too_and_no_contact_details(self):
        reply = self.board(self.leader)
        self.assertEqual(reply.status_code, 200)
        self.assertTrue(all("short_name" in p for p in reply.data["people"]))
        self.assertNotIn("99911122", reply.content.decode())
