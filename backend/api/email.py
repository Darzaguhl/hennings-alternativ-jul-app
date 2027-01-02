import json
import logging
import urllib.error
import urllib.request

from django.conf import settings

from .rehearsal import is_invented

logger = logging.getLogger(__name__)


def send_invite_email(invite) -> bool:
    """Send an admin/staff invite email via Resend.

    Returns True if sent (or skipped because RESEND_API_KEY isn't set --
    local dev/tests don't need a real key, and the link is logged instead),
    False if Resend returned an error. Never raises: a failed email
    shouldn't block invite creation, since the invite row and its token are
    already valid and the link can be shared manually as a fallback.
    """

    from .models import Membership

    accept_url = f"{settings.ADMIN_DASHBOARD_URL}/accept-invite?token={invite.token}"

    if is_invented(invite.email):
        return True  # an øvelse: made-up addresses are never written to
    if not settings.RESEND_API_KEY:
        logger.info("RESEND_API_KEY not set; skipping invite email. Link: %s", accept_url)
        return True

    # The role names in the model are English; the email is Norwegian. «Koordinator» is what the
    # dashboard calls the check-in staff access.
    invited = {
        Membership.ROLE_OWNER: "som eier",
        Membership.ROLE_ADMIN: "som admin",
        Membership.ROLE_LEDER: "som leder",
        Membership.ROLE_CHECKIN_STAFF: "som koordinator",
    }[invite.role]
    payload = {
        "from": settings.RESEND_FROM_EMAIL,
        "to": [invite.email],
        "subject": f"Du er invitert {invited} — {invite.event.title}",
        "html": (
            f"<p>Hei!</p>"
            f"<p>{invite.invited_by.email} har invitert deg <strong>{invited}</strong> "
            f"for {invite.event.title}.</p>"
            f'<p><a href="{accept_url}">Sett opp kontoen din</a></p>'
            f"<p>Lenken er gyldig i 7 dager.</p>"
        ),
    }
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        "https://api.resend.com/emails",
        data=data,
        headers={
            "Authorization": f"Bearer {settings.RESEND_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return 200 <= response.status < 300
    except urllib.error.URLError as exc:
        logger.error("Failed to send invite email to %s: %s", invite.email, exc)
        return False


def send_newsletter_confirm_email(to, link) -> bool:
    """«Is this you?», before an address goes on the newsletter list (api/newsletter.py). True only when it was
    handed over to be sent; without a key (local runs) the link is logged instead. Never raises."""

    if is_invented(to):
        return True
    if not settings.RESEND_API_KEY:
        logger.info("RESEND_API_KEY not set; skipping newsletter confirmation. Link: %s", link)
        return True
    payload = {
        "from": settings.RESEND_FROM_EMAIL,
        "to": [to],
        "reply_to": "post@alternativjul.no",
        "subject": "Bekreft påmeldingen til Hennings nyhetsbrev",
        "html": (
            f"<p>Hei!</p><p>Denne adressen er meldt på Hennings nyhetsbrev.</p>"
            f'<p><a href="{link}">Bekreft påmeldingen</a></p>'
            f"<p>Lenken gjelder i tre dager. Var det ikke deg, kan du se bort fra e-posten. Da skjer ingenting.</p>"
        ),
    }
    request = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return 200 <= response.status < 300
    except urllib.error.URLError as exc:
        logger.error("Failed to send newsletter confirmation: %s", exc)
        return False


def send_hotel_email(to, name, subject, line) -> bool:
    """A hotel booking, to someone without an account (an act's contact). True only when it was really handed over
    to be sent, so «sendt» is never shown for a mail that went nowhere. Never raises."""

    import html

    if not to or is_invented(to):
        return False
    if not settings.RESEND_API_KEY:
        logger.info("RESEND_API_KEY not set; skipping hotel e-mail.")
        return False
    payload = {
        "from": settings.RESEND_FROM_EMAIL,
        "to": [to],
        "reply_to": "post@alternativjul.no",
        "subject": subject,
        "html": (
            f"<p>Hei{' ' + html.escape(name) if name else ''}!</p><p>{html.escape(line)}</p>"
            f"<p>Spørsmål? Svar på denne e-posten, eller skriv til post@alternativjul.no.</p>"
            f"<p>Vi gleder oss til å se dere!</p>"
        ),
    }
    request = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return 200 <= response.status < 300
    except urllib.error.URLError as exc:
        logger.error("Failed to send hotel e-mail: %s", exc)
        return False


def send_access_removed_email(user, event, role) -> bool:
    """Tell an eier or admin that their access was taken away, so it never happens unnoticed. Never raises."""

    import html

    if not user.email or is_invented(user.email):
        return True
    if not settings.RESEND_API_KEY:
        logger.info("RESEND_API_KEY not set; skipping access-removed e-mail.")
        return True
    what = {"owner": "eier", "admin": "admin"}[role]
    payload = {
        "from": settings.RESEND_FROM_EMAIL,
        "to": [user.email],
        "subject": f"Tilgangen din er endret — {event.title}",
        "html": (
            f"<p>Hei!</p><p>Du er ikke lenger {what} for {html.escape(event.title)}.</p>"
            f"<p>Er dette en feil, ta kontakt med en eier.</p>"
        ),
    }
    request = urllib.request.Request(
        "https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return 200 <= response.status < 300
    except urllib.error.URLError as exc:
        logger.error("Failed to send access-removed e-mail: %s", exc)
        return False


def send_password_setup_email(setup_token) -> bool:
    """Send a volunteer the link to set (or reset) their password so they
    can log in on the website or in the app -- sent automatically right after a
    passwordless registration, and on demand via the app's "first time /
    forgot password" request flow (see views.request_password_setup), so
    the wording here deliberately doesn't assume which one this is.

    Same fire-and-forget shape as send_invite_email: returns True if sent
    or skipped (no RESEND_API_KEY, e.g. local dev/tests), False on a
    Resend error. Never raises -- a failed email shouldn't block whatever
    triggered it, since the token row is already valid and the link could
    be resent or shared manually."""

    set_password_url = f"{settings.WEBSITE_URL}/set-password.html?token={setup_token.token}"

    if is_invented(setup_token.user.email):
        return True  # an øvelse
    if not settings.RESEND_API_KEY:
        logger.info("RESEND_API_KEY not set; skipping password setup email. Link: %s", set_password_url)
        return True

    payload = {
        "from": settings.RESEND_FROM_EMAIL,
        "to": [setup_token.user.email],
        "subject": "Sett passord for Hennings Alternativ Jul",
        "html": (
            f"<p>Hei!</p>"
            f"<p>Bruk lenken under for å sette et passord for kontoen din på Hennings Alternativ Jul "
            f"— så kan du logge inn på «Min side» på nettsiden eller i appen, og se oppgavene og vaktene dine.</p>"
            f'<p><a href="{set_password_url}">Sett passord</a></p>'
            f"<p>Har du ikke bedt om dette selv, kan du trygt ignorere denne e-posten.</p>"
        ),
    }
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        "https://api.resend.com/emails",
        data=data,
        headers={
            "Authorization": f"Bearer {settings.RESEND_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return 200 <= response.status < 300
    except urllib.error.URLError as exc:
        logger.error("Failed to send password setup email to %s: %s", setup_token.user.email, exc)
        return False


def send_placement_emails(messages) -> int:
    """Tell volunteers where they are placed (or what changed). `messages` are dicts with `to`,
    `first_name`, `lines`, `kinds` and (optionally) `link`, the person's «Min plan» address. Sent through Resend's batch endpoint, 100 to a call, since
    sending one by one would hit Resend's rate limit. Returns how many were handed to Resend (all of them
    when RESEND_API_KEY isn't set, as with the other e-mails: local dev and tests send nothing). Never
    raises."""

    import html

    # An øvelse has made-up addresses: they are never written to, and never counted as sent.
    messages = [m for m in messages if not is_invented(m.get("to"))]
    if not messages:
        return 0
    if not settings.RESEND_API_KEY:
        logger.info("RESEND_API_KEY not set; skipping %d placement e-mails.", len(messages))
        return len(messages)

    def link_html(m):
        # Only ever an address we built ourselves (the website plus a random token), but escaped all the same.
        if not m.get("link"):
            return ""
        return f'<p><a href="{html.escape(m["link"], quote=True)}">Se planen din og send oss en melding</a></p>'

    def app_html(m):
        # The arrangement's own https addresses, checked when they were saved, and escaped here all the same.
        links = m.get("app_links")
        if not links:
            return ""
        anchors = " · ".join(f'<a href="{html.escape(url, quote=True)}">{name}</a>' for name, url in links)
        also = " og får beskjed om endringer" if settings.PUSH_ENABLED else ""
        return f"<p>Last ned appen, så sjekker du deg selv inn i døra{also}: {anchors}</p>"

    def payload(m):
        only_changes = m["kinds"] <= {"changed", "removed"}
        name = html.escape(m["first_name"] or "")
        items = "".join(f"<li>{html.escape(line)}</li>" for line in m["lines"])
        if m["kinds"] == {"signup"}:  # an answer to a signup, not yet a placement
            return {
                "from": settings.RESEND_FROM_EMAIL,
                "to": [m["to"]],
                "subject": "Påmeldingen din – Alternativ Jul",
                "html": (
                    f"<p>Hei{' ' + name if name else ''}!</p>"
                    f"<ul>{items}</ul>"
                    f"{link_html(m)}"
                    f"<p>Spørsmål? Svar til post@alternativjul.no.</p>"
                ),
            }
        if m["kinds"] == {"reply"}:  # an answer to their tilbakemelding
            return {
                "from": settings.RESEND_FROM_EMAIL,
                "to": [m["to"]],
                "subject": "Svar på tilbakemeldingen din – Alternativ Jul",
                "html": (
                    f"<p>Hei{' ' + name if name else ''}!</p>"
                    f"<ul>{items}</ul>"
                    f"{link_html(m)}"
                    f"<p>Spørsmål? Svar til post@alternativjul.no.</p>"
                ),
            }
        if m["kinds"] == {"drive"}:
            return {
                "from": settings.RESEND_FROM_EMAIL,
                "to": [m["to"]],
                "subject": "Kjøreliste – Alternativ Jul",
                "html": (
                    f"<p>Hei{' ' + name if name else ''}!</p>"
                    f"<ul>{items}</ul>"
                    f"{link_html(m)}"
                    f"<p>Spørsmål? Svar til post@alternativjul.no.</p>"
                ),
            }
        return {
            "from": settings.RESEND_FROM_EMAIL,
            "to": [m["to"]],
            "subject": "Endring i planen din – Alternativ Jul" if only_changes else "Din plassering – Alternativ Jul",
            "html": (
                f"<p>Hei{' ' + name if name else ''}!</p>"
                f"<p>{'Dette har endret seg i planen din:' if only_changes else 'Slik ser planen din ut:'}</p>"
                f"<ul>{items}</ul>"
                f"{link_html(m)}"
                f"<p>Du hører hvem som leder oppgaven når du sjekker inn. "
                f"Passer det ikke? Gi tilbakemelding på siden over (eller i appen), eller svar til post@alternativjul.no. "
                f"Kan du ikke komme, må du melde deg av på «Min side» eller i appen.</p>"
                f"{app_html(m)}"
                f"<p>Vi gleder oss til å se deg!</p>"
            ),
        }

    sent = 0
    for start in range(0, len(messages), 100):
        batch = [payload(m) for m in messages[start : start + 100]]
        request = urllib.request.Request(
            "https://api.resend.com/emails/batch",
            data=json.dumps(batch).encode("utf-8"),
            headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                if 200 <= response.status < 300:
                    sent += len(batch)
        except urllib.error.URLError as exc:
            logger.error("Failed to send %d placement e-mails: %s", len(batch), exc)
    return sent
