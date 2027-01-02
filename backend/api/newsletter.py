"""«Hennings nyhetsbrev»: asked for on the website, confirmed by e-mail, then put on the list in Resend.

The list lives in Resend only, where the letters are written and sent and where people unsubscribe. Nothing is
stored here: the link in the confirmation e-mail carries the address, signed and dated.
"""

import datetime
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.core import signing
from rest_framework import permissions, serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.response import Response

from .email import send_newsletter_confirm_email
from .throttling import NewsletterConfirmRateThrottle, NewsletterEmailRateThrottle, NewsletterRateThrottle

logger = logging.getLogger(__name__)

SALT = "newsletter"
LINK_LIFETIME = datetime.timedelta(days=3)

_LATER = "Noe gikk galt hos oss. Prøv igjen litt senere."


def is_open() -> bool:
    """Whether the list is set up: the key that may manage contacts, and which segment they go into."""
    return bool(settings.RESEND_CONTACTS_API_KEY and settings.RESEND_NEWSLETTER_SEGMENT_ID)


def _resend(method, path, body=None) -> int:
    """Resend's answer as its HTTP status; 0 when it could not be reached."""
    request = urllib.request.Request(
        f"https://api.resend.com{path}",
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Authorization": f"Bearer {settings.RESEND_CONTACTS_API_KEY}", "Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, TimeoutError):
        return 0


def add_to_list(email) -> bool:
    """Put a confirmed address on the list. It may be there already, or have unsubscribed earlier: the person has
    now asked again, so it is set to subscribed and added to the segment either way."""
    segment = settings.RESEND_NEWSLETTER_SEGMENT_ID
    address = urllib.parse.quote(email, safe="@")
    created = _resend("POST", "/contacts", {"email": email, "unsubscribed": False, "segments": [{"id": segment}]})
    subscribed = _resend("PATCH", f"/contacts/{address}", {"unsubscribed": False})
    added = _resend("POST", f"/contacts/{address}/segments/{segment}")
    # 409: already in the segment. A new contact got the segment when it was made.
    ok = 200 <= subscribed < 300 and (200 <= created < 300 or 200 <= added < 300 or added == 409)
    if not ok:
        # No address in the log: the numbers say what went wrong.
        logger.error("Newsletter: Resend answered %s, %s and %s.", created, subscribed, added)
    return ok


class SignupSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)


@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
def newsletter_status(request):
    """GET: whether the website should offer the newsletter."""
    return Response({"open": is_open()})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([NewsletterRateThrottle, NewsletterEmailRateThrottle])
def newsletter_signup(request):
    """POST {email, website}: send the confirmation e-mail. `website` is a field people never see: a robot fills it
    in, and then it looks like it worked and nothing is sent. The answer is the same whether or not the address is
    on the list already."""
    if not is_open():
        return Response({"detail": "Not enabled."}, status=status.HTTP_404_NOT_FOUND)
    if str(request.data.get("website") or "").strip():
        return Response({"ok": True})
    serializer = SignupSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    email = serializer.validated_data["email"].strip().lower()
    token = signing.dumps(email, salt=SALT)
    # After the #, so that the address is not written into any server's log.
    if not send_newsletter_confirm_email(email, f"{settings.WEBSITE_URL}/nyhetsbrev.html#{token}"):
        return Response({"detail": _LATER}, status=status.HTTP_502_BAD_GATEWAY)
    return Response({"ok": True})


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([NewsletterConfirmRateThrottle])
def newsletter_confirm(request):
    """POST {token}: the button on the page the e-mail leads to. A button and not the link itself, since mail
    filters open links on their own."""
    if not is_open():
        return Response({"detail": "Not enabled."}, status=status.HTTP_404_NOT_FOUND)
    try:
        email = signing.loads(str(request.data.get("token") or ""), salt=SALT, max_age=LINK_LIFETIME)
    except signing.SignatureExpired:
        return Response(
            {"detail": "Lenken er for gammel. Meld deg på en gang til på forsiden."}, status=status.HTTP_400_BAD_REQUEST
        )
    except signing.BadSignature:
        return Response(
            {"detail": "Lenken er ikke gyldig. Sjekk at du brukte hele lenken fra e-posten."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not add_to_list(email):
        return Response({"detail": _LATER}, status=status.HTTP_502_BAD_GATEWAY)
    return Response({"ok": True})
