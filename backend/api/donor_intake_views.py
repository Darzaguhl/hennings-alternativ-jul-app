"""The two ways a message gets into the donor inbox without a person pasting it in:

- the public form on the website («Tilby en gave»), open to anyone, so it has a spam trap, per-address and
  per-e-mail limits and needs consent;
- the feed from the shared mailbox (post@), which only whoever holds the token can use.

Both only add a message. Nothing is sent back, and nothing about a donor changes without a person doing it."""

import hmac
import re
from email.utils import parseaddr
from html import unescape

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.html import strip_tags
from rest_framework import permissions, serializers, status
from rest_framework.decorators import api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.response import Response

from . import donor_inbox
from .donor_inbox import addresses
from .models import DonorMessage
from .throttling import DonorIngestRateThrottle, DonorOfferEmailRateThrottle, DonorOfferRateThrottle

# Automatic mail is not a donor writing to us: out-of-office replies and bounces.
_AUTOMATIC = re.compile(
    r"^\s*(automatisk svar|automatic reply|auto:|autosvar|out of office|fravær|undeliverable|delivery status notification|"
    r"returned mail|mail delivery (failed|subsystem))",
    re.I,
)


class DonorOfferSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    organisation = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    phone = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    what = serializers.CharField(max_length=3000)
    consent = serializers.BooleanField()

    def validate_consent(self, value):
        if value is not True:
            raise serializers.ValidationError("Du må godta at vi lagrer opplysningene for at vi kan kontakte deg.")
        return value

    def validate_what(self, value):
        if not value.strip():
            raise serializers.ValidationError("Fortell oss hva du vil gi.")
        return value.strip()


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([DonorOfferRateThrottle, DonorOfferEmailRateThrottle])
def donor_offer(request):
    """POST {name, email, organisation?, phone?, what, consent, website}: someone offers a gift. `website` is a
    field people never see: a robot fills it in, and then it looks like it worked and nothing is saved."""
    if str(request.data.get("website") or "").strip():
        return Response({"ok": True}, status=status.HTTP_201_CREATED)
    serializer = DonorOfferSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    donor_inbox.intake(
        DonorMessage.SOURCE_FORM,
        body=data["what"], subject=f"Gave via nettsiden: {data['organisation'] or data['name']}",
        from_name=data["name"], from_email=data["email"], organisation=data["organisation"], phone=data["phone"],
    )
    return Response({"ok": True}, status=status.HTTP_201_CREATED)


def plain_text(html):
    """The text of an HTML mail: line breaks kept, tags and entities gone."""
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", html or "")
    return re.sub(r"\n{3,}", "\n\n", unescape(strip_tags(html))).strip()


class IngestSerializer(serializers.Serializer):
    message_id = serializers.CharField(max_length=200)
    from_email = serializers.CharField(max_length=254, required=False, allow_blank=True, default="")
    from_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    subject = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    body = serializers.CharField(max_length=200000, required=False, allow_blank=True, default="")
    body_html = serializers.CharField(max_length=500000, required=False, allow_blank=True, default="")
    received_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    # "out" = a copy of mail we sent. to_email = who it went to: one or several addresses, separated by ; or ,
    direction = serializers.ChoiceField(choices=["in", "out"], required=False, default="in")
    to_email = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    # Which of our mailboxes the flow watches, so one inbox can hold several and be filtered by it.
    mailbox = serializers.CharField(max_length=254, required=False, allow_blank=True, default="")


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([DonorIngestRateThrottle])
def donor_inbox_ingest(request):
    """POST with `Authorization: Bearer <DONOR_INBOX_INGEST_TOKEN>` and {message_id, from_email, from_name, subject,
    body | body_html, received_at, direction?, to_email?}: one mail from the shared mailbox. The same message_id twice
    is added once, so a flow that runs again does no harm. Mail from our own domains and automatic replies are left
    out. With direction=out it is a copy of mail we sent: kept as history on the donor it went to (matched by the
    address in to_email), and left out if it went to nobody we know. It marks what it answers as done. From somebody's
    own mailbox (see is_personal_mailbox) only mail from people we already deal with is kept."""
    token = settings.DONOR_INBOX_INGEST_TOKEN
    if not token:
        return Response({"detail": "Not enabled."}, status=status.HTTP_404_NOT_FOUND)
    scheme, _, given = request.headers.get("Authorization", "").partition(" ")
    if scheme != "Bearer" or not hmac.compare_digest(given.strip().encode(), token.encode()):
        return Response({"detail": "Wrong token."}, status=status.HTTP_401_UNAUTHORIZED)

    serializer = IngestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    # A sender can arrive as «Kari Test <kari@firma.no>»; the address and the name are kept apart.
    name, address = parseaddr(data["from_email"])
    data["from_email"], data["from_name"] = address or data["from_email"].strip(), data["from_name"] or name
    sent = data["direction"] == DonorMessage.DIR_OUT
    mailbox = (parseaddr(data["mailbox"])[1] or data["mailbox"]).strip().lower()
    when = data["received_at"] or timezone.now()
    own = settings.DONOR_INBOX_OWN_DOMAINS
    donor, artist, recipients = None, None, []
    if sent:
        # Mail we sent is kept only when it went to a donor we know: that is what makes the history whole, and
        # mail to volunteers, suppliers we have no record of or each other is none of the CRM's business.
        recipients = [a for a in addresses(data["to_email"]) if a.rsplit("@", 1)[-1] not in own]
        donor = next((d for d in (donor_inbox.match_donor(a) for a in recipients) if d), None)
        if donor is None:
            artist = next((x for x in (donor_inbox.artist_by_address(DonorMessage.SOURCE_FEED, a) for a in recipients) if x), None)
        if donor is None and artist is None:
            # Not kept, but it may still be the answer to something waiting from someone we do not know yet.
            answered = donor_inbox.mark_answered(recipients, data["subject"], when, mailbox or data["from_email"].lower())
            return Response({"ignored": "no_donor", **({"answered": answered} if answered else {})})
    else:
        if data["from_email"].strip().lower().rsplit("@", 1)[-1] in own:
            return Response({"ignored": "own"})
        if _AUTOMATIC.match(data["subject"]):
            return Response({"ignored": "automatic"})
        # Somebody's own mailbox holds private mail too: from there only people we already deal with are kept.
        if donor_inbox.is_personal_mailbox(mailbox) and not donor_inbox.is_known_correspondent(data["from_email"]):
            return Response({"ignored": "private"})
    body = data["body"].strip() or plain_text(data["body_html"])
    if not body:
        return Response({"ignored": "empty"})
    if DonorMessage.objects.filter(source=DonorMessage.SOURCE_FEED, external_id=data["message_id"]).exists():
        return Response({"duplicate": True})
    try:
        with transaction.atomic():
            message = donor_inbox.intake(
                DonorMessage.SOURCE_FEED, body=body, subject=data["subject"], from_name=data["from_name"],
                from_email=data["from_email"], external_id=data["message_id"], received_at=when,
                direction=data["direction"], to_email="; ".join(recipients), donor=donor, artist=artist,
                mailbox=mailbox,
            )
            if sent:
                donor_inbox.mark_answered(recipients, data["subject"], when, mailbox or data["from_email"].lower())
                donor_inbox.note_contact(recipients, when)
    except IntegrityError:  # the same mail arrived twice at once
        return Response({"duplicate": True})
    return Response({"id": message.id}, status=status.HTTP_201_CREATED)
