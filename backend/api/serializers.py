from django.conf import settings
from django.db import IntegrityError, transaction
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password as validate_password_strength
from django.utils import timezone
from rest_framework import serializers
from rest_framework_simplejwt.exceptions import AuthenticationFailed
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer, TokenRefreshSerializer

from .models import (
    Assignment,
    Commendation,
    Rating,
    Event,
    EventCheckIn,
    Invite,
    InventoryCategory,
    InventoryItem,
    Membership,
    OppgaveSlot,
    PasswordSetupToken,
    Shift,
    ShiftConflict,
    ShiftSignup,
    Skill,
    X1Signup,
)
from .placement import taken_part
from . import photos
from .privacy import can_see, sees_everyone, sees_private_details
from .staffing import table

User = get_user_model()


class SkillSerializer(serializers.ModelSerializer):
    class Meta:
        model = Skill
        fields = ["id", "name", "is_flexible", "priority", "rank", "color", "summary", "instructions"]


class PublicSkillSerializer(SkillSerializer):
    """The catalogue as the signup page sees it, before anyone has signed in: the instructions are only for the
    people placed on the oppgave."""

    class Meta(SkillSerializer.Meta):
        fields = ["id", "name", "is_flexible", "priority", "rank", "color", "summary"]


class UserSerializer(serializers.ModelSerializer):
    """The shared, minimal profile shape embedded all over the API --
    shift participants, leaders, pool entries, assignments -- so every
    volunteer on a shift can already see this much about every other
    volunteer on it. Contact details (phone/address/birthdate) must never
    be added here; see MeSerializer for where those belong.

    The picture is here, but only filled in for those privacy.py lets see the person."""

    photo = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "username", "email", "first_name", "last_name", "experience_notes", "photo"]

    def get_photo(self, obj):
        return photos.url(obj, self.context.get("request"))

    def to_representation(self, obj):
        data = super().to_representation(obj)
        request = self.context.get("request")
        # Anonymous requests only ever serialise the account they just made or
        # signed in to (register, social login).
        if request is None or not request.user.is_authenticated:
            return data
        if obj.pk in self.context.get("reveal", ()) or can_see(request, obj.pk):
            return data
        # Name only. The keys stay, so clients don't have to cope without them.
        for key in data:
            if key == "photo":
                data[key] = None
            elif key not in ("id", "first_name", "last_name"):
                data[key] = ""
        return data


class MeSerializer(UserSerializer):
    """UserSerializer plus contact details a volunteer submitted at signup
    -- fine for them to see about themselves, and for an admin/staff/leader
    to see on the roster (UserViewSet.list/retrieve is already gated to
    self-or-roster-viewer, see _can_view_roster), but never appropriate in
    the broadly-shared contexts plain UserSerializer is embedded in.

    participation_years is derived, not stored: the events where the volunteer
    was placed in an oppgave and turned up (see placement.taken_part). Lets the signup page's returning-volunteer
    login show real history instead of a self-reported (and easily wrong)
    field."""

    participation_years = serializers.SerializerMethodField()

    class Meta(UserSerializer.Meta):
        fields = UserSerializer.Meta.fields + ["phone", "address", "birthdate", "about", "participation_years"]

    def to_representation(self, obj):
        data = super().to_representation(obj)
        request = self.context.get("request")
        # A leader needs to reach their team, not know where they live.
        if request is not None and request.user.is_authenticated and request.user != obj and not sees_private_details(request):
            data.update(address="", birthdate=None, about="")
            if not sees_everyone(request):
                data["participation_years"] = []
        return data

    def get_participation_years(self, obj):
        placements = getattr(obj, "taken_part", None)  # fetched for the whole list, see UserViewSet
        if placements is None:
            placements = taken_part(obj.assignments.select_related("event"))
        years = {a.event.year_label for a in placements}
        return sorted(years)


class UserAdminNoteSerializer(serializers.ModelSerializer):
    """Deliberately separate from UserSerializer, which is embedded all over
    the API (shift participants, leaders, pool entries, /me) and returned to
    the volunteer themselves. admin_notes must never appear in that path --
    only fetched/edited via UserViewSet.notes, which checks the requester is
    an event admin/owner first."""

    class Meta:
        model = User
        fields = ["id", "email", "admin_notes"]
        read_only_fields = ["id", "email"]


EMAIL_TAKEN = "Denne e-postadressen er allerede registrert."


class RegisterSerializer(serializers.ModelSerializer):
    """Public self-registration: email plus the contact details the org
    needs on file for a volunteer (name, phone, address, birthdate),
    optionally a password. `username` is set equal to the email internally
    so the rest of the codebase (which still refers to User.username in
    places) keeps working without change; login itself goes through
    EmailBackend, not username.

    Volunteers don't need a password -- they get a JWT session immediately
    on registration and that's enough to use the app/site they signed up
    from. Admins/staff who need to log in to the admin dashboard from
    scratch should supply a password so they can do a real email+password
    login later; omitting it leaves the account with Django's standard
    unusable-password marker (set_password(None)), not a guessable default.

    Oppgave interest is no longer collected here as a blanket skill
    tag -- it's expressed per (vakt, oppgave) via OppgaveSlotViewSet.signup
    once the account exists, see PublicEventSerializer."""

    password = serializers.CharField(write_only=True, required=False, allow_blank=True, default="")
    # first_name/last_name/phone/address are blank=True on the model (an
    # invited admin/staff account has no need for them), so the model
    # field alone wouldn't require them here -- explicit required=True
    # enforces it specifically for public self-registration.
    first_name = serializers.CharField(required=True)
    last_name = serializers.CharField(required=True)
    phone = serializers.CharField(required=True)
    address = serializers.CharField(required=True)
    birthdate = serializers.DateField(required=True)
    # Kvalifikasjoner / "fortell om deg selv" -- unlike the contact fields
    # above, these are optional: open-ended bio fields, not core identity.
    experience_notes = serializers.CharField(required=False, allow_blank=True)
    about = serializers.CharField(required=False, allow_blank=True)

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "password",
            "first_name",
            "last_name",
            "phone",
            "address",
            "birthdate",
            "experience_notes",
            "about",
        ]

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(EMAIL_TAKEN, code="email_exists")
        return value

    def validate_password(self, value):
        if not value:
            return value
        if len(value) < 8:
            raise serializers.ValidationError("Passordet må ha minst 8 tegn.")
        validate_password_strength(value)
        return value

    def validate_birthdate(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError("Fødselsdatoen kan ikke være fram i tid.")
        return value

    def create(self, validated_data):
        password = validated_data.get("password") or None
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    username=validated_data["email"],
                    email=validated_data["email"],
                    password=password,
                    first_name=validated_data["first_name"],
                    last_name=validated_data["last_name"],
                    phone=validated_data["phone"],
                    address=validated_data["address"],
                    birthdate=validated_data["birthdate"],
                    experience_notes=validated_data.get("experience_notes", ""),
                    about=validated_data.get("about", ""),
                )
        except IntegrityError:  # the form was sent twice at once: the other one made the account
            raise serializers.ValidationError({"email": [EMAIL_TAKEN]}, code="email_exists")
        return user


class EmailTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Login with {"email": ..., "password": ...} instead of username.
    Resolved to a real user via EmailBackend (see AUTHENTICATION_BACKENDS)."""

    username_field = "email"


class RefreshSerializer(TokenRefreshSerializer):
    """simplejwt expects the account behind a refresh token to still exist, and answers 500 when the row is gone."""

    def validate(self, attrs):
        try:
            return super().validate(attrs)
        except get_user_model().DoesNotExist:
            raise AuthenticationFailed("Innloggingen gjelder ikke lenger. Logg inn på nytt.", "no_active_account")


class MembershipSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)
    user_id = serializers.PrimaryKeyRelatedField(source="user", queryset=User.objects.all(), write_only=True)

    class Meta:
        model = Membership
        fields = ["id", "event", "user", "user_id", "role", "created_at"]
        read_only_fields = ["event", "user", "created_at"]


class InviteSerializer(serializers.ModelSerializer):
    """Admin-facing: creating/listing pending invites for an event. Token is
    intentionally excluded -- the invite link is only ever sent by email,
    never shown back to the inviter, so a shoulder-surfed screen can't be
    used to accept someone else's invite."""

    invited_by = UserSerializer(read_only=True)
    is_usable = serializers.BooleanField(read_only=True)

    class Meta:
        model = Invite
        fields = ["id", "event", "email", "role", "invited_by", "created_at", "expires_at", "accepted_at", "is_usable"]
        read_only_fields = ["event", "invited_by", "created_at", "expires_at", "accepted_at", "is_usable"]


class InvitePreviewSerializer(serializers.ModelSerializer):
    """Public: what the accept-invite page shows before the person sets a
    password. No token in the response body -- the frontend already has it
    from the URL, and echoing it back serves no purpose."""

    event_title = serializers.CharField(source="event.title", read_only=True)
    is_usable = serializers.BooleanField(read_only=True)

    class Meta:
        model = Invite
        fields = ["email", "role", "event_title", "is_usable"]
        read_only_fields = fields


class AcceptInviteSerializer(serializers.Serializer):
    token = serializers.CharField(write_only=True)
    password = serializers.CharField(write_only=True, min_length=8, validators=[validate_password_strength])

    def validate_token(self, value):
        invite = Invite.objects.filter(token=value).select_related("event").first()
        if not invite or not invite.is_usable:
            raise serializers.ValidationError("This invite link is invalid or has expired.")
        self.invite = invite
        return value


class PasswordSetupPreviewSerializer(serializers.Serializer):
    """Public: what the set-password page shows before the volunteer picks
    a password. No token in the response body, same reasoning as
    InvitePreviewSerializer."""

    email = serializers.EmailField(source="user.email", read_only=True)
    is_usable = serializers.BooleanField(read_only=True)


class SetPasswordSerializer(serializers.Serializer):
    token = serializers.CharField(write_only=True)
    password = serializers.CharField(write_only=True, min_length=8, validators=[validate_password_strength])

    def validate_token(self, value):
        setup_token = PasswordSetupToken.objects.filter(token=value).select_related("user").first()
        if not setup_token or not setup_token.is_usable:
            raise serializers.ValidationError("This link is invalid or has expired.")
        self.setup_token = setup_token
        return value


class RequestPasswordSetupSerializer(serializers.Serializer):
    """Public: 'first time / lost the email' request for a fresh
    password-setup link, entered directly in the app. Deliberately just an
    email -- the view always responds the same way regardless of whether
    an account exists, so this can't be used to check which emails are
    registered."""

    email = serializers.EmailField()


def _https_only(value):
    if value and not value.startswith("https://"):
        raise serializers.ValidationError("Lenken må begynne med https://.")
    return value


class EventSerializer(serializers.ModelSerializer):
    created_by = UserSerializer(read_only=True)
    viewer_role = serializers.SerializerMethodField()
    signups_open = serializers.BooleanField(read_only=True)
    signups_end_at = serializers.DateTimeField(read_only=True)
    # The switch: opens or closes registration now (see Event.signups_open).
    set_signups_open = serializers.BooleanField(write_only=True, required=False)
    # Whether rewriting volunteer_info should be announced; leave out for yes. Untick for a typo.
    notify_volunteers = serializers.BooleanField(write_only=True, required=False)

    class Meta:
        model = Event
        fields = [
            "id",
            "title",
            "description",
            "volunteer_info",
            "notify_volunteers",
            "date",
            "is_active",
            "is_rehearsal",
            "signup_opens_at",
            "signup_closes_at",
            "signups_open",
            "signups_end_at",
            "set_signups_open",
            "use_staffing_profiles",
            "feedback_tell_read",
            "show_vakt_counts", "vakt_counts_mode", "show_oppgave_counts", "cancel_needs_approval",
            "app_ios_url", "app_android_url", "show_achievements",
            "station_checkin",
            "checkin_code_rotates",
            "checkin_opens_before",
            "checkin_closes_after",
            "rating_visibility",
            "max_oppgaver_per_vakt",
            "max_consecutive_shifts",
            "warn_consecutive_shifts",
            "x1_min_shifts",
            "x1_min_core_shifts",
            "x1_core_first",
            "x1_core_last",
            "created_by",
            "viewer_role",
        ]
        # is_active is read-only here on purpose -- it's exclusive (only one
        # event active at a time), so it only changes via the dedicated
        # activate/deactivate actions, which handle deactivating the rest.
        read_only_fields = ["created_by", "is_active", "is_rehearsal"]
        extra_kwargs = {
            "max_oppgaver_per_vakt": {"min_value": 1},
            "max_consecutive_shifts": {"min_value": 1},
            "warn_consecutive_shifts": {"min_value": 1},
            "x1_min_shifts": {"min_value": 1},
            "volunteer_info": {"max_length": 4000},
            "checkin_opens_before": {"min_value": 0, "max_value": 240},
            "checkin_closes_after": {"min_value": 0, "max_value": 720},
        }

    # These become links and QR codes for volunteers.
    def validate_app_ios_url(self, value):
        return _https_only(value)

    def validate_app_android_url(self, value):
        return _https_only(value)

    def create(self, validated_data):
        validated_data.pop("notify_volunteers", None)
        validated_data.pop("set_signups_open", None)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        switch = validated_data.pop("set_signups_open", None)
        # New times take over from an earlier press of the switch.
        if any(
            key in validated_data and validated_data[key] != getattr(instance, key)
            for key in ("signup_opens_at", "signup_closes_at")
        ):
            instance.signups_manual, instance.signups_manual_at = None, None
        if switch is not None:
            instance.signups_manual, instance.signups_manual_at = switch, timezone.now()
        return super().update(instance, validated_data)

    def validate(self, attrs):
        # A partial update sends only some fields: check the range as it will be.
        first = attrs.get("x1_core_first", getattr(self.instance, "x1_core_first", 5))
        last = attrs.get("x1_core_last", getattr(self.instance, "x1_core_last", 10))
        if first > last:
            raise serializers.ValidationError({"x1_core_last": "The core range must end at or after it starts."})
        return attrs

    def get_viewer_role(self, obj):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return None
        if obj.is_owner(user):
            return Membership.ROLE_OWNER
        if obj.is_admin(user):
            return Membership.ROLE_ADMIN
        if obj.can_run(user):
            return Membership.ROLE_CHECKIN_STAFF
        if obj.is_checkin_staff(user):
            return "leder"
        if obj.oppgave_slots.filter(leaders=user).exists():
            return "shift_leader"
        return "volunteer"


class PublicShiftSerializer(serializers.ModelSerializer):
    """Safe subset for anonymous website visitors browsing oppgaver before
    signing up -- deliberately excludes participants/leaders (ShiftSerializer
    embeds full UserSerializer, i.e. emails, for every signed-up volunteer,
    which must never be public)."""

    is_full = serializers.BooleanField(read_only=True)
    is_critical = serializers.BooleanField(read_only=True)
    signed_up = serializers.SerializerMethodField()
    needed = serializers.SerializerMethodField()

    class Meta:
        model = Shift
        fields = [
            "id",
            "event",
            "title",
            "date",
            "start_time",
            "end_time",
            "capacity",
            "criticality",
            "is_critical",
            "is_full",
            "vakt_number",
            "signed_up",
            "needed",
        ]
        read_only_fields = fields

    # Both null when the event doesn't show the numbers (see staffing.volunteer_counts).
    def get_signed_up(self, obj):
        return self._count(obj, "signed_up")

    def get_needed(self, obj):
        return self._count(obj, "needed")

    def _count(self, obj, key):
        counts = self.context.get("vakt_counts")
        return None if counts is None else counts.get(obj.pk, {}).get(key, 0 if key == "signed_up" else None)


class PublicShiftConflictSerializer(serializers.ModelSerializer):
    """Just the shift ids -- the website already has the full shift objects
    from PublicShiftSerializer, it only needs to know which pairs it can't
    let a visitor combine. See ShiftConflict."""

    class Meta:
        model = ShiftConflict
        fields = ["shift_a", "shift_b"]
        read_only_fields = fields


class PublicOppgaveSlotSerializer(serializers.ModelSerializer):
    """Safe subset for the public website: which oppgave is offered on
    which vakt, with how much room is left -- what lets the signup form
    render "for Vakt 5, here are the oppgaver you can pick"."""

    skill_name = serializers.CharField(source="skill.name", read_only=True)
    skill_summary = serializers.CharField(source="skill.summary", read_only=True)
    is_flexible = serializers.BooleanField(source="skill.is_flexible", read_only=True)
    signup_count = serializers.SerializerMethodField()
    is_full = serializers.BooleanField(read_only=True)

    class Meta:
        model = OppgaveSlot
        fields = [
            "id", "shift", "skill", "skill_name", "skill_summary", "is_flexible", "capacity", "signup_count", "is_full",
        ]
        read_only_fields = fields

    def get_signup_count(self, obj):
        counts = self.context.get("oppgave_counts")
        return None if counts is None else counts.get(obj.pk, 0)


class PublicEventSerializer(serializers.ModelSerializer):
    """Safe subset for the public website signup page -- no created_by
    (would embed the admin's email/profile), just enough to render a
    signup form: name, blurb, the day's oppgaver, and whether the signup
    window is currently open so the site can show the form or a
    closed/not-yet-open message."""

    shifts = PublicShiftSerializer(many=True, read_only=True)
    conflicts = PublicShiftConflictSerializer(many=True, read_only=True, source="shift_conflicts")
    oppgave_slots = PublicOppgaveSlotSerializer(many=True, read_only=True)
    signups_open = serializers.BooleanField(read_only=True)
    app_push = serializers.SerializerMethodField()

    def get_app_push(self, obj):
        return settings.PUSH_ENABLED


    class Meta:
        model = Event
        fields = [
            "id",
            "title",
            "description",
            "date",
            "shifts",
            "conflicts",
            "oppgave_slots",
            "signup_opens_at",
            "signup_closes_at",
            "signups_open",
            # The signup rules, so the form can mirror them.
            "max_oppgaver_per_vakt",
            "max_consecutive_shifts",
            "x1_min_shifts",
            "x1_min_core_shifts",
            "x1_core_first",
            "x1_core_last",
            "vakt_counts_mode",  # what the numbers count, so the page can name them
            "app_ios_url",
            "app_android_url",
            "app_push",  # so the prompts promise notifications only when they are sent
        ]
        read_only_fields = fields


class ShiftSerializer(serializers.ModelSerializer):
    created_by = UserSerializer(read_only=True)
    participants = serializers.SerializerMethodField()
    signup_count = serializers.IntegerField(read_only=True)
    assigned_count = serializers.IntegerField(read_only=True)
    is_full = serializers.BooleanField(read_only=True)
    is_critical = serializers.BooleanField(read_only=True)
    is_led_by_viewer = serializers.SerializerMethodField()

    class Meta:
        model = Shift
        fields = [
            "id",
            "event",
            "title",
            "date",
            "start_time",
            "end_time",
            "capacity",
            "criticality",
            "profile",
            "vakt_number",
            "checkin_opens_before",
            "checkin_closes_after",
            "meal_start",
            "meal_end",
            "meal_note",
            "is_critical",
            "created_by",
            "is_led_by_viewer",
            "participants",
            "signup_count",
            "assigned_count",
            "is_full",
        ]
        read_only_fields = ["created_by"]
        extra_kwargs = {
            "checkin_opens_before": {"min_value": 0, "max_value": 240},
            "checkin_closes_after": {"min_value": 0, "max_value": 720},
        }

    def validate(self, attrs):
        # A break is a span: both ends or neither. It may cross midnight on a night vakt.
        start = attrs.get("meal_start", getattr(self.instance, "meal_start", None))
        end = attrs.get("meal_end", getattr(self.instance, "meal_end", None))
        if (start is None) != (end is None):
            raise serializers.ValidationError({"meal_end": ["Skriv både når matpausen starter og slutter."]})
        if start is not None and start == end:
            raise serializers.ValidationError({"meal_end": ["Matpausen kan ikke slutte når den starter."]})
        return attrs

    def get_participants(self, obj):
        # Who has signed up is itself private: list only those the viewer may see.
        request = self.context.get("request")
        people = obj.participants.all()
        if request is not None:
            people = [p for p in people if can_see(request, p.pk)]
        return UserSerializer(people, many=True, context=self.context).data

    def get_is_led_by_viewer(self, obj):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False
        # From the prefetched oppgaver and leaders, not a query per vakt.
        return any(leader.pk == user.pk for slot in obj.oppgave_slots.all() for leader in slot.leaders.all())


class ShiftConflictSerializer(serializers.ModelSerializer):
    # Titles alongside the ids so the admin dashboard can render "«Vakt 6» ↔
    # «Vakt 7»" without a second lookup against the shift list it already has.
    shift_a_title = serializers.CharField(source="shift_a.title", read_only=True)
    shift_b_title = serializers.CharField(source="shift_b.title", read_only=True)

    class Meta:
        model = ShiftConflict
        fields = ["id", "event", "shift_a", "shift_b", "shift_a_title", "shift_b_title"]


class X1SignupSerializer(serializers.ModelSerializer):
    """A volunteer's own opt-in to serve as vaktleder (X1) -- eligibility
    is checked once at creation time, see X1SignupViewSet.perform_create
    and X1Signup's docstring."""

    class Meta:
        model = X1Signup
        fields = ["id", "event", "user", "created_at"]
        read_only_fields = ["user", "created_at"]


class InventoryCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = InventoryCategory
        fields = ["id", "name"]


class InventoryItemSerializer(serializers.ModelSerializer):
    """A single logged gift/donation movement -- see InventoryItem's
    docstring for the in/out and quantity-is-always-human-confirmed
    reasoning. category_name/logged_by_email alongside the ids, same
    reasoning as OppgaveSlotSerializer's skill_name -- avoids a second
    lookup in the admin dashboard and the app."""

    category_name = serializers.CharField(source="category.name", read_only=True)
    logged_by_email = serializers.SerializerMethodField()

    def get_logged_by_email(self, obj):
        request = self.context.get("request")
        if not obj.logged_by or (request is not None and not can_see(request, obj.logged_by_id)):
            return None
        return obj.logged_by.email

    class Meta:
        model = InventoryItem
        fields = [
            "id",
            "event",
            "category",
            "category_name",
            "description",
            "quantity",
            "direction",
            "photo",
            "logged_by",
            "logged_by_email",
            "note",
            "created_at",
        ]
        read_only_fields = ["logged_by", "created_at"]


class OppgaveSlotSerializer(serializers.ModelSerializer):
    """Admin-facing CRUD for the (vakt, oppgave) combinations an admin
    curates -- see OppgaveSlot and OppgaveSlotViewSet. skill_name alongside
    the id, same reasoning as ShiftConflictSerializer's shift_a_title/
    shift_b_title -- avoids a second lookup in the admin dashboard."""

    skill_name = serializers.CharField(source="skill.name", read_only=True)
    is_flexible = serializers.BooleanField(source="skill.is_flexible", read_only=True)
    shift_title = serializers.CharField(source="shift.title", read_only=True)
    signup_count = serializers.IntegerField(read_only=True)
    assigned_count = serializers.IntegerField(read_only=True)
    is_full = serializers.BooleanField(read_only=True)
    leaders = UserSerializer(many=True, read_only=True)
    leader_ids = serializers.PrimaryKeyRelatedField(
        source="leaders",
        queryset=User.objects.all(),
        many=True,
        write_only=True,
        required=False,
    )
    is_led_by_viewer = serializers.SerializerMethodField()
    profile_minimum = serializers.SerializerMethodField()
    profile_target = serializers.SerializerMethodField()

    class Meta:
        model = OppgaveSlot
        fields = [
            "id",
            "event",
            "shift",
            "shift_title",
            "skill",
            "skill_name",
            "is_flexible",
            "capacity",
            "min_count",
            "profile_minimum",
            "profile_target",
            "signup_count",
            "assigned_count",
            "is_full",
            "leaders",
            "leader_ids",
            "is_led_by_viewer",
        ]
        read_only_fields = ["event"]

    def _profile_needs(self, obj):
        # What the vakt's profile asks of this oppgave, ignoring the slot's own min_count.
        # The table is read once per event, not once per slot.
        cache = self.context.setdefault("_standards", {})
        if obj.event_id not in cache:
            cache[obj.event_id] = table(obj.event)
        row = cache[obj.event_id].get((obj.shift.profile, obj.skill_id))
        return row.minimum if row else None, row.target if row else None

    def get_profile_minimum(self, obj):
        return self._profile_needs(obj)[0]

    def get_profile_target(self, obj):
        return self._profile_needs(obj)[1]

    def get_is_led_by_viewer(self, obj):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            return False
        return any(leader.pk == user.pk for leader in obj.leaders.all())


class ShiftSignupSerializer(serializers.ModelSerializer):
    shift = ShiftSerializer(read_only=True)
    oppgave_slot = OppgaveSlotSerializer(read_only=True)
    user = UserSerializer(read_only=True)

    class Meta:
        model = ShiftSignup
        fields = [
            "id",
            "shift",
            "oppgave_slot",
            "user",
            "has_relevant_experience",
            "experience_notes",
            "created_at",
        ]
        read_only_fields = fields


class EventCheckInSerializer(serializers.ModelSerializer):
    user = UserSerializer(read_only=True)

    class Meta:
        model = EventCheckIn
        fields = ["id", "event", "user", "date", "checked_in_at"]
        read_only_fields = fields


class AssignmentSerializer(serializers.ModelSerializer):
    shift = ShiftSerializer(read_only=True)
    oppgave_slot = OppgaveSlotSerializer(read_only=True)
    user = UserSerializer(read_only=True)
    confirmed_by = UserSerializer(read_only=True)

    class Meta:
        model = Assignment
        fields = ["id", "shift", "oppgave_slot", "user", "confirmed_by", "confirmed_at"]
        read_only_fields = fields


class CommendationSerializer(serializers.ModelSerializer):
    """Internal-only -- see Commendation. event/oppgave_slot/flagged_by are
    derived server-side from the Assignment and the requester, never taken
    from the client; the client only says who (user) and on which vakt
    (shift), plus an optional note."""

    user_email = serializers.CharField(source="user.email", read_only=True)
    user_name = serializers.SerializerMethodField()
    flagged_by_email = serializers.CharField(source="flagged_by.email", read_only=True, default=None)
    shift_title = serializers.CharField(source="shift.title", read_only=True)
    skill_name = serializers.CharField(source="oppgave_slot.skill.name", read_only=True, default=None)

    class Meta:
        model = Commendation
        fields = [
            "id",
            "event",
            "user",
            "user_email",
            "user_name",
            "shift",
            "shift_title",
            "oppgave_slot",
            "skill_name",
            "flagged_by",
            "flagged_by_email",
            "note",
            "created_at",
        ]
        read_only_fields = ["event", "oppgave_slot", "flagged_by", "created_at"]

    def get_user_name(self, obj):
        return f"{obj.user.first_name} {obj.user.last_name}".strip()


class RatingSerializer(serializers.ModelSerializer):
    """Internal-only -- see Rating. event/oppgave_slot/rated_by are derived
    server-side from the Assignment and the requester; the client says who
    (user), on which vakt (shift), the level, and the note."""

    user_email = serializers.CharField(source="user.email", read_only=True)
    user_name = serializers.SerializerMethodField()
    rated_by_email = serializers.CharField(source="rated_by.email", read_only=True, default=None)
    shift_title = serializers.CharField(source="shift.title", read_only=True)
    skill_name = serializers.CharField(source="oppgave_slot.skill.name", read_only=True, default=None)

    class Meta:
        model = Rating
        fields = [
            "id",
            "event",
            "user",
            "user_email",
            "user_name",
            "shift",
            "shift_title",
            "oppgave_slot",
            "skill_name",
            "rated_by",
            "rated_by_email",
            "level",
            "note",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["event", "oppgave_slot", "rated_by", "created_at", "updated_at"]
        # Uniqueness is checked in RatingViewSet.perform_create (rated_by is
        # server-derived, so DRF can't build the validator from the body).
        validators = []

    def get_user_name(self, obj):
        return f"{obj.user.first_name} {obj.user.last_name}".strip()

    def validate(self, attrs):
        # On a partial update only some fields are present -- fall back to
        # the stored values so "Bekymring needs a note" holds either way.
        instance = self.instance
        level = attrs.get("level", instance.level if instance else None)
        note = attrs.get("note", instance.note if instance else "")
        note = (note or "").strip()
        if "note" in attrs:
            attrs["note"] = note
        if level == Rating.LEVEL_BEKYMRING and not note:
            raise serializers.ValidationError({"note": "A note is required when the rating is Bekymring."})
        return attrs
