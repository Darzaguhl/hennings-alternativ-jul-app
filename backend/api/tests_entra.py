import time
from unittest import mock

import jwt
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .models import SocialIdentity, User
from .social import SocialAuthError, verify_id_token
from .tests import _FakeJwkClient, _rsa_keypair

TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
ISSUER = f"https://{TENANT}.ciamlogin.com/{TENANT}/v2.0"
META = {"issuer": ISSUER, "jwks_uri": "https://example.invalid/keys"}

ENTRA = dict(ENTRA_TENANT_ID=TENANT, ENTRA_TENANT_SUBDOMAIN="hennings", ENTRA_CLIENT_ID=CLIENT)


@override_settings(**ENTRA)
class EntraBase(TestCase):
    @classmethod
    def setUpClass(cls):
        # RSA keys can't be deep-copied, so not setUpTestData.
        super().setUpClass()
        cls.private_pem, cls.public_key = _rsa_keypair()
        cls.other_pem, _ = _rsa_keypair()

    def setUp(self):
        for target, kwargs in (
            ("api.social._jwk_client", {"return_value": _FakeJwkClient(self.public_key)}),
            ("api.social._entra_metadata", {"return_value": META}),
        ):
            patcher = mock.patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def mint(self, key=None, **overrides):
        now = int(time.time())
        claims = {
            "iss": ISSUER, "aud": CLIENT, "tid": TENANT, "sub": "pairwise-1", "oid": "oid-1",
            "iat": now, "exp": now + 600, "email": "Kari@Example.com", "name": "Kari Nordmann",
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, key or self.private_pem, algorithm="RS256", headers={"kid": "t"})


class EntraTokenTests(EntraBase):
    def test_a_valid_token_gives_the_tenant_id_name_and_address(self):
        claims = verify_id_token("entra", self.mint())
        self.assertEqual(
            (claims.provider, claims.subject, claims.email, claims.first_name, claims.last_name),
            ("entra", "oid-1", "kari@example.com", "Kari", "Nordmann"),
        )

    def test_the_stable_oid_is_used_and_sub_only_when_it_is_missing(self):
        self.assertEqual(verify_id_token("entra", self.mint(oid=None)).subject, "pairwise-1")

    def test_the_address_is_found_in_the_other_places_azure_puts_it(self):
        self.assertEqual(verify_id_token("entra", self.mint(email=None, emails=["a@example.com"])).email, "a@example.com")
        self.assertEqual(verify_id_token("entra", self.mint(email=None, preferred_username="p@example.com")).email, "p@example.com")
        self.assertEqual(verify_id_token("entra", self.mint(email=None, preferred_username="not-an-address")).email, "")

    def test_the_address_is_not_vouched_for_until_the_settings_say_so(self):
        # Fails closed: no trusted methods and local accounts not trusted.
        for extra in ({}, {"idp": "google.com"}, {"idp": "facebook.com"}):
            self.assertFalse(verify_id_token("entra", self.mint(**extra)).email_verified, extra)

    @override_settings(ENTRA_TRUSTED_IDPS=["google.com", "apple.com"])
    def test_only_the_listed_methods_vouch_for_it(self):
        self.assertTrue(verify_id_token("entra", self.mint(idp="google.com")).email_verified)
        self.assertTrue(verify_id_token("entra", self.mint(idp="Apple.com")).email_verified)
        self.assertFalse(verify_id_token("entra", self.mint(idp="facebook.com")).email_verified)
        # No idp claim is a local account, which is a separate switch.
        self.assertFalse(verify_id_token("entra", self.mint()).email_verified)

    @override_settings(ENTRA_LOCAL_EMAIL_VERIFIED=True)
    def test_a_local_account_can_be_trusted_but_a_federated_one_still_is_not(self):
        self.assertTrue(verify_id_token("entra", self.mint()).email_verified)
        self.assertFalse(verify_id_token("entra", self.mint(idp="facebook.com")).email_verified)

    def test_a_claim_saying_the_address_is_verified_is_enough(self):
        self.assertTrue(verify_id_token("entra", self.mint(email_verified=True)).email_verified)
        self.assertFalse(verify_id_token("entra", self.mint(email_verified="no")).email_verified)

    def test_no_address_is_never_verified(self):
        self.assertFalse(verify_id_token("entra", self.mint(email=None, email_verified=True)).email_verified)

    def test_wrong_audience_issuer_tenant_expiry_or_key_are_refused(self):
        now = int(time.time())
        bad = [
            self.mint(aud="someone-elses-app"),
            self.mint(iss="https://login.microsoftonline.com/x/v2.0"),
            self.mint(tid="another-tenant"),
            self.mint(exp=now - 60),
            self.mint(key=self.other_pem),
        ]
        for token in bad:
            with self.assertRaises(SocialAuthError) as caught:
                verify_id_token("entra", token)
            self.assertEqual(caught.exception.code, "invalid_token")

    def test_not_configured_and_unreachable_are_told_apart(self):
        with override_settings(ENTRA_CLIENT_ID=""):
            with self.assertRaises(SocialAuthError) as caught:
                verify_id_token("entra", self.mint())
            self.assertEqual(caught.exception.code, "provider_not_configured")

    def test_providers_endpoint_lists_the_tenant_for_the_clients(self):
        data = APIClient().get("/api/auth/social/providers/").data
        self.assertEqual(data["entra"], {"client_id": CLIENT, "authority": f"https://hennings.ciamlogin.com/{TENANT}/v2.0"})
        with override_settings(ENTRA_CLIENT_ID=""):
            self.assertNotIn("entra", APIClient().get("/api/auth/social/providers/").data)


class EntraMetadataTests(TestCase):
    def test_an_unreachable_or_broken_discovery_document_is_a_503_not_a_crash(self):
        from . import social

        social._entra_metadata_cache.clear()
        with override_settings(**ENTRA), mock.patch("api.social.urllib.request.urlopen", side_effect=OSError("down")):
            with self.assertRaises(SocialAuthError) as caught:
                social._entra_metadata()
        self.assertEqual((caught.exception.code, caught.exception.status), ("provider_unavailable", 503))

    def test_the_document_is_read_once_an_hour(self):
        import io
        import json

        from . import social

        social._entra_metadata_cache.clear()
        reply = lambda *a, **k: mock.MagicMock(__enter__=lambda s: io.BytesIO(json.dumps(META).encode()), __exit__=lambda *x: None)  # noqa: E731
        with override_settings(**ENTRA), mock.patch("api.social.urllib.request.urlopen", side_effect=reply) as opened:
            self.assertEqual(social._entra_metadata(), META)
            social._entra_metadata()
        self.assertEqual(opened.call_count, 1)
        self.assertIn(f"{TENANT}/v2.0/.well-known/openid-configuration", opened.call_args.args[0])
        social._entra_metadata_cache.clear()


@override_settings(ENTRA_TRUSTED_IDPS=["google.com", "apple.com"])
class EntraLoginTests(EntraBase):
    def login(self, token, **body):
        return APIClient().post("/api/auth/social/", {"provider": "entra", "id_token": token, **body}, format="json")

    def test_a_first_sign_in_makes_an_account_and_a_second_one_returns_to_it(self):
        first = self.login(self.mint(idp="google.com"))
        self.assertEqual(first.status_code, 201)
        user = User.objects.get(email="kari@example.com")
        self.assertFalse(user.has_usable_password())
        self.assertEqual(self.login(self.mint(idp="google.com")).status_code, 200)
        self.assertEqual(User.objects.count(), 1)

    def test_the_same_person_through_another_method_is_the_same_account(self):
        self.login(self.mint(idp="google.com", oid="oid-google"))
        again = self.login(self.mint(idp="apple.com", oid="oid-apple"))
        self.assertEqual(again.status_code, 200)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(SocialIdentity.objects.filter(provider="entra").count(), 2)
        # ...and either one still works.
        self.assertEqual(self.login(self.mint(idp="google.com", oid="oid-google")).status_code, 200)

    def test_an_address_that_was_not_vouched_for_is_refused(self):
        reply = self.login(self.mint(idp="facebook.com", oid="oid-fb"))
        self.assertEqual((reply.status_code, reply.data["code"]), (400, "email_unverified"))
        self.assertEqual(User.objects.count(), 0)

    def test_a_linked_identity_signs_in_even_if_the_address_is_no_longer_vouched_for(self):
        user = User.objects.create_user(username="kari@example.com", email="kari@example.com")
        SocialIdentity.objects.create(user=user, provider="entra", subject="oid-fb", email="kari@example.com")
        self.assertEqual(self.login(self.mint(idp="facebook.com", oid="oid-fb")).status_code, 200)

    def test_an_account_with_a_password_must_connect_from_inside(self):
        User.objects.create_user(username="kari@example.com", email="kari@example.com", password="pw")
        reply = self.login(self.mint(idp="google.com"))
        self.assertEqual((reply.status_code, reply.data["code"]), (409, "password_account"))

    def test_connecting_from_inside_works_for_any_method_and_for_several(self):
        user = User.objects.create_user(username="kari@example.com", email="kari@example.com", password="pw")
        client = APIClient()
        client.force_authenticate(user=user)
        for oid, idp in (("oid-fb", "facebook.com"), ("oid-g", "google.com")):
            reply = client.post(
                "/api/auth/social/identities/",
                {"provider": "entra", "id_token": self.mint(idp=idp, oid=oid)},
                format="json",
            )
            self.assertIn(reply.status_code, (200, 201), reply.data)
        self.assertEqual(user.social_identities.filter(provider="entra").count(), 2)
        self.assertEqual(client.delete("/api/auth/social/identities/entra/").status_code, 204)
        self.assertEqual(user.social_identities.count(), 0)

    def test_the_only_way_in_cannot_be_unlinked(self):
        self.login(self.mint(idp="google.com"))
        user = User.objects.get()
        client = APIClient()
        client.force_authenticate(user=user)
        reply = client.delete("/api/auth/social/identities/entra/")
        self.assertEqual((reply.status_code, reply.data["code"]), (400, "last_login_method"))


class OldDirectLinksTests(TestCase):
    def test_the_migration_clears_the_old_google_and_microsoft_links_and_keeps_the_azure_ones(self):
        import importlib

        from django.apps import apps

        migration = importlib.import_module("api.migrations.0053_remove_direct_google_microsoft")
        kari = User.objects.create_user(username="k@example.com", email="k@example.com")
        for provider, subject in (("google", "g"), ("microsoft", "m"), ("entra", "e")):
            SocialIdentity.objects.create(user=kari, provider=provider, subject=subject)
        migration.drop_direct_links(apps, None)
        self.assertEqual(list(SocialIdentity.objects.values_list("provider", flat=True)), ["entra"])
        # The person and their account are untouched.
        self.assertTrue(User.objects.filter(pk=kari.pk, is_active=True).exists())
