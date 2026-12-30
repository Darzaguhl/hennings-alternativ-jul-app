"""The donor inbox: messages from donors and would-be donors, matched to who they are, sorted by the AI and
answered with a drafted reply. Everything here only suggests: nothing is sent, and no donor, line or date is
changed without a person doing it."""

import datetime
import logging
import re
import threading
from email.utils import parseaddr

from django.conf import settings
from django.db import close_old_connections, transaction
from django.db.models import Q
from django.utils import timezone

from . import plan_suggestions
from .ai import AIError, run_task
from .models import Artist, ArtistApplication, ArtistContact, Donor, DonorContact, DonorMessage, Event, PlanLine, User, current_year

log = logging.getLogger(__name__)

MAX_SENT = 4000  # characters of a message the AI gets to read

# An address at one of these says nothing about which company it is.
FREE_MAIL = {
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.no", "outlook.com", "outlook.no", "live.com", "live.no",
    "msn.com", "icloud.com", "me.com", "mac.com", "yahoo.com", "yahoo.no", "online.no", "getmail.no", "tele2.no",
    "broadpark.no", "protonmail.com", "proton.me", "gmx.com", "start.no", "frisurf.no", "lyse.net", "c2i.net",
}

_HEADER = re.compile(r"^\s*(fra|from|sendt|sent|til|to|kopi|cc|emne|subject|dato|date)\s*:", re.I)
_QUOTE_START = re.compile(r"^\s*(den .{3,80} skrev|on .{3,100} wrote|-{2,}\s*(original|opprinnelig|forwarded|videresendt)|_{8,})", re.I)


def addresses(text):
    """The plain addresses in «a@x.no; Navn <b@y.no>, c@z.no», lower-cased, without repeats."""
    found = []
    for part in re.split(r"[;,]", text or ""):
        address = parseaddr(part)[1].strip().lower()
        if "@" in address and address not in found:
            found.append(address)
    return found


def is_personal_mailbox(mailbox) -> bool:
    """One person's own mail, fed in: a mailbox somebody logs in to the admin with, and not one of the shared ones."""
    box = (mailbox or "").strip().lower()
    if not box or box in settings.DONOR_INBOX_SHARED_MAILBOXES:
        return False
    return User.objects.filter(email__iexact=box, is_active=True).exists()


def is_known_correspondent(address) -> bool:
    """Someone we already deal with: a giver's, hotel's or artist's contact (or their company's domain), a
    registered volunteer, or an address we have had mail with before."""
    from . import signup_mail  # not at the top: it needs the views, which need this module

    address = (address or "").strip().lower()
    if not address:
        return False
    if match_donor(address) or artist_by_address(DonorMessage.SOURCE_FEED, address) or signup_mail.match_volunteer(address):
        return True
    if DonorMessage.objects.filter(from_email__iexact=address).exists():
        return True
    written = DonorMessage.objects.filter(direction=DonorMessage.DIR_OUT, to_email__icontains=address).values_list("to_email", flat=True)
    return any(address in addresses(to) for to in written)


_REPLY_PREFIX = re.compile(r"^\s*(?:(?:re|sv|aw|vs|vb|fw|fwd)\s*(?:\[\d+\])?\s*:\s*)+", re.I)


def _thread(subject) -> str:
    """The subject without «Re:», «SV:» and the like, to tell whether two mails are one conversation."""
    return " ".join(_REPLY_PREFIX.sub("", subject or "").split()).casefold()[:150]


def mark_answered(recipients, subject, sent_at, mailbox) -> int:
    """A mail we sent answers what was waiting from the people it went to: the same subject, or (for the website's
    form, which starts no mail thread) anything from them. Returns how many. They are marked done, except a
    volunteer's mail with changes still proposed: somebody has to decide those, answered or not."""
    wanted = Q()
    for address in recipients:
        wanted |= Q(from_email__iexact=address)
    if not wanted:
        return 0
    key, count = _thread(subject), 0
    waiting = DonorMessage.objects.filter(
        wanted, direction=DonorMessage.DIR_IN, status=DonorMessage.STATUS_NEW, received_at__lte=sent_at
    )
    for message in waiting:
        if message.source != DonorMessage.SOURCE_FORM and (not key or _thread(message.subject) != key):
            continue
        message.answered_at, message.answered_from = sent_at, (mailbox or "")[:254]
        fields = ["answered_at", "answered_from"]
        if not (message.topic == DonorMessage.TOPIC_VOLUNTEER and (message.signup_plan or {}).get("actions")):
            message.status, message.handled_at = DonorMessage.STATUS_HANDLED, sent_at
            fields += ["status", "handled_at"]
        message.save(update_fields=fields)
        count += 1
    return count


def note_contact(recipients, sent_at):
    """We wrote to them: «sist kontaktet» moves forward for each giver among the recipients."""
    day = min(timezone.localdate(sent_at), timezone.localdate())
    for donor in {d.pk: d for d in (match_donor(a) for a in recipients) if d}.values():
        if donor.last_contacted_on is None or donor.last_contacted_on < day:
            donor.last_contacted_on = day
            donor.save(update_fields=["last_contacted_on"])


def earlier_mail(message, limit=3) -> list:
    """The latest mail before this one with the same address, either way, oldest first: what a short reply like
    «ja, det går fint» is an answer to. Without signatures and quoted text."""
    address = (message.from_email or "").strip().lower()
    if not address:
        return []
    rows = (
        DonorMessage.objects.filter(
            Q(direction=DonorMessage.DIR_IN, from_email__iexact=address)
            | Q(direction=DonorMessage.DIR_OUT, to_email__icontains=address),
            received_at__lte=message.received_at,
        )
        .exclude(pk=message.pk)
        .order_by("-received_at", "-id")[: limit * 3]
    )
    found = []
    for row in rows:
        if row.direction == DonorMessage.DIR_OUT and address not in addresses(row.to_email):
            continue  # «ola@x.no» is also inside «nicola@x.no»
        who = "Vi skrev" if row.direction == DonorMessage.DIR_OUT else "De skrev"
        day = timezone.localtime(row.received_at).date().isoformat()
        found.append(f"{who} {day}, emne «{row.subject}»:\n{clean_body(row.body)[:800]}")
        if len(found) == limit:
            break
    return found[::-1]


def clean_body(text) -> str:
    """The new part of a message: without a header block at the top, a signature, or the mail it answers."""
    kept, started = [], False
    for line in str(text or "").replace("\r", "").split("\n"):
        stripped = line.strip()
        if not started:
            if not stripped or _HEADER.match(stripped):
                continue  # still in the header block (a mail pasted whole)
            started = True
        if stripped in ("--", "-- ") or _QUOTE_START.match(stripped) or _HEADER.match(stripped):
            break
        if stripped.startswith(">"):
            continue
        kept.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept).strip())[:MAX_SENT]


def match_donor(from_email="", organisation=""):
    """Who this is: a known contact's address, else a company's own domain, else a donor of that name."""
    email = (from_email or "").strip().lower()
    if email:
        contact = DonorContact.objects.filter(email__iexact=email).select_related("donor").first()
        if contact:
            return contact.donor
        domain = email.rsplit("@", 1)[-1]
        if domain and domain not in FREE_MAIL:
            found = {
                c.donor_id: c.donor
                for c in DonorContact.objects.filter(email__iendswith="@" + domain).select_related("donor")
            }
            if len(found) == 1:
                return next(iter(found.values()))
    name = (organisation or "").strip()
    if name:
        return Donor.objects.filter(name__iexact=name).first()
    return None


# What a registered volunteer writes that is still a matter for the donor side: they offer something, or send a bill.
DONOR_MATTERS = ("tilbud", "faktura")


def volunteer_by_address(source, from_email):
    """The registered volunteer a mail belongs to going by the address alone, so it lands in the signup list with or
    without AI. None when the address is also a donor contact's (both: the AI decides by what it says, and without AI
    it stays with the donors), and for the gift form, which is for gifts whoever fills it in."""
    from . import signup_mail  # not at the top: it needs the views, which need this module

    if source == DonorMessage.SOURCE_FORM:
        return None
    volunteer = signup_mail.match_volunteer(from_email)
    if volunteer is None or DonorContact.objects.filter(email__iexact=(from_email or "").strip()).exists():
        return None
    return volunteer


_LINK = re.compile(r"https?://[^\s<>\"')\]]+")


def links_in(text) -> str:
    """The web addresses written in a text, one per line, without repeats."""
    found = []
    for link in _LINK.findall(str(text or "")):
        link = link.rstrip(".,;:!?")
        if link not in found:
            found.append(link)
    return "\n".join(found[:10])[:2000]


def artist_by_address(source, from_email):
    """The act a mail is from, going by its contacts' addresses (else a domain only one act uses), so it is filed on
    that profile with or without AI. Not for someone who is also a donor contact (the AI decides by what they say) and
    not for the gift form."""
    address = (from_email or "").strip().lower()
    if not address or source == DonorMessage.SOURCE_FORM or DonorContact.objects.filter(email__iexact=address).exists():
        return None
    contact = ArtistContact.objects.filter(email__iexact=address).select_related("artist").order_by("-artist__created_at", "-id").first()
    if contact:
        return contact.artist
    domain = address.rsplit("@", 1)[-1]
    if not domain or domain in FREE_MAIL or DonorContact.objects.filter(email__iendswith="@" + domain).exists():
        return None
    found = {c.artist_id: c.artist for c in ArtistContact.objects.filter(email__iendswith="@" + domain).select_related("artist")}
    return next(iter(found.values())) if len(found) == 1 else None


def apply_this_year(artist, message):
    """Make sure the act has an application for this Christmas, started from the mail that asks."""
    year = current_year()
    if artist.applications.filter(year=year).exists():
        return
    ArtistApplication.objects.create(
        artist=artist, year=year, source=ArtistApplication.SOURCE_MAIL, name=artist.name, contact_name=message.from_name,
        email=message.from_email, phone=message.phone, genre=artist.genre,
        description=clean_body(message.body)[:3000], links=links_in(message.body),
    )


def to_artists(message, wants_to_play=True):
    """File a mail on an act: the one it is from, or a new profile made from what the mail says. When the mail is about
    playing (`wants_to_play`), the act gets an application for this Christmas if it has none."""
    artist = message.artist
    if artist is None and message.from_email:
        artist = artist_by_address(DonorMessage.SOURCE_PASTED, message.from_email)
    if artist is None:
        artist = Artist.objects.create(
            name=(message.from_name or message.organisation or message.from_email or "Ukjent artist")[:150],
            links=links_in(message.body),
        )
        if message.from_email or message.phone:
            ArtistContact.objects.create(artist=artist, name=message.from_name, email=message.from_email, phone=message.phone, is_primary=True)
    if wants_to_play:
        apply_this_year(artist, message)
    message.topic, message.artist = DonorMessage.TOPIC_ARTIST, artist
    message.donor, message.volunteer, message.signup_plan = None, None, {}
    message.save(update_fields=["topic", "artist", "donor", "volunteer", "signup_plan"])
    return artist


def pull_in_mail(contact) -> int:
    """File earlier mail from a contact's address on the act: mail that came before we knew who it was. Only mail that
    belongs to nobody yet (no donor, not a volunteer's)."""
    if not contact.email or DonorContact.objects.filter(email__iexact=contact.email).exists():
        return 0
    return DonorMessage.objects.filter(
        from_email__iexact=contact.email, topic=DonorMessage.TOPIC_DONOR, donor__isnull=True, direction=DonorMessage.DIR_IN
    ).update(topic=DonorMessage.TOPIC_ARTIST, artist=contact.artist)


def pull_in_hotel_mail(contact) -> int:
    """File earlier mail from a hotel contact's address on the hotel: mail that came before we had the address. Only
    mail that belongs to nobody yet."""
    if not contact.email or contact.donor.kind != Donor.KIND_HOTEL:
        return 0
    return DonorMessage.objects.filter(
        from_email__iexact=contact.email, topic=DonorMessage.TOPIC_DONOR, donor__isnull=True, direction=DonorMessage.DIR_IN
    ).update(donor=contact.donor)


def to_hotel(message):
    """The sender is a hotel: the one the mail is already on, else the one of that name (or a new one), with the
    sender as a contact."""
    donor = message.donor
    if donor is None:
        domain = message.from_email.rsplit("@", 1)[-1].lower() if message.from_email else ""
        company = domain.split(".")[0].title() if domain and domain not in FREE_MAIL else ""
        name = (message.organisation or company or message.from_name or message.from_email or "Ukjent hotell").strip()[:150]
        donor = Donor.objects.filter(name__iexact=name).first() or Donor.objects.create(name=name, kind=Donor.KIND_HOTEL)
    if donor.kind != Donor.KIND_HOTEL:
        donor.kind = Donor.KIND_HOTEL
        donor.save(update_fields=["kind"])
    message.topic, message.donor = DonorMessage.TOPIC_DONOR, donor
    message.volunteer, message.artist, message.signup_plan = None, None, {}
    message.save(update_fields=["topic", "donor", "volunteer", "artist", "signup_plan"])
    if message.from_email and not donor.contacts.filter(email__iexact=message.from_email).exists():
        contact = DonorContact.objects.create(donor=donor, name=message.from_name, email=message.from_email, phone=message.phone)
        pull_in_hotel_mail(contact)
    return donor


def history(donor) -> str:
    """What they gave the last two years, in a line, for the AI and for a person reading the message."""
    if donor is None:
        return ""
    this_year = timezone.localdate().year
    lines = (
        PlanLine.objects.filter(donor=donor, year__gte=this_year - 2, status__in=PlanLine.PROMISED_STATUSES)
        .select_related("item")
        .order_by("-year", "item__name")[:8]
    )
    parts = []
    for line in lines:
        amount = line.quantity_received or line.quantity_confirmed
        parts.append(f"{line.year}: {line.item.name}" + (f" {amount.normalize():f} {line.unit}".rstrip() if amount else ""))
    return "; ".join(parts)


def given(donor, year) -> list:
    """What arrived from this donor that year, one short text per line: «Brød (50 stk)»."""
    lines = PlanLine.objects.filter(donor=donor, year=year, status=PlanLine.STATUS_DELIVERED).select_related("item").order_by("item__name")
    things = []
    for line in lines:
        amount = line.quantity_received if line.quantity_received is not None else line.quantity_confirmed
        if amount is None:
            things.append(line.item.name)
        elif amount:  # recorded as nothing: it never came, so there is nothing to thank for
            number = f"{amount.normalize():f}".replace(".", ",")
            things.append(f"{line.item.name} ({f'{number} {line.unit}'.strip()})")
    return things


def thanks_template(first_name, individual, year, things) -> dict:
    """The thank-you without AI: the same facts, plainly."""
    who = "du" if individual else "dere"
    listed = "\n".join(f"- {thing}" for thing in things)
    hello = f"Hei {first_name}".strip()
    return {
        "subject": f"Takk for gaven til julen {year}",
        "body": (
            f"{hello},\n\nTusen takk for det {who} ga til Hennings Alternativ Jul {year}:\n{listed}\n\n"
            f"{who.capitalize()} er med på å gjøre julen god for mange.\n\nHilsen\n[ditt navn]\nHennings Alternativ Jul"
        ),
    }


def draft_thanks(donor, year, instruction=""):
    """A thank-you to read through and send, from what arrived that year, or None when nothing did. Written by the
    AI when it is on, otherwise (or when it fails) from a plain template, with why in «ai_message». Nothing is
    saved or sent."""
    things = given(donor, year)
    if not things:
        return None
    contacts = list(donor.contacts.all())  # the primary one comes first
    contact = next((c for c in contacts if c.email), contacts[0] if contacts else None)
    first_name = contact.name.split()[0] if contact and contact.name.strip() else ""
    individual = donor.kind == Donor.KIND_INDIVIDUAL
    answer = {"email": contact.email if contact else "", "ai": False, "ai_message": ""}
    event = _ai_event()
    if event is not None:
        context = {
            "donor": donor.name, "individual": individual, "first_name": first_name, "year": year,
            "given": things, "instruction": (instruction or "").strip()[:300],
        }
        try:
            return {**answer, **run_task(event, "draft_donor_thanks", context).data, "ai": True}
        except AIError as err:
            if err.code != "disabled":
                answer["ai_message"] = err.message
    return {**answer, **thanks_template(first_name, individual, year, things)}


def _ai_event():
    """The arrangement whose AI settings the inbox uses: the active one."""
    return Event.objects.filter(is_active=True, is_rehearsal=False).first()


def intake(source, *, body, subject="", from_name="", from_email="", organisation="", phone="", external_id="", received_at=None, donor=None, direction=DonorMessage.DIR_IN, to_email="", mailbox="", artist=None):
    """Add a message, match it to a donor, and start sorting it in the background. Returns the message. A sent
    message (direction out) is only history: it is already dealt with and is not sorted."""
    sent = direction == DonorMessage.DIR_OUT
    volunteer = None if sent or donor else volunteer_by_address(source, from_email)
    if artist is None and not (sent or donor or volunteer):
        artist = artist_by_address(source, from_email)
    topic = DonorMessage.TOPIC_VOLUNTEER if volunteer else DonorMessage.TOPIC_ARTIST if artist else DonorMessage.TOPIC_DONOR
    message = DonorMessage.objects.create(
        topic=topic,
        volunteer=volunteer,
        artist=artist,
        mailbox=(mailbox or "")[:254],
        direction=direction,
        to_email=(to_email or "")[:254],
        status=DonorMessage.STATUS_HANDLED if sent else DonorMessage.STATUS_NEW,
        ai_status=DonorMessage.AI_OFF if sent else DonorMessage.AI_PENDING,
        source=source,
        external_id=(external_id or "")[:200],
        from_name=(from_name or "")[:150],
        from_email=(from_email or "")[:254],
        organisation=(organisation or "")[:150],
        phone=(phone or "")[:40],
        subject=(subject or "")[:200],
        body=str(body or "")[:20000],
        received_at=received_at or timezone.now(),
        donor=donor or (None if sent or volunteer or artist else match_donor(from_email, organisation)),
    )
    if not sent:
        start_sorting(message)
    return message


def start_sorting(message):
    transaction.on_commit(lambda: threading.Thread(target=sort, args=(message.pk,), daemon=True).start())


def sort(message_id):
    """Sort one message (also run again on request). Never loses the message if something goes wrong."""
    try:
        message = DonorMessage.objects.select_related("donor").get(pk=message_id)
        event = _ai_event()
        if event is None:
            message.ai_status = DonorMessage.AI_OFF
            message.save(update_fields=["ai_status"])
            return
        context = {
            "today": timezone.localdate().isoformat(),
            "donor": message.donor.name if message.donor else message.organisation,
            "history": history(message.donor),
            "lines": plan_suggestions.lines_for_ai(message),
            "earlier": earlier_mail(message),
            "subject": message.subject,
            "body": clean_body(message.body),
        }
        try:
            result = run_task(event, "sort_donor_message", context)
        except AIError as err:
            message.ai_status = DonorMessage.AI_OFF if err.code in ("disabled", "not_configured") else DonorMessage.AI_FAILED
            message.save(update_fields=["ai_status"])
            return
        data = result.data
        message.ai_status = DonorMessage.AI_DONE
        message.ai_category, message.ai_urgency, message.ai_summary = data["category"], data["urgency"], data["summary"]
        message.ai_extracted = {
            "answer": data.get("answer", "uklart"),
            "items": data["items"],
            "pickup": data["pickup"],
            "next_action": data["next_action"],
            "next_action_date": data["next_action_date"],
        }
        message.ai_model = result.model
        # The AI catches the new ones (and says which side, for someone who is on both). A known volunteer stays one
        # unless what they write is plainly a donor matter.
        artist_category = DonorMessage.TOPIC_ARTIST_CATEGORY
        if data["category"] == DonorMessage.TOPIC_VOLUNTEER_CATEGORY or (
            data["category"] not in DONOR_MATTERS + (artist_category,) and volunteer_by_address(message.source, message.from_email)
        ):
            message.save()
            from . import signup_mail  # not at the top: it needs the views, which need this module

            signup_mail.route(message, event)
            return
        if data["category"] == artist_category or message.artist_id or artist_by_address(message.source, message.from_email):
            message.save()
            to_artists(message, wants_to_play=data["category"] == artist_category)
            return
        # Not about a signup (any more): it belongs with the donors.
        message.topic, message.volunteer, message.signup_plan = DonorMessage.TOPIC_DONOR, None, {}
        if message.donor_id is None:
            message.donor = match_donor(message.from_email, message.organisation)
        message.save()
    except Exception:  # noqa: BLE001 -- sorting must never lose the message itself
        log.warning("Could not sort donor message %s", message_id, exc_info=True)
    finally:
        close_old_connections()


def draft_reply(message, instruction=""):
    """Write a reply draft (saved on the message). Raises AIError, which the caller shows. Takes a few seconds."""
    event = _ai_event()
    if event is None:
        raise AIError("disabled", "Det finnes ikke noe aktivt arrangement å hente AI-innstillingene fra.")
    first = (message.from_name or "").strip().split(" ")[0] if message.from_name else ""
    if message.topic == DonorMessage.TOPIC_VOLUNTEER:
        context = {
            "first_name": first,
            "summary": (message.signup_plan or {}).get("summary") or message.ai_summary,
            "subject": message.subject,
            "body": clean_body(message.body),
            "instruction": (instruction or "").strip()[:300],
        }
        result = run_task(event, "draft_volunteer_reply", context)
        message.draft_instruction = context["instruction"]
        message.draft_subject, message.draft_body = result.data["subject"], result.data["body"]
        message.save(update_fields=["draft_instruction", "draft_subject", "draft_body"])
        return message
    context = {
        "donor": message.donor.name if message.donor else message.organisation,
        "history": history(message.donor),
        "first_name": first,
        "category": message.ai_category,
        "summary": message.ai_summary,
        "subject": message.subject,
        "body": clean_body(message.body),
        "earlier": earlier_mail(message),
        "instruction": (instruction or "").strip()[:300],
    }
    result = run_task(event, "draft_donor_reply", context)
    message.draft_instruction = context["instruction"]
    message.draft_subject = result.data["subject"]
    message.draft_body = result.data["body"]
    message.save(update_fields=["draft_instruction", "draft_subject", "draft_body"])
    return message
