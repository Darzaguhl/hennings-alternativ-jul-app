import datetime
import uuid

from django.conf import settings
from django.contrib.auth.models import AbstractUser, Group, Permission
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone


class Skill(models.Model):
    """The oppgave catalogue -- role names like "Kokk" or "Vertskap". Which
    vakter a given oppgave actually applies to is no longer decided by a
    coarse phase tag here; it's simply whichever OppgaveSlot rows an admin
    has created for that (shift, skill) pair."""

    name = models.CharField(max_length=100, unique=True)
    # The colour of the name tag for this oppgave. Vertskap is white, and white
    # can be used for anything.
    TAG_COLOURS = [
        ("hvit", "Hvit"), ("gul", "Gul"), ("oransje", "Oransje"), ("rød", "Rød"), ("rosa", "Rosa"),
        ("lilla", "Lilla"), ("lyseblå", "Lyseblå"), ("blå", "Blå"), ("turkis", "Turkis"), ("grønn", "Grønn"), ("brun", "Brun"),
        ("grå", "Grå"), ("svart", "Svart"),
    ]
    color = models.CharField(max_length=20, blank=True, choices=TAG_COLOURS, help_text="Name tag colour.")
    PRIORITY_CRITICAL = "critical"
    PRIORITY_IMPORTANT = "important"
    PRIORITY_REDUCIBLE = "reducible"
    PRIORITY_CHOICES = (
        (PRIORITY_CRITICAL, "Kritisk"),
        (PRIORITY_IMPORTANT, "Viktig"),
        (PRIORITY_REDUCIBLE, "Kan reduseres"),
    )
    priority = models.CharField(
        max_length=10,
        choices=PRIORITY_CHOICES,
        default=PRIORITY_IMPORTANT,
        help_text="How much the vakt depends on this oppgave. Critical ones (Helse, Sikkerhet, the kitchen) are filled "
        "first, may take people who didn't ask for them, and are the last to give people away. A staffing profile "
        "can set a different priority for a busier or quieter vakt.",
    )
    rank = models.PositiveSmallIntegerField(
        default=100,
        help_text="The order within the same priority: 1 is filled first and is the last to give people away.",
    )
    summary = models.CharField(
        max_length=200,
        blank=True,
        help_text="One or two sentences about the oppgave, shown to anyone on the signup page.",
    )
    instructions = models.TextField(
        blank=True,
        max_length=2000,
        help_text="What the volunteers on this oppgave should know and do. Shown to them on «Min plan» once they are "
        "placed, and read by anyone with that link: never put phone numbers or other personal details here.",
    )
    is_flexible = models.BooleanField(
        default=False,
        help_text="\"Hva som helst\": the volunteer will help with anything. They wait in the pool at "
        "check-in and can be given any oppgave on that vakt. Can't be combined with specific oppgaver.",
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class User(AbstractUser):
    phone = models.CharField(max_length=20, blank=True, null=True)
    address = models.CharField(max_length=255, blank=True)
    birthdate = models.DateField(null=True, blank=True)
    avatar = models.ImageField(upload_to="avatars/", blank=True, null=True)
    skills = models.ManyToManyField(Skill, blank=True, related_name="users")
    experience_notes = models.TextField(
        blank=True,
        help_text="Freeform background: previous experience, education, certifications.",
    )
    about = models.TextField(blank=True, help_text="Freeform 'tell us about yourself' from signup.")
    deleted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Set when the person's details were erased (see api/erasure.py). The account is then only an "
        "anonymous «Slettet bruker» that attendance and placements still point to.",
    )
    admin_notes = models.TextField(
        blank=True,
        help_text="Private notes for admins only, e.g. behavior from previous years. "
        "Never exposed to the volunteer themselves -- see UserAdminNoteSerializer.",
    )
    groups = models.ManyToManyField(
        Group,
        related_name="api_user_groups",
        blank=True,
        help_text="The groups this user belongs to.",
        verbose_name="groups",
    )
    user_permissions = models.ManyToManyField(
        Permission,
        related_name="api_user_permissions",
        blank=True,
        help_text="Specific permissions for this user.",
        verbose_name="user permissions",
    )

    class Meta:
        constraints = [
            # Case-insensitive uniqueness: AbstractUser.email has no
            # uniqueness at all by default, and every lookup in this
            # codebase already treats email as case-insensitive
            # (email__iexact) -- a plain unique=True wouldn't actually
            # match that and would still let "Foo@x.com" and "foo@x.com"
            # collide. EmailBackend.authenticate's User.objects.get(...)
            # throws an uncaught MultipleObjectsReturned (500) if two
            # accounts ever share an email, so this was a live crash-on-
            # login risk, not just a data-hygiene one.
            #
            # Excludes blank email: AbstractUser.email is blank=True, and
            # plenty of accounts legitimately have none (Django-admin-only
            # staff, various test fixtures) -- those aren't "the same
            # account" just because both happen to have no email.
            models.UniqueConstraint(
                Lower("email"),
                name="unique_user_email_ci",
                condition=~models.Q(email=""),
            ),
        ]

    def __str__(self) -> str:
        return self.username


def default_incident_alert_to():
    return ["admin"]


class Event(models.Model):
    """One year's Alternativ Jul. Multiple Event rows can exist (next year's
    can be set up ahead of time while this year's is still live), but
    exactly one is ever "active" -- is_active -- which is what the public
    website/app show volunteers (see public_event) and what the app's
    single-event screen loads. Activating one deactivates all others (see
    EventViewSet.activate); a freshly created event starts inactive so
    setting one up ahead of time doesn't silently replace what's live.

    created_by is kept purely as a record of who originally set it up; it
    carries no ongoing permission weight (see is_owner) and losing that
    account must not take the event down with it, hence SET_NULL rather
    than CASCADE."""

    RATING_VISIBILITY_OWN = "own"
    RATING_VISIBILITY_TEAM = "team"
    RATING_VISIBILITY_CHOICES = (
        (RATING_VISIBILITY_OWN, "Own — a leader sees only the ratings they gave themselves"),
        (RATING_VISIBILITY_TEAM, "Team — a leader also sees other leaders' ratings of people on their vakter"),
    )

    title = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    date = models.DateTimeField(null=True, blank=True)
    code = models.UUIDField(unique=True, default=uuid.uuid4, editable=False)
    is_active = models.BooleanField(
        default=False,
        help_text="The one event the public website/app show. Only one event is active at a time.",
    )
    signup_opens_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Volunteer registration is closed before this time. Blank = no lower bound.",
    )
    signup_closes_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Volunteer registration is closed after this time. Blank = when the event is over.",
    )
    signups_manual = models.BooleanField(
        null=True, blank=True,
        help_text="Registration opened (yes) or closed (no) with the switch. Holds until the next of the two times "
        "above arrives. Blank = the times decide.",
    )
    signups_manual_at = models.DateTimeField(null=True, blank=True, help_text="When the switch was last used.")
    app_ios_url = models.URLField(
        blank=True, help_text="Where the app is downloaded for iPhone. The prompts to get the app are hidden while both are blank."
    )
    app_android_url = models.URLField(blank=True, help_text="Where the app is downloaded for Android.")
    show_achievements = models.BooleanField(
        default=True, help_text="Whether volunteers see achievements beside the vakter they have done («Julene dine»)."
    )
    feedback_auto_read = models.BooleanField(
        default=False,
        help_text="Tell a volunteer that their tilbakemelding has been read as soon as somebody opens it. Off: a button does it.",
    )
    volunteer_info = models.TextField(
        blank=True, max_length=4000, help_text="Practical information every volunteer should know, one point per line."
    )
    checkin_opens_before = models.PositiveSmallIntegerField(
        default=45, help_text="Minutes before a vakt starts that check-in opens (usually 30-45)."
    )
    checkin_closes_after = models.PositiveSmallIntegerField(
        null=True, blank=True,
        help_text="Minutes after a vakt starts that check-in closes. Blank = open until the vakt ends. Once it is "
        "closed, volunteers can't check themselves in, and those who didn't come are «ikke møtt».",
    )
    checkin_code_rotates = models.BooleanField(
        default=True,
        help_text="On: the code shown at the door changes every half minute, so a photo of it stops working. "
        "Off: one fixed code that can be printed and hung up; it works until someone makes a new one.",
    )
    checkin_code_version = models.PositiveIntegerField(
        default=1, help_text="Bumped to make a new code and end every old one at once."
    )
    is_rehearsal = models.BooleanField(
        default=False,
        help_text="An øvelse: a practice event with invented volunteers (api/rehearsal.py). It can never be the active "
        "event, nothing is e-mailed or pushed from it, and it can be thrown away and started again.",
    )
    AI_PROVIDER_CHOICES = (("off", "Av"), ("anthropic", "Claude (Anthropic)"), ("openai_compatible", "OpenAI-kompatibel"))
    ai_provider = models.CharField(
        max_length=20,
        choices=AI_PROVIDER_CHOICES,
        default="off",
        help_text="Which AI does the work for features that use one (see api/ai). The keys are in the server's "
        "environment, never in the database.",
    )
    ai_model = models.CharField(max_length=100, blank=True, help_text="Blank = the provider's default model.")
    ai_base_url = models.CharField(max_length=200, blank=True, help_text="For an OpenAI-compatible provider: https://…/v1")
    SIGNUP_MAIL_CHOICES = (("off", "Av"), ("assisted", "Forslag, ett klikk"), ("autonomous", "Selvstendig"))
    signup_mail_mode = models.CharField(
        max_length=10,
        choices=SIGNUP_MAIL_CHOICES,
        default="assisted",
        help_text="What the AI does with mail from volunteers about their signup (api/signup_mail.py). Assisted: it "
        "proposes, a person clicks. Autonomous: it also does avmeldinger and simple changes itself when the mail is "
        "clear, and tells the volunteer.",
    )
    station_checkin = models.BooleanField(
        default=False,
        help_text="Off: someone who has checked in at the door and been placed counts as at their station. "
        "On: they must check in at the station too («på plass»), on the honor system: they say so themselves, "
        "and a leader can mark them.",
    )
    rating_visibility = models.CharField(
        max_length=10,
        choices=RATING_VISIBILITY_CHOICES,
        default=RATING_VISIBILITY_OWN,
        help_text="Who besides admins can read post-event ratings. See Rating.",
    )
    # Signup rules (see views.OppgaveSlotViewSet.signup and X1SignupViewSet),
    # editable per event on the dashboard's Vakter page. The public signup
    # page mirrors them to grey options out; these are what is enforced.
    # Who gets a push when a hendelse is marked «haster» (keys from incidents.ALERT_GROUPS). Empty: nobody.
    incident_alert_to = models.JSONField(default=default_incident_alert_to, blank=True)

    # Off: every vakt needs the same number on each oppgave (the Middels row of StaffingStandard, with the oppgave's
    # own priority). On: each vakt is Lav, Middels or Høy, with numbers of its own.
    use_staffing_profiles = models.BooleanField(default=False)

    # Volunteers see how many have signed up for each vakt, so that the thin ones get filled.
    show_vakt_counts = models.BooleanField(default=True)
    # What the numbers count: everyone who has asked to join (or was placed), or only those a planner has said yes to.
    COUNT_REQUESTS, COUNT_APPROVED = "requests", "approved"
    vakt_counts_mode = models.CharField(
        max_length=8, choices=((COUNT_REQUESTS, "Påmeldte"), (COUNT_APPROVED, "Godkjente")), default=COUNT_REQUESTS
    )
    show_oppgave_counts = models.BooleanField(default=False)  # the same numbers for each oppgave
    # A signup is binding: leaving a vakt takes a request with a message, which the planners answer. Off, the
    # volunteer takes themselves off.
    cancel_needs_approval = models.BooleanField(default=True)
    max_oppgaver_per_vakt = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        default=3,
        help_text="Most oppgaver one volunteer may sign up for on one vakt. Blank = no limit. "
        "\"Hva som helst\" is chosen instead of oppgaver, never on top of them.",
    )
    max_consecutive_shifts = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        default=2,
        help_text="Most vakter in a row one volunteer may sign up for. Blank = no limit.",
    )
    warn_consecutive_shifts = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        default=3,
        help_text="The leader view marks someone on this many vakter in a row (amber), and on more (red). "
        "A warning only, it stops nothing. Blank = no warning.",
    )
    x1_min_shifts = models.PositiveSmallIntegerField(default=3, help_text="Vaktleder (X1): vakter needed in total.")
    x1_min_core_shifts = models.PositiveSmallIntegerField(
        default=2, help_text="Vaktleder (X1): how many of those must be in the core range (0 = no such demand)."
    )
    x1_core_first = models.PositiveSmallIntegerField(default=5, help_text="First vakt number of the core range.")
    x1_core_last = models.PositiveSmallIntegerField(default=10, help_text="Last vakt number of the core range.")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="events_created",
    )

    def __str__(self) -> str:
        return f"{self.title} ({self.code})"

    @property
    def signups_end_at(self):
        """When registration closes by itself: the chosen time, else the end of
        the event, which is the day of its last vakt or its own date, whichever
        is later. None while it has neither."""

        if self.signup_closes_at:
            return self.signup_closes_at
        # .all(), so a page that has already fetched the vakter asks nothing more.
        days = [shift.date for shift in self.shifts.all()]
        if self.date:
            days.append(timezone.localtime(self.date).date())
        if not days:
            return None
        return timezone.make_aware(datetime.datetime.combine(max(days), datetime.time.max))

    @property
    def signups_open(self) -> bool:
        """Whether new volunteers can register right now. Without an opening
        time there is no lower bound; without a closing time it closes when the
        event is over (signups_end_at). The switch (signups_manual) wins until
        one of the two is reached after it was used: opening early still closes
        at the end, and closing by hand before the opening date doesn't stop it
        opening."""

        now = timezone.now()
        closes = self.signups_end_at
        if self.signups_manual is not None and self.signups_manual_at:
            reached = any(
                at and self.signups_manual_at < at <= now for at in (self.signup_opens_at, closes)
            )
            if not reached:
                return self.signups_manual
        if self.signup_opens_at and now < self.signup_opens_at:
            return False
        if closes and now > closes:
            return False
        return True

    @property
    def year_label(self) -> str:
        """A stable per-event label for grouping oppgave history/volunteer
        participation by year -- falls back to the event's title when it
        has no date set. Shared by oppgave_history and MeSerializer's
        participation_years, so both group the same way."""

        if self.date:
            return str(self.date.year)
        return self.title

    def is_owner(self, user) -> bool:
        """Ownership is purely a Membership role -- no permanent fallback
        tied to whoever historically created the row. perform_create still
        grants the creator an owner Membership up front (see EventViewSet),
        but from then on it's a normal, revocable/transferable role like
        any other, and remove_membership refuses to remove the last one."""

        if not user.is_authenticated:
            return False
        return self.memberships.filter(user=user, role=Membership.ROLE_OWNER).exists()

    def is_admin(self, user) -> bool:
        if not user.is_authenticated:
            return False
        if self.is_owner(user):
            return True
        return self.memberships.filter(user=user, role=Membership.ROLE_ADMIN).exists()

    def can_run(self, user) -> bool:
        """Runs all the systems of the event: eier, admin and koordinator. Setting it up, and giving roles, still
        takes is_admin."""
        if not user.is_authenticated:
            return False
        return self.memberships.filter(user=user, role__in=Membership.RUNNING_ROLES).exists()

    def is_checkin_staff(self, user) -> bool:
        """At the door and on the night: those who run the event, and ledere. A leder sees every oppgave there
        and changes only the ones they lead."""
        if not user.is_authenticated:
            return False
        return self.memberships.filter(user=user, role__in=Membership.LEADING_ROLES).exists()


class MembershipQuerySet(models.QuerySet):
    def current(self):
        """The roles that still give access to people and data across the system. A role goes with its
        arrangement: it counts while that one is active, being prepared, or finished less than 90 days ago.
        An eier's does not run out, so someone can always set up the next one."""
        cutoff = timezone.localdate() - datetime.timedelta(days=Membership.LASTS_DAYS)
        vakter = Shift.objects.filter(event=models.OuterRef("event"))
        return self.filter(
            models.Q(event__is_active=True)
            | models.Q(models.Exists(vakter.filter(date__gte=cutoff)))
            | (models.Q(created_at__date__gte=cutoff) & ~models.Q(models.Exists(vakter)))
            | models.Q(role=Membership.ROLE_OWNER, event__is_rehearsal=False)
        )


class Membership(models.Model):
    """Event-wide admin roles. The owner can manage everything, including
    granting/revoking admin access -- admins can manage everything
    else (vakter, check-in staff, pool/assignment) but can't create or
    remove other admins/owners, so no single compromised or careless
    admin account can lock out the rest. Oppgave-level leadership is
    scoped per oppgave on a vakt instead (see OppgaveSlot.leaders), since a
    leader's authority doesn't extend to the whole event.
    """

    ROLE_OWNER = "owner"
    ROLE_ADMIN = "admin"
    ROLE_CHECKIN_STAFF = "checkin_staff"
    # Runs the event like an admin, but changes nothing in its setup; can be oppgaveleder.
    ROLE_LEDER = "leder"
    ROLE_CHOICES = (
        (ROLE_OWNER, "Owner"),
        (ROLE_ADMIN, "Admin"),
        (ROLE_LEDER, "Leder"),
        (ROLE_CHECKIN_STAFF, "Check-in staff"),
    )

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="event_memberships")
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = MembershipQuerySet.as_manager()

    MAX_OWNERS = 2
    LASTS_DAYS = 90
    RUNNING_ROLES = (ROLE_OWNER, ROLE_ADMIN, ROLE_CHECKIN_STAFF)  # run all the systems
    LEADING_ROLES = (*RUNNING_ROLES, ROLE_LEDER)  # may be oppgaveleder, and work the door

    class Meta:
        unique_together = ("event", "user", "role")

    def __str__(self) -> str:
        return f"{self.user} — {self.role} @ {self.event}"


def generate_invite_token() -> str:
    return uuid.uuid4().hex


def default_invite_expiry():
    return timezone.now() + timezone.timedelta(days=7)


class Invite(models.Model):
    """An admin/staff invite: owner or admin invites someone by email to a
    role on an event. Distinct from Membership -- an Invite is a pending
    offer with its own token/expiry; accepting one (via /api/invites/accept/)
    creates (or reuses) the User and the actual Membership row.

    Unlike volunteer self-registration, invited roles need a real password
    so the person can log in to the admin dashboard -- accept_invite sets
    one, whether the account is new or already existed as a passwordless
    volunteer signup.
    """

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="invites")
    email = models.EmailField()
    role = models.CharField(max_length=20, choices=Membership.ROLE_CHOICES)
    token = models.CharField(max_length=64, unique=True, default=generate_invite_token, editable=False)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="invites_sent"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(default=default_invite_expiry)
    accepted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Invite({self.email} → {self.role} @ {self.event})"

    @property
    def is_expired(self) -> bool:
        return timezone.now() > self.expires_at

    @property
    def is_usable(self) -> bool:
        return self.accepted_at is None and not self.is_expired


def generate_password_setup_token() -> str:
    return uuid.uuid4().hex


def default_password_setup_expiry():
    return timezone.now() + timezone.timedelta(days=90)


class PasswordSetupToken(models.Model):
    """Lets a volunteer set or reset their password by email -- covers both
    a volunteer who registered without one (the normal path, see
    RegisterSerializer: the public website deliberately doesn't collect
    one) and someone who had one and forgot it. Created automatically
    right after a passwordless registration, and on demand via
    views.request_password_setup (the app's "first time / forgot
    password" flow); single-use like Invite, and long-lived since
    volunteers often sign up months before the event and may not act on
    the email right away."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="password_setup_tokens"
    )
    token = models.CharField(max_length=64, unique=True, default=generate_password_setup_token, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(default=default_password_setup_expiry)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"PasswordSetupToken({self.user.email})"

    @property
    def is_expired(self) -> bool:
        return timezone.now() > self.expires_at

    @property
    def is_usable(self) -> bool:
        return self.used_at is None and not self.is_expired


def generate_qr_payload() -> str:
    """Only kept because migration 0007 names it. Personal QR codes are gone: volunteers scan the
    event's rotating code instead (see checkin_code.py)."""

    return uuid.uuid4().hex


class Shift(models.Model):
    """A vakt: a numbered time slot within an Event (e.g. "Vakt 5", 24 Dec
    13:00-23:00). Distinct from Skill ("oppgave") -- a single vakt has many
    volunteers doing many different oppgaver at once; a vakt is when, an
    oppgave is what. See OppgaveSlot for how the two combine."""

    CRITICALITY_NORMAL = "normal"
    CRITICALITY_CRITICAL = "critical"
    CRITICALITY_CHOICES = (
        (CRITICALITY_NORMAL, "Normal"),
        (CRITICALITY_CRITICAL, "Critical — requires relevant experience"),
    )

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="shifts")
    title = models.CharField(max_length=100)
    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    capacity = models.PositiveIntegerField(null=True, blank=True, help_text="Maximum volunteers. Blank = no limit.")
    criticality = models.CharField(
        max_length=10,
        choices=CRITICALITY_CHOICES,
        default=CRITICALITY_NORMAL,
    )
    PROFILE_LOW = "low"
    PROFILE_MEDIUM = "medium"
    PROFILE_HIGH = "high"
    PROFILE_CHOICES = (
        (PROFILE_LOW, "Lav"),
        (PROFILE_MEDIUM, "Middels"),
        (PROFILE_HIGH, "Høy"),
    )
    profile = models.CharField(
        max_length=10,
        choices=PROFILE_CHOICES,
        default=PROFILE_MEDIUM,
        help_text="How busy the vakt is. Sets the minimum and the wanted number per oppgave (see StaffingStandard).",
    )
    # The food break on this vakt, told to the volunteers. Both times or neither.
    # Check-in times for this vakt alone, e.g. a busy one like vakt 5. Blank = the event's.
    checkin_opens_before = models.PositiveSmallIntegerField(null=True, blank=True)
    checkin_closes_after = models.PositiveSmallIntegerField(null=True, blank=True)
    meal_start = models.TimeField(null=True, blank=True)
    meal_end = models.TimeField(null=True, blank=True)
    meal_note = models.CharField(max_length=60, blank=True, help_text="What is served, e.g. «Pizza».")
    vakt_number = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="The vakt's number, if it's one of the main numbered vakter (e.g. 5 for "
        "'Vakt 5') -- used for the X1 vaktleder eligibility rule (>=2 of vakt 5-10). "
        "Blank for non-numbered vakter (lettered prep/teardown ones, etc.).",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="shifts_created",
    )
    participants = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="ShiftSignup",
        related_name="shifts_signed_up",
        blank=True,
    )

    class Meta:
        ordering = ["date", "start_time"]

    def __str__(self) -> str:
        return f"{self.event.title} — {self.title} ({self.date})"

    @property
    def is_critical(self) -> bool:
        return self.criticality == self.CRITICALITY_CRITICAL

    # The counts below cost a database query each. List views annotate them in one go
    # (n_signups, n_assignments), and these use that when it is there.
    @property
    def signup_count(self) -> int:
        n = getattr(self, "n_signups", None)
        return self.signups.count() if n is None else n

    @property
    def assigned_count(self) -> int:
        n = getattr(self, "n_assignments", None)
        return self.assignments.count() if n is None else n

    @property
    def is_full(self) -> bool:
        return self.capacity is not None and self.signup_count >= self.capacity

    def is_led_by(self, user) -> bool:
        """Whether the user leads any oppgave on this vakt."""
        return user.is_authenticated and self.oppgave_slots.filter(leaders=user).exists()


class OppgaveSlot(models.Model):
    """A specific oppgave (Skill) needed during a specific vakt (Shift),
    with its own capacity -- the actual unit a volunteer signs up for and
    an admin assigns them to.

    Replaces the old two-independent-things model: a global Skill interest
    tag on the user with no shift reference, and a Shift signup with no
    skill reference. Also replaces the old Shift.phase / Skill.allowed_in_*
    compatibility mechanism -- compatibility is now just "does a slot exist
    for this (shift, skill) pair", curated by an admin (see
    OppgaveSlotViewSet) rather than a coarse phase match."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="oppgave_slots")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="oppgave_slots")
    skill = models.ForeignKey(Skill, on_delete=models.CASCADE, related_name="oppgave_slots")
    capacity = models.PositiveIntegerField(
        null=True, blank=True, help_text="Maximum volunteers for this oppgave on this vakt. Blank = no limit."
    )
    min_count = models.PositiveIntegerField(
        null=True, blank=True, help_text="How many are needed. Only shown when planning; it stops nothing."
    )
    leaders = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name="slots_led",
        blank=True,
        help_text="Oppgave leaders: can assign people to this oppgave on this vakt and follow up that team.",
    )

    class Meta:
        unique_together = ("shift", "skill")
        ordering = ["shift__date", "shift__start_time", "skill__name"]

    def save(self, *args, **kwargs):
        self.event = self.shift.event
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.skill} — {self.shift}"

    def is_led_by(self, user) -> bool:
        return user.is_authenticated and self.leaders.filter(pk=user.pk).exists()

    # As on Shift: a list view annotates n_signups and n_assignments instead of one query each.
    @property
    def signup_count(self) -> int:
        n = getattr(self, "n_signups", None)
        return self.signups.count() if n is None else n

    @property
    def assigned_count(self) -> int:
        n = getattr(self, "n_assignments", None)
        return self.assignments.count() if n is None else n

    @property
    def is_full(self) -> bool:
        # Mirrors Shift.is_full's existing semantics -- checks interest
        # (signups), not confirmed placements -- so it closes further
        # signups once enough interest exists. The separate over-capacity
        # check in EventViewSet.assign is what actually stops over-placing
        # people once assignment happens.
        return self.capacity is not None and self.signup_count >= self.capacity


class StaffingStandard(models.Model):
    """What an oppgave needs on a vakt of a given profile (Lav, Middels, Høy):
    the minimum it can still function on, and the number wanted. Per event, and
    only a starting point -- an OppgaveSlot's own min_count wins over the
    minimum here. A blank priority means the oppgave's own."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="staffing_standards")
    profile = models.CharField(max_length=10, choices=Shift.PROFILE_CHOICES)
    skill = models.ForeignKey(Skill, on_delete=models.CASCADE, related_name="staffing_standards")
    minimum = models.PositiveIntegerField(default=0, help_text="The fewest people the oppgave can function on.")
    target = models.PositiveIntegerField(default=0, help_text="The number wanted.")
    priority = models.CharField(
        max_length=10,
        choices=Skill.PRIORITY_CHOICES,
        null=True,
        blank=True,
        help_text="Overrides the oppgave's own priority on vakter with this profile. Blank = the oppgave's own.",
    )

    class Meta:
        unique_together = ("event", "profile", "skill")

    def __str__(self) -> str:
        return f"{self.skill} · {self.profile} · {self.minimum}/{self.target}"


class PushDevice(models.Model):
    """A phone that can be sent a push notification: the Expo push token the app
    registers after login. One person can have several, and a token belongs to
    one person at a time (the last to register it)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_devices")
    token = models.CharField(max_length=200, unique=True)
    platform = models.CharField(max_length=20, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.user} ({self.platform or 'phone'})"


class DoorScreen(models.Model):
    """A screen on the wall: at the entrance it shows the check-in code, in the crew room how the vakt
    stands (`kind`). It is never signed in as a person: it holds a secret link that can only fetch what
    its kind shows, it expires, and staff can cut it off. Only a hash of the token is kept."""

    KIND_DOOR, KIND_WALL = "door", "wall"
    KIND_CHOICES = ((KIND_DOOR, "Innsjekk-kode"), (KIND_WALL, "Veggskjerm"))

    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=KIND_DOOR)

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="door_screens")
    token_hash = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=60, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"Skjerm {self.label or self.pk} ({self.event})"

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None and self.expires_at > timezone.now()


class PublishedPlacement(models.Model):
    """What a volunteer has been told about one vakt: the oppgave they were placed on when planning was
    last published. Planning is a draft until then, so this, not the live Assignment, is what the
    volunteer sees before arriving, and what a later publish is compared against so that only the
    differences are sent."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="published_placements")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="published_placements")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="published_placements")
    oppgave_slot = models.ForeignKey(
        OppgaveSlot, on_delete=models.SET_NULL, null=True, blank=True, related_name="published_placements"
    )
    published_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ("user", "shift")


class PlacementPublication(models.Model):
    """One press of «Publiser»: who pressed it and what it sent."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="placement_publications")
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    published_at = models.DateTimeField(auto_now_add=True)
    new_count = models.PositiveIntegerField(default=0)
    changed_count = models.PositiveIntegerField(default=0)
    removed_count = models.PositiveIntegerField(default=0)
    recipients = models.PositiveIntegerField(default=0, help_text="People with something to be told.")
    emailed = models.PositiveIntegerField(default=0, help_text="How many e-mails went out (filled in once they have).")

    class Meta:
        ordering = ["-published_at"]


class PlanLink(models.Model):
    """The secret link in a «your placement» e-mail, to the «Min plan» page on the website. It holds a long
    random token and can only show that person's own published placements and send feedback about them:
    it is not a login. Only a hash of the token is kept. Several can be valid at once (each e-mail gets its
    own), and all stop working when the event is over."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="plan_links")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="plan_links")
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ["-created_at"]


class WorkPackage(models.Model):
    """An arbeidspakke: a practical job that is part of the vakter, such as setting up the cloakroom or rigging
    the food service, done by the volunteers on an oppgave and led by that oppgave's leader. It can span
    several vakter (the preparation days are vakter too): it is one package with one set of tasks, however many
    vakter it takes. It points at the oppgave itself (Skill), not at one vakt's slot, since each vakt has its
    own. It is made of ordered WorkTasks, and whether it is open, under way or done is worked out from them
    (api/work.py), not stored."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="work_packages")
    shifts = models.ManyToManyField(Shift, related_name="work_packages", help_text="The vakter it runs over; at least one.")
    skill = models.ForeignKey(
        Skill,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_packages",
        help_text="The oppgave whose people do it. Empty = whoever is on the vakt.",
    )
    area = models.CharField(max_length=60, blank=True, help_text="What it is about, e.g. «Garderoben». Groups the list.")
    title = models.CharField(max_length=150)
    description = models.TextField(blank=True, max_length=1000)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Who answers for it. Empty = the leaders of its oppgave.",
    )
    due_time = models.TimeField(
        null=True, blank=True, help_text="Done by this time on the last vakt's day. Empty = by the end of the last vakt."
    )
    position = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["area", "position", "id"]


class WorkTask(models.Model):
    """One step of a WorkPackage («Sette ut bord»), with instructions for whoever does it."""

    package = models.ForeignKey(WorkPackage, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField(max_length=200)
    instructions = models.TextField(blank=True, max_length=1000)
    position = models.PositiveSmallIntegerField(default=0)
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = ["position", "id"]


class AIRun(models.Model):
    """One call to an AI: which task, which provider and model, how long, how many tokens, whether it
    worked. Not what was sent or answered: that stays out of the log."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="ai_runs")
    task = models.CharField(max_length=40)
    provider = models.CharField(max_length=20)
    model = models.CharField(max_length=100, blank=True)
    ok = models.BooleanField()
    error_code = models.CharField(max_length=30, blank=True)
    duration_ms = models.PositiveIntegerField(default=0)
    input_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class PlacementFeedback(models.Model):
    """A volunteer's comment on where they have been placed («Tilbakemelding» in the app). The planners read
    it in Planlegging. If the event has an AI set up, it sorts the comment (category, urgency, summary, a
    suggestion) to help them; it never acts on it. Deleted when the person is erased."""

    STATUS_NEW, STATUS_HANDLED, STATUS_DISMISSED = "new", "handled", "dismissed"
    STATUS_CHOICES = ((STATUS_NEW, "Ny"), (STATUS_HANDLED, "Ferdig"), (STATUS_DISMISSED, "Avvist"))
    AI_PENDING, AI_DONE, AI_FAILED, AI_OFF = "pending", "done", "failed", "off"
    AI_CHOICES = ((AI_PENDING, "Venter"), (AI_DONE, "Sortert"), (AI_FAILED, "Feilet"), (AI_OFF, "Ikke sortert"))

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="placement_feedback")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="placement_feedback")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="placement_feedback")
    oppgave_slot = models.ForeignKey(OppgaveSlot, on_delete=models.SET_NULL, null=True, blank=True, related_name="placement_feedback")
    message = models.TextField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_NEW)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    handled_at = models.DateTimeField(null=True, blank=True)
    handled_note = models.CharField(max_length=300, blank=True)
    # The answer sent back to the volunteer, once. `handled_note` is for the planners only.
    reply = models.TextField(max_length=500, blank=True)
    replied_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    replied_at = models.DateTimeField(null=True, blank=True)
    # When the volunteer was told that it has been read, once. An answer says the same, so none is sent after one.
    read_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    read_at = models.DateTimeField(null=True, blank=True)
    ai_status = models.CharField(max_length=10, choices=AI_CHOICES, default=AI_PENDING)
    ai_category = models.CharField(max_length=20, blank=True)
    ai_urgency = models.CharField(max_length=10, blank=True)
    ai_summary = models.CharField(max_length=300, blank=True)
    ai_suggestion = models.CharField(max_length=300, blank=True)
    ai_wished_oppgave = models.CharField(max_length=100, blank=True)
    ai_model = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-created_at"]


class HelpRequest(models.Model):
    """«Hent hjelp»: an oppgave leader says their oppgave needs more people now.
    Other leaders or an admin answer by sending someone across (a HelpMove). It
    stays open until enough have been sent or someone closes it."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="help_requests")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="help_requests")
    oppgave_slot = models.ForeignKey(OppgaveSlot, on_delete=models.CASCADE, related_name="help_requests")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="help_requests"
    )
    needed = models.PositiveSmallIntegerField(help_text="How many more people are needed.")
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            # One open request per oppgave: asking again changes it.
            models.UniqueConstraint(
                fields=["oppgave_slot"], condition=models.Q(closed_at__isnull=True), name="one_open_help_per_slot"
            )
        ]

    def __str__(self) -> str:
        return f"Hjelp til {self.oppgave_slot} ({self.needed})"

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class HelpMove(models.Model):
    """One person sent across to answer a HelpRequest."""

    request = models.ForeignKey(HelpRequest, on_delete=models.CASCADE, related_name="moves")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="help_moves")
    # Where they came from; blank when they were waiting with no oppgave.
    from_slot = models.ForeignKey(OppgaveSlot, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    sent_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class FloorRequest(models.Model):
    """«Trenger en pause», «Bytte oppgave» and «Bytte plass i oppgaven»: what a volunteer asks their oppgave leader
    while the vakt is running, and the answer (see api/floor.py). It is open (ended_at empty) until it is over: the
    pause ended, the request taken back, or the answer read. A move to another oppgave is over at once."""

    KIND_PAUSE = "pause"
    KIND_SWAP = "swap"
    KIND_ROTATE = "rotate"
    KIND_CHOICES = ((KIND_PAUSE, "Pause"), (KIND_SWAP, "Bytte oppgave"), (KIND_ROTATE, "Bytte plass i oppgaven"))
    STATUS_MATE = "mate"
    STATUS_WAITING = "waiting"
    STATUS_LATER = "later"
    STATUS_APPROVED = "approved"
    STATUS_DENIED = "denied"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = (
        (STATUS_MATE, "Venter på den andre"),
        (STATUS_WAITING, "Venter"),
        (STATUS_LATER, "Vent litt"),
        (STATUS_APPROVED, "Godkjent"),
        (STATUS_DENIED, "Avslått"),
        (STATUS_CANCELLED, "Trukket"),
    )

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="floor_requests")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="floor_requests")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="floor_requests")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_WAITING)
    # The oppgave they would rather have; only for a swap.
    to_slot = models.ForeignKey(OppgaveSlot, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    # Their reason for a swap; the spot in the oppgave they would rather stand on for a rotation.
    note = models.CharField(max_length=120, blank=True)
    # Who stands on that spot now, and so has to agree before the leader can. Empty when it is free.
    mate = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True, related_name="floor_mate_of"
    )
    mate_ok = models.BooleanField(null=True, blank=True)
    mate_read_at = models.DateTimeField(null=True, blank=True)
    # A leader put them on pause without being asked.
    by_leader = models.BooleanField(default=False)
    answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["shift", "user"], condition=models.Q(ended_at__isnull=True), name="one_open_floor_request"
            )
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} · {self.shift} ({self.status})"


class Incident(models.Model):
    """«Hendelse»: something a leader reports while a vakt is running -- someone hurt, a quarrel, something
    missing. The others who can see the vakt on Live read it, and it stays as the record afterwards."""

    KIND_HEALTH, KIND_SECURITY, KIND_MISSING, KIND_OTHER = "health", "security", "missing", "other"
    KIND_CHOICES = (
        (KIND_HEALTH, "Helse og skade"), (KIND_SECURITY, "Sikkerhet"), (KIND_MISSING, "Mangler noe"), (KIND_OTHER, "Annet")
    )

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="incidents")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="incidents")
    # Blank when it is about the vakt as a whole.
    oppgave_slot = models.ForeignKey(OppgaveSlot, on_delete=models.SET_NULL, null=True, blank=True, related_name="incidents")
    reported_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="incidents")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=KIND_OTHER)
    text = models.TextField(max_length=1000)
    urgent = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    handled_at = models.DateTimeField(null=True, blank=True)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    resolution = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()}: {self.text[:40]}"


class ShiftSignup(models.Model):
    """A user's expressed interest in doing a given oppgave on its day.

    A user may shortlist several oppgaver for the same day (including more
    than one for the same vakt, e.g. willing to do either Kjøkken or
    Vertskap on Vakt 5) — this is a candidate list, not a commitment.
    Exactly one gets turned into an Assignment, at check-in time. shift/
    event/date are denormalized from oppgave_slot purely to make querying
    "this user's candidates for today" cheap.

    has_relevant_experience / experience_notes are only meaningful when the
    shift is critical (see Shift.is_critical) — the signup flow should ask
    for them in that case.
    """

    oppgave_slot = models.ForeignKey(OppgaveSlot, on_delete=models.CASCADE, related_name="signups")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="signups")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="shift_signups")
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="shift_signups")
    date = models.DateField()
    has_relevant_experience = models.BooleanField(null=True, blank=True)
    experience_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("oppgave_slot", "user")

    def save(self, *args, **kwargs):
        self.shift = self.oppgave_slot.shift
        self.event = self.shift.event
        self.date = self.shift.date
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.user} → {self.oppgave_slot}"


class ShiftConflict(models.Model):
    """An admin-declared pair of vakter that can't both be signed up for.

    Not a computable rule -- an earlier version of this validation
    rejected any two vakter whose times overlapped, which turned out
    wrong: the real event schedule has several overlapping pairs (e.g.
    a day vakt ending as the night vakt starts) that are fine to combine,
    and no overlap-duration threshold separates those from the pairs
    that genuinely aren't fine (e.g. an all-night vakt immediately
    followed by a full day vakt, with zero rest between). That's a
    judgment call about workload, not geometry, so it's data the
    organizers curate per event rather than logic computed from
    start/end times -- see ShiftViewSet.signup."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="shift_conflicts")
    shift_a = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="conflicts_as_a")
    shift_b = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="conflicts_as_b")

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.shift_a} ↔ {self.shift_b}"


class X1Signup(models.Model):
    """A volunteer's opt-in to serve as vaktleder (X1) for an event -- not
    a real time-bound vakt (no single date/time of its own; see
    OppgaveSlot for those), but a leadership role layered on top of a
    volunteer's other signups for the same event.

    Eligibility ("Kombinasjon med påmelding på minst tre andre vakter, og
    derav minst to av vaktene fra 5-10") is validated once, at creation
    time, in X1SignupViewSet.perform_create -- not re-checked afterward if
    the volunteer later withdraws an underlying vakt signup."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="x1_signups")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="x1_signups")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("event", "user")

    def __str__(self) -> str:
        return f"{self.user} — X1 @ {self.event}"


class InventoryCategory(models.Model):
    """The gift/donation catalogue -- category names like "Vinterjakker" or
    "Leker". Same shape and role as Skill (the oppgave catalogue): a
    small, admin-curated list, not scoped to a single event, so it doesn't
    need re-creating year to year."""

    name = models.CharField(max_length=100, unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Inventory categories"

    def __str__(self) -> str:
        return self.name


class InventoryItem(models.Model):
    """One logged gift/donation movement -- either DIRECTION_IN (a team
    inventorying what's arrived) or DIRECTION_OUT (something given away
    during the night, e.g. via a rally/game). Net stock per category is
    in-total minus out-total, computed on read (see
    InventoryItemViewSet.summary) rather than tracked as a running counter,
    so a corrected/deleted entry can never leave the total out of sync.

    quantity is always human-confirmed -- even when an AI suggestion seeds
    the form (see api.ai.tasks.IdentifyInventoryPhoto), counting an irregular pile of
    donated goods from one photo is not reliable, so nothing here is ever
    saved from that suggestion without a person having seen and could-edit
    the number first.

    photo is the volunteer's actual photo of the item(s), kept (not just
    used transiently for identification) so an admin reviewing the log can
    see what was actually logged -- see Gotchas in CLAUDE.md for why this
    needs real object storage configured, not Render's own disk."""

    DIRECTION_IN = "in"
    DIRECTION_OUT = "out"
    DIRECTION_CHOICES = (
        (DIRECTION_IN, "Inn (mottatt)"),
        (DIRECTION_OUT, "Ut (gitt bort)"),
    )

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="inventory_items")
    # PROTECT, not CASCADE (unlike Skill -> OppgaveSlot): this is a ledger
    # of real donations received/given away, so deleting a category should
    # never silently take a whole history of logged items with it.
    category = models.ForeignKey(InventoryCategory, on_delete=models.PROTECT, related_name="items")
    description = models.CharField(max_length=255, blank=True)
    quantity = models.PositiveIntegerField(default=1)
    direction = models.CharField(max_length=3, choices=DIRECTION_CHOICES, default=DIRECTION_IN)
    photo = models.ImageField(upload_to="inventory/%Y/%m/", blank=True, null=True)
    # SET_NULL, not CASCADE: losing a volunteer's account shouldn't delete
    # the inventory records they logged -- same reasoning as other
    # "who did this" fields elsewhere (e.g. Shift.created_by).
    logged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="inventory_items_logged"
    )
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        sign = "+" if self.direction == self.DIRECTION_IN else "-"
        return f"{sign}{self.quantity} {self.category} @ {self.event}"


class EventCheckIn(models.Model):
    """Marks that a user turned up for one vakt. Attendance is per vakt.

    Deliberately decoupled from any specific oppgave: arriving puts a
    volunteer "in the pool" for that vakt. It is only paired with an Assignment
    once one has been resolved (automatically or by an admin). shift is empty
    only for someone who turned up on a day with no vakt to put them on.
    """

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="arrivals")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="event_arrivals")
    shift = models.ForeignKey("Shift", on_delete=models.CASCADE, null=True, blank=True, related_name="arrivals")
    date = models.DateField()
    checked_in_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-checked_in_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "shift"], condition=models.Q(shift__isnull=False), name="one_checkin_per_vakt"
            ),
            models.UniqueConstraint(
                fields=["event", "user", "date"],
                condition=models.Q(shift__isnull=True),
                name="one_checkin_per_day_without_vakt",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.shift_id:
            self.event = self.shift.event
            self.date = self.shift.date
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.user} arrived @ {self.event} ({self.date})"


class Assignment(models.Model):
    """The final, admin-confirmed placement of a user onto one oppgave slot
    on one vakt — as opposed to ShiftSignup, which is just a candidate.

    shift is denormalized from oppgave_slot so the DB enforces at most one
    confirmed placement per user per vakt, even though a user may have
    shortlisted (ShiftSignup'd) several oppgaver on it.
    """

    oppgave_slot = models.ForeignKey(OppgaveSlot, on_delete=models.CASCADE, related_name="assignments")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="assignments")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="assignments")
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="assignments")
    date = models.DateField()
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="assignments_confirmed",
    )
    confirmed_at = models.DateTimeField(auto_now_add=True)
    on_station_at = models.DateTimeField(
        null=True, blank=True, help_text="When they, or a leader, said they were at their station. Only used when the event asks for it."
    )

    class Meta:
        unique_together = ("user", "shift")
        ordering = ["-confirmed_at"]

    def save(self, *args, **kwargs):
        self.shift = self.oppgave_slot.shift
        self.event = self.shift.event
        self.date = self.shift.date
        super().save(*args, **kwargs)
        # Placing someone is saying yes to them.
        VaktDecision.objects.filter(user=self.user_id, shift=self.shift_id, status=VaktDecision.WAITING).update(
            status=VaktDecision.APPROVED, decided_by=self.confirmed_by_id, decided_at=timezone.now()
        )

    def __str__(self) -> str:
        return f"{self.user} assigned to {self.oppgave_slot}"


class Commendation(models.Model):
    """A leader's "this person could take on more responsibility" flag,
    raised during the event ("Fremhev"). Positive-only by design -- concerns
    go through the post-event rating, not here -- and strictly internal:
    the flagged volunteer must never be able to read it (see
    CommendationViewSet, which scopes the queryset to admins and to the
    flag's own author, and never exposes it on any user-facing serializer).

    Tied to the Assignment the person actually worked (not just any
    signup), so a leader can only flag someone who was confirmed onto a
    shift they lead. shift/oppgave_slot are copied from that assignment
    rather than FK'd to it, so the flag survives the assignment being
    changed or removed later.

    Not unique per (event, user): the same person can be flagged by
    several leaders, or on several shifts -- repeated flags are the signal.
    """

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="commendations")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="commendations")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="commendations")
    oppgave_slot = models.ForeignKey(
        OppgaveSlot, on_delete=models.SET_NULL, null=True, blank=True, related_name="commendations"
    )
    flagged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="commendations_given",
    )
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.user} fremhevet @ {self.shift}"


class Rating(models.Model):
    """A leader's (or admin's) post-event assessment of one volunteer on one
    vakt: Utmerket / God / Ok / Bekymring. Strictly internal -- the rated
    volunteer must never be able to read it (see RatingViewSet, which scopes
    the queryset to admins, the rating's author and, if the event allows it,
    the other leaders of that vakt; it is never on a user-facing serializer).

    One rating per (shift, user, rated_by): a volunteer who worked two vakter
    can be rated by each vakt's leader, and a vakt with two leaders gets two
    independent opinions. A leader revisits their rating by editing it.

    "Bekymring" must carry a note saying what happened -- a bare concern
    flag is neither fair to the volunteer nor useful to whoever reads it
    later. Like Commendation, shift/oppgave_slot are copied from the
    Assignment the person actually worked, not FK'd to it, so the rating
    survives the assignment being changed or removed afterwards.
    """

    LEVEL_UTMERKET = "utmerket"
    LEVEL_GOD = "god"
    LEVEL_OK = "ok"
    LEVEL_BEKYMRING = "bekymring"
    LEVEL_CHOICES = (
        (LEVEL_UTMERKET, "Utmerket"),
        (LEVEL_GOD, "God"),
        (LEVEL_OK, "Ok"),
        (LEVEL_BEKYMRING, "Bekymring"),
    )

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="ratings")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="ratings")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="ratings")
    oppgave_slot = models.ForeignKey(
        OppgaveSlot, on_delete=models.SET_NULL, null=True, blank=True, related_name="ratings"
    )
    rated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="ratings_given",
    )
    level = models.CharField(max_length=10, choices=LEVEL_CHOICES)
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["shift", "user", "rated_by"], name="unique_rating_per_leader_per_shift"),
        ]

    def __str__(self) -> str:
        return f"{self.user}: {self.level} @ {self.shift}"


class StandingOverride(models.Model):
    """An admin's manual decision about someone's standing, which wins over
    the automatic one (see api/standing.py) -- e.g. clearing a single bad
    night's "Bekymring", or flagging a concern the ratings never captured.
    Internal only, like everything about standing: the volunteer never
    sees it. A required note says why, so the next admin can tell.

    Per user, not per event, because standing spans years; the data it
    overrides is always read through the requesting admin's own events
    (see StandingViewSet), so it never exposes another event's records.
    """

    LEVEL_GOOD = "good"
    LEVEL_CONCERN = "concern"
    LEVEL_CHOICES = (
        (LEVEL_GOOD, "Good"),
        (LEVEL_CONCERN, "Concern"),
    )

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="standing_override")
    level = models.CharField(max_length=10, choices=LEVEL_CHOICES)
    note = models.CharField(max_length=300)
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="standing_overrides_set"
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.user}: {self.level}"


class AbsenceExcuse(models.Model):
    """An admin's decision that one specific absence shouldn't count against
    someone -- a late sick call, a family emergency -- recorded per person
    per vakt (without a shift it covers the whole day). Avmelding in time already removes the signup, so this is for
    the cases that came too late (or never made it into the system).

    An excused absence is neither a no-show nor attendance: it simply drops
    out of the volunteer's no-show rate. Internal only, like all standing
    data. Only meaningful for a day the person actually signed up for and
    missed; attendance_excuse refuses to excuse anything else.
    """

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="absence_excuses")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="absence_excuses")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, null=True, blank=True, related_name="absence_excuses")
    date = models.DateField()
    note = models.CharField(max_length=300, blank=True)
    excused_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="absence_excuses_given"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "shift"], condition=models.Q(shift__isnull=False), name="unique_absence_excuse_per_vakt"
            ),
            models.UniqueConstraint(
                fields=["event", "user", "date"],
                condition=models.Q(shift__isnull=True),
                name="unique_absence_excuse_per_day",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} excused @ {self.event} ({self.date})"


class SocialIdentity(models.Model):
    """Links a User to an account at an external identity provider (the Azure
    sign-in, which fronts Google, Apple, Meta and an e-mail code). The provider only ever proves *who
    someone is*; it never grants anything here -- admin/leader access stays
    entirely in our own Memberships and shift leaders, so linking a sign-in
    account to a staff user doesn't change what that user can do.

    Looked up by (provider, subject), not e-mail: a person can change their
    address at the provider without losing access, and nobody can claim an
    identity by registering an address. One identity per provider per user (several for Azure sign-in).
    """

    PROVIDER_CHOICES = (("entra", "Azure sign-in (Google, Apple, Meta, e-mail code)"),)

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="social_identities")
    provider = models.CharField(max_length=20, choices=PROVIDER_CHOICES)
    subject = models.CharField(max_length=255)
    email = models.EmailField(blank=True, help_text="The address the provider reported when linked; informational.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "subject"], name="unique_social_identity_subject"),
            # One per provider -- except Azure sign-in, where signing in with Google and later with Apple
            # makes two different Azure users for the same person.
            models.UniqueConstraint(
                fields=["user", "provider"],
                condition=~models.Q(provider="entra"),
                name="unique_social_identity_per_provider",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} @ {self.provider}"


# ---------------------------------------------------------------------------
# CRM: donors/suppliers, the yearly food plan, and what happened with it.
#
# Organisation-wide, not per event: the relationships and the plan span
# years (and events), and only admins (of any event) can see any of it --
# contact details of business contacts, prices and gift values included.
# ---------------------------------------------------------------------------


class Donor(models.Model):
    """A company or person we get food/drink from, as a sponsor (gift), a
    supplier (we pay) or both. The relationship outlives any one Christmas:
    year-specific facts live on PlanLine, who to talk to on DonorContact."""

    KIND_COMPANY = "company"
    KIND_INDIVIDUAL = "individual"
    KIND_OTHER = "other"
    # A hotel we book rooms with: contacts and history like a giver's, but kept apart from the givers.
    KIND_HOTEL = "hotel"
    KIND_CHOICES = ((KIND_COMPANY, "Company"), (KIND_INDIVIDUAL, "Individual"), (KIND_OTHER, "Other"), (KIND_HOTEL, "Hotel"))

    REL_SPONSOR = "sponsor"
    REL_SUPPLIER = "supplier"
    REL_BOTH = "both"
    REL_UNKNOWN = "unknown"
    RELATIONSHIP_CHOICES = (
        (REL_SPONSOR, "Sponsor -- gives for free"),
        (REL_SUPPLIER, "Supplier -- we buy"),
        (REL_BOTH, "Sponsor and supplier"),
        (REL_UNKNOWN, "Unknown"),
    )

    name = models.CharField(max_length=150)
    kind = models.CharField(max_length=12, choices=KIND_CHOICES, default=KIND_COMPANY)
    relationship = models.CharField(max_length=10, choices=RELATIONSHIP_CHOICES, default=REL_UNKNOWN)
    owner_name = models.CharField(
        max_length=100,
        blank=True,
        help_text="Who on our side handles this relationship. Free text: they don't all have accounts.",
    )
    notes = models.TextField(blank=True)
    last_contacted_on = models.DateField(null=True, blank=True)
    next_contact_on = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            # Case-insensitive, so "BAMA" and "Bama" can't become two donors.
            models.UniqueConstraint(models.functions.Lower("name"), name="unique_donor_name_ci"),
        ]

    def __str__(self) -> str:
        return self.name


class DonorContact(models.Model):
    """A person at a donor. Business contact details are personal data, so
    they're admin-only and deleted with the donor."""

    donor = models.ForeignKey(Donor, on_delete=models.CASCADE, related_name="contacts")
    name = models.CharField(max_length=150, blank=True)
    role = models.CharField(max_length=100, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    is_primary = models.BooleanField(default=False)
    notes = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-is_primary", "name", "email"]

    def __str__(self) -> str:
        return f"{self.name or self.email} @ {self.donor}"


class DonorNote(models.Model):
    """A note about contact with a donor that did not come in as a message: a call, a meeting, a word in passing.
    It is what lets the donor's history show the whole story and not only what arrived by mail. Admin-only, and
    deleted with the donor."""

    KIND_NOTE, KIND_CALL, KIND_MEETING, KIND_EMAIL = "note", "call", "meeting", "email"
    KIND_CHOICES = ((KIND_NOTE, "Notat"), (KIND_CALL, "Samtale"), (KIND_MEETING, "Møte"), (KIND_EMAIL, "E-post"))

    donor = models.ForeignKey(Donor, on_delete=models.CASCADE, related_name="contact_notes")
    occurred_on = models.DateField(default=datetime.date.today, help_text="When the contact happened.")
    kind = models.CharField(max_length=8, choices=KIND_CHOICES, default=KIND_NOTE)
    text = models.TextField(max_length=2000)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-occurred_on", "-id"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} {self.occurred_on} @ {self.donor}"


class FoodItem(models.Model):
    """What we plan for, independent of year and supplier ("Bacon",
    "Kransekake") -- the thing forecasts follow across years."""

    name = models.CharField(max_length=150)
    category = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["category", "name"]
        constraints = [models.UniqueConstraint(models.functions.Lower("name"), name="unique_food_item_name_ci")]

    def __str__(self) -> str:
        return self.name


class PlanLine(models.Model):
    """One item for one Christmas, from one donor: what we wanted, what was
    confirmed, what actually arrived, and how it went.

    Quantities are a number plus a unit; the sheets also say things like
    "7 kasser av hver" or "100kg Costa finmalt", so anything the number+unit
    doesn't capture is kept in quantity_note rather than lost. A forecast only
    compares quantities in the same unit.

    The outcome is what makes next year's suggestion possible: without a
    record of "ran out early" or "200 kg left over" there is nothing to learn
    from. It is entered by hand; imported lines carry a *guess* from the old
    comments (outcome_source) that someone should confirm.
    """

    # The way a gift goes: planned -> asked -> discussing -> confirmed -> pickup booked -> delivered ("Mottatt"),
    # then it is accounted for and thanked (dates below, not statuses, so they can happen in either order).
    # cancelled = we drop it; declined = the donor said no this year ("ask again next year"): it is left out of this
    # year's numbers like a cancelled one, but a next year's plan still carries it over, which a cancelled one is not.
    STATUS_PLANNED = "planned"
    STATUS_ASKED = "asked"
    STATUS_DISCUSSING = "discussing"
    STATUS_CONFIRMED = "confirmed"
    STATUS_PICKUP_BOOKED = "pickup_booked"
    STATUS_DELIVERED = "delivered"
    STATUS_CANCELLED = "cancelled"
    STATUS_DECLINED = "declined"
    STATUS_CHOICES = (
        (STATUS_PLANNED, "Planned"),
        (STATUS_ASKED, "Asked"),
        (STATUS_DISCUSSING, "In discussion"),
        (STATUS_CONFIRMED, "Confirmed"),
        (STATUS_PICKUP_BOOKED, "Pickup booked"),
        (STATUS_DELIVERED, "Delivered"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_DECLINED, "Declined"),
    )
    # Still on its way: not arrived and not off the table.
    OPEN_STATUSES = (STATUS_PLANNED, STATUS_ASKED, STATUS_DISCUSSING, STATUS_CONFIRMED, STATUS_PICKUP_BOOKED)
    # Said yes: what the donor promised.
    PROMISED_STATUSES = (STATUS_CONFIRMED, STATUS_PICKUP_BOOKED, STATUS_DELIVERED)

    KIND_GOODS, KIND_CASH, KIND_SERVICE = "goods", "cash", "service"
    KIND_CHOICES = ((KIND_GOODS, "Goods"), (KIND_CASH, "Cash"), (KIND_SERVICE, "Service"))

    ACQ_GIFT = "gift"
    ACQ_PURCHASE = "purchase"
    ACQ_MIXED = "mixed"
    ACQ_UNKNOWN = "unknown"
    ACQUISITION_CHOICES = (
        (ACQ_GIFT, "Gift"),
        (ACQ_PURCHASE, "Purchase"),
        (ACQ_MIXED, "Gift and purchase"),
        (ACQ_UNKNOWN, "Unknown"),
    )

    MODE_PICKUP = "pickup"
    MODE_DELIVERY = "delivery"
    MODE_UNKNOWN = "unknown"
    MODE_CHOICES = ((MODE_PICKUP, "We pick up"), (MODE_DELIVERY, "They deliver"), (MODE_UNKNOWN, "Unknown"))

    OUTCOME_RAN_OUT_EARLY = "ran_out_early"
    OUTCOME_RAN_OUT = "ran_out"
    OUTCOME_RIGHT = "right"
    OUTCOME_LEFTOVER = "leftover"
    OUTCOME_CHOICES = (
        (OUTCOME_RAN_OUT_EARLY, "Ran out early"),
        (OUTCOME_RAN_OUT, "Ran out"),
        (OUTCOME_RIGHT, "About right"),
        (OUTCOME_LEFTOVER, "Leftover"),
    )
    SOURCE_MANUAL = "manual"
    SOURCE_IMPORTED = "imported"

    year = models.PositiveSmallIntegerField(db_index=True, help_text="The Christmas this is for, e.g. 2025.")
    item = models.ForeignKey(FoodItem, on_delete=models.CASCADE, related_name="lines")
    donor = models.ForeignKey(Donor, on_delete=models.SET_NULL, null=True, blank=True, related_name="lines")
    via_donor = models.ForeignKey(
        Donor,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lines_arranged",
        help_text="Someone who arranged it for us (e.g. 'Mills via Roy'): the donor is Mills, this is Roy's company.",
    )
    status = models.CharField(max_length=14, choices=STATUS_CHOICES, default=STATUS_PLANNED)
    kind = models.CharField(max_length=7, choices=KIND_CHOICES, default=KIND_GOODS)
    estimated_value = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="What it is worth in NOK (a rough figure; for cash, the amount), for the donor's receipt and the books.",
    )

    unit = models.CharField(max_length=20, blank=True)
    quantity_requested = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    quantity_confirmed = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    quantity_received = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    quantity_note = models.CharField(max_length=200, blank=True)

    acquisition = models.CharField(max_length=10, choices=ACQUISITION_CHOICES, default=ACQ_UNKNOWN)
    unit_price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True, help_text="NOK per `unit`, when we pay."
    )
    price_note = models.CharField(max_length=200, blank=True)

    delivery_date = models.DateField(null=True, blank=True)
    delivery_mode = models.CharField(max_length=10, choices=MODE_CHOICES, default=MODE_UNKNOWN)
    # The pickup, when we fetch it: a time window, where, who and in what, and what the load needs.
    pickup_from = models.DateTimeField(null=True, blank=True)
    pickup_to = models.DateTimeField(null=True, blank=True)
    pickup_address = models.CharField(max_length=200, blank=True)
    pickup_driver = models.CharField(max_length=100, blank=True)
    pickup_vehicle = models.CharField(max_length=100, blank=True)
    needs_cold = models.BooleanField(default=False)
    expiry_date = models.DateField(null=True, blank=True, help_text="Best before, for fresh goods.")

    # What happens next, in words and by when, so nothing sits without a next step.
    next_action = models.CharField(max_length=200, blank=True)
    next_action_on = models.DateField(null=True, blank=True)
    accounted_on = models.DateField(null=True, blank=True, help_text="When it was entered in the books.")
    thanked_on = models.DateField(null=True, blank=True, help_text="When the donor was thanked.")

    outcome = models.CharField(max_length=14, choices=OUTCOME_CHOICES, blank=True)
    outcome_source = models.CharField(max_length=10, blank=True)
    leftover_quantity = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    ran_out_note = models.CharField(max_length=200, blank=True, help_text="When it ran out, in words.")
    comment = models.TextField(blank=True)
    next_year_note = models.TextField(blank=True, help_text="What to do differently next year.")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["year", "item__category", "item__name"]
        constraints = [models.UniqueConstraint(fields=["year", "item", "donor"], name="unique_plan_line_per_donor")]

    def __str__(self) -> str:
        return f"{self.year} {self.item}"


class GuestCount(models.Model):
    """How many guests were served on a day -- the number food quantities
    really scale with. Organisation-wide (not tied to an event) so earlier
    years can be entered too, even ones from before this system."""

    date = models.DateField(unique=True)
    guests = models.PositiveIntegerField()
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["date"]

    def __str__(self) -> str:
        return f"{self.date}: {self.guests}"


class Kitchen(models.Model):
    """MatServ: a kitchen that makes dishes and gets the refill orders for them («Hovedkjøkken»)."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="kitchens")
    name = models.CharField(max_length=80)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self) -> str:
        return self.name


class Dish(models.Model):
    """MatServ: a dish that is served and refilled («Ribbe»), made at one kitchen. Not the same as a FoodItem,
    which is what is bought; this is what is on the serving table."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="dishes")
    name = models.CharField(max_length=80)
    kitchen = models.ForeignKey(Kitchen, on_delete=models.CASCADE, related_name="dishes")
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self) -> str:
        return self.name


class ServingStation(models.Model):
    """MatServ: where food is served and refills are asked for («Marmorsalen · Varmmat»). It offers some
    of the dishes, in the order they stand on the table (StationDish)."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="serving_stations")
    name = models.CharField(max_length=80)
    position = models.PositiveSmallIntegerField(default=0)
    dishes = models.ManyToManyField(Dish, through="StationDish", related_name="stations")

    class Meta:
        ordering = ["position", "id"]

    def __str__(self) -> str:
        return self.name


class StationDish(models.Model):
    station = models.ForeignKey(ServingStation, on_delete=models.CASCADE, related_name="station_dishes")
    dish = models.ForeignKey(Dish, on_delete=models.CASCADE, related_name="station_dishes")
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]
        unique_together = ("station", "dish")


class FoodOrder(models.Model):
    """MatServ: one request for more of a dish at a serving station. ordered → ready (the kitchen has it in the
    cabinet) → delivered (the runner has taken it to the station); or cancelled. Only one is open per station
    and dish: asking again only makes it urgent."""

    STATUS_ORDERED = "ordered"
    STATUS_READY = "ready"
    STATUS_DELIVERED = "delivered"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = (
        (STATUS_ORDERED, "Bestilt"),
        (STATUS_READY, "Klar i skapet"),
        (STATUS_DELIVERED, "Levert"),
        (STATUS_CANCELLED, "Avbrutt"),
    )
    OPEN = (STATUS_ORDERED, STATUS_READY)

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="food_orders")
    station = models.ForeignKey(ServingStation, on_delete=models.CASCADE, related_name="orders")
    dish = models.ForeignKey(Dish, on_delete=models.CASCADE, related_name="orders")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ORDERED)
    urgent = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    ready_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["station", "dish"],
                condition=models.Q(status__in=["ordered", "ready"]),
                name="one_open_order_per_station_and_dish",
            )
        ]


class MatScreen(models.Model):
    """MatServ: a tablet at a serving station, a kitchen, or with the runner. Like DoorScreen it is never
    signed in as a person: it holds a secret link (only a hash is kept) that works for this one role, for this
    event, until it expires or staff cut it off."""

    ROLE_SERVING = "serving"
    ROLE_KITCHEN = "kitchen"
    ROLE_RUNNER = "runner"
    ROLE_CHOICES = ((ROLE_SERVING, "Servering"), (ROLE_KITCHEN, "Kjøkken"), (ROLE_RUNNER, "Runner"))

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="mat_screens")
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    station = models.ForeignKey(ServingStation, on_delete=models.CASCADE, null=True, blank=True, related_name="screens")
    kitchen = models.ForeignKey(Kitchen, on_delete=models.CASCADE, null=True, blank=True, related_name="screens")
    token_hash = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=60, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None and self.expires_at > timezone.now()


class DonorMessage(models.Model):
    """A message from or about a donor, in the donor inbox («Henvendelser»): pasted in, sent in by the web form or
    fed in from a mailbox. Kept as the history of the contact. If the event has an AI chosen (api/ai), each
    one is sorted in the background and a reply can be drafted on request; it never sends anything or changes a
    donor, a line or a date by itself: a person reads every one and sends every answer."""

    SOURCE_PASTED, SOURCE_FORM, SOURCE_FEED = "pasted", "form", "feed"
    SOURCE_CHOICES = ((SOURCE_PASTED, "Limt inn"), (SOURCE_FORM, "Nettskjema"), (SOURCE_FEED, "E-post"))
    STATUS_NEW, STATUS_HANDLED, STATUS_DISMISSED = "new", "handled", "dismissed"
    STATUS_CHOICES = ((STATUS_NEW, "Ny"), (STATUS_HANDLED, "Ferdig"), (STATUS_DISMISSED, "Avvist"))
    AI_PENDING, AI_DONE, AI_FAILED, AI_OFF = "pending", "done", "failed", "off"
    AI_CHOICES = ((AI_PENDING, "Venter"), (AI_DONE, "Sortert"), (AI_FAILED, "Mislyktes"), (AI_OFF, "Av"))
    # Whose mail it is, decided when it is sorted: the AI calls a mail about signing up for a vakt «frivillig», and it then
    # goes to the signup list in Planlegging and is left out of the donor inbox.
    TOPIC_DONOR, TOPIC_VOLUNTEER, TOPIC_ARTIST = "donor", "volunteer", "artist"
    TOPIC_ARTIST_CATEGORY = "artist"  # the AI category that makes a mail an artist's
    TOPIC_VOLUNTEER_CATEGORY = "frivillig"  # the AI category that makes a mail a volunteer's
    TOPIC_CHOICES = ((TOPIC_DONOR, "Giver"), (TOPIC_VOLUNTEER, "Frivillig"), (TOPIC_ARTIST, "Artist"))
    # In = a donor wrote to us. Out = we wrote to a donor (a copy of mail we sent): kept as history only, so it is
    # never sorted by the AI and never waits as «new».
    DIR_IN, DIR_OUT = "in", "out"
    DIRECTION_CHOICES = ((DIR_IN, "Mottatt"), (DIR_OUT, "Sendt"))

    created_at = models.DateTimeField(auto_now_add=True)
    direction = models.CharField(max_length=3, choices=DIRECTION_CHOICES, default=DIR_IN)
    topic = models.CharField(max_length=9, choices=TOPIC_CHOICES, default=TOPIC_DONOR, db_index=True)
    mailbox = models.CharField(max_length=254, blank=True, help_text="Which of our mailboxes it came to (or was sent from), when fed in.")
    artist = models.ForeignKey("Artist", on_delete=models.SET_NULL, null=True, blank=True, related_name="messages")
    volunteer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        help_text="The registered volunteer a signup mail is from (the sender's address matches exactly one).",
    )
    signup_plan = models.JSONField(default=dict, blank=True, help_text="What the AI proposes doing about a signup mail: a suggestion.")
    signup_result = models.JSONField(default=dict, blank=True, help_text="What was done about it, by whom, and whether it was undone.")
    to_email = models.CharField(max_length=254, blank=True, help_text="Who a sent message went to (the donor's address).")
    received_at = models.DateTimeField(default=timezone.now)
    source = models.CharField(max_length=8, choices=SOURCE_CHOICES, default=SOURCE_PASTED)
    external_id = models.CharField(max_length=200, blank=True, help_text="The mail's own id, so one is never added twice.")
    from_name = models.CharField(max_length=150, blank=True)
    from_email = models.EmailField(blank=True)
    organisation = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    subject = models.CharField(max_length=200, blank=True)
    body = models.TextField(max_length=20000)
    donor = models.ForeignKey(Donor, on_delete=models.SET_NULL, null=True, blank=True, related_name="messages")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_NEW)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    handled_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True, help_text="When a mail we sent, fed in from a mailbox, answered this one.")
    answered_from = models.CharField(max_length=254, blank=True, help_text="Which of our addresses answered it.")

    ai_status = models.CharField(max_length=8, choices=AI_CHOICES, default=AI_PENDING)
    ai_category = models.CharField(max_length=20, blank=True)
    ai_urgency = models.CharField(max_length=8, blank=True)
    ai_summary = models.CharField(max_length=300, blank=True)
    ai_extracted = models.JSONField(default=dict, blank=True, help_text="Items, pickup and next step as the AI read them: a suggestion.")
    plan_result = models.JSONField(default=dict, blank=True, help_text="What was applied from it to the food plan, by whom, and what was there before.")
    ai_model = models.CharField(max_length=100, blank=True)

    draft_instruction = models.CharField(max_length=300, blank=True)
    draft_subject = models.CharField(max_length=200, blank=True)
    draft_body = models.TextField(max_length=4000, blank=True)

    class Meta:
        ordering = ["-received_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "external_id"], condition=~models.Q(external_id=""), name="one_donor_message_per_mail"
            )
        ]

    def __str__(self) -> str:
        return self.subject or self.body[:40]


def current_year():
    return datetime.date.today().year


class Artist(models.Model):
    """An act we are in touch with, over the years: what a Donor is for gifts. It has contacts (mail from their
    addresses is filed here), dated notes about calls and meetings, and an application for each Christmas they want
    to play. Personal data: admin-only, and deleted together with their mail when removed."""

    name = models.CharField(max_length=150, help_text="The act: a person, a band, a choir.")
    genre = models.CharField(max_length=100, blank=True)
    links = models.TextField(max_length=2000, blank=True, help_text="One address per line: music, video, a page about them.")
    notes = models.TextField(max_length=2000, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self) -> str:
        return self.name


class ArtistContact(models.Model):
    """A person to reach about an act: the artist, a bandmate, a manager."""

    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name="contacts")
    name = models.CharField(max_length=150, blank=True)
    role = models.CharField(max_length=100, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    is_primary = models.BooleanField(default=False)

    class Meta:
        ordering = ["-is_primary", "name", "email"]

    def __str__(self) -> str:
        return f"{self.name or self.email} @ {self.artist}"


class ArtistNote(models.Model):
    """A call, a meeting or a word in passing with an act, dated: what never came in as a message."""

    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name="contact_notes")
    occurred_on = models.DateField(default=datetime.date.today)
    kind = models.CharField(max_length=8, choices=DonorNote.KIND_CHOICES, default=DonorNote.KIND_NOTE)
    text = models.TextField(max_length=2000)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-occurred_on", "-id"]


class ArtistApplication(models.Model):
    """One act's wish to play one Christmas: sent in by the website form, recognised in mail to us, or added by hand.
    The organisers rate and decide; nothing here is decided by the AI."""

    STATUS_NEW, STATUS_CONSIDERING, STATUS_OFFERED = "ny", "vurderes", "tilbudt"
    STATUS_CONFIRMED, STATUS_WAITING, STATUS_DECLINED = "bekreftet", "venteliste", "takket_nei"
    STATUS_CHOICES = (
        (STATUS_NEW, "Ny"), (STATUS_CONSIDERING, "Vurderes"), (STATUS_OFFERED, "Tilbudt tid"),
        (STATUS_CONFIRMED, "Bekreftet"), (STATUS_WAITING, "Venteliste"), (STATUS_DECLINED, "Takket nei"),
    )
    SOURCE_FORM, SOURCE_MAIL, SOURCE_MANUAL = "form", "mail", "manual"
    SOURCE_CHOICES = ((SOURCE_FORM, "Nettskjema"), (SOURCE_MAIL, "E-post"), (SOURCE_MANUAL, "Lagt til"))

    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name="applications")
    created_at = models.DateTimeField(auto_now_add=True)
    year = models.PositiveSmallIntegerField(default=current_year, db_index=True, help_text="The Christmas they want to play.")
    name = models.CharField(max_length=150, help_text="The act: a person, a band, a choir.")
    contact_name = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=40, blank=True)
    genre = models.CharField(max_length=100, blank=True)
    members = models.PositiveSmallIntegerField(null=True, blank=True)
    description = models.TextField(max_length=3000, blank=True)
    links = models.TextField(max_length=2000, blank=True, help_text="One address per line: music, video, a page about them.")
    preferred_days = models.CharField(max_length=200, blank=True)
    technical_needs = models.TextField(max_length=1000, blank=True)
    fee = models.CharField(max_length=100, blank=True, help_text="What they ask for, in words («gratis», an amount).")
    needs_hotel = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_NEW)
    source = models.CharField(max_length=6, choices=SOURCE_CHOICES, default=SOURCE_MANUAL)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return self.name


class ArtistRating(models.Model):
    """One organiser's view of an application: one to five stars and a line, changeable."""

    application = models.ForeignKey(ArtistApplication, on_delete=models.CASCADE, related_name="ratings")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="artist_ratings")
    stars = models.PositiveSmallIntegerField()
    comment = models.CharField(max_length=500, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [models.UniqueConstraint(fields=["application", "user"], name="one_artist_rating_per_person")]


class ProgrammeSlot(models.Model):
    """An act on stage: a day, a time and a place. One that ends at or before the time it starts runs past midnight."""

    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name="slots")
    date = models.DateField(db_index=True)
    start_time = models.TimeField()
    end_time = models.TimeField()
    stage = models.CharField(max_length=80, blank=True, help_text="The room or stage.")
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "start_time", "stage", "id"]

    def __str__(self) -> str:
        return f"{self.artist} {self.date} {self.start_time:%H:%M}"

    @property
    def period(self):
        start = datetime.datetime.combine(self.date, self.start_time)
        end = datetime.datetime.combine(self.date, self.end_time)
        return start, end if end > start else end + datetime.timedelta(days=1)


class HotelBooking(models.Model):
    """A hotel room for a volunteer, a leader, an artist or someone else, for some nights. Names only: nothing more is
    kept about the person staying."""

    GUEST_CHOICES = (("volunteer", "Frivillig"), ("leader", "Leder"), ("artist", "Artist"), ("other", "Annet"))
    STATUS_REQUESTED, STATUS_CONFIRMED, STATUS_CANCELLED = "forespurt", "bekreftet", "avbestilt"
    STATUS_CHOICES = ((STATUS_REQUESTED, "Forespurt"), (STATUS_CONFIRMED, "Bekreftet"), (STATUS_CANCELLED, "Avbestilt"))
    PAYMENT_CHOICES = (("ukjent", "Ikke avklart"), ("sponset", "Sponset"), ("betalt", "Vi betaler"))

    guest = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="hotel_bookings",
        help_text="The registered person the room is for: they see it on their profile. Blank for artists and others.",
    )
    guest_name = models.CharField(max_length=150)
    guest_type = models.CharField(max_length=9, choices=GUEST_CHOICES, default="volunteer")
    artist = models.ForeignKey(Artist, on_delete=models.SET_NULL, null=True, blank=True, related_name="hotel_bookings")
    hotel = models.ForeignKey(Donor, on_delete=models.SET_NULL, null=True, blank=True, related_name="hotel_stays")
    rooms = models.PositiveSmallIntegerField(default=1)
    check_in = models.DateField(db_index=True)
    check_out = models.DateField()
    status = models.CharField(max_length=9, choices=STATUS_CHOICES, default=STATUS_REQUESTED)
    cancel_by = models.DateField(null=True, blank=True, help_text="The last day it can be cancelled without paying.")
    payment = models.CharField(max_length=7, choices=PAYMENT_CHOICES, default="ukjent")
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, help_text="NOK, for the whole stay.")
    sponsor = models.ForeignKey(Donor, on_delete=models.SET_NULL, null=True, blank=True, related_name="hotel_bookings")
    notes = models.CharField(max_length=500, blank=True)
    told_at = models.DateTimeField(null=True, blank=True, help_text="When the artist was last e-mailed about it.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["check_in", "hotel", "guest_name", "id"]

    def __str__(self) -> str:
        return f"{self.guest_name} {self.check_in}"


class ArtistLookup(models.Model):
    """What was found about an act on the web (api/artist_lookup.py), when someone asked. A summary with sources, for a
    person to weigh; it changes nothing."""

    STATUS_PENDING, STATUS_DONE, STATUS_FAILED = "pending", "done", "failed"
    STATUS_CHOICES = ((STATUS_PENDING, "Søker"), (STATUS_DONE, "Ferdig"), (STATUS_FAILED, "Mislyktes"))

    artist = models.ForeignKey(Artist, on_delete=models.CASCADE, related_name="lookups")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=8, choices=STATUS_CHOICES, default=STATUS_PENDING)
    error = models.CharField(max_length=300, blank=True)
    result = models.JSONField(default=dict, blank=True)
    model = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class HotelRequest(models.Model):
    """A volunteer or leader asking for a room for some nights of one Christmas. It is answered by booking one
    (api/hotel.py works that out from the bookings) or by saying no."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="hotel_requests")
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="hotel_requests")
    check_in = models.DateField()
    check_out = models.DateField()
    note = models.CharField(max_length=300, blank=True)
    declined_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["user", "event"], name="one_hotel_request_per_person")]


class SignupLog(models.Model):
    """One signup or withdrawal, kept after the signup itself is gone: the history of what a person asked for and
    where it came from (api/signup_log.py)."""

    SOURCE_CHOICES = (
        ("web", "Nettsiden"), ("app", "Appen"), ("email", "E-post"), ("import", "Import"), ("admin", "Arrangøren"),
        ("unknown", "Ukjent"),
    )

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="signup_log")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="signup_log")
    shift = models.ForeignKey(Shift, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    action = models.CharField(
        max_length=8,
        choices=(
            ("signup", "Meldte på"), ("withdraw", "Meldte av"), ("approve", "Godkjent"), ("deny", "Avslått"),
            ("cancel", "Kansellert"), ("request", "Ba om å bli meldt av"), ("retract", "Trakk forespørselen"),
            ("keep", "Beholdt på vakten"),
        ),
    )
    source = models.CharField(max_length=7, choices=SOURCE_CHOICES, default="unknown")
    label = models.CharField(max_length=250, help_text="The vakt and oppgave as they were called then.")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["event", "user"])]


class VaktDecision(models.Model):
    """The planners' answer to one person's signup for one vakt (api/decisions.py). No row means approved."""

    WAITING, APPROVED, DENIED, CANCELLED = "waiting", "approved", "denied", "cancelled"

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="vakt_decisions")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="vakt_decisions")
    shift = models.ForeignKey(Shift, on_delete=models.CASCADE, related_name="decisions")
    status = models.CharField(
        max_length=9,
        choices=((WAITING, "Venter"), (APPROVED, "Godkjent"), (DENIED, "Avslått"), (CANCELLED, "Kansellert")),
        default=WAITING,
    )
    wishes = models.JSONField(default=list, blank=True, help_text="Oppgave slots wished for when it was denied or cancelled.")
    message = models.TextField(blank=True, help_text="Sent to the volunteer with the answer.")
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    # The volunteer's request to be taken off. It is open while cancel_requested_at is set; the reason stays.
    cancel_reason = models.TextField(blank=True)
    cancel_requested_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ("user", "shift")
        indexes = [models.Index(fields=["event", "status"])]


class SignupNote(models.Model):
    """The planners' own comment on a person's signup for an arrangement. Never shown to the person."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="signup_notes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="signup_notes")
    comment = models.TextField()
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("event", "user")



class DriveRun(models.Model):
    """A kjøreliste: one trip (or one day's deliveries to us), who drives it and its stops. Its own thing, not an
    arbeidspakke: a driver need not be on any vakt. The people on it see it once it has been sent to them."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="drive_runs")
    date = models.DateField()
    title = models.CharField(max_length=150)
    vehicle = models.CharField(max_length=100, blank=True)
    note = models.TextField(blank=True, max_length=1000)
    driver = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="drive_runs_driven"
    )
    helpers = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="drive_runs_helped")
    # Who has been told they are on it, so that someone taken off can be told too.
    told = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="+")
    sent_at = models.DateTimeField(null=True, blank=True)
    changed_at = models.DateTimeField(null=True, blank=True, help_text="Last change to what the people on it see.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date", "title", "pk"]

    def __str__(self) -> str:
        return f"{self.date} {self.title}"


class DriveStop(models.Model):
    """One stop on a kjøreliste: something to fetch, something that is delivered to us, or another errand."""

    KIND_PICKUP, KIND_DELIVERY, KIND_OTHER = "pickup", "delivery", "other"
    KIND_CHOICES = ((KIND_PICKUP, "Hente"), (KIND_DELIVERY, "Ta imot"), (KIND_OTHER, "Annet"))

    run = models.ForeignKey(DriveRun, on_delete=models.CASCADE, related_name="stops")
    kind = models.CharField(max_length=8, choices=KIND_CHOICES, default=KIND_PICKUP)
    time_from = models.TimeField(null=True, blank=True)
    time_to = models.TimeField(null=True, blank=True)
    place = models.CharField(max_length=150)
    address = models.CharField(max_length=200, blank=True)
    contact = models.CharField(max_length=150, blank=True, help_text="Who to ask for there, and their number.")
    load = models.CharField(max_length=300, blank=True, help_text="What, and how much.")
    needs_cold = models.BooleanField(default=False)
    # The gifts this stop was generated from: they are not offered again.
    lines = models.ManyToManyField(PlanLine, blank=True, related_name="drive_stops")
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = [models.F("time_from").asc(nulls_last=True), "pk"]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} {self.place}"


class VenueMap(models.Model):
    """The 3D map of the house as one page (see api/venue_map.py). There is one; uploading replaces it."""

    page = models.TextField()
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    uploaded_at = models.DateTimeField(auto_now_add=True)


class MapItem(models.Model):
    """A guard post, storage spot or room someone has put on the map for an arrangement."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="map_items")
    kind = models.CharField(max_length=10)  # «places» or «rooms», as the map calls them
    key = models.CharField(max_length=40)  # the map's own id for it
    data = models.JSONField(default=dict)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("event", "kind", "key")


class Message(models.Model):
    """One message to one person, as it was sent: what their «Beskjeder» lists (see push.notify). Theirs alone,
    and gone with their account."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="messages")
    title = models.CharField(max_length=200)
    body = models.TextField()
    # What it is about, as in the push: placement, drive, floor_answer, ...
    kind = models.CharField(max_length=30, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.title} ({self.user_id})"
