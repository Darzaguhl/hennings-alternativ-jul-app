import datetime
import hashlib

from django.db.models import Max, Min
from django.utils import timezone
from rest_framework.throttling import AnonRateThrottle, SimpleRateThrottle, UserRateThrottle

# The busy days: from a few days before the first vakt (people sort out their passwords then) until the
# day after the last one (a night vakt ends the next morning).
EVENT_LEAD = datetime.timedelta(days=3)
EVENT_TAIL = datetime.timedelta(days=1)


def event_time() -> bool:
    """Whether the active event is on now, going by the dates of its vakter."""
    from .models import Shift

    dates = Shift.objects.filter(event__is_active=True).aggregate(first=Min("date"), last=Max("date"))
    if dates["first"] is None:
        return False
    return dates["first"] - EVENT_LEAD <= timezone.localdate() <= dates["last"] + EVENT_TAIL


def signup_time() -> bool:
    """Whether volunteers are signing up now, or the event is on."""
    from .models import Event

    event = Event.objects.filter(is_active=True).first()
    return bool(event and event.signups_open) or event_time()


class ClientAddressMixin:
    """Which address a request comes from. Hosted, it passes through Cloudflare and the host's own relays,
    so the forwarded-for chain that DRF uses by default can differ from one request to the next and each
    one would be counted afresh. Cloudflare gives the visitor's own address in CF-Connecting-IP. Without
    that header (local runs, tests) DRF's usual rule applies."""

    def get_ident(self, request):
        return request.META.get("HTTP_CF_CONNECTING_IP", "").strip() or super().get_ident(request)


class BusyTimeMixin:
    """A limit shared by everyone behind one network address, such as the wifi at the venue: low on
    ordinary days, and the "<scope>_busy" rate while `busy()` says a crowd is expected."""

    busy = staticmethod(event_time)

    def get_rate(self):
        scope = f"{self.scope}_busy" if self.busy() else self.scope
        return self.THROTTLE_RATES[scope]


class EmailRateThrottle(SimpleRateThrottle):
    """A limit that follows the e-mail address in the request, the same every day. A request without
    one is not counted here; the address limits and the view's validation still apply."""

    def who(self, request, email):
        return email

    def get_cache_key(self, request, view):
        email = request.data.get("email") if hasattr(request.data, "get") else None
        if not isinstance(email, str) or not email.strip():
            return None
        ident = self.who(request, email.strip().lower())
        return self.cache_format % {"scope": self.scope, "ident": hashlib.sha256(ident.encode()).hexdigest()}


class RegisterRateThrottle(ClientAddressMixin, BusyTimeMixin, AnonRateThrottle):
    """Public self-registration, per address. Busy while signup is open: a household, a school class or
    a workplace may sign up from one address."""

    scope = "register"
    busy = staticmethod(signup_time)


class LoginRateThrottle(ClientAddressMixin, BusyTimeMixin, AnonRateThrottle):
    """Login attempts per address. At the venue everyone shares one, so this is only the outer limit;
    LoginAccountRateThrottle is what slows down guessing."""

    scope = "login"


class LoginAccountRateThrottle(ClientAddressMixin, EmailRateThrottle):
    """Login attempts on one account from one address. The address is part of it so that someone else
    guessing cannot lock the real owner out."""

    scope = "login_account"

    def who(self, request, email):
        return f"{email}|{self.get_ident(request)}"


class AdminLoginRateThrottle(ClientAddressMixin, SimpleRateThrottle):
    """The server's own /admin/ login, per address: very few people ever use it, so the limit is low."""

    scope = "admin_login"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class PasswordSetupRequestRateThrottle(ClientAddressMixin, BusyTimeMixin, AnonRateThrottle):
    """The 'send me a password link' endpoint takes just an email and
    always responds the same way (see request_password_setup) -- without
    this, it's a free way to spam arbitrary inboxes or burn through the
    Resend quota."""

    scope = "password_setup_request"


class PasswordSetupEmailRateThrottle(EmailRateThrottle):
    """Password links to one e-mail address, from wherever they are asked for."""

    scope = "password_setup_email"


class PasswordSetupConfirmRateThrottle(ClientAddressMixin, BusyTimeMixin, AnonRateThrottle):
    """Redeeming a password-setup/reset token. The token itself is
    unguessable (128 bits), so this is about limiting scripted noise
    rather than brute-forcing it."""

    scope = "password_setup_confirm"


class InventoryIdentifyRateThrottle(UserRateThrottle):
    """Each call spends a real Anthropic API request. Unlike the throttles
    above, this endpoint is already behind IsAuthenticated, so it's keyed
    per-user (UserRateThrottle) rather than per-IP -- several volunteers on
    the same venue wifi shouldn't share one limit."""

    scope = "inventory_identify"


class DoorScreenRateThrottle(ClientAddressMixin, AnonRateThrottle):
    """The screens at the entrance poll for the next code every half minute. Per IP, and several
    tablets can share one venue address, so this only stops scripted noise."""

    scope = "door_screen"


class WallScreenRateThrottle(ClientAddressMixin, AnonRateThrottle):
    """The wall screens ask for the figures every 20 seconds, perhaps several behind one venue address."""

    scope = "wall_screen"


class MatScreenRateThrottle(ClientAddressMixin, AnonRateThrottle):
    """The MatServ tablets poll for orders every few seconds, several behind one venue address. A secret link is
    needed anyway, so this only stops scripted noise."""

    scope = "mat_screen"


class FeedbackRateThrottle(UserRateThrottle):
    """A volunteer sending feedback: a few a day is plenty, and each one may cost an AI call. Reading the
    queue is not limited."""

    scope = "feedback"

    def allow_request(self, request, view):
        return True if request.method != "POST" else super().allow_request(request, view)


class PlanLinkRateThrottle(ClientAddressMixin, BusyTimeMixin, AnonRateThrottle):
    """The «Min plan» page is opened from an e-mail without logging in. Per IP; the tokens themselves cannot be
    guessed, so this only stops scripted noise."""

    scope = "plan"


class DonorOfferRateThrottle(ClientAddressMixin, AnonRateThrottle):
    """The public form for offering a gift, per address: it ends up in the inbox of the people who run the
    arrangement and is read by the AI, so scripted noise is kept out."""

    scope = "donor_offer"


class DonorOfferEmailRateThrottle(EmailRateThrottle):
    """Offers from one e-mail address, from wherever they are sent."""

    scope = "donor_offer_email"


class DonorIngestRateThrottle(ClientAddressMixin, AnonRateThrottle):
    """The feed from the mailbox. It needs its token anyway; this only stops guessing and runaway loops."""

    scope = "donor_ingest"


class ArtistFormRateThrottle(ClientAddressMixin, AnonRateThrottle):
    """The public «Vil du opptre?» form, per address."""

    scope = "artist_form"


class ArtistFormEmailRateThrottle(EmailRateThrottle):
    """Applications from one e-mail address, from wherever they are sent."""

    scope = "artist_form_email"


class NewsletterRateThrottle(ClientAddressMixin, AnonRateThrottle):
    """The newsletter form on the front page, per address."""

    scope = "newsletter"


class NewsletterEmailRateThrottle(EmailRateThrottle):
    """Confirmation e-mails to one address, from wherever they are asked for."""

    scope = "newsletter_email"


class NewsletterConfirmRateThrottle(ClientAddressMixin, AnonRateThrottle):
    """The confirm button. The link is signed, so this only stops scripted noise."""

    scope = "newsletter_confirm"


class ArtistLookupRateThrottle(UserRateThrottle):
    """Each lookup costs web searches and a fair amount of AI reading."""

    scope = "artist_lookup"

