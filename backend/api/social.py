"""Verifying the ID token of the one sign-in we accept: Azure (Microsoft Entra External ID), which
sits in front of Google, Apple, Meta and an e-mail code.

The clients (website, admin dashboard, mobile app) run the browser sign-in against the tenant and hand
us the resulting OpenID Connect ID token; we never see a password. Here we check the token the way
Microsoft documents: signature against the tenant's published keys, issuer, audience (it must have
been minted for *our* client ID, not some other app's), tenant and expiry.

What we trust from a verified token is *only* what the tenant vouches for. The one subtle part is
e-mail: we link and create accounts by e-mail, so we need to know the sign-in method really verified
it. Microsoft does not document that, so it fails closed: see ENTRA_TRUSTED_IDPS in settings and
_entra_email_verified. (Google and Microsoft used to be verified here directly; that is gone.)
"""

import json
import time
import urllib.request
from dataclasses import dataclass

import jwt
from django.conf import settings

PROVIDER_ENTRA = "entra"
PROVIDERS = (PROVIDER_ENTRA,)


class SocialAuthError(Exception):
    """A sign-in we refuse. `code` is stable for clients to branch on."""

    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass
class SocialClaims:
    provider: str
    subject: str
    email: str
    email_verified: bool
    first_name: str
    last_name: str


_jwk_clients = {}


def _jwk_client(url):
    # PyJWKClient caches the fetched key set, so this isn't a network call
    # per login.
    if url not in _jwk_clients:
        _jwk_clients[url] = jwt.PyJWKClient(url, cache_keys=True, lifespan=3600)
    return _jwk_clients[url]


def entra_configured():
    return bool(settings.ENTRA_CLIENT_ID and settings.ENTRA_TENANT_ID and settings.ENTRA_TENANT_SUBDOMAIN)


def entra_authority():
    """The tenant's OpenID Connect base address; clients add /.well-known/openid-configuration."""
    return f"https://{settings.ENTRA_TENANT_SUBDOMAIN}.ciamlogin.com/{settings.ENTRA_TENANT_ID}/v2.0"


def configured_providers():
    """What the clients may offer, plus the *public* web client IDs they
    need to start the provider's sign-in (client IDs are not secrets)."""
    result = {}
    if entra_configured():
        result[PROVIDER_ENTRA] = {"client_id": settings.ENTRA_CLIENT_ID, "authority": entra_authority()}
    return result


def _decode(token, jwks_url, **kwargs):
    try:
        key = _jwk_client(jwks_url).get_signing_key_from_jwt(token).key
        return jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
            **kwargs,
        )
    except jwt.PyJWTError:
        raise SocialAuthError("invalid_token", "The sign-in could not be verified. Try again.")


def _truthy(value):
    return value is True or str(value).lower() == "true"


def _split_name(full_name):
    parts = (full_name or "").strip().split()
    if not parts:
        return "", ""
    return parts[0], " ".join(parts[1:])


_entra_metadata_cache = {}


def _entra_metadata():
    """The tenant's own discovery document (issuer and signing keys), fetched once an hour. Microsoft
    says to validate against what this returns rather than a hand-built issuer."""
    cached = _entra_metadata_cache.get("doc")
    if cached and time.time() - cached[0] < 3600:
        return cached[1]
    try:
        with urllib.request.urlopen(f"{entra_authority()}/.well-known/openid-configuration", timeout=10) as reply:
            doc = json.load(reply)
        if not (doc.get("issuer") and doc.get("jwks_uri")):
            raise ValueError("incomplete discovery document")
    except Exception:  # noqa: BLE001
        raise SocialAuthError("provider_unavailable", "Sign-in is not available right now. Try again.", status=503)
    _entra_metadata_cache["doc"] = (time.time(), doc)
    return doc


def _entra_email(payload):
    candidates = [payload.get("email"), *(payload.get("emails") or []), payload.get("preferred_username")]
    for candidate in candidates:
        if isinstance(candidate, str) and "@" in candidate:
            return candidate.strip().lower()
    return ""


def _entra_email_verified(payload):
    """Whether the sign-in method vouches for the e-mail address. Fails closed: with the
    settings empty, nobody is matched to an account by e-mail (see ENTRA_TRUSTED_IDPS)."""
    if _truthy(payload.get("email_verified")):
        return True
    idp = payload.get("idp")
    if isinstance(idp, str) and idp:
        return idp.strip().lower() in settings.ENTRA_TRUSTED_IDPS
    return settings.ENTRA_LOCAL_EMAIL_VERIFIED


def verify_entra(token):
    if not entra_configured():
        raise SocialAuthError("provider_not_configured", "Azure sign-in is not set up.", status=503)
    meta = _entra_metadata()
    payload = _decode(token, meta["jwks_uri"], audience=settings.ENTRA_CLIENT_ID, issuer=meta["issuer"])
    if payload.get("tid") not in (None, settings.ENTRA_TENANT_ID):
        raise SocialAuthError("invalid_token", "The sign-in could not be verified. Try again.")
    email = _entra_email(payload)
    first, last = payload.get("given_name") or "", payload.get("family_name") or ""
    if not (first or last):
        first, last = _split_name(payload.get("name"))
    return SocialClaims(
        provider=PROVIDER_ENTRA,
        # `oid` is this person's id in our tenant and the same for every app registration in it.
        subject=str(payload.get("oid") or payload["sub"]),
        email=email,
        email_verified=bool(email) and _entra_email_verified(payload),
        first_name=first,
        last_name=last,
    )


def verify_id_token(provider, token):
    """Verified claims for a provider's ID token, or SocialAuthError."""
    if provider not in PROVIDERS:
        raise SocialAuthError("unknown_provider", "Unknown sign-in provider.")
    if not token or not isinstance(token, str):
        raise SocialAuthError("invalid_token", "The sign-in could not be verified. Try again.")
    return verify_entra(token)
