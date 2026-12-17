from rest_framework.throttling import AnonRateThrottle, UserRateThrottle


class RegisterRateThrottle(AnonRateThrottle):
    """Public self-registration. Generous enough for a household signing up
    several people from one IP, tight enough to block scripted signups."""

    scope = "register"


class LoginRateThrottle(AnonRateThrottle):
    """Login attempts, keyed by IP -- slows down credential stuffing without
    locking out someone who just mistypes their password a few times."""

    scope = "login"


class PasswordSetupRequestRateThrottle(AnonRateThrottle):
    """The 'send me a password link' endpoint takes just an email and
    always responds the same way (see request_password_setup) -- without
    this, it's a free way to spam an arbitrary inbox or burn through the
    Resend quota."""

    scope = "password_setup_request"


class PasswordSetupConfirmRateThrottle(AnonRateThrottle):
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


class DoorScreenRateThrottle(AnonRateThrottle):
    """The screens at the entrance poll for the next code every half minute. Per IP, and several
    tablets can share one venue address, so this only stops scripted noise."""

    scope = "door_screen"


class MatScreenRateThrottle(AnonRateThrottle):
    """The MatServ tablets poll for orders every few seconds, several behind one venue address. A secret link is
    needed anyway, so this only stops scripted noise."""

    scope = "mat_screen"


class FeedbackRateThrottle(UserRateThrottle):
    """A volunteer sending feedback: a few a day is plenty, and each one may cost an AI call. Reading the
    queue is not limited."""

    scope = "feedback"

    def allow_request(self, request, view):
        return True if request.method != "POST" else super().allow_request(request, view)


class PlanLinkRateThrottle(AnonRateThrottle):
    """The «Min plan» page is opened from an e-mail without logging in. Per IP; the tokens themselves cannot be
    guessed, so this only stops scripted noise."""

    scope = "plan"
