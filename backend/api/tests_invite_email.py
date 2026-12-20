import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from .email import send_invite_email
from .models import Membership


@override_settings(RESEND_API_KEY="test-key")
class InviteEmailWordingTests(SimpleTestCase):
    """The invitation is Norwegian all through, including what you're invited to."""

    def sent(self, role):
        invite = SimpleNamespace(
            role=role,
            token="t",
            email="ny@example.test",
            invited_by=SimpleNamespace(email="eier@example.test"),
            event=SimpleNamespace(title="Alternativ Jul 2026", date=date(2026, 12, 24)),
        )
        with patch("api.email.urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.status = 200
            self.assertTrue(send_invite_email(invite))
        return json.loads(urlopen.call_args.args[0].data)

    def test_every_role_is_named_in_norwegian(self):
        expected = {
            Membership.ROLE_OWNER: "som eier",
            Membership.ROLE_ADMIN: "som admin",
            Membership.ROLE_LEDER: "som leder",
            Membership.ROLE_CHECKIN_STAFF: "som koordinator",
        }
        self.assertEqual(set(expected), {role for role, _ in Membership.ROLE_CHOICES})
        for role, words in expected.items():
            payload = self.sent(role)
            self.assertEqual(payload["subject"], f"Du er invitert {words} — Alternativ Jul 2026")
            self.assertIn(f"<strong>{words}</strong>", payload["html"])
