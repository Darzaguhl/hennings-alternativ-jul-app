import json
import time
import urllib.error
from unittest import mock

from django.core import signing
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APITestCase

from .newsletter import SALT

SET_UP = override_settings(
    RESEND_API_KEY="send-only",
    RESEND_CONTACTS_API_KEY="full",
    RESEND_NEWSLETTER_SEGMENT_ID="seg-1",
    WEBSITE_URL="https://web.example",
)


class FakeResend:
    """Stands in for urlopen: remembers what was asked, and answers 200 unless told otherwise."""

    def __init__(self, **answers):
        self.calls, self.answers = [], answers

    def __call__(self, request, timeout=None):
        body = json.loads(request.data) if request.data else None
        path = request.full_url.removeprefix("https://api.resend.com")
        self.calls.append((request.get_method(), path, body))
        code = self.answers.get(f"{request.get_method()} {path}", 200)
        if code == 0:
            raise urllib.error.URLError("down")
        if code >= 300:
            raise urllib.error.HTTPError(request.full_url, code, "no", {}, None)
        response = mock.MagicMock(status=code)
        response.__enter__.return_value = response
        return response


class NewsletterTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def _post(self, what, data, resend=None):
        resend = resend or FakeResend()
        with mock.patch("urllib.request.urlopen", resend):
            response = self.client.post(f"/api/public/newsletter/{what}/", data, format="json")
        return response, resend.calls

    def test_not_offered_until_the_list_is_set_up(self):
        with override_settings(RESEND_CONTACTS_API_KEY="", RESEND_NEWSLETTER_SEGMENT_ID=""):
            self.assertEqual(self.client.get("/api/public/newsletter/").data, {"open": False})
            response, calls = self._post("signup", {"email": "kari@example.com"})
        self.assertEqual((response.status_code, calls), (404, []))
        with SET_UP:
            self.assertEqual(self.client.get("/api/public/newsletter/").data, {"open": True})

    @SET_UP
    def test_signing_up_sends_a_link_and_adds_nobody_yet(self):
        response, calls = self._post("signup", {"email": " Kari@Example.com "})
        self.assertEqual(response.status_code, 200, response.data)
        ((method, path, mail),) = calls
        self.assertEqual((method, path, mail["to"]), ("POST", "/emails", ["kari@example.com"]))
        token = mail["html"].split("https://web.example/nyhetsbrev.html#")[1].split('"')[0]
        self.assertEqual(signing.loads(token, salt=SALT), "kari@example.com")

    @SET_UP
    def test_a_robot_or_a_wrong_address_sends_nothing(self):
        response, calls = self._post("signup", {"email": "kari@example.com", "website": "http://spam"})
        self.assertEqual((response.status_code, calls), (200, []))
        response, calls = self._post("signup", {"email": "kari"})
        self.assertEqual((response.status_code, calls), (400, []))

    @SET_UP
    def test_one_address_gets_three_mails_a_day(self):
        for _ in range(3):
            self.assertEqual(self._post("signup", {"email": "kari@example.com"})[0].status_code, 200)
        response, calls = self._post("signup", {"email": "kari@example.com"})
        self.assertEqual((response.status_code, calls), (429, []))

    @SET_UP
    def test_says_so_when_the_mail_could_not_be_sent(self):
        response, _ = self._post("signup", {"email": "kari@example.com"}, FakeResend(**{"POST /emails": 500}))
        self.assertEqual(response.status_code, 502)

    @SET_UP
    def test_confirming_puts_the_address_on_the_list(self):
        response, calls = self._post("confirm", {"token": signing.dumps("kari+jul@example.com", salt=SALT)})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            calls,
            [
                ("POST", "/contacts", {"email": "kari+jul@example.com", "unsubscribed": False, "segments": [{"id": "seg-1"}]}),
                ("PATCH", "/contacts/kari%2Bjul@example.com", {"unsubscribed": False}),
                ("POST", "/contacts/kari%2Bjul@example.com/segments/seg-1", None),
            ],
        )

    @SET_UP
    def test_somebody_who_is_there_already_is_subscribed_again(self):
        token = signing.dumps("kari@example.com", salt=SALT)
        there = FakeResend(**{"POST /contacts": 409, "POST /contacts/kari@example.com/segments/seg-1": 409})
        self.assertEqual(self._post("confirm", {"token": token}, there)[0].status_code, 200)

    @SET_UP
    def test_says_so_when_the_list_could_not_be_reached(self):
        token = signing.dumps("kari@example.com", salt=SALT)
        for answers in ({"PATCH /contacts/kari@example.com": 401}, {"PATCH /contacts/kari@example.com": 0},
                        {"POST /contacts": 422, "POST /contacts/kari@example.com/segments/seg-1": 404}):
            response, _ = self._post("confirm", {"token": token}, FakeResend(**answers))
            self.assertEqual(response.status_code, 502, answers)

    @SET_UP
    def test_a_made_up_or_old_link_adds_nobody(self):
        with mock.patch("django.core.signing.time.time", return_value=time.time() - 4 * 86400):
            old = signing.dumps("kari@example.com", salt=SALT)
        for token in ("", "nonsense", signing.dumps("kari@example.com", salt="something-else"), old):
            response, calls = self._post("confirm", {"token": token})
            self.assertEqual((response.status_code, calls), (400, []), token)
