from unittest import skipUnless

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings

# The login page links to its stylesheet, and tests run without the collected static files.
PLAIN_STATIC = override_settings(
    STORAGES={**settings.STORAGES, "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}
)


@PLAIN_STATIC
class AdminLoginTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def _try(self, address="198.51.100.1", password="wrong"):
        return self.client.post(
            "/admin/login/", {"username": "boss@example.com", "password": password}, HTTP_CF_CONNECTING_IP=address
        )

    def test_attempts_are_limited_per_address(self):
        for _ in range(10):
            self.assertEqual(self._try().status_code, 200)
        response = self._try()
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response)
        # Another address is not held up by it, and the form itself still opens.
        self.assertEqual(self._try(address="198.51.100.2").status_code, 200)
        self.assertEqual(self.client.get("/admin/login/", HTTP_CF_CONNECTING_IP="198.51.100.1").status_code, 200)

    def test_the_right_password_is_refused_too_once_the_limit_is_reached(self):
        get_user_model().objects.create_superuser(username="boss", email="boss@example.com", password="right-one-42")
        for _ in range(10):
            self._try()
        self.assertEqual(self._try(password="right-one-42").status_code, 429)

    def test_logging_in_still_works(self):
        get_user_model().objects.create_superuser(username="boss", email="boss@example.com", password="right-one-42")
        response = self.client.post(
            "/admin/login/?next=/admin/", {"username": "boss@example.com", "password": "right-one-42"}
        )
        self.assertRedirects(response, "/admin/")


@skipUnless(settings.SECURE_PROXY_SSL_HEADER, "Set only when DJANGO_DEBUG is off, as it is when hosted.")
@PLAIN_STATIC
class HttpsTests(TestCase):
    def test_browsers_are_told_to_keep_to_https(self):
        response = self.client.get("/admin/login/", HTTP_X_FORWARDED_PROTO="https")
        self.assertEqual(response["Strict-Transport-Security"], "max-age=31536000")
        self.assertTrue(response.cookies["csrftoken"]["secure"])
