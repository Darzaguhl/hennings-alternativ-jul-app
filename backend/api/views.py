import base64
import datetime
import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Prefetch, Q, Sum
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, permissions, status, viewsets
from rest_framework.decorators import action, api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView

from . import decisions
from .checkin import choose_vakt, is_closed, running_or_today, window
from .live import current_shift, live, running_now
from .leader_grid import leader_grid
from . import door_screen, plan_link, publishing
from . import notices
from . import photos
from .storage_errors import storing
from . import matserv
from . import rehearsal as rehearsal_module
from . import feedback as feedback_module
from . import history as history_module
from . import venue_map
from . import hotel as hotel_rooms
from . import signup_log
from . import drives
from .choices import choice_numbers
from . import ready as ready_module
from . import work as work_module
from . import todo as todo_module
from .ai import AIError, run_task
from .ai.providers import PROVIDERS as AI_PROVIDERS
from .ai.providers.openai_compatible import check_base_url
from .ai.tasks import TASKS as AI_TASKS
from .checkin_code import current as current_code, is_valid as is_valid_code
from .erasure import ErasureError, erase_user
from .help import HelpError, send as send_help
from . import floor
from . import incidents
from . import wall
from .push import valid_token
from .staffing import NO_NEEDS, oppgave_counts, standing_by_shift, volunteer_counts
from .placement import board, overview, suggest, taken_part
from .privacy import sees_everyone, visible_ids
from .profile import volunteer_profile
from .standing import STATUS_NO_SHOW, attendance_records, compute_standings
from .volunteer_import import ImportFileError, import_volunteers
from .email import send_access_removed_email, send_invite_email, send_password_setup_email
from .models import (
    VaktDecision,
    DriveStop,
    HotelRequest,
    AbsenceExcuse,
    Assignment,
    Commendation,
    Rating,
    StandingOverride,
    DoorScreen,
    Dish,
    FoodOrder,
    Kitchen,
    MatScreen,
    ServingStation,
    Event,
    EventCheckIn,
    FloorRequest,
    HelpRequest,
    Incident,
    Invite,
    PlacementFeedback,
    PushDevice,
    InventoryCategory,
    InventoryItem,
    Membership,
    Message,
    OppgaveSlot,
    PasswordSetupToken,
    Shift,
    ShiftConflict,
    ShiftSignup,
    SignupNote,
    Skill,
    StaffingStandard,
    X1Signup,
)
from .serializers import (
    AcceptInviteSerializer,
    AssignmentSerializer,
    CommendationSerializer,
    RatingSerializer,
    EmailTokenObtainPairSerializer,
    EventSerializer,
    InventoryCategorySerializer,
    InventoryItemSerializer,
    InvitePreviewSerializer,
    InviteSerializer,
    MeSerializer,
    MembershipSerializer,
    OppgaveSlotSerializer,
    PasswordSetupPreviewSerializer,
    PublicEventSerializer,
    RegisterSerializer,
    RequestPasswordSetupSerializer,
    SetPasswordSerializer,
    ShiftConflictSerializer,
    ShiftSerializer,
    ShiftSignupSerializer,
    SkillSerializer,
    PublicSkillSerializer,
    UserAdminNoteSerializer,
    UserSerializer,
    X1SignupSerializer,
)
from .throttling import (
    DoorScreenRateThrottle,
    WallScreenRateThrottle,
    MatScreenRateThrottle,
    FeedbackRateThrottle,
    PlanLinkRateThrottle,
    InventoryIdentifyRateThrottle,
    LoginAccountRateThrottle,
    LoginRateThrottle,
    PasswordSetupConfirmRateThrottle,
    PasswordSetupEmailRateThrottle,
    PasswordSetupRequestRateThrottle,
    RegisterRateThrottle,
)


# How many have signed up and been placed, worked out in the same query as the vakt or
# oppgave (see Shift.signup_count), so a list doesn't ask the database once per row.
_COUNTS = {
    "n_signups": Count("signups", distinct=True),
    "n_assignments": Count("assignments", distinct=True),
}


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def public_event(request):
    """Unauthenticated: the current event + its oppgaver, for the public
    website signup page. Deliberately a separate, minimal endpoint rather
    than opening up EventViewSet/ShiftViewSet -- those embed full volunteer
    profiles (emails) in participants/leaders, which must stay private."""

    event = (
        Event.objects.filter(is_active=True)
        .prefetch_related(
            # The counts come with the rows, not one query for each vakt and oppgave.
            Prefetch("shifts", queryset=Shift.objects.annotate(**_COUNTS)),
            "shift_conflicts",
            Prefetch("oppgave_slots", queryset=OppgaveSlot.objects.select_related("skill").annotate(**_COUNTS)),
        )
        .first()
    )
    if not event:
        return Response({"detail": "No event configured yet."}, status=status.HTTP_404_NOT_FOUND)
    context = {"request": request, "vakt_counts": volunteer_counts(event), "oppgave_counts": oppgave_counts(event)}
    return Response(PublicEventSerializer(event, context=context).data)


@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([DoorScreenRateThrottle])
def door_screen_code(request):
    """What a screen at the entrance shows. Authorised by its own secret link, sent as
    `Authorization: DoorScreen <token>`, and nothing else: it is not a login."""
    scheme, _, raw = request.headers.get("Authorization", "").partition(" ")
    screen = door_screen.lookup(raw.strip()) if scheme == "DoorScreen" else None
    if screen is None:
        return Response(
            {"detail": "Skjermen er koblet fra eller utløpt. Be en ansvarlig om en ny lenke.", "code": "screen_inactive"},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    now = timezone.now()
    if screen.last_seen_at is None or now - screen.last_seen_at > datetime.timedelta(seconds=60):
        DoorScreen.objects.filter(pk=screen.pk).update(last_seen_at=now)
    reply = Response(
        {"event": {"title": screen.event.title}, "screen_expires_at": screen.expires_at, **current_code(screen.event)}
    )
    reply["Cache-Control"] = "no-store"
    return reply


@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([WallScreenRateThrottle])
def wall_screen_feed(request):
    """What a wall screen shows: counts only, no names (see wall.py). Authorised by its own secret link,
    sent as `Authorization: WallScreen <token>`, and nothing else: it is not a login."""
    scheme, _, raw = request.headers.get("Authorization", "").partition(" ")
    screen = door_screen.lookup(raw.strip(), DoorScreen.KIND_WALL) if scheme == "WallScreen" else None
    if screen is None:
        return Response(
            {"detail": "Skjermen er koblet fra eller utløpt. Be en ansvarlig om en ny lenke.", "code": "screen_inactive"},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    now = timezone.now()
    if screen.last_seen_at is None or now - screen.last_seen_at > datetime.timedelta(seconds=60):
        DoorScreen.objects.filter(pk=screen.pk).update(last_seen_at=now)
    reply = Response({**wall.build(screen.event, now), "screen_expires_at": screen.expires_at})
    reply["Cache-Control"] = "no-store"
    return reply


_MAT_INACTIVE = {
    "detail": "Skjermen er koblet fra eller utløpt. Be en ansvarlig om en ny lenke.",
    "code": "screen_inactive",
}


def _mat_screen(request):
    """The MatServ screen this request comes from, by `Authorization: MatScreen <token>`; none if the link is
    unknown, expired or cut off."""
    scheme, _, raw = request.headers.get("Authorization", "").partition(" ")
    screen = matserv.lookup(raw.strip()) if scheme == "MatScreen" else None
    if screen is not None:
        now = timezone.now()
        if screen.last_seen_at is None or now - screen.last_seen_at > datetime.timedelta(seconds=30):
            MatScreen.objects.filter(pk=screen.pk).update(last_seen_at=now)
    return screen


def _mat_reply(screen):
    reply = Response(matserv.feed(screen))
    reply["Cache-Control"] = "no-store"
    return reply


@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([MatScreenRateThrottle])
def mat_screen_feed(request):
    """What a MatServ tablet shows now. Authorised by its own secret link and nothing else: not a login."""
    screen = _mat_screen(request)
    if screen is None:
        return Response(_MAT_INACTIVE, status=status.HTTP_401_UNAUTHORIZED)
    return _mat_reply(screen)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([MatScreenRateThrottle])
def mat_screen_order(request):
    """A serving station asks for more of a dish: POST {dish}."""
    screen = _mat_screen(request)
    if screen is None:
        return Response(_MAT_INACTIVE, status=status.HTTP_401_UNAUTHORIZED)
    if screen.role != MatScreen.ROLE_SERVING:
        return Response({"detail": "Denne skjermen kan ikke bestille."}, status=status.HTTP_403_FORBIDDEN)
    dish = Dish.objects.filter(pk=request.data.get("dish") or 0, event=screen.event).first()
    if dish is None:
        return Response({"detail": "Retten finnes ikke."}, status=status.HTTP_404_NOT_FOUND)
    try:
        matserv.place(screen.station, dish)
    except matserv.MatError as err:
        return Response({"detail": str(err)}, status=status.HTTP_400_BAD_REQUEST)
    return _mat_reply(screen)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([MatScreenRateThrottle])
def mat_screen_act(request, order_id, action):
    """One tap on an order: the station cancels its own, the kitchen says it is ready, the runner says delivered.
    Each screen may only do its own role's tap, and only on its own orders."""
    screen = _mat_screen(request)
    if screen is None:
        return Response(_MAT_INACTIVE, status=status.HTTP_401_UNAUTHORIZED)
    allowed = {"cancel": MatScreen.ROLE_SERVING, "ready": MatScreen.ROLE_KITCHEN, "deliver": MatScreen.ROLE_RUNNER}
    if action not in allowed or screen.role != allowed[action]:
        return Response({"detail": "Denne skjermen kan ikke gjøre det."}, status=status.HTTP_403_FORBIDDEN)
    order = FoodOrder.objects.select_related("dish").filter(pk=order_id, event=screen.event).first()
    if order is None or (screen.station_id and order.station_id != screen.station_id) or (
        screen.kitchen_id and order.dish.kitchen_id != screen.kitchen_id
    ):
        return Response({"detail": "Bestillingen finnes ikke."}, status=status.HTTP_404_NOT_FOUND)
    try:
        matserv.ACTIONS[action](order)
    except matserv.MatError as err:
        return Response({"detail": str(err)}, status=status.HTTP_409_CONFLICT)
    return _mat_reply(screen)


def _plan_link(request):
    scheme, _, raw = request.headers.get("Authorization", "").partition(" ")
    return plan_link.lookup(raw.strip()) if scheme == "PlanLink" else None


def _with_work(event, placements):
    """Each told placement with the arbeidspakker the volunteer is part of on that vakt."""
    work = work_module.for_volunteer(event, placements)
    return [{**placement, "work": work.get(placement["shift"], [])} for placement in placements]


_PLAN_EXPIRED = {
    "detail": "Lenken er utløpt eller ugyldig. Bruk lenken i den nyeste e-posten du fikk, eller skriv til post@alternativjul.no.",
    "code": "plan_link_invalid",
}


@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([PlanLinkRateThrottle])
def my_plan(request):
    """«Min plan», for the page the placement e-mail links to. Authorised by the secret link in it, sent as
    `Authorization: PlanLink <token>`, and nothing else: it is not a login. Shows only that person's own
    published placements, never who leads them."""
    link = _plan_link(request)
    if link is None:
        return Response(_PLAN_EXPIRED, status=status.HTTP_401_UNAUTHORIZED)
    reply = Response(
        {
            "event": {"title": link.event.title, "volunteer_info": link.event.volunteer_info},
            "first_name": link.user.first_name,
            "placements": _with_work(link.event, publishing.told(link.event, link.user)),
            "hotel": hotel_rooms.mine(link.user),
            "drives": drives.mine(link.event, link.user),
        }
    )
    reply["Cache-Control"] = "no-store"
    return reply


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([PlanLinkRateThrottle])
def my_plan_feedback(request):
    """POST {shift, message} from «Min plan»: feedback on a placement they were told, as from the app."""
    link = _plan_link(request)
    if link is None:
        return Response(_PLAN_EXPIRED, status=status.HTTP_401_UNAUTHORIZED)
    if feedback_module.over_the_daily_limit(link.event, link.user):
        return Response({"detail": "Du har sendt mange meldinger i dag. Prøv igjen i morgen."}, status=status.HTTP_429_TOO_MANY_REQUESTS)
    created, problem = feedback_module.submit(link.event, link.user, request.data.get("shift"), request.data.get("message"))
    if problem:
        return Response({"detail": problem}, status=status.HTTP_400_BAD_REQUEST)
    return Response({"id": created.pk}, status=status.HTTP_201_CREATED)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([PlanLinkRateThrottle])
def my_plan_drive_stop(request):
    """POST {stop, done} from «Min plan»: tick off a stop on a kjøreliste you are on."""
    link = _plan_link(request)
    if link is None:
        return Response(_PLAN_EXPIRED, status=status.HTTP_401_UNAUTHORIZED)
    stop_id = str(request.data.get("stop", ""))
    runs = drives.visible_to(link.user).filter(event=link.event)
    stop = DriveStop.objects.filter(pk=stop_id, run__in=runs).first() if stop_id.isdigit() else None
    if stop is None:
        return Response({"detail": "Fant ikke stoppet på en kjøreliste du står på."}, status=status.HTTP_404_NOT_FOUND)
    drives.tick(stop, link.user, bool(request.data.get("done")))
    return Response(drives.stop_view(stop))


def _hotel_request(request, user, event):
    """The person's «Trenger du hotell?»: GET what can be asked and what is, PUT {nights, note}, DELETE to withdraw."""
    if request.method == "PUT":
        problem = hotel_rooms.save_request(user, event, request.data.get("nights"), request.data.get("note"))
        if problem:
            return Response({"detail": problem}, status=status.HTTP_400_BAD_REQUEST)
    elif request.method == "DELETE" and event is not None:
        HotelRequest.objects.filter(user=user, event=event).delete()
    return Response(hotel_rooms.request_state(user, event))


@api_view(["GET", "PUT", "DELETE"])
@permission_classes([permissions.IsAuthenticated])
def my_hotel_request(request):
    return _hotel_request(request, request.user, hotel_rooms.active_event())


@api_view(["GET", "PUT", "DELETE"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([PlanLinkRateThrottle])
def my_plan_hotel_request(request):
    """The same from «Min plan», for someone without the app."""
    link = _plan_link(request)
    if link is None:
        return Response(_PLAN_EXPIRED, status=status.HTTP_401_UNAUTHORIZED)
    return _hotel_request(request, link.user, link.event)


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def signup_overview(request):
    """GET ?event=: everyone's signups for an arrangement, however they came in. Admins and eiere."""
    events = Event.objects.filter(pk=request.query_params["event"]) if request.query_params.get("event", "").isdigit() else Event.objects.filter(is_active=True)
    event = events.first()
    if event is None:
        return Response([])
    if not event.can_run(request.user):
        return Response({"detail": "Only an admin can see the signups."}, status=status.HTTP_403_FORBIDDEN)
    return Response(signup_log.everyone(event))


def _signup_event(request, value):
    """The arrangement meant, and the refusal if this user may not handle its signups."""
    event = Event.objects.filter(pk=value).first() if str(value).isdigit() else None
    if event is None:
        return None, Response({"detail": "Fant ikke arrangementet."}, status=status.HTTP_404_NOT_FOUND)
    if not event.can_run(request.user):
        return None, Response({"detail": "Only an admin can handle the signups."}, status=status.HTTP_403_FORBIDDEN)
    return event, None


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def signup_decide(request):
    """POST {event, user, shifts: [id], action: approve|deny|cancel, message}. Admins and eiere."""
    event, refused = _signup_event(request, request.data.get("event"))
    if refused:
        return refused
    action_name = request.data.get("action")
    shifts = request.data.get("shifts")
    user_id = request.data.get("user")
    answers = (decisions.RELEASE, decisions.KEEP)
    if action_name not in (decisions.APPROVE, decisions.DENY, decisions.CANCEL, *answers):
        return Response({"detail": "Ukjent handling."}, status=status.HTTP_400_BAD_REQUEST)
    if not isinstance(shifts, list) or not shifts or not all(isinstance(i, int) for i in shifts):
        return Response({"detail": "Velg minst én vakt."}, status=status.HTTP_400_BAD_REQUEST)
    volunteer = User.objects.filter(pk=user_id, deleted_at__isnull=True).first() if isinstance(user_id, int) else None
    if volunteer is None:
        return Response({"detail": "Fant ikke personen."}, status=status.HTTP_404_NOT_FOUND)
    message = str(request.data.get("message") or "")[:2000]
    handle = decisions.answer_request if action_name in answers else decisions.decide
    return Response({"changed": handle(event, volunteer, shifts, action_name, message, request.user)})


@api_view(["PUT"])
@permission_classes([permissions.IsAuthenticated])
def signup_note(request):
    """PUT {event, user, comment}: the planners' internal comment. Empty removes it."""
    event, refused = _signup_event(request, request.data.get("event"))
    if refused:
        return refused
    user_id = request.data.get("user")
    volunteer = User.objects.filter(pk=user_id, deleted_at__isnull=True).first() if isinstance(user_id, int) else None
    if volunteer is None:
        return Response({"detail": "Fant ikke personen."}, status=status.HTTP_404_NOT_FOUND)
    comment = str(request.data.get("comment") or "").strip()[:4000]
    if comment:
        SignupNote.objects.update_or_create(event=event, user=volunteer, defaults={"comment": comment, "updated_by": request.user})
    else:
        SignupNote.objects.filter(event=event, user=volunteer).delete()
    return Response({"comment": comment})


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def my_hotel(request):
    """The signed-in person's own hotel rooms, for their profile."""
    return Response(hotel_rooms.mine(request.user))


@api_view(["POST", "DELETE"])
@permission_classes([permissions.IsAuthenticated])
def push_token(request):
    """The app tells us which phone to send this person's notifications to
    (POST {token, platform}), and takes it back on logout (DELETE {token})."""
    token = request.data.get("token")
    if not valid_token(token):
        return Response({"detail": "Ugyldig push-token."}, status=status.HTTP_400_BAD_REQUEST)
    if request.method == "DELETE":
        PushDevice.objects.filter(user=request.user, token=token).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    platform = str(request.data.get("platform") or "")[:20]
    PushDevice.objects.update_or_create(token=token, defaults={"user": request.user, "platform": platform})
    return Response(status=status.HTTP_204_NO_CONTENT)


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def public_skills(request):
    """Unauthenticated: the catalogue of oppgaver (roles like Kokk,
    Lydtekniker, Vaktleder) a volunteer can express interest in at
    signup, independent of which vakt/shift they pick. See public_event
    for why this is a separate minimal endpoint rather than opening up
    SkillViewSet."""

    skills = Skill.objects.all()
    return Response(PublicSkillSerializer(skills, many=True).data)


class EmailTokenObtainPairView(TokenObtainPairView):
    serializer_class = EmailTokenObtainPairSerializer
    throttle_classes = [LoginRateThrottle, LoginAccountRateThrottle]

User = get_user_model()


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def invite_preview(request, token):
    """Unauthenticated: what the accept-invite page shows before the person
    sets a password -- which role, which event, whether the link is still
    usable. Looked up by token in the URL, not authenticated, since the
    invitee has no account (or isn't logged in) yet."""

    invite = Invite.objects.select_related("event").filter(token=token).first()
    if not invite:
        return Response({"detail": "Invite not found."}, status=status.HTTP_404_NOT_FOUND)
    return Response(InvitePreviewSerializer(invite).data)


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def accept_invite(request):
    """Unauthenticated: set a password and redeem an invite token in one
    step. Reuses the existing User if the email already has an account
    (e.g. a passwordless volunteer signup being promoted to admin) rather
    than creating a duplicate -- this is the one path that sets a password
    on an already-existing account, which is why it's a dedicated endpoint
    rather than going through RegisterSerializer."""

    serializer = AcceptInviteSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    invite = serializer.invite
    password = serializer.validated_data["password"]

    with transaction.atomic():
        user = User.objects.filter(email__iexact=invite.email).first()
        if invite.role == Membership.ROLE_OWNER and _no_room_for_owner(invite.event, besides=user):
            return Response({"detail": TOO_MANY_OWNERS}, status=status.HTTP_400_BAD_REQUEST)
        if not user:
            user = User(username=invite.email, email=invite.email)
        user.set_password(password)
        user.save()
        Membership.objects.get_or_create(event=invite.event, user=user, role=invite.role)
        invite.accepted_at = timezone.now()
        invite.save(update_fields=["accepted_at"])

    refresh = RefreshToken.for_user(user)
    return Response(
        {
            "user": UserSerializer(user, context={"request": request}).data,
            "access": str(refresh.access_token),
            "refresh": str(refresh),
            "event": EventSerializer(invite.event, context={"request": request}).data,
        }
    )


class RegisterView(generics.CreateAPIView):
    """Public self-registration: email, optionally a password. Returns JWT
    tokens immediately so the caller (website or app) can go straight into
    signing up for oppgaver without a separate login step.

    Gated by the active event's signup window (Event.signups_open) -- if
    there's no active event, or its window is closed, registration is
    refused rather than silently creating an account nobody can act on
    yet.

    Registering without a password (the normal path -- the public website
    deliberately doesn't collect one) also emails a link to set one later,
    so the volunteer can log in to the mobile app instead of being stuck
    with the one-time JWT this response returns. See PasswordSetupToken."""

    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]
    throttle_classes = [RegisterRateThrottle]
    queryset = User.objects.all()

    def create(self, request, *args, **kwargs):
        event = Event.objects.filter(is_active=True).first()
        if not event:
            return Response({"detail": "No event configured yet."}, status=status.HTTP_404_NOT_FOUND)
        if not event.signups_open:
            return Response({"detail": "Signups are not open right now."}, status=status.HTTP_403_FORBIDDEN)

        serializer = self.get_serializer(data=request.data)
        # An e-mail that is already registered gets a code too, so the signup page can offer the way in.
        try:
            serializer.is_valid(raise_exception=True)
            user = serializer.save()
        except ValidationError as error:
            codes = error.get_codes()
            if isinstance(codes, dict) and "email_exists" in codes.get("email", []):
                return Response({**error.detail, "code": "email_exists"}, status=status.HTTP_400_BAD_REQUEST)
            raise

        if not user.has_usable_password():
            setup_token = PasswordSetupToken.objects.create(user=user)
            send_password_setup_email(setup_token)

        refresh = RefreshToken.for_user(user)
        return Response(
            {
                "user": MeSerializer(user, context={"request": request}).data,
                "access": str(refresh.access_token),
                "refresh": str(refresh),
            },
            status=status.HTTP_201_CREATED,
        )


@api_view(["GET"])
@permission_classes([permissions.AllowAny])
def password_setup_preview(request, token):
    """Unauthenticated: what the set-password page shows before the
    volunteer picks a password -- which email, whether the link is still
    usable. Same shape as invite_preview."""

    setup_token = PasswordSetupToken.objects.select_related("user").filter(token=token).first()
    if not setup_token:
        return Response({"detail": "Link not found."}, status=status.HTTP_404_NOT_FOUND)
    return Response(PasswordSetupPreviewSerializer(setup_token).data)


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@throttle_classes([PasswordSetupConfirmRateThrottle])
def set_password(request):
    """Unauthenticated: redeem a PasswordSetupToken and set a password in
    one step. Doesn't log the user in -- the whole point is they'll log in
    later from the mobile app, which is a separate device/session."""

    serializer = SetPasswordSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    setup_token = serializer.setup_token
    password = serializer.validated_data["password"]

    with transaction.atomic():
        user = setup_token.user
        user.set_password(password)
        user.save(update_fields=["password"])
        setup_token.used_at = timezone.now()
        setup_token.save(update_fields=["used_at"])

    return Response({"detail": "Password set. You can now log in with the app."})


@api_view(["POST"])
@permission_classes([permissions.AllowAny])
@throttle_classes([PasswordSetupRequestRateThrottle, PasswordSetupEmailRateThrottle])
def request_password_setup(request):
    """Unauthenticated: request a fresh password-setup/reset link, entered
    directly in the app (see the mobile app's set-password screen) instead
    of only ever being sent automatically at registration. Doubles as
    "forgot password" -- setting one for the first time and replacing one
    you've forgotten are the same operation here, so this issues a token
    regardless of whether the account already has a password.

    Always responds with the same generic message regardless of whether
    the email is registered or anything else about it -- otherwise this
    endpoint could be used to check which emails have accounts."""

    serializer = RequestPasswordSetupSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    email = serializer.validated_data["email"]

    user = User.objects.filter(email__iexact=email).first()
    if user:
        setup_token = PasswordSetupToken.objects.create(user=user)
        send_password_setup_email(setup_token)

    return Response({"detail": "If an account exists for that email, a link has been sent."})


MAX_VOLUNTEER_IMPORT_BYTES = 5 * 1024 * 1024

def _has_room(slot):
    return slot.capacity is None or slot.assigned_count < slot.capacity


def _neediest_first(slots):
    """Oppgave slots ordered by how empty they are (share of places filled);
    ones with no stated capacity come after those that still need people."""

    def sort_key(slot):
        filled = slot.assigned_count / slot.capacity if slot.capacity else 1.0
        return (filled, slot.assigned_count, slot.skill.name)

    return sorted(slots, key=sort_key)


def _rank_candidates(signups):
    """Order a user's candidate ShiftSignups for a day, best suggestion first.

    Critical shifts with a confirmed "yes" on relevant experience sort ahead
    of ones with an unconfirmed/"no" answer. Then an oppgave with room before
    a full one, the person's own priority (first choice first, «hva som helst»
    last), and at last whichever is most understaffed. The admin always has
    final say via EventViewSet.assign.
    """
    numbers = choice_numbers(signups)

    def sort_key(signup):
        shift = signup.shift
        oppgave_slot = signup.oppgave_slot
        if shift.is_critical:
            if signup.has_relevant_experience is True:
                experience_score = 0
            elif signup.has_relevant_experience is None:
                experience_score = 1
            else:
                experience_score = 2
        else:
            experience_score = 0

        if oppgave_slot.capacity is not None:
            urgency = oppgave_slot.capacity - oppgave_slot.assigned_count
        else:
            urgency = float("inf")

        return (experience_score, urgency <= 0, numbers.get(signup.pk, len(signups) + 1), urgency)

    return sorted(signups, key=sort_key)


def _incident_kinds():
    """What a hendelse can be about."""
    return [{"value": value, "label": text} for value, text in Incident.KIND_CHOICES]


def _as_id(value):
    """An id from a request body, or None (which finds nothing) when it isn't a number."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _can_view_pool(event, user) -> bool:
    if event.is_checkin_staff(user):
        return True
    return OppgaveSlot.objects.filter(event=event, leaders=user).exists()


def _is_any_event_admin(user) -> bool:
    """Admin notes on a User aren't scoped to one event -- the org runs one
    event at a time in practice -- so this checks admin/owner status on any
    event rather than requiring an event in the URL.

    Deliberately Membership-only, same as Event.is_owner/is_admin --
    created_by carries no permission weight (see
    OwnershipEnforcementRegressionTests.test_created_by_alone_grants_no_permissions).
    It used to also treat "created this event" as sufficient here, which
    combined with EventViewSet.perform_create being open to any
    authenticated user, meant anyone could self-escalate to "any event
    admin" by creating a throwaway event. perform_create is now gated by
    this same check, closing the loop."""

    if not user.is_authenticated:
        return False
    return Membership.objects.current().filter(user=user, role__in=[Membership.ROLE_OWNER, Membership.ROLE_ADMIN]).exists()


def _check_new_leaders(serializer, event):
    """Only ledere, admins and eiere can be made oppgaveleder. Call after the permission check."""
    leaders = serializer.validated_data.get("leaders")
    if not leaders:
        return
    had = set(serializer.instance.leaders.values_list("pk", flat=True)) if serializer.instance else set()
    allowed = set(Membership.objects.filter(event=event, role__in=Membership.LEADING_ROLES).values_list("user_id", flat=True))
    if any(u.pk not in had and u.pk not in allowed for u in leaders):
        raise ValidationError({"leader_ids": ["Bare ledere, koordinatorer, admin og eiere kan være oppgaveleder. Gi personen rollen «Leder» først."]})


def _runs_systems_anywhere(user) -> bool:
    """Eier, admin or koordinator of a current arrangement."""
    return user.is_authenticated and Membership.objects.current().filter(user=user, role__in=Membership.RUNNING_ROLES).exists()


def _runs_any_event(user) -> bool:
    """Holds any role above frivillig in a current arrangement."""
    return user.is_authenticated and Membership.objects.current().filter(user=user, role__in=Membership.LEADING_ROLES).exists()


TOO_MANY_OWNERS = f"Det kan bare være {Membership.MAX_OWNERS} eiere. Fjern en av dem først."


def _no_room_for_owner(event, *, besides=None, count_invites=False) -> bool:
    """Whether another eier would be one too many. Locks the event, so call inside a transaction."""
    Event.objects.select_for_update(no_key=True).get(pk=event.pk)
    owners = Membership.objects.filter(event=event, role=Membership.ROLE_OWNER)
    if besides is not None:
        owners = owners.exclude(user=besides)
    taken = owners.count()
    if count_invites:
        taken += sum(1 for i in Invite.objects.filter(event=event, role=Membership.ROLE_OWNER) if i.is_usable)
    return taken >= Membership.MAX_OWNERS


def _revoke_all_sessions_for(user) -> None:
    """Force a person's existing app/dashboard sessions to stop working,
    rather than leaving them valid until they happen to expire on their
    own (up to REFRESH_TOKEN_LIFETIME) -- a JWT is otherwise stateless and
    doesn't care that the role it was issued under just got revoked. Used
    when an owner/admin role is removed (see remove_membership); relies on
    SIMPLE_JWT's ROTATE_REFRESH_TOKENS, which is what makes every issued
    refresh token show up in OutstandingToken in the first place."""

    for outstanding in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=outstanding)


@transaction.atomic
def _resolve_checkin(event, user, performed_by, shift=None):
    """Check `user` in to a vakt and try to resolve a single Assignment
    automatically. Without `shift` the vakt is chosen by the clock (see
    checkin.choose_vakt).

    Returns a dict describing the outcome. Never raises for the expected
    "nothing to resolve yet" / "ambiguous" cases — those become pool
    entries for an admin to resolve via EventViewSet.assign.
    """

    shift = shift or choose_vakt(event, user)
    if shift is None:
        EventCheckIn.objects.get_or_create(event=event, user=user, date=timezone.localdate(), shift=None)
        return {"status": "pending_pool", "reason": "no_candidates", "shift": None, "candidates": []}

    # One placement at a time per vakt, so two arrivals can't both take the last place.
    Shift.objects.select_for_update(no_key=True).get(pk=shift.pk)
    _, arrived_now = EventCheckIn.objects.get_or_create(
        user=user, shift=shift, defaults={"event": event, "date": shift.date}
    )

    planned = Assignment.objects.filter(user=user, shift=shift).select_related("oppgave_slot__skill").first()
    if planned:
        return {
            "status": "assigned" if arrived_now else "already_assigned",
            "shift": shift,
            "oppgave": planned.oppgave_slot.skill.name,
        }

    candidates = list(
        decisions.approved_only(ShiftSignup.objects.filter(user=user, shift=shift)).select_related(
            "shift", "oppgave_slot", "oppgave_slot__skill"
        )
    )

    if not candidates:
        return {"status": "pending_pool", "reason": "no_candidates", "shift": shift, "candidates": []}

    # Auto-resolve only when there's exactly one candidate on this vakt.
    # "Hva som helst" is never auto-assigned: the point is that someone picks
    # what they should do.
    only = candidates[0].oppgave_slot
    if len(candidates) == 1 and not shift.is_critical and not only.skill.is_flexible and _has_room(only):
        Assignment.objects.create(oppgave_slot=only, user=user, confirmed_by=performed_by)
        return {"status": "assigned", "shift": shift, "oppgave": only.skill.name}

    return {"status": "pending_pool", "reason": "needs_admin_review", "shift": shift, "candidates": candidates}


def _checkin_response(attendee, result, request):
    attendee_payload = UserSerializer(attendee, context={"request": request}).data
    shift = result["shift"]
    payload = {
        "status": result["status"],
        "user": attendee_payload,
        "shift": ShiftSerializer(shift, context={"request": request}).data if shift else None,
    }
    status_code = status.HTTP_200_OK
    where = f" til {shift.title}" if shift else ""
    payload["oppgave"] = result.get("oppgave")

    if result["status"] == "already_assigned":
        payload["message"] = f"Allerede sjekket inn{where}. Skal til {result['oppgave']}."
    elif result["status"] == "assigned":
        payload["message"] = f"Sjekket inn{where}. Skal til {result['oppgave']}."
        status_code = status.HTTP_201_CREATED
    else:  # pending_pool
        payload["candidates"] = ShiftSignupSerializer(result["candidates"], many=True, context={"request": request}).data
        if result["reason"] == "no_candidates":
            payload["message"] = f"Sjekket inn{where}. Ikke påmeldt — venter i poolen."
        else:
            payload["message"] = f"Sjekket inn{where}. Venter i poolen på en oppgave."
        status_code = status.HTTP_202_ACCEPTED

    return Response(payload, status=status_code)


@api_view(["GET"])
@permission_classes([permissions.IsAuthenticated])
def oppgave_history(request):
    """Cross-event history: for each distinct oppgave (Skill), across every
    event regardless of which one is active, how many people signed up vs.
    how many actually ended up assigned (i.e. showed up and were placed) --
    summed across every vakt that oppgave was offered on that year.

    Grouped by skill via OppgaveSlot, not by shift title -- shift titles
    are per-vakt ("Vakt 5"), not per-oppgave, so grouping by them used to
    conflate every oppgave offered on same-numbered vakter across different
    years instead of tracking the oppgave itself.

    The gap between signups and assigned is no-shows -- signing up doesn't
    mean showing up, so only placements the person turned up for count (see
    placement.taken_part). An øvelse is left out altogether. fill_rate is
    assigned/signups; oversubscription_factor is its inverse, i.e. roughly how many signups to accept per
    seat you actually want filled, based on history. Only meaningful once
    a few years of real data exist -- with one or two, it's a rough
    starting point, not a forecast."""

    if not _runs_systems_anywhere(request.user):
        return Response({"detail": "Only an admin can view this."}, status=status.HTTP_403_FORBIDDEN)

    slots = OppgaveSlot.objects.filter(event__is_rehearsal=False).select_related("event", "skill").annotate(
        signup_total=Count("signups", distinct=True),
        assigned_total=Count(
            "assignments", filter=Q(assignments__in=taken_part(Assignment.objects.all())), distinct=True
        ),
    )

    groups: dict = {}
    for slot in slots:
        key = slot.skill_id
        year = slot.event.year_label
        entry = groups.setdefault(
            key, {"title": slot.skill.name, "years": {}, "total_signups": 0, "total_assigned": 0}
        )
        yearly = entry["years"].setdefault(year, {"signups": 0, "assigned": 0})
        yearly["signups"] += slot.signup_total
        yearly["assigned"] += slot.assigned_total
        entry["total_signups"] += slot.signup_total
        entry["total_assigned"] += slot.assigned_total

    results = []
    for entry in groups.values():
        fill_rate = entry["total_assigned"] / entry["total_signups"] if entry["total_signups"] else None
        results.append(
            {
                "title": entry["title"],
                "years": [
                    {"year": year, "signups": v["signups"], "assigned": v["assigned"]}
                    for year, v in sorted(entry["years"].items())
                ],
                "total_signups": entry["total_signups"],
                "total_assigned": entry["total_assigned"],
                "fill_rate": round(fill_rate, 3) if fill_rate is not None else None,
                "oversubscription_factor": round(1 / fill_rate, 2) if fill_rate else None,
            }
        )

    results.sort(key=lambda r: r["title"].lower())
    return Response(results)


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_serializer_class(self):
        # list/retrieve is already restricted (see get_queryset) to either
        # your own record or a roster-viewing admin/staff/leader -- either
        # way, contact details are appropriate here. update/partial_update
        # is included too -- perform_update already restricts writes to
        # "your own profile only," so this just lets a volunteer actually
        # edit their own contact fields (the returning-login-then-resubmit
        # flow on the signup page PATCHes here). Nested UserSerializer
        # usages elsewhere (shift participants/pool/assignments) stay on
        # the plain minimal serializer regardless.
        if self.action in ("list", "retrieve", "me", "update", "partial_update"):
            return MeSerializer
        return UserSerializer

    def get_queryset(self):
        # Who sees whom is decided in privacy.py: everyone for eier, admin and
        # koordinator, their own team for leaders, otherwise only yourself.
        # Filtering (rather than refusing) keeps /api/users/<own id>/ working.
        queryset = super().get_queryset()
        if self.action == "list":
            # For participation_years: all the placements at once, not one look-up per person.
            queryset = queryset.prefetch_related(
                Prefetch("assignments", queryset=taken_part(Assignment.objects.select_related("event")), to_attr="taken_part")
            )
        if self.action in ("list", "retrieve", "profile") and not sees_everyone(self.request):
            return queryset.filter(pk__in=visible_ids(self.request))
        if self.action == "list":
            # Erased people are only an anonymous trace of what happened, not part of the roster.
            queryset = queryset.filter(deleted_at__isnull=True)
            # The invented people of an øvelse only show when it is the one being looked at.
            if self.request.query_params.get("rehearsal") != "1":
                queryset = queryset.exclude(email__iendswith="@" + rehearsal_module.DOMAIN)
        return queryset

    def list(self, request, *args, **kwargs):
        # The check-in search. Anyone may turn up at the door, so whoever works it is given every name and
        # e-mail, and nothing more about them (see privacy.py).
        if request.query_params.get("door") == "1" and _runs_any_event(request.user):
            people = User.objects.filter(deleted_at__isnull=True)
            if request.query_params.get("rehearsal") != "1":
                people = people.exclude(email__iendswith="@" + rehearsal_module.DOMAIN)
            return Response(list(people.order_by("pk").values("id", "email", "first_name", "last_name")))
        return super().list(request, *args, **kwargs)

    def perform_update(self, serializer):
        if serializer.instance != self.request.user:
            raise PermissionDenied("You can only update your own profile.")
        serializer.save()

    def perform_destroy(self, instance):
        if instance != self.request.user and not _is_any_event_admin(self.request.user):
            raise PermissionDenied("You can only delete your own account.")
        photos.remove(instance)
        instance.delete()

    @action(detail=True, methods=["post", "delete"], url_path="photo")
    def photo(self, request, pk=None):
        """Your own profile picture: POST it as `photo`, DELETE to take it away. An admin may take
        someone else's away, never put one there. Who sees it is decided in privacy.py."""
        person = self.get_object()
        own = person.pk == request.user.pk
        if request.method == "DELETE":
            if not (own or _is_any_event_admin(request.user)):
                raise PermissionDenied("Du kan bare fjerne ditt eget bilde.")
            photos.remove(person)
            return Response(status=status.HTTP_204_NO_CONTENT)
        if not own:
            raise PermissionDenied("Du kan bare laste opp ditt eget bilde.")
        upload = request.FILES.get("photo")
        if upload is None:
            return Response({"detail": "Velg et bilde."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            photos.save(person, upload)
        except photos.PhotoError as err:
            return Response({"detail": str(err)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"photo": photos.url(person, request)})

    @action(detail=False, methods=["post"], url_path="me/delete")
    def delete_me(self, request):
        """«Slett konto»: POST {confirm: "SLETT"} erases the signed-in person's details (see
        api/erasure.py). What happened -- attendance, placements -- stays, anonymously."""
        if request.data.get("confirm") != "SLETT":
            return Response({"detail": "Skriv SLETT for å bekrefte."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            erase_user(request.user)
        except ErasureError as err:
            return Response({"detail": str(err)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path="erase")
    def erase(self, request, pk=None):
        """An admin erases a person's details, e.g. after a request by e-mail (GDPR). Same as
        «Slett konto» but for someone else; it can't be undone."""
        if not _is_any_event_admin(request.user):
            raise PermissionDenied("Only an admin can erase a volunteer.")
        person = get_object_or_404(User, pk=pk)
        try:
            erase_user(person)
        except ErasureError as err:
            return Response({"detail": str(err)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get"], url_path="profile")
    def profile(self, request, pk=None):
        """Everything about one volunteer in one place, as much of it as the
        viewer may see (see profile.py)."""

        person = self.get_object()
        is_admin = _runs_systems_anywhere(request.user)
        return Response(
            {
                "user": MeSerializer(person, context={"request": request}).data,
                # What they've said they'd like, e.g. from an imported list.
                "wishes": [s.name for s in person.skills.all() if not s.is_flexible],
                "events": volunteer_profile(person, request.user, is_admin=is_admin, is_staff=sees_everyone(request)),
                # Where they sleep is theirs and the planners' business, not every team leader's.
                "hotel": hotel_rooms.mine(person) if is_admin or person == request.user else [],
                "signup_history": signup_log.history(person) if is_admin or person == request.user else [],
            }
        )

    @action(detail=True, methods=["get"], url_path="feedback")
    def feedback(self, request, pk=None):
        """What this volunteer has written about their placements, newest first, for their profile: for eier,
        admin and koordinator, and only from arrangements they are that on."""
        events = Event.objects.filter(
            memberships__user=request.user, memberships__role__in=Membership.RUNNING_ROLES, is_rehearsal=False
        )
        if not events:
            return Response({"detail": "Bare eier, admin og koordinator kan se dette."}, status=status.HTTP_403_FORBIDDEN)
        items = PlacementFeedback.objects.filter(user=self.get_object(), event__in=events).select_related(
            "event", "user", "shift", "oppgave_slot__skill", "replied_by", "read_by"
        ).order_by("-created_at")
        return Response({"items": [feedback_module.as_dict(item) for item in items]})

    @action(detail=False, methods=["get"], url_path="me/messages")
    def my_messages(self, request):
        """«Beskjeder»: the newest messages sent to the signed-in person. Only one's own."""
        mine = Message.objects.filter(user=request.user)
        return Response({
            "unread": mine.filter(read_at__isnull=True).count(),
            "messages": [
                {
                    "id": m.pk, "title": m.title, "body": m.body, "kind": m.kind,
                    "created_at": m.created_at, "unread": m.read_at is None,
                }
                for m in mine.order_by("-id")[:100]
            ],
        })

    @action(detail=False, methods=["post"], url_path="me/messages/read")
    def read_my_messages(self, request):
        """One has seen the list: {up_to: id}, the newest shown, so that one arriving meanwhile stays new."""
        up_to = request.data.get("up_to")
        if type(up_to) is not int or not 0 < up_to < 2**62:
            return Response({"detail": "up_to må være et tall."}, status=status.HTTP_400_BAD_REQUEST)
        mine = Message.objects.filter(user=request.user, read_at__isnull=True)
        mine.filter(pk__lte=up_to).update(read_at=timezone.now())
        return Response({"unread": mine.count()})

    @action(detail=False, methods=["get"], url_path="me/history")
    def my_history(self, request):
        """«Julene dine»: one's own attended vakter and achievements (see api/history.py)."""
        return Response(history_module.history(request.user))

    @action(detail=False, methods=["get"], url_path="me")
    def me(self, request):
        serializer = self.get_serializer(request.user)
        return Response(serializer.data)

    @action(detail=True, methods=["get", "patch"], url_path="notes")
    def notes(self, request, pk=None):
        """Private admin notes about a volunteer (behavior, previous years,
        etc.) -- deliberately not on the regular User serializer, which the
        volunteer themselves can see via /me and which is embedded all over
        the API (shift participants, pool, leaders)."""

        if not _runs_systems_anywhere(request.user):
            return Response({"detail": "Only an event admin can view or edit notes."}, status=status.HTTP_403_FORBIDDEN)

        user = self.get_object()
        if request.method == "GET":
            return Response(UserAdminNoteSerializer(user).data)

        serializer = UserAdminNoteSerializer(user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class EventViewSet(viewsets.ModelViewSet):
    queryset = Event.objects.all().select_related("created_by")
    serializer_class = EventSerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        # Requires already being an admin/owner of an existing event (or
        # Django staff, for bootstrapping the very first event in a fresh
        # deployment via the Django admin) -- previously any authenticated
        # user could create an event and become its owner, which (via
        # _is_any_event_admin) was enough to self-escalate into reading and
        # editing every volunteer's private admin notes.
        # The creator becomes eier of the new arrangement, so only an eier may (or an admin would promote themselves).
        owns = Membership.objects.filter(
            user=self.request.user, role=Membership.ROLE_OWNER, event__is_rehearsal=False
        ).exists()
        if not (self.request.user.is_staff or owns):
            raise PermissionDenied("Bare en eier kan opprette et nytt arrangement.")
        event = serializer.save(created_by=self.request.user)
        Membership.objects.get_or_create(event=event, user=self.request.user, role=Membership.ROLE_OWNER)

    def perform_destroy(self, instance):
        if not instance.is_owner(self.request.user):
            raise PermissionDenied("Only an owner can delete this event.")
        if instance.is_rehearsal:
            rehearsal_module.remove(instance)  # also the invented people
            return
        instance.delete()

    def perform_update(self, serializer):
        if not self.get_object().is_admin(self.request.user):
            raise PermissionDenied("Only an admin can update this event.")
        announce = serializer.validated_data.pop("notify_volunteers", True)
        changes_times = bool({"checkin_opens_before", "checkin_closes_after"} & set(serializer.validated_data))
        with transaction.atomic():
            before = serializer.instance.volunteer_info
            times = notices.checkin_times(serializer.instance) if changes_times else {}
            event = serializer.save()
            if announce and event.is_active and changes_times:
                notices.event_checkin_changed(event, times)
            if announce and event.is_active and event.volunteer_info.strip() != before.strip():
                notices.info_changed(event)

    @action(detail=True, methods=["post"], url_path="activate")
    def activate(self, request, pk=None):
        """Make this the one active event -- deactivates every other event
        in the same transaction, since exactly one is ever active."""

        event = self.get_object()
        if not event.is_owner(request.user):
            raise PermissionDenied("Only an owner can activate an event.")
        if event.is_rehearsal:
            return Response(
                {"detail": "En øvelse kan ikke gjøres aktiv: nettsiden og appen skal aldri vise den."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        with transaction.atomic():
            Event.objects.exclude(pk=event.pk).filter(is_active=True).update(is_active=False)
            event.is_active = True
            event.save(update_fields=["is_active"])
        return Response(EventSerializer(event, context={"request": request}).data)

    @action(detail=False, methods=["post"], url_path="rehearsal")
    @transaction.atomic
    def start_rehearsal(self, request):
        """«Start en øvelse»: a practice event with invented volunteers around now (see rehearsal.py). One at a time.
        Any admin may start one; the people who run the real event get the same roles in it."""
        if not (request.user.is_staff or _is_any_event_admin(request.user)):
            raise PermissionDenied("Only an admin can start an øvelse.")
        User.objects.select_for_update(no_key=True).get(pk=request.user.pk)  # a double click makes one øvelse
        current = rehearsal_module.existing()
        if current:
            return Response(
                {"detail": "Det finnes allerede en øvelse.", "id": current.pk}, status=status.HTTP_409_CONFLICT
            )
        event = rehearsal_module.build(request.user)
        return Response(EventSerializer(event, context={"request": request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="rehearsal/restart")
    def restart_rehearsal(self, request, pk=None):
        """«Start på nytt»: throw the øvelse away and make a fresh one around the time it is now."""
        event = self.get_object()
        if not event.is_rehearsal:
            return Response({"detail": "Dette er ikke en øvelse."}, status=status.HTTP_400_BAD_REQUEST)
        if not event.is_owner(request.user):
            raise PermissionDenied("Only an owner can start the øvelse over.")
        fresh = rehearsal_module.start_over(event, request.user)
        return Response(EventSerializer(fresh, context={"request": request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="deactivate")
    def deactivate(self, request, pk=None):
        event = self.get_object()
        if not event.is_owner(request.user):
            raise PermissionDenied("Only an owner can deactivate an event.")
        event.is_active = False
        event.save(update_fields=["is_active"])
        return Response(EventSerializer(event, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="checkin")
    def checkin(self, request, pk=None):
        """Check in a volunteer for today; resolves automatically when the
        person has exactly one non-critical oppgave signed up for today,
        otherwise they're added to the pool for admin assignment.

        Check-in staff pick someone (`user_id`), e.g. from the dashboard's
        Innsjekk list for someone without a phone. Volunteers check themselves
        in with the code at the door: see self_checkin."""

        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only check-in staff can check in attendees."}, status=status.HTTP_403_FORBIDDEN)

        user_id = request.data.get("user_id")
        if not user_id:
            return Response({"detail": "user_id is required"}, status=status.HTTP_400_BAD_REQUEST)
        attendee = get_object_or_404(User, pk=user_id)

        shift = None
        if request.data.get("shift_id"):
            shift = get_object_or_404(Shift, pk=request.data["shift_id"], event=event)
            # Today's vakter, or last night's: the same days check-in covers.
            if shift.date < timezone.localdate() - datetime.timedelta(days=1) or shift.date > timezone.localdate():
                return Response(
                    {"detail": "Man kan bare sjekke inn til dagens vakter."}, status=status.HTTP_400_BAD_REQUEST
                )

        result = _resolve_checkin(event, attendee, performed_by=request.user, shift=shift)
        return _checkin_response(attendee, result, request)

    @action(detail=True, methods=["post"], url_path="checkin/remove")
    def remove_checkin(self, request, pk=None):
        """Undo a check-in -- a mis-scan, or someone leaving before being
        assigned to anything. Only removes today's (or a given date's)
        arrival record; never touches ShiftSignup/Assignment history, so
        the person can be checked back in later without losing their
        candidate signups."""

        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only check-in staff can remove a check-in."}, status=status.HTTP_403_FORBIDDEN)

        user_id = request.data.get("user_id")
        if not user_id:
            return Response({"detail": "user_id is required"}, status=status.HTTP_400_BAD_REQUEST)

        date_param = request.data.get("date")
        if date_param:
            try:
                target_date = datetime.date.fromisoformat(date_param)
            except ValueError:
                return Response({"detail": "date must be YYYY-MM-DD"}, status=status.HTTP_400_BAD_REQUEST)
        else:
            target_date = timezone.localdate()

        checkins = EventCheckIn.objects.filter(event=event, user_id=user_id)
        if request.data.get("shift_id"):
            checkins = checkins.filter(shift_id=request.data["shift_id"])
        else:
            checkins = checkins.filter(date=target_date)
        deleted, _ = checkins.delete()
        if not deleted:
            return Response({"detail": "No check-in found for that user on that date."}, status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path="import-volunteers")
    def import_volunteers(self, request, pk=None):
        """POST multipart {file, dry_run?}: bring in volunteers who signed up
        elsewhere (see volunteer_import.py). Admin only. With dry_run=true
        nothing is saved."""

        event = self.get_object()
        if not event.can_run(request.user):
            return Response({"detail": "Only an admin can import volunteers."}, status=status.HTTP_403_FORBIDDEN)

        upload = request.FILES.get("file")
        if not upload:
            raise ValidationError({"file": "Velg en Excel- eller CSV-fil."})
        if not upload.name.lower().endswith((".xlsx", ".csv")):
            raise ValidationError({"file": "Filen må være .xlsx eller .csv."})
        if upload.size > MAX_VOLUNTEER_IMPORT_BYTES:
            raise ValidationError({"file": "Filen er for stor (maks 5 MB)."})
        dry_run = str(request.data.get("dry_run", "")).lower() in ("1", "true", "yes")
        try:
            report = import_volunteers(event, upload, dry_run=dry_run)
        except ImportFileError as err:
            raise ValidationError({"file": str(err)})
        return Response(report)

    @action(detail=True, methods=["get"], url_path="arrivals")
    def arrivals(self, request, pk=None):
        """Per vakt: who is expected, how many have arrived and who is still
        missing. For the people running the door. Without a date it is
        today's vakter, and last night's while it is still going.

        Expected on a vakt: an approved signup, a place on it, or leading an
        oppgave there. `here` (everyone checked in, walk-ins too), `waiting`
        (signed up, not yet approved) and the check-in window let the door see
        where the person in front of them belongs."""

        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only check-in staff can see arrivals."}, status=status.HTTP_403_FORBIDDEN)

        date_param = request.query_params.get("date")
        try:
            date = datetime.date.fromisoformat(date_param) if date_param else timezone.localdate()
        except ValueError:
            return Response({"detail": "date must be YYYY-MM-DD"}, status=status.HTTP_400_BAD_REQUEST)

        shifts = running_or_today(event) if not date_param else list(event.shifts.filter(date=date))
        shifts.sort(key=lambda s: (s.date, s.start_time, s.title))
        arrived = set(EventCheckIn.objects.filter(shift__in=shifts).values_list("shift_id", "user_id"))
        signups = ShiftSignup.objects.filter(shift__in=shifts)
        by_shift = {}

        def expect(shift_id, user):
            return by_shift.setdefault(shift_id, {}).setdefault(user.pk, (user, []))[1]

        for signup in decisions.approved_only(signups).select_related("user", "oppgave_slot__skill"):
            expect(signup.shift_id, signup.user).append(signup.oppgave_slot.skill.name)
        # Placed by hand or leading there: on the vakt with or without a signup of their own.
        for placed in Assignment.objects.filter(shift__in=shifts).select_related("user", "oppgave_slot__skill"):
            oppgaver = expect(placed.shift_id, placed.user)
            if not oppgaver:
                oppgaver.append(placed.oppgave_slot.skill.name)
        for slot in OppgaveSlot.objects.filter(shift__in=shifts).select_related("skill").prefetch_related("leaders"):
            for leader in slot.leaders.all():
                expect(slot.shift_id, leader).append(f"Leder {slot.skill.name}")
        signed_up = set(signups.values_list("shift_id", "user_id"))

        minimums = standing_by_shift(event)
        vakter = []
        for shift in shifts:
            people = by_shift.get(shift.pk, {})
            missing = [
                {
                    "user": user.pk,
                    "email": user.email,
                    "name": f"{user.first_name} {user.last_name}".strip(),
                    "oppgaver": oppgaver,
                }
                for user_id, (user, oppgaver) in people.items()
                if (shift.pk, user_id) not in arrived
            ]
            missing.sort(key=lambda p: (p["name"] or p["email"]).lower())
            opens, closes = window(shift)
            vakter.append(
                {
                    "shift": shift.pk,
                    "title": shift.title,
                    "start_time": shift.start_time,
                    "end_time": shift.end_time,
                    "minimum": minimums.get(shift.pk, NO_NEEDS)["minimum"],
                    "expected": len(people),
                    "arrived": len(people) - len(missing),
                    "closed": is_closed(shift),
                    "missing": missing,
                    "opens": opens.isoformat(),
                    "closes": closes.isoformat(),
                    "here": sorted(user_id for shift_id, user_id in arrived if shift_id == shift.pk),
                    "waiting": sorted(
                        user_id for shift_id, user_id in signed_up if shift_id == shift.pk and user_id not in people
                    ),
                }
            )
        return Response({"date": date.isoformat(), "vakter": vakter})

    @action(detail=True, methods=["get"], url_path="live")
    def live(self, request, pk=None):
        """The vakter running now (`running`, two when they overlap; the next one when none is), or the one
        named by ?shift=, as stations, with the list of hendelser. Staff see every vakt; an oppgave leader
        only the vakter where they lead something."""
        event = self.get_object()
        runs_the_door = event.is_checkin_staff(request.user)
        shifts = list(event.shifts.all())
        if not runs_the_door:
            shifts = [s for s in shifts if s.is_led_by(request.user)]
            if not shifts:
                return Response({"detail": "Only staff or an oppgave leader can see this."}, status=403)
        shifts.sort(key=lambda s: (s.date, s.start_time))
        asked = request.query_params.get("shift")
        if asked:
            shift = next((s for s in shifts if str(s.pk) == asked), None)
            if shift is None:
                return Response({"detail": "Fant ikke vakten."}, status=status.HTTP_404_NOT_FOUND)
        else:
            shift = current_shift(shifts)
        shown = [shift] if asked else running_now(shifts)
        figures = {s.pk: live(s, request.user, runs_the_door=runs_the_door, request=request) for s in shown}
        now = timezone.now()
        earlier = [s for s in shifts if s.pk not in figures and window(s)[1] < now]
        return Response(
            {
                "shifts": [{"id": s.pk, "title": s.title, "date": s.date} for s in shifts],
                "live": figures[shift.pk] if shift else None,
                "running": [figures[s.pk] for s in shown],
                "log": incidents.log(shown, request.user, runs_the_door=runs_the_door, earlier=earlier),
                "incident_kinds": _incident_kinds(),
            }
        )

    @action(detail=True, methods=["get"], url_path="my-schedule")
    def my_schedule(self, request, pk=None):
        """The viewer's own day and signups: whether they've checked in today,
        which oppgaver they signed up for and which they've been given. Only
        ever their own."""

        event = self.get_object()
        today = timezone.localdate()

        def entry(row):
            slot = row.oppgave_slot
            return {
                "slot": slot.pk,
                "shift": slot.shift_id,
                "shift_title": slot.shift.title,
                "date": slot.shift.date,
                "start_time": slot.shift.start_time,
                "end_time": slot.shift.end_time,
                "meal_start": slot.shift.meal_start,
                "meal_end": slot.shift.meal_end,
                "meal_note": slot.shift.meal_note,
                "skill_name": slot.skill.name,
                "is_flexible": slot.skill.is_flexible,
            }

        arrived_on = set(
            EventCheckIn.objects.filter(event=event, user=request.user).values_list("shift_id", flat=True)
        )

        def mine(model):
            return (
                model.objects.filter(event=event, user=request.user)
                .select_related("oppgave_slot__shift", "oppgave_slot__skill")
                .prefetch_related("oppgave_slot__leaders")
                .order_by("date", "oppgave_slot__shift__start_time", "oppgave_slot__skill__name")
            )

        def leaders_of(row):
            """Who leads this oppgave on this vakt, by name only (never contact
            details), and never yourself."""
            names = [
                f"{u.first_name} {u.last_name}".strip()
                for u in row.oppgave_slot.leaders.all()
                if u.pk != request.user.pk
            ]
            return sorted(n for n in names if n)

        def leader_cards(row):
            """The same people, with their picture if they have one."""
            cards = [
                {"name": f"{u.first_name} {u.last_name}".strip(), "photo": photos.url(u, request)}
                for u in row.oppgave_slot.leaders.all()
                if u.pk != request.user.pk
            ]
            return sorted((c for c in cards if c["name"]), key=lambda c: c["name"])

        # The vakt a check-in would be for now, if it is one of theirs.
        current = choose_vakt(event, request.user)
        if current and not (
            ShiftSignup.objects.filter(user=request.user, shift=current).exists()
            or Assignment.objects.filter(user=request.user, shift=current).exists()
        ):
            current = None
        chosen = sorted(
            mine(ShiftSignup),
            key=lambda s: (s.date, s.oppgave_slot.shift.start_time, s.oppgave_slot.skill.is_flexible, s.created_at, s.pk),
        )
        numbers = choice_numbers(chosen)
        answered = decisions.statuses(event=event, user=request.user)
        arrivals = EventCheckIn.objects.filter(event=event, user=request.user)
        arrival = arrivals.filter(shift=current).first() if current else arrivals.filter(date=today).first()
        return Response(
            {
                "date": today,
                "volunteer_info": event.volunteer_info,
                "map": venue_map.available(event, request.user),
                # The film for volunteers is a file on the website, so the app plays the same one.
                "video_url": f"{settings.WEBSITE_URL.rstrip('/')}/video/frivillig.mp4",
                "current_shift": {"id": current.pk, "title": current.title} if current else None,
                "checked_in_at": arrival.checked_in_at if arrival else None,
                "signups": [
                    {**entry(s), "choice": numbers.get(s.pk), "approval": answered.get((s.user_id, s.shift_id), "approved")}
                    for s in chosen
                ],
                "assignments": [
                    # Checked in is the same as at the station, unless the event asks for more.
                    # Who leads it is told only to someone who has checked in for the vakt: this
                    # list is limited to those, signups never carry it.
                    {
                        **entry(a),
                        "on_station": a.on_station_at is not None or not event.station_checkin,
                        "leaders": leaders_of(a),
                        "leader_cards": leader_cards(a),
                        "instructions": a.oppgave_slot.skill.instructions,
                        "color": a.oppgave_slot.skill.color,
                    }
                    for a in mine(Assignment)
                    if a.shift_id in arrived_on
                ],
                "station_checkin": event.station_checkin,
                # Whether leaving a vakt is a request, and the requests still waiting for an answer.
                "cancel_needs_approval": event.cancel_needs_approval,
                "cancel_requests": {
                    row.shift_id: {"message": row.cancel_reason, "at": row.cancel_requested_at}
                    for row in VaktDecision.objects.filter(
                        event=event, user=request.user, cancel_requested_at__isnull=False
                    )
                },
                # How many have signed up for each vakt, or null when the event doesn't show it.
                "vakt_counts": volunteer_counts(event),
                "vakt_counts_mode": event.vakt_counts_mode,
                "oppgave_counts": oppgave_counts(event),
                # What they were told when the plan was published, for vakter still to come that they
                # haven't checked in to. Not the live plan, which is a draft until it is published.
                "planned": publishing.told(event, request.user, exclude_shifts=arrived_on),
            }
        )

    @action(detail=True, methods=["get"], url_path="attendance")
    def attendance(self, request, pk=None):
        """Day by day and vakt by vakt: who signed up, who actually arrived and
        who didn't -- the record behind "no-show" in volunteer standing. Admin
        only. Check-in is expected every day, so a past signup with no
        check-in is a no-show unless an admin has excused it (see
        attendance_excuse)."""

        event = self.get_object()
        if not event.can_run(request.user):
            return Response({"detail": "Only an admin can see attendance."}, status=status.HTTP_403_FORBIDDEN)

        records = attendance_records([event.pk])
        users = User.objects.in_bulk({r["user"] for r in records})
        order = {"no_show": 0, "excused": 1, "upcoming": 2, "attended": 3, "walk_in": 4}

        by_date = {}
        for rec in records:
            person = users[rec["user"]]
            by_date.setdefault(rec["date"], []).append(
                {
                    "user": rec["user"],
                    "shift": rec["shift"],
                    "shift_title": rec["shift_title"],
                    "user_email": person.email,
                    "user_name": f"{person.first_name} {person.last_name}".strip(),
                    "status": rec["status"],
                    "oppgaver": rec["oppgaver"],
                    "assigned": rec["assigned"],
                    "excuse_note": rec["excuse_note"],
                }
            )

        days = []
        for date in sorted(by_date):
            people = sorted(
                by_date[date],
                key=lambda p: (p["shift_title"] or "", order[p["status"]], (p["user_name"] or p["user_email"]).lower()),
            )
            days.append(
                {
                    "date": date.isoformat(),
                    "checked_in": sum(1 for p in people if p["status"] in ("attended", "walk_in")),
                    "signed_up": sum(1 for p in people if p["status"] != "walk_in"),
                    "no_shows": sum(1 for p in people if p["status"] == STATUS_NO_SHOW),
                    "excused": sum(1 for p in people if p["status"] == "excused"),
                    "people": people,
                }
            )
        return Response({"event": event.pk, "days": days})

    @action(detail=True, methods=["post", "delete"], url_path="attendance/excuse")
    def attendance_excuse(self, request, pk=None):
        """Excuse (POST) or un-excuse (DELETE) one absence so it stops
        counting against the volunteer's standing.

        POST {user_id, date, note?} excuses one person's absence on that
        day; POST {date, all: true, note?} excuses every current no-show on
        that day (e.g. a day check-in wasn't run). Only a real, unexcused
        no-show can be excused -- nothing is recorded for someone who
        attended, withdrew, or is still upcoming. DELETE {user_id, date}
        takes the excuse back. Admin only."""

        event = self.get_object()
        if not event.can_run(request.user):
            return Response({"detail": "Only an admin can excuse an absence."}, status=status.HTTP_403_FORBIDDEN)

        try:
            date = datetime.date.fromisoformat(str(request.data.get("date")))
        except ValueError:
            return Response({"detail": "date must be YYYY-MM-DD"}, status=status.HTTP_400_BAD_REQUEST)

        shift_id = request.data.get("shift") or None
        if shift_id is not None:
            shift_id = get_object_or_404(Shift, pk=shift_id, event=event).pk

        if request.method == "DELETE":
            excuses = AbsenceExcuse.objects.filter(event=event, user_id=request.data.get("user_id"), date=date)
            if shift_id and excuses.filter(shift_id=shift_id).exists():
                excuses = excuses.filter(shift_id=shift_id)
            deleted, _ = excuses.delete()
            if not deleted:
                return Response({"detail": "No excuse found for that person on that date."}, status=status.HTTP_404_NOT_FOUND)
            return Response(status=status.HTTP_204_NO_CONTENT)

        note = str(request.data.get("note") or "").strip()
        if len(note) > 300:
            return Response({"detail": "Keep the note under 300 characters."}, status=status.HTTP_400_BAD_REQUEST)

        absent = [
            (r["user"], r["shift"])
            for r in attendance_records([event.pk])
            if r["date"] == date and r["status"] == STATUS_NO_SHOW and shift_id in (None, r["shift"])
        ]
        if request.data.get("all"):
            targets = absent
        else:
            try:
                user_id = int(request.data.get("user_id"))
            except (TypeError, ValueError):
                return Response({"detail": "user_id is required"}, status=status.HTTP_400_BAD_REQUEST)
            targets = [t for t in absent if t[0] == user_id]
            if not targets:
                return Response(
                    {"detail": "That person has no unexcused absence on that date."}, status=status.HTTP_400_BAD_REQUEST
                )

        for user_id, shift in targets:
            AbsenceExcuse.objects.update_or_create(
                event=event,
                user_id=user_id,
                date=date,
                shift_id=shift,
                defaults={"note": note, "excused_by": request.user},
            )
        return Response({"excused": len(targets)})

    @action(detail=True, methods=["get"], url_path="checkin-code")
    def checkin_code(self, request, pk=None):
        """The code to show on the screen at the door. Only the people running the door can
        see it; it changes every half minute, so ask again before it runs out."""
        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only check-in staff can see the code."}, status=status.HTTP_403_FORBIDDEN)
        return Response(current_code(event))

    @action(detail=True, methods=["post"], url_path="checkin-code/refresh")
    def refresh_checkin_code(self, request, pk=None):
        """Make a new code now: every older one stops working at once. For a fixed code that was
        photographed or has been up too long; a rotating code seldom needs it."""
        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only check-in staff can make a new code."}, status=status.HTTP_403_FORBIDDEN)
        Event.objects.filter(pk=event.pk).update(checkin_code_version=F("checkin_code_version") + 1)
        event.refresh_from_db()
        return Response(current_code(event))

    @action(detail=True, methods=["get", "post"], url_path="door-screens")
    def door_screens(self, request, pk=None):
        """The screens at the entrance. GET lists the ones that are on; POST {label, hours} links a
        new one and returns its secret token once (it is not kept). See api/door_screen.py."""
        return self._screens(request, DoorScreen.KIND_DOOR)

    @action(detail=True, methods=["get", "post"], url_path="wall-screens")
    def wall_screens(self, request, pk=None):
        """The wall screens, linked the same way as the ones at the entrance."""
        return self._screens(request, DoorScreen.KIND_WALL)

    def _screens(self, request, kind):
        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only check-in staff can manage screens."}, status=status.HTTP_403_FORBIDDEN)
        if request.method == "POST":
            try:
                hours = int(request.data.get("hours", door_screen.DEFAULT_HOURS))
            except (TypeError, ValueError):
                hours = 0
            if not 1 <= hours <= door_screen.MAX_HOURS:
                return Response(
                    {"detail": f"Velg mellom 1 og {door_screen.MAX_HOURS} timer."}, status=status.HTTP_400_BAD_REQUEST
                )
            if door_screen.active(event, kind).count() >= door_screen.MAX_ACTIVE:
                return Response(
                    {"detail": "Det er mange skjermer koblet til. Koble fra noen først."}, status=status.HTTP_400_BAD_REQUEST
                )
            label = str(request.data.get("label") or "")
            screen, raw = door_screen.create(event, request.user, label=label, hours=hours, kind=kind)
            return Response(
                {"id": screen.pk, "label": screen.label, "token": raw, "expires_at": screen.expires_at},
                status=status.HTTP_201_CREATED,
            )
        return Response(
            [
                {
                    "id": s.pk, "label": s.label, "created_at": s.created_at,
                    "expires_at": s.expires_at, "last_seen_at": s.last_seen_at,
                }
                for s in door_screen.active(event, kind)
            ]
        )

    @action(detail=True, methods=["delete"], url_path=r"door-screens/(?P<screen_id>[0-9]+)")
    def disconnect_door_screen(self, request, pk=None, screen_id=None):
        """Cut a screen off: its link stops working at once."""
        return self._disconnect(request, screen_id, DoorScreen.KIND_DOOR)

    @action(detail=True, methods=["delete"], url_path=r"wall-screens/(?P<screen_id>[0-9]+)")
    def disconnect_wall_screen(self, request, pk=None, screen_id=None):
        return self._disconnect(request, screen_id, DoorScreen.KIND_WALL)

    def _disconnect(self, request, screen_id, kind):
        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only check-in staff can manage screens."}, status=status.HTTP_403_FORBIDDEN)
        screen = get_object_or_404(DoorScreen, pk=screen_id, event=event, kind=kind)
        if screen.revoked_at is None:
            screen.revoked_at = timezone.now()
            screen.save(update_fields=["revoked_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get"], url_path="matserv")
    def matserv_overview(self, request, pk=None):
        """MatServ for the dashboard: the layout, the open orders and the last delivered, and the screens on."""
        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only staff can see this."}, status=status.HTTP_403_FORBIDDEN)
        return Response(
            {
                "layout": matserv.layout(event),
                **matserv.overview(event),
                "screens": [
                    {
                        "id": s.pk, "role": s.role, "label": s.label, "title": matserv.screen_title(s),
                        "created_at": s.created_at, "expires_at": s.expires_at, "last_seen_at": s.last_seen_at,
                    }
                    for s in matserv.active_screens(event)
                ],
            }
        )

    @action(detail=True, methods=["put"], url_path="matserv/layout")
    def matserv_layout(self, request, pk=None):
        """PUT {kitchens, dishes, stations}: the whole layout. Admins only."""
        event = self.get_object()
        if not event.can_run(request.user):
            return Response({"detail": "Only an admin can change this."}, status=status.HTTP_403_FORBIDDEN)
        try:
            return Response(matserv.save_layout(event, request.data))
        except matserv.MatError as err:
            return Response({"detail": str(err)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=["post"], url_path="matserv/demo")
    def matserv_demo(self, request, pk=None):
        """Fill an empty layout with the starting one (Marmorsalen, Restauranten, two kitchens). Admins only."""
        event = self.get_object()
        if not event.can_run(request.user):
            return Response({"detail": "Only an admin can change this."}, status=status.HTTP_403_FORBIDDEN)
        try:
            return Response(matserv.load_demo(event), status=status.HTTP_201_CREATED)
        except matserv.MatError as err:
            return Response({"detail": str(err)}, status=status.HTTP_409_CONFLICT)

    @action(detail=True, methods=["post"], url_path="matserv/screens")
    def matserv_screens(self, request, pk=None):
        """Link a tablet: POST {role, station | kitchen, label, hours}. Returns its secret token once."""
        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only staff can manage screens."}, status=status.HTTP_403_FORBIDDEN)
        try:
            hours = int(request.data.get("hours", matserv.DEFAULT_HOURS))
        except (TypeError, ValueError):
            hours = 0
        if not 1 <= hours <= matserv.MAX_HOURS:
            return Response({"detail": f"Velg mellom 1 og {matserv.MAX_HOURS} timer."}, status=status.HTTP_400_BAD_REQUEST)
        if matserv.active_screens(event).count() >= matserv.MAX_ACTIVE:
            return Response({"detail": "Det er mange skjermer koblet til. Koble fra noen først."}, status=status.HTTP_400_BAD_REQUEST)
        role = request.data.get("role")
        if role not in dict(MatScreen.ROLE_CHOICES):
            return Response({"detail": "Velg hva skjermen er til."}, status=status.HTTP_400_BAD_REQUEST)
        station = ServingStation.objects.filter(pk=request.data.get("station") or 0, event=event).first()
        kitchen = Kitchen.objects.filter(pk=request.data.get("kitchen") or 0, event=event).first()
        try:
            screen, raw = matserv.create_screen(
                event, request.user, role, station=station, kitchen=kitchen, label=str(request.data.get("label") or ""), hours=hours
            )
        except matserv.MatError as err:
            return Response({"detail": str(err)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {"id": screen.pk, "title": matserv.screen_title(screen), "role": screen.role, "token": raw, "expires_at": screen.expires_at},
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["delete"], url_path=r"matserv/screens/(?P<screen_id>[0-9]+)")
    def matserv_disconnect(self, request, pk=None, screen_id=None):
        """Cut a tablet off: its link stops working at once."""
        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only staff can manage screens."}, status=status.HTTP_403_FORBIDDEN)
        screen = get_object_or_404(MatScreen, pk=screen_id, event=event)
        if screen.revoked_at is None:
            screen.revoked_at = timezone.now()
            screen.save(update_fields=["revoked_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path=r"matserv/orders/(?P<order_id>[0-9]+)/(?P<what>cancel|ready|deliver)")
    def matserv_order(self, request, pk=None, order_id=None, what=None):
        """Staff correct an order from the dashboard: cancel it, say it is ready, or say it is delivered."""
        event = self.get_object()
        if not event.is_checkin_staff(request.user):
            return Response({"detail": "Only staff can do this."}, status=status.HTTP_403_FORBIDDEN)
        order = get_object_or_404(FoodOrder, pk=order_id, event=event)
        try:
            matserv.ACTIONS[what](order)
        except matserv.MatError as err:
            return Response({"detail": str(err)}, status=status.HTTP_409_CONFLICT)
        return Response(matserv.order_json(order))

    @action(detail=True, methods=["post"], url_path="self-checkin")
    def self_checkin(self, request, pk=None):
        """The volunteer scans the code shown at the door: POST {code}. The code changes every
        half minute and is checked here (see checkin_code.py), so being logged in is not enough.
        The vakt is chosen by the clock and the person's own signups."""

        event = self.get_object()
        if not is_valid_code(event, request.data.get("code")):
            return Response(
                {"detail": "Koden er ugyldig eller utløpt. Skann koden på skjermen ved inngangen på nytt."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        now = timezone.localtime()
        shift = choose_vakt(event, request.user, now)
        if shift is not None and is_closed(shift, now):
            if not EventCheckIn.objects.filter(user=request.user, shift=shift).exists():
                return Response(
                    {
                        "detail": f"Innsjekkingen for {shift.title} er stengt. Snakk med en av lederne ved inngangen."
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
        result = _resolve_checkin(event, request.user, performed_by=request.user, shift=shift)
        return _checkin_response(request.user, result, request)

    @action(detail=True, methods=["get"], url_path="planning")
    def planning(self, request, pk=None):
        """Every vakt's progress, for the planning page's overview."""
        event = self.get_object()
        if not _can_view_pool(event, request.user):
            return Response({"detail": "Only staff or an oppgave leader can plan."}, status=status.HTTP_403_FORBIDDEN)
        return Response(overview(event))

    @action(detail=True, methods=["get"], url_path="leader-grid")
    def leaders_overview(self, request, pk=None):
        """Who leads which oppgave on which vakt, and how many vakter in a row
        each leader has. Staff and oppgave leaders may look; changing leaders
        stays an admin job (the oppgave slot's leader_ids)."""
        event = self.get_object()
        if not _can_view_pool(event, request.user):
            return Response({"detail": "Only staff or an oppgave leader can see this."}, status=status.HTTP_403_FORBIDDEN)
        return Response(leader_grid(event, request.user, can_edit=event.can_run(request.user), request=request))

    @action(detail=True, methods=["post"], url_path="help")
    def ask_for_help(self, request, pk=None):
        """«Hent hjelp»: POST {slot, needed, note} says an oppgave needs more people
        now. An oppgave leader may ask for their own oppgave, staff for any. One open
        request per oppgave: asking again changes it."""
        event = self.get_object()
        slot = get_object_or_404(
            OppgaveSlot.objects.select_related("skill", "shift"), pk=request.data.get("slot"), event=event
        )
        if slot.skill.is_flexible:
            return Response({"detail": "Velg en bestemt oppgave."}, status=status.HTTP_400_BAD_REQUEST)
        if not (event.can_run(request.user) or slot.is_led_by(request.user)):
            return Response({"detail": "Du kan bare hente hjelp til oppgaver du leder."}, status=status.HTTP_403_FORBIDDEN)
        try:
            needed = int(request.data.get("needed"))
        except (TypeError, ValueError):
            needed = 0
        if not 1 <= needed <= 50:
            return Response({"detail": "Si hvor mange du trenger (1–50)."}, status=status.HTTP_400_BAD_REQUEST)
        note = str(request.data.get("note") or "").strip()[:200]
        with transaction.atomic():
            OppgaveSlot.objects.select_for_update(no_key=True).get(pk=slot.pk)
            ask = HelpRequest.objects.filter(oppgave_slot=slot, closed_at__isnull=True).first()
            if ask is None:
                ask = HelpRequest(event=event, shift=slot.shift, oppgave_slot=slot, requested_by=request.user)
            else:
                # Asking again counts what has already been sent.
                needed += ask.moves.count()
            ask.needed, ask.note = needed, note
            ask.save()
        return Response({"id": ask.pk}, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path=r"help/(?P<request_id>[0-9]+)/send")
    def send_help(self, request, pk=None, request_id=None):
        """POST {user_id}: send that person to the oppgave that asked. An oppgave
        leader sends their own people; staff send anyone who is there, including
        those waiting with no oppgave."""
        event = self.get_object()
        ask = get_object_or_404(HelpRequest, pk=request_id, event=event)
        runs_the_door = event.can_run(request.user)
        if not (runs_the_door or ask.shift.is_led_by(request.user)):
            return Response({"detail": "Only staff or an oppgave leader can answer."}, status=status.HTTP_403_FORBIDDEN)
        user_id = request.data.get("user_id")
        if not isinstance(user_id, int):
            return Response({"detail": "user_id mangler."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            ask = send_help(ask, user_id, request.user, runs_the_door=runs_the_door)
        except HelpError as err:
            return Response({"detail": err.detail}, status=err.status)
        return Response({"sent": ask.moves.count(), "open": ask.is_open})

    @action(detail=True, methods=["post"], url_path=r"help/(?P<request_id>[0-9]+)/close")
    def close_help(self, request, pk=None, request_id=None):
        """Close a request: it's covered, or no longer needed. The oppgave's leader,
        whoever asked, or staff."""
        event = self.get_object()
        ask = get_object_or_404(HelpRequest, pk=request_id, event=event)
        if not (event.can_run(request.user) or ask.oppgave_slot.is_led_by(request.user)
                or ask.requested_by_id == request.user.pk):
            return Response({"detail": "Du kan ikke lukke denne."}, status=status.HTTP_403_FORBIDDEN)
        if ask.closed_at is None:
            ask.closed_at = timezone.now()
            ask.save(update_fields=["closed_at"])
        return Response({"open": False})

    @action(detail=True, methods=["get", "post"], url_path="floor")
    def floor_requests(self, request, pk=None):
        """«Pause», «Bytte oppgave» and «Bytte plass». GET: the viewer's own, for the vakter running now. POST {shift,
        kind: pause|swap|rotate, to_slot?, note?, mate?} asks; POST {shift, kind: pause, user_id} is a leader putting one of their
        people on pause."""
        event = self.get_object()
        if request.method == "GET":
            return Response(floor.mine(event, request.user))
        shift = get_object_or_404(Shift, pk=_as_id(request.data.get("shift")), event=event)
        try:
            if request.data.get("user_id") not in (None, ""):
                if request.data.get("kind") != FloorRequest.KIND_PAUSE:
                    raise floor.FloorError("En leder kan bare sette pause her.")
                made = floor.set_pause(event, request.user, shift, _as_id(request.data.get("user_id")))
            else:
                made = floor.ask(
                    event, request.user, shift, request.data.get("kind"),
                    to_slot_id=_as_id(request.data.get("to_slot")), note=str(request.data.get("note") or ""),
                    mate_id=_as_id(request.data.get("mate")),
                )
        except floor.FloorError as err:
            return Response({"detail": err.detail}, status=err.status)
        return Response({"id": made.pk, "status": made.status}, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path=r"floor/(?P<request_id>[0-9]+)/(?P<what>approve|later|deny|yes|no|seen|end)")
    def floor_answer(self, request, pk=None, request_id=None, what=None):
        """Answer a request (the leader: approve, later, deny; the one asked to change spot: yes, no, seen), or end
        it: see api/floor.py for who may do which."""
        event = self.get_object()
        asked = get_object_or_404(FloorRequest, pk=request_id, event=event)
        try:
            if what == "end":
                done = floor.end(asked, request.user)
            elif what in ("yes", "no"):
                done = floor.mate_answer(asked, request.user, what == "yes")
            elif what == "seen":
                done = floor.seen(asked, request.user)
            else:
                done = floor.answer(asked, request.user, what)
        except floor.FloorError as err:
            return Response({"detail": err.detail}, status=err.status)
        return Response({"id": done.pk, "status": done.status})

    @action(detail=True, methods=["get", "post"], url_path="incidents")
    def report_incident(self, request, pk=None):
        """GET: everything reported during the event, for Historikk (eier, admin and ledere).
        «Meld hendelse»: POST {shift, slot?, kind, text, urgent}. Anyone who can see that vakt on Live
        may report: staff, or a leader of an oppgave on it."""
        event = self.get_object()
        if request.method == "GET":
            if not event.can_run(request.user):
                return Response({"detail": "Bare eier, admin og koordinator kan se historikken."}, status=status.HTTP_403_FORBIDDEN)
            entries = incidents.log(list(event.shifts.all()), request.user, runs_the_door=True)
            return Response({"log": entries, "incident_kinds": _incident_kinds()})
        shift = get_object_or_404(Shift, pk=_as_id(request.data.get("shift")), event=event)
        if not (event.is_checkin_staff(request.user) or shift.is_led_by(request.user)):
            return Response({"detail": "Bare ledere kan melde hendelser på vakten."}, status=status.HTTP_403_FORBIDDEN)
        slot = None
        if request.data.get("slot") not in (None, ""):
            slot = get_object_or_404(OppgaveSlot, pk=_as_id(request.data.get("slot")), shift=shift)
        kind = request.data.get("kind")
        if kind not in dict(Incident.KIND_CHOICES):
            return Response({"detail": "Velg hva det gjelder."}, status=status.HTTP_400_BAD_REQUEST)
        text = str(request.data.get("text") or "").strip()
        if not text:
            return Response({"detail": "Skriv hva som har skjedd."}, status=status.HTTP_400_BAD_REQUEST)
        if len(text) > incidents.MAX_TEXT:
            return Response(
                {"detail": f"Teksten kan være på høyst {incidents.MAX_TEXT} tegn."}, status=status.HTTP_400_BAD_REQUEST
            )
        incident = Incident.objects.create(
            event=event, shift=shift, oppgave_slot=slot, reported_by=request.user, kind=kind, text=text,
            urgent=request.data.get("urgent") is True,
        )
        if incident.urgent:
            incidents.alert(incident)
        return Response({"id": incident.pk}, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get", "patch"], url_path="incident-alerts")
    def incident_alerts(self, request, pk=None):
        """Who gets a push for an urgent hendelse. GET the choice and how many each group reaches;
        PATCH {to: [keys]} to change it. Setup, so eiere and admins only."""
        event = self.get_object()
        if not event.is_admin(request.user):
            return Response({"detail": "Bare eiere og admin kan endre dette."}, status=status.HTTP_403_FORBIDDEN)
        if request.method == "PATCH":
            chosen = request.data.get("to")
            known = [value for value, _ in incidents.ALERT_GROUPS]
            if not isinstance(chosen, list) or any(value not in known for value in chosen):
                return Response({"detail": "Ukjent mottakergruppe."}, status=status.HTTP_400_BAD_REQUEST)
            event.incident_alert_to = [value for value in known if value in chosen]
            event.save(update_fields=["incident_alert_to"])
        return Response({"to": event.incident_alert_to, "groups": incidents.alert_groups(event)})

    @action(detail=True, methods=["post"], url_path=r"incidents/(?P<incident_id>[0-9]+)/handle")
    def handle_incident(self, request, pk=None, incident_id=None):
        """POST {resolution?}: the hendelse is dealt with. Staff, the reporter, or the oppgave's leader."""
        event = self.get_object()
        incident = get_object_or_404(Incident.objects.select_related("oppgave_slot"), pk=incident_id, event=event)
        if not incidents.may_handle(incident, request.user, runs_the_door=event.is_checkin_staff(request.user)):
            return Response({"detail": "Du kan ikke lukke denne."}, status=status.HTTP_403_FORBIDDEN)
        incidents.handle(incident, request.user, str(request.data.get("resolution") or "").strip())
        return Response({"open": False})

    @action(detail=True, methods=["get", "post"], url_path="feedback", throttle_classes=[FeedbackRateThrottle])
    def feedback(self, request, pk=None):
        """GET: the feedback queue, for the people running the planning (an oppgave leader sees what is about
        their own oppgaver). `?status=open` (the default) or `all`. POST {shift, message}: a volunteer comments
        on a vakt they have been told their placement on. If the event has an AI set up it sorts the comment
        in the background; a person reads every one."""
        event = self.get_object()
        if request.method == "POST":
            created, problem = feedback_module.submit(event, request.user, request.data.get("shift"), request.data.get("message"))
            if problem:
                return Response({"detail": problem}, status=status.HTTP_400_BAD_REQUEST)
            return Response({"id": created.pk}, status=status.HTTP_201_CREATED)
        if not _can_view_pool(event, request.user):
            return Response({"detail": "Only staff or an oppgave leader can read this."}, status=status.HTTP_403_FORBIDDEN)
        queryset = feedback_module.visible_to(event, request.user)
        if request.query_params.get("status", "open") != "all":
            queryset = queryset.filter(status=PlacementFeedback.STATUS_NEW)
        items = [feedback_module.as_dict(f) for f in queryset.distinct()]
        # Urgent ones first, then the oldest.
        items.sort(key=lambda i: (i["ai"]["urgency"] != "haster", i["created_at"]))
        return Response({"items": items, "open": feedback_module.visible_to(event, request.user).filter(status="new").distinct().count()})

    @action(detail=True, methods=["post"], url_path=r"feedback/(?P<feedback_id>[0-9]+)/handle")
    def handle_feedback(self, request, pk=None, feedback_id=None):
        """POST {status: handled | dismissed | new, note}: mark a piece of feedback as dealt with. Whoever may read
        it may do this."""
        event = self.get_object()
        if not _can_view_pool(event, request.user):
            return Response({"detail": "Only staff or an oppgave leader can do this."}, status=status.HTTP_403_FORBIDDEN)
        item = get_object_or_404(feedback_module.visible_to(event, request.user).distinct(), pk=feedback_id)
        new_status = request.data.get("status")
        if new_status not in (PlacementFeedback.STATUS_NEW, PlacementFeedback.STATUS_HANDLED, PlacementFeedback.STATUS_DISMISSED):
            return Response({"detail": "Ugyldig status."}, status=status.HTTP_400_BAD_REQUEST)
        feedback_module.handle(item, request.user, new_status, request.data.get("note"))
        return Response(feedback_module.as_dict(item))

    @action(detail=True, methods=["post"], url_path=r"feedback/(?P<feedback_id>[0-9]+)/read")
    def read_feedback(self, request, pk=None, feedback_id=None):
        """POST {auto}: tell the volunteer it has been read, once. `auto` is the dashboard saying it has just shown
        it, which only counts where the event asks for that and nobody has dealt with it. Whoever may read it
        may do this."""
        event = self.get_object()
        if not _can_view_pool(event, request.user):
            return Response({"detail": "Only staff or an oppgave leader can do this."}, status=status.HTTP_403_FORBIDDEN)
        item = get_object_or_404(feedback_module.visible_to(event, request.user).distinct(), pk=feedback_id)
        if not request.data.get("auto") or (event.feedback_auto_read and item.status == PlacementFeedback.STATUS_NEW):
            feedback_module.mark_read(item, request.user)
        return Response(feedback_module.as_dict(item))

    @action(detail=True, methods=["post"], url_path=r"feedback/(?P<feedback_id>[0-9]+)/reply")
    def reply_feedback(self, request, pk=None, feedback_id=None):
        """POST {message}: answer the volunteer, once. They get it by e-mail and in «Beskjeder», and the
        feedback is marked as dealt with. Whoever may read it may do this."""
        event = self.get_object()
        if not _can_view_pool(event, request.user):
            return Response({"detail": "Only staff or an oppgave leader can do this."}, status=status.HTTP_403_FORBIDDEN)
        item = get_object_or_404(feedback_module.visible_to(event, request.user).distinct(), pk=feedback_id)
        problem = feedback_module.reply(item, request.user, request.data.get("message"))
        if problem:
            return Response({"detail": problem}, status=status.HTTP_400_BAD_REQUEST)
        return Response(feedback_module.as_dict(item))

    @action(detail=True, methods=["get", "put"], url_path="ai")
    def ai_settings(self, request, pk=None):
        """Which AI the event uses, for the features that use one (see api/ai). Admins only. PUT {provider,
        model, base_url}. The keys are never here: they are in the server's environment, and this only says
        whether they are there."""
        event = self.get_object()
        if not event.is_admin(request.user):
            return Response({"detail": "Only an admin can see this."}, status=status.HTTP_403_FORBIDDEN)
        if request.method == "PUT":
            provider = request.data.get("provider", event.ai_provider)
            if provider != "off" and provider not in AI_PROVIDERS:
                return Response({"detail": "Ukjent AI-leverandør."}, status=status.HTTP_400_BAD_REQUEST)
            model = str(request.data.get("model", event.ai_model) or "").strip()[:100]
            base_url = str(request.data.get("base_url", event.ai_base_url) or "").strip()[:200]
            if provider != "off" and AI_PROVIDERS[provider].needs_base_url:
                if base_url:
                    try:
                        check_base_url(base_url)
                    except AIError as err:
                        return Response({"detail": err.message}, status=status.HTTP_400_BAD_REQUEST)
            else:
                base_url = ""
            event.ai_provider, event.ai_model, event.ai_base_url = provider, model, base_url
            fields = ["ai_provider", "ai_model", "ai_base_url"]
            if "signup_mail_mode" in request.data:
                mode = request.data["signup_mail_mode"]
                if mode not in dict(Event.SIGNUP_MAIL_CHOICES):
                    return Response({"detail": "Ukjent innstilling."}, status=status.HTTP_400_BAD_REQUEST)
                event.signup_mail_mode = mode
                fields.append("signup_mail_mode")
            event.save(update_fields=fields)
        since = timezone.now() - datetime.timedelta(days=30)
        usage = {}
        for row in event.ai_runs.filter(created_at__gte=since).values("task", "ok").annotate(
            n=Count("id"), tin=Sum("input_tokens"), tout=Sum("output_tokens")
        ):
            entry = usage.setdefault(row["task"], {"runs": 0, "failed": 0, "input_tokens": 0, "output_tokens": 0})
            entry["runs"] += row["n"]
            entry["failed"] += 0 if row["ok"] else row["n"]
            entry["input_tokens"] += row["tin"] or 0
            entry["output_tokens"] += row["tout"] or 0
        return Response(
            {
                "provider": event.ai_provider,
                "model": event.ai_model,
                "base_url": event.ai_base_url,
                "signup_mail_mode": event.signup_mail_mode,
                "providers": [
                    {
                        "key": p.key,
                        "label": p.label,
                        "default_model": p.default_model,
                        "needs_base_url": p.needs_base_url,
                        "configured": p.configured(),
                        "api_key_variable": p.api_key_variable,
                    }
                    for p in AI_PROVIDERS.values()
                ],
                "tasks": [
                    {"name": t.name, "title": t.title, "description": t.description, "data_sent": t.data_sent}
                    for t in AI_TASKS.values()
                    if t.name != "ping"
                ],
                "usage_30_days": usage,
            }
        )

    @action(detail=True, methods=["post"], url_path="ai/test")
    def ai_test(self, request, pk=None):
        """Try the chosen AI with a fixed harmless text (nothing from the system is sent)."""
        event = self.get_object()
        if not event.is_admin(request.user):
            return Response({"detail": "Only an admin can do this."}, status=status.HTTP_403_FORBIDDEN)
        started = time.monotonic()
        try:
            result = run_task(event, "ping", {})
        except AIError as err:
            return Response({"ok": False, "code": err.code, "message": err.message})
        return Response({"ok": True, "model": result.model, "ms": int((time.monotonic() - started) * 1000)})

    @action(detail=True, methods=["get"], url_path="todo")
    def todo(self, request, pk=None):
        """«Oversikt»: what needs doing now (numbers, most urgent first) and how the coming vakter stand.
        Admins and the door staff see the whole event, an oppgave leader only their own oppgaver."""
        event = self.get_object()
        if not todo_module.can_see(event, request.user):
            return Response({"detail": "Only staff or an oppgave leader can see this."}, status=status.HTTP_403_FORBIDDEN)
        return Response(todo_module.build(event, request.user))

    @action(detail=True, methods=["post"], url_path="work-packages/copy")
    def copy_work_packages(self, request, pk=None):
        """POST {from_event}: copy an earlier event's arbeidspakker (and their tasks) onto the vakter here with the
        same titles. Admins only. Nothing that was done comes along. Returns how many were copied and skipped."""
        event = self.get_object()
        if not event.can_run(request.user):
            return Response({"detail": "Only an admin can do this."}, status=status.HTTP_403_FORBIDDEN)
        source = get_object_or_404(Event, pk=request.data.get("from_event") or 0)
        if source.pk == event.pk:
            return Response({"detail": "Velg et annet arrangement."}, status=status.HTTP_400_BAD_REQUEST)
        if source.is_rehearsal and not event.is_rehearsal:
            return Response(
                {"detail": "En øvelse kan ikke brukes som mal for et ekte arrangement."}, status=status.HTTP_400_BAD_REQUEST
            )
        copied, skipped = work_module.copy_from(event, source)
        return Response({"copied": copied, "skipped": skipped})

    @action(detail=True, methods=["get"], url_path="ready")
    def ready(self, request, pk=None):
        """«Klar for arrangementet?»: a checklist of what has to be set up before the event runs. Admins only."""
        event = self.get_object()
        if not ready_module.can_see(event, request.user):
            return Response({"detail": "Only an admin can see this."}, status=status.HTTP_403_FORBIDDEN)
        return Response(ready_module.build(event))

    @action(detail=True, methods=["get"], url_path="placements/unpublished")
    def unpublished_placements(self, request, pk=None):
        """What «Publiser» would tell people now: how many new, changed and removed placements there are
        since the plan was last published, and how many people that is. Numbers only. For the people who
        run the planning (admins and the door staff), not leaders."""
        event = self.get_object()
        if not event.can_run(request.user):
            return Response({"detail": "Only staff can see this."}, status=status.HTTP_403_FORBIDDEN)
        new, changed, removed = publishing.diff(event)
        people = {c.user_id for c in new + changed + removed}
        last = event.placement_publications.first()
        return Response(
            {
                "new": len(new),
                "changed": len(changed),
                "removed": len(removed),
                "people": len(people),
                "last_published_at": last.published_at if last else None,
            }
        )

    @action(detail=True, methods=["post"], url_path="placements/publish")
    def publish_placements(self, request, pk=None):
        """«Publiser»: tell every volunteer whose placement is new, changed or removed since last time, by
        e-mail (and a notification for those with the app). Only the differences are sent."""
        event = self.get_object()
        if not event.can_run(request.user):
            return Response({"detail": "Only staff can publish."}, status=status.HTTP_403_FORBIDDEN)
        publication = publishing.publish(event, request.user)
        if publication is None:
            return Response({"detail": "Ingen endringer å publisere."}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {
                "new": publication.new_count,
                "changed": publication.changed_count,
                "removed": publication.removed_count,
                "people": publication.recipients,
                **({"practice_links": publication.practice_links} if event.is_rehearsal else {}),
            },
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["get", "put"], url_path="staffing")
    def staffing(self, request, pk=None):
        """What each oppgave needs on a vakt of each profile (Lav, Middels, Høy):
        minimum, wanted number and priority. Staff and oppgave leaders may read
        it; changing it is an admin job.

        PUT {standards: [{profile, skill, minimum, target, priority}]} saves the
        rows listed (a blank priority means the oppgave's own); the rest stay."""
        event = self.get_object()
        if request.method == "PUT":
            if not event.is_admin(request.user):
                return Response({"detail": "Only an admin can change this."}, status=status.HTTP_403_FORBIDDEN)
            rows = request.data.get("standards")
            if not isinstance(rows, list):
                return Response({"detail": "standards må være en liste."}, status=status.HTTP_400_BAD_REQUEST)
            profiles = {key for key, _ in Shift.PROFILE_CHOICES}
            priorities = {key for key, _ in Skill.PRIORITY_CHOICES}
            skills = set(Skill.objects.values_list("pk", flat=True))
            clean = []
            for row in rows:
                try:
                    profile, skill = row["profile"], int(row["skill"])
                    minimum, target = int(row["minimum"]), int(row["target"])
                    priority = row.get("priority") or None
                except (KeyError, TypeError, ValueError):
                    return Response({"detail": "Ugyldig rad."}, status=status.HTTP_400_BAD_REQUEST)
                if profile not in profiles or skill not in skills or (priority and priority not in priorities):
                    return Response({"detail": "Ugyldig profil, oppgave eller prioritet."}, status=status.HTTP_400_BAD_REQUEST)
                if minimum < 0 or target < 0:
                    return Response({"detail": "Tallene kan ikke være negative."}, status=status.HTTP_400_BAD_REQUEST)
                if target < minimum:
                    return Response(
                        {"detail": "Målet kan ikke være lavere enn minimum."}, status=status.HTTP_400_BAD_REQUEST
                    )
                clean.append((profile, skill, minimum, target, priority))
            with transaction.atomic():
                for profile, skill, minimum, target, priority in clean:
                    StaffingStandard.objects.update_or_create(
                        event=event,
                        profile=profile,
                        skill_id=skill,
                        defaults={"minimum": minimum, "target": target, "priority": priority},
                    )
        elif not _can_view_pool(event, request.user):
            return Response({"detail": "Only staff or an oppgave leader can see this."}, status=status.HTTP_403_FORBIDDEN)
        return Response(
            {
                "profiles": [{"key": key, "label": label} for key, label in Shift.PROFILE_CHOICES],
                "priorities": [{"key": key, "label": label} for key, label in Skill.PRIORITY_CHOICES],
                "skills": [
                    {"id": sk.pk, "name": sk.name, "color": sk.color, "priority": sk.priority, "rank": sk.rank}
                    for sk in Skill.objects.filter(is_flexible=False)
                ],
                "standards": [
                    {
                        "profile": row.profile,
                        "skill": row.skill_id,
                        "minimum": row.minimum,
                        "target": row.target,
                        "priority": row.priority,
                    }
                    for row in StaffingStandard.objects.filter(event=event)
                ],
                "can_edit": event.is_admin(request.user),
            }
        )

    @action(detail=True, methods=["get"], url_path="pool")
    def pool(self, request, pk=None):
        """List everyone checked in today who doesn't yet have a confirmed
        oppgave, oldest arrival first (first-come-first-served queue), with
        their candidate signups (ranked) and a suggestion."""

        event = self.get_object()
        if not _can_view_pool(event, request.user):
            return Response({"detail": "You don't have access to this event's pool."}, status=status.HTTP_403_FORBIDDEN)

        date_param = request.query_params.get("date")
        if date_param:
            try:
                target_date = datetime.date.fromisoformat(date_param)
            except ValueError:
                return Response({"detail": "date must be YYYY-MM-DD"}, status=status.HTTP_400_BAD_REQUEST)
        else:
            target_date = timezone.localdate()

        placed = set(Assignment.objects.filter(event=event, date=target_date).values_list("user_id", "shift_id"))
        placed_users = {user_id for user_id, _ in placed}
        arrivals = (
            EventCheckIn.objects.filter(event=event, date=target_date)
            .select_related("user", "shift")
            .prefetch_related("user__skills")
            .order_by("checked_in_at")
        )

        runs_the_door = event.is_checkin_staff(request.user)
        entries = []
        for arrival in arrivals:
            if arrival.shift_id is None:
                if arrival.user_id in placed_users:
                    continue
            elif (arrival.user_id, arrival.shift_id) in placed:
                continue
            candidates = list(
                decisions.approved_only(ShiftSignup.objects.filter(user=arrival.user, shift_id=arrival.shift_id)).select_related(
                    "shift", "shift__event", "oppgave_slot", "oppgave_slot__skill"
                )
            )
            ranked = _rank_candidates(candidates)
            # Someone who ticked "hva som helst" can be given any oppgave on
            # those vakter, not only the ones they signed up for.
            flexible_shift_ids = {c.shift_id for c in candidates if c.oppgave_slot.skill.is_flexible}
            open_slots = _neediest_first(
                OppgaveSlot.objects.filter(shift_id__in=flexible_shift_ids, skill__is_flexible=False)
                .select_related("shift", "skill")
                .prefetch_related("leaders")
            )
            if not runs_the_door and not any(
                slot.is_led_by(request.user) for slot in [c.oppgave_slot for c in ranked] + list(open_slots)
            ):
                continue
            suggestion = ranked[0].oppgave_slot if ranked else None
            if suggestion is not None and (
                suggestion.skill.is_flexible or (flexible_shift_ids and not _has_room(suggestion))
            ):
                suggestion = next((slot for slot in open_slots if _has_room(slot)), suggestion)
            # Someone waiting to be placed is shown in full to whoever can place them.
            context = {"request": request, "reveal": {arrival.user_id}}
            entries.append(
                {
                    # One person can wait for two vakter, so this is what's unique.
                    "id": arrival.pk,
                    "shift": (
                        {"id": arrival.shift.pk, "title": arrival.shift.title} if arrival.shift else None
                    ),
                    "user": UserSerializer(arrival.user, context=context).data,
                    "checked_in_at": arrival.checked_in_at,
                    "wishes": [s.name for s in arrival.user.skills.all() if not s.is_flexible],
                    "candidates": ShiftSignupSerializer(ranked, many=True, context=context).data,
                    "open_slots": OppgaveSlotSerializer(open_slots, many=True, context={"request": request}).data,
                    "suggested_oppgave_slot": (
                        OppgaveSlotSerializer(suggestion, context={"request": request}).data if suggestion else None
                    ),
                }
            )

        return Response(entries)

    @action(detail=True, methods=["post"], url_path="assign")
    @transaction.atomic
    def assign(self, request, pk=None):
        """Eier, admin, koordinator or the target oppgave's leader confirms a specific
        oppgave slot for a checked-in, unassigned volunteer — the final
        step out of the pool."""

        event = self.get_object()

        user_id = request.data.get("user_id")
        oppgave_slot_id = request.data.get("oppgave_slot_id")
        if not user_id or not oppgave_slot_id:
            return Response({"detail": "user_id and oppgave_slot_id are required"}, status=status.HTTP_400_BAD_REQUEST)

        attendee = get_object_or_404(User, pk=user_id)
        oppgave_slot = get_object_or_404(OppgaveSlot, pk=oppgave_slot_id, event=event)
        shift = oppgave_slot.shift

        if not (event.can_run(request.user) or oppgave_slot.is_led_by(request.user)):
            return Response(
                {"detail": "Bare eier, admin, koordinator eller lederen for oppgaven kan plassere."},
                status=status.HTTP_403_FORBIDDEN,
            )

        Shift.objects.select_for_update(no_key=True).get(pk=shift.pk)
        if not EventCheckIn.objects.filter(user=attendee, shift=shift).exists():
            # Someone who turned up with no vakt gets one by being placed.
            walk_in = EventCheckIn.objects.filter(event=event, user=attendee, date=shift.date, shift=None).first()
            if not walk_in:
                return Response(
                    {"detail": "Personen har ikke sjekket inn til denne vakten."}, status=status.HTTP_400_BAD_REQUEST
                )
            walk_in.shift = shift
            walk_in.save()

        if oppgave_slot.assigned_count >= (oppgave_slot.capacity or float("inf")):
            return Response(
                {"detail": "Denne oppgaven er full på denne vakten."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():
                assignment = Assignment.objects.create(oppgave_slot=oppgave_slot, user=attendee, confirmed_by=request.user)
        except IntegrityError:
            return Response(
                {"detail": "Personen har allerede fått en oppgave på denne vakten."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            AssignmentSerializer(assignment, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["get", "post"], url_path="memberships")
    def memberships(self, request, pk=None):
        """List (GET) or add (POST) owner/admin/check-in-staff roles
        for this event. Oppgave leadership isn't managed here — see
        OppgaveSlot.leaders.

        Granting owner or admin requires being an owner yourself, so no
        single admin can unilaterally create more admins or lock
        out the rest. A plain admin can still add/remove check-in
        staff."""

        event = self.get_object()
        if not (event.is_admin(request.user) or (request.method == "GET" and event.can_run(request.user))):
            return Response({"detail": "Only an admin can manage members."}, status=status.HTTP_403_FORBIDDEN)

        if request.method == "GET":
            qs = Membership.objects.filter(event=event).select_related("user")
            return Response(MembershipSerializer(qs, many=True, context={"request": request}).data)

        requested_role = request.data.get("role")
        if requested_role in (Membership.ROLE_OWNER, Membership.ROLE_ADMIN) and not event.is_owner(request.user):
            return Response(
                {"detail": "Only an owner can grant owner or admin access."}, status=status.HTTP_403_FORBIDDEN
            )

        serializer = MembershipSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                newcomer = serializer.validated_data["user"]
                if requested_role == Membership.ROLE_OWNER and _no_room_for_owner(event, besides=newcomer):
                    return Response({"detail": TOO_MANY_OWNERS}, status=status.HTTP_400_BAD_REQUEST)
                membership = serializer.save(event=event)
        except IntegrityError:
            return Response({"detail": "This user already has that role."}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            MembershipSerializer(membership, context={"request": request}).data, status=status.HTTP_201_CREATED
        )

    @action(detail=True, methods=["post"], url_path="remove-membership")
    def remove_membership(self, request, pk=None):
        event = self.get_object()
        if not event.is_admin(request.user):
            return Response({"detail": "Only an admin can manage members."}, status=status.HTTP_403_FORBIDDEN)

        membership_id = request.data.get("membership_id")
        membership = Membership.objects.filter(event=event, pk=membership_id).first()
        if not membership:
            return Response({"detail": "Membership not found."}, status=status.HTTP_404_NOT_FOUND)

        if membership.role in (Membership.ROLE_OWNER, Membership.ROLE_ADMIN) and not event.is_owner(
            request.user
        ):
            return Response(
                {"detail": "Only an owner can remove owner or admin access."}, status=status.HTTP_403_FORBIDDEN
            )

        if membership.role == Membership.ROLE_OWNER:
            other_owners = Membership.objects.filter(event=event, role=Membership.ROLE_OWNER).exclude(pk=membership.pk)
            if not other_owners.exists():
                return Response(
                    {"detail": "Cannot remove the last owner. Make someone else an owner first."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        removed_user = membership.user
        removed_role = membership.role
        membership.delete()
        if removed_role in Membership.LEADING_ROLES and not event.is_checkin_staff(removed_user):
            for slot in OppgaveSlot.objects.filter(event=event, shift__date__gte=timezone.localdate(), leaders=removed_user):
                slot.leaders.remove(removed_user)
        if removed_role in (Membership.ROLE_OWNER, Membership.ROLE_ADMIN) and removed_user != request.user:
            send_access_removed_email(removed_user, event, removed_role)
        # Their role here is gone, but any session issued while they still
        # had it stays valid otherwise -- cut it off rather than leaving
        # that to chance.
        _revoke_all_sessions_for(removed_user)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["get", "post"], url_path="invites")
    def invites(self, request, pk=None):
        """List (GET) or send (POST) admin/staff invites for this event.

        Same tiering as memberships: only an owner can invite someone as
        owner/admin; a plain admin can still invite check-in staff. Unlike
        memberships, this doesn't require the invitee to already have an
        account -- accept_invite creates one if needed."""

        event = self.get_object()
        if not event.is_admin(request.user):
            return Response({"detail": "Only an admin can manage invites."}, status=status.HTTP_403_FORBIDDEN)

        if request.method == "GET":
            qs = Invite.objects.filter(event=event).select_related("invited_by")
            return Response(InviteSerializer(qs, many=True, context={"request": request}).data)

        requested_role = request.data.get("role")
        if requested_role in (Membership.ROLE_OWNER, Membership.ROLE_ADMIN) and not event.is_owner(request.user):
            return Response(
                {"detail": "Only an owner can invite someone as owner or admin."}, status=status.HTTP_403_FORBIDDEN
            )

        email = (request.data.get("email") or "").strip()
        if not email:
            return Response({"detail": "email is required"}, status=status.HTTP_400_BAD_REQUEST)
        if requested_role not in dict(Membership.ROLE_CHOICES):
            return Response({"detail": "Invalid role"}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            if requested_role == Membership.ROLE_OWNER and _no_room_for_owner(event, count_invites=True):
                return Response({"detail": TOO_MANY_OWNERS}, status=status.HTTP_400_BAD_REQUEST)
            invite = Invite.objects.create(event=event, email=email, role=requested_role, invited_by=request.user)
        send_invite_email(invite)
        return Response(InviteSerializer(invite, context={"request": request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="revoke-invite")
    def revoke_invite(self, request, pk=None):
        event = self.get_object()
        if not event.is_admin(request.user):
            return Response({"detail": "Only an admin can manage invites."}, status=status.HTTP_403_FORBIDDEN)

        invite_id = request.data.get("invite_id")
        invite = Invite.objects.filter(event=event, pk=invite_id).first()
        if not invite:
            return Response({"detail": "Invite not found."}, status=status.HTTP_404_NOT_FOUND)

        if invite.role in (Membership.ROLE_OWNER, Membership.ROLE_ADMIN) and not event.is_owner(request.user):
            return Response(
                {"detail": "Only an owner can revoke an owner or admin invite."}, status=status.HTTP_403_FORBIDDEN
            )

        invite.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def _conflicting_signup(user, shift):
    """The user's existing ShiftSignup in this event for a vakt that's been
    declared (by an admin, via ShiftConflict) to conflict with `shift`, if
    any. Deliberately not a computed time-overlap check -- an earlier
    version rejected any two vakter whose times overlapped, on the theory
    that the real site's "can't combine vakt 6+7 or 9+10" rule was just
    two instances of that. It wasn't: the real schedule also has vakt 5
    overlapping vakt 6, and vakt 8 overlapping vakt 9, neither of which
    the real rule forbids, and there's no overlap-duration threshold that
    separates the forbidden pairs (45 min) from the allowed ones
    (44-60 min). Which combinations are actually too demanding is a
    judgment call about workload, not something derivable from start/end
    times -- see ShiftConflict."""

    conflict_shift_ids = set(
        ShiftConflict.objects.filter(Q(shift_a=shift) | Q(shift_b=shift), event=shift.event).values_list(
            "shift_a_id", "shift_b_id"
        )
    )
    other_ids = {shift_id for pair in conflict_shift_ids for shift_id in pair if shift_id != shift.id}
    if not other_ids:
        return None
    signup = (
        ShiftSignup.objects.filter(event=shift.event, user=user, shift_id__in=other_ids)
        .select_related("shift")
        .first()
    )
    return signup.shift if signup else None


def _exceeds_consecutive_limit(user, shift):
    """True if signing up for `shift` would give the user more vakter in a row
    than the event allows (Event.max_consecutive_shifts; 2 by default -- the
    burnout rule "ikke mulig å melde seg på tre sammenhengende vakter").
    "In a row" means adjacent positions in the event's full vakt sequence
    (date, start_time order), not merely touching in time."""

    limit = shift.event.max_consecutive_shifts
    if not limit:
        return False
    ordered_ids = list(Shift.objects.filter(event=shift.event).order_by("date", "start_time").values_list("id", flat=True))
    if shift.id not in ordered_ids:
        return False
    index = ordered_ids.index(shift.id)

    signed_up_ids = set(
        ShiftSignup.objects.filter(event=shift.event, user=user).values_list("shift_id", flat=True)
    )
    signed_up_ids.add(shift.id)

    run = limit + 1  # the shortest run that breaks the rule
    for window_start in range(index - limit, index + 1):
        if window_start < 0 or window_start + run > len(ordered_ids):
            continue
        if all(ordered_ids[i] in signed_up_ids for i in range(window_start, window_start + run)):
            return True
    return False


_NUMBER_WORDS = {1: "én", 2: "to", 3: "tre", 4: "fire", 5: "fem", 6: "seks", 7: "sju", 8: "åtte", 9: "ni", 10: "ti"}


def _number_word(n):
    return _NUMBER_WORDS.get(n, str(n))


def _signup_source(request):
    """The website says so («via»: "web"); everything else signing itself up is the app."""
    return "web" if request.data.get("via") == "web" else "app"


def _oppgave_choice_refusal(user, slot):
    """Why this user may not add this oppgave on this vakt, or None: at most Event.max_oppgaver_per_vakt specific
    oppgaver on one vakt. «Hva som helst» comes on top, as a fallback after the choices (see choices.py). Nothing
    already signed up is removed to make room -- the volunteer is told why instead."""

    shift = slot.shift
    if slot.skill.is_flexible:
        return None
    chosen = ShiftSignup.objects.filter(user=user, oppgave_slot__shift=shift, oppgave_slot__skill__is_flexible=False).count()
    limit = shift.event.max_oppgaver_per_vakt
    if limit and chosen >= limit:
        return f"Du kan velge høyst {limit} {'oppgave' if limit == 1 else 'oppgaver'} per vakt."
    return None


class ShiftViewSet(viewsets.ModelViewSet):
    queryset = (
        Shift.objects.select_related("event", "created_by")
        .prefetch_related("participants", "oppgave_slots__leaders")
        .annotate(**_COUNTS)
    )
    serializer_class = ShiftSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        event_id = self.request.query_params.get("event")
        if event_id:
            queryset = queryset.filter(event_id=event_id)
        return queryset

    def perform_create(self, serializer):
        event = serializer.validated_data["event"]
        if not event.is_admin(self.request.user):
            raise PermissionDenied("Only an admin can add vakter.")
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        # Leaders are per oppgave, so none of them owns the vakt itself.
        if not self.get_object().event.is_admin(self.request.user):
            raise PermissionDenied("Only an admin can edit vakter.")
        with transaction.atomic():
            before = notices.as_told(serializer.instance)
            notices.vakt_changed(serializer.save(), before)

    def perform_destroy(self, instance):
        if not instance.event.is_admin(self.request.user):
            raise PermissionDenied("Only an admin can delete this vakt.")
        with transaction.atomic():
            notices.vakt_cancelled(instance)
            instance.delete()

    def _planner(self, shift):
        """(may open the board, may place anyone). A leder plans the oppgaver they lead, like any oppgave leader."""
        runs_it = shift.event.can_run(self.request.user)
        return runs_it or shift.is_led_by(self.request.user), runs_it

    @action(detail=True, methods=["get"], url_path="board")
    def board(self, request, pk=None):
        """Who has signed up for this vakt and where each one is placed."""
        shift = self.get_object()
        allowed, runs_the_door = self._planner(shift)
        if not allowed:
            return Response({"detail": "Only staff or an oppgave leader can plan."}, status=status.HTTP_403_FORBIDDEN)
        return Response(board(shift, request.user, runs_the_door=runs_the_door))

    @staticmethod
    def _on_vakt(shift):
        """Everyone who signed up for, is placed on or turned up to this vakt."""
        known = set(ShiftSignup.objects.filter(shift=shift).values_list("user_id", flat=True))
        known |= set(Assignment.objects.filter(shift=shift).values_list("user_id", flat=True))
        arrivals = EventCheckIn.objects.filter(Q(shift=shift) | Q(shift=None, event=shift.event, date=shift.date))
        return known | set(arrivals.values_list("user_id", flat=True))

    @action(detail=True, methods=["post"], url_path="on-station")
    def on_station(self, request, pk=None):
        """POST {on: bool, user_ids?: [...]}: say who is at their station («på plass»).

        Only when the event asks for a check-in at the station; otherwise
        arriving at the door is enough and there is nothing to say. Without
        user_ids it is you, on the honor system, once you have checked in and
        been placed. With user_ids, staff may mark anyone and an oppgave leader
        the people at their own oppgaver."""
        shift = self.get_object()
        event = shift.event
        if not event.station_checkin:
            return Response(
                {"detail": "Innsjekk på stasjonen er ikke slått på."}, status=status.HTTP_403_FORBIDDEN
            )
        on = request.data.get("on", True)
        if not isinstance(on, bool):
            return Response({"detail": "on må være true eller false."}, status=status.HTTP_400_BAD_REQUEST)
        mark = timezone.now() if on else None

        user_ids = request.data.get("user_ids")
        if user_ids is None:
            if not EventCheckIn.objects.filter(shift=shift, user=request.user).exists():
                return Response({"detail": "Sjekk inn først."}, status=status.HTTP_400_BAD_REQUEST)
            rows = Assignment.objects.filter(shift=shift, user=request.user)
            if not rows.exists():
                return Response({"detail": "Du er ikke plassert på en oppgave ennå."}, status=status.HTTP_400_BAD_REQUEST)
            return Response({"updated": rows.update(on_station_at=mark)})

        if not isinstance(user_ids, list) or not user_ids or not all(isinstance(i, int) for i in user_ids):
            return Response({"detail": "user_ids må være en liste."}, status=status.HTTP_400_BAD_REQUEST)
        rows = Assignment.objects.filter(shift=shift, user_id__in=user_ids)
        if not event.can_run(request.user):
            if not shift.is_led_by(request.user):
                return Response({"detail": "Bare eier, admin, koordinator eller oppgavelederen kan merke andre."}, status=403)
            rows = rows.filter(oppgave_slot__leaders=request.user)
        if rows.count() != len(set(user_ids)):
            return Response(
                {"detail": "Noen er ikke plassert, eller på en oppgave du ikke leder."}, status=status.HTTP_400_BAD_REQUEST
            )
        return Response({"updated": rows.update(on_station_at=mark)})

    @action(detail=True, methods=["get"], url_path="suggest")
    def suggest(self, request, pk=None):
        """A proposed placement of everyone still unplaced. Saves nothing."""
        shift = self.get_object()
        if not shift.event.can_run(request.user):
            return Response({"detail": "Du kan ikke plassere alle på denne vakten."}, status=403)
        return Response(suggest(shift))

    @action(detail=True, methods=["post"], url_path="apply-suggestion")
    def apply_suggestion(self, request, pk=None):
        """POST {placements: [{user_id, slot}]}: place everyone in the list. Only
        people still unplaced, and only where there is room: if the board has
        changed since the suggestion was made, nothing is placed."""
        shift = self.get_object()
        if not shift.event.can_run(request.user):
            return Response({"detail": "Du kan ikke plassere alle på denne vakten."}, status=403)
        rows = request.data.get("placements")
        valid = isinstance(rows, list) and rows and all(
            isinstance(r, dict) and isinstance(r.get("user_id"), int) and isinstance(r.get("slot"), int) for r in rows
        )
        if not valid:
            return Response({"detail": "placements må være en liste."}, status=status.HTTP_400_BAD_REQUEST)
        user_ids = [r["user_id"] for r in rows]
        if len(set(user_ids)) != len(user_ids):
            return Response({"detail": "Samme person er med flere ganger."}, status=status.HTTP_400_BAD_REQUEST)
        changed = Response(
            {"detail": "Planen har endret seg siden forslaget. Be om et nytt forslag."}, status=status.HTTP_409_CONFLICT
        )

        with transaction.atomic():
            Shift.objects.select_for_update().get(pk=shift.pk)
            slots = {s.pk: s for s in OppgaveSlot.objects.filter(shift=shift).select_related("skill")}
            if not set(user_ids) <= self._on_vakt(shift) or any(
                r["slot"] not in slots or slots[r["slot"]].skill.is_flexible for r in rows
            ):
                return changed
            if Assignment.objects.filter(shift=shift, user_id__in=user_ids).exists():
                return changed
            added = {}
            for r in rows:
                added[r["slot"]] = added.get(r["slot"], 0) + 1
            for slot_id, count in added.items():
                slot = slots[slot_id]
                if slot.capacity is not None and slot.assignments.count() + count > slot.capacity:
                    return changed
            for r in rows:
                Assignment.objects.create(oppgave_slot=slots[r["slot"]], user_id=r["user_id"], confirmed_by=request.user)
            for checkin in EventCheckIn.objects.filter(
                event=shift.event, date=shift.date, shift=None, user_id__in=user_ids
            ):
                checkin.shift = shift
                checkin.save()
        return Response({"placed": len(rows)})

    @action(detail=True, methods=["post"], url_path="place")
    def place(self, request, pk=None):
        """POST {user_ids: [...], slot: id | null}: put people on an oppgave of
        this vakt, or take them off. All of them or none.

        Eier, admin and koordinator may move anyone. An oppgave leader may take
        unplaced people into their own oppgave and release their own."""

        shift = self.get_object()
        allowed, runs_the_door = self._planner(shift)
        if not allowed:
            return Response({"detail": "Only staff or an oppgave leader can plan."}, status=status.HTTP_403_FORBIDDEN)

        user_ids = request.data.get("user_ids")
        if not isinstance(user_ids, list) or not user_ids or not all(isinstance(i, int) for i in user_ids):
            return Response({"detail": "user_ids må være en liste."}, status=status.HTTP_400_BAD_REQUEST)
        user_ids = list(dict.fromkeys(user_ids))

        slot = None
        if request.data.get("slot") is not None:
            slot = get_object_or_404(
                OppgaveSlot.objects.select_related("skill"), pk=request.data["slot"], shift=shift
            )
            if slot.skill.is_flexible:
                return Response({"detail": "Velg en bestemt oppgave."}, status=status.HTTP_400_BAD_REQUEST)

        # Only people who belong to this vakt.
        if not set(user_ids) <= self._on_vakt(shift):
            return Response({"detail": "Noen av dem hører ikke til denne vakten."}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            # Lock the vakt, so two planners can't both take the last place.
            Shift.objects.select_for_update().get(pk=shift.pk)
            current = {
                a.user_id: a
                for a in Assignment.objects.filter(shift=shift, user_id__in=user_ids).select_related("oppgave_slot")
            }
            if not runs_the_door:
                if slot and not slot.is_led_by(request.user):
                    return Response({"detail": "Du kan bare plassere på dine egne oppgaver."}, status=403)
                if any(not a.oppgave_slot.is_led_by(request.user) for a in current.values()):
                    return Response(
                        {"detail": "Noen er plassert på en oppgave du ikke leder. Be en admin eller koordinator flytte dem."},
                        status=403,
                    )

            if slot is None:
                for assignment in current.values():
                    assignment.delete()
                return Response({"placed": 0, "removed": len(current)})

            moving = [i for i in user_ids if i not in current or current[i].oppgave_slot_id != slot.pk]
            if slot.capacity is not None and slot.assignments.count() + len(moving) > slot.capacity:
                free = max(slot.capacity - slot.assignments.count(), 0)
                return Response(
                    {"detail": f"Det er bare plass til {free} til på {slot.skill.name}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            for user_id in moving:
                assignment = current.get(user_id) or Assignment(user_id=user_id)
                assignment.oppgave_slot = slot
                assignment.confirmed_by = request.user
                assignment.save()
            # Someone who turned up with no vakt now has one.
            for checkin in EventCheckIn.objects.filter(
                event=shift.event, date=shift.date, shift=None, user_id__in=moving
            ):
                checkin.shift = shift
                checkin.save()

        return Response({"placed": len(moving), "removed": 0})

    @action(detail=True, methods=["get"], url_path="assignments")
    def assignments(self, request, pk=None):
        shift = self.get_object()
        is_admin = shift.event.can_run(request.user)
        if not (is_admin or shift.is_led_by(request.user)):
            return Response(
                {"detail": "Only an admin or an oppgave leader on this vakt can view assignments."},
                status=status.HTTP_403_FORBIDDEN,
            )
        assignments = shift.assignments.select_related("user", "confirmed_by")
        if not is_admin:
            # A leader sees their own team, not the whole vakt.
            assignments = assignments.filter(oppgave_slot__leaders=request.user)
        serializer = AssignmentSerializer(assignments, many=True, context={"request": request})
        return Response(serializer.data)

    @action(detail=True, methods=["put"], url_path="my-oppgaver")
    @transaction.atomic
    def my_oppgaver(self, request, pk=None):
        """PUT {slots: [oppgave slot ids, first choice first], flexible: true|false}: change which oppgaver one wants
        on a vakt one is already signed up for, all at once. That is what makes it possible to swap the only oppgave
        where a signup is binding. It never adds or removes a vakt, so the answer the planners gave stands."""
        shift = self.get_object()
        user = request.user
        User.objects.select_for_update(no_key=True).get(pk=user.pk)  # the same locks a signup takes
        slots = {
            s.pk: s
            for s in OppgaveSlot.objects.select_for_update(no_key=True, of=("self",))
            .select_related("skill", "shift__event", "event")
            .filter(shift=shift)
        }
        mine = list(ShiftSignup.objects.filter(user=user, shift=shift).select_related("oppgave_slot__skill"))

        def refuse(detail):
            return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)

        if not mine:
            return refuse("Du er ikke påmeldt denne vakten.")
        if shift.date < timezone.localdate():
            return refuse("Vakten er allerede over.")
        wanted = request.data.get("slots")
        if not isinstance(wanted, list) or not all(isinstance(i, int) for i in wanted) or len(set(wanted)) != len(wanted):
            return refuse("Velg oppgavene på nytt.")
        if not all(i in slots and not slots[i].skill.is_flexible for i in wanted):
            return refuse("En av oppgavene finnes ikke på denne vakten.")
        limit = shift.event.max_oppgaver_per_vakt
        if limit and len(wanted) > limit:
            return refuse(f"Du kan velge høyst {limit} {'oppgave' if limit == 1 else 'oppgaver'} per vakt.")
        if request.data.get("flexible") is True:
            wanted = wanted + [s.pk for s in slots.values() if s.skill.is_flexible][:1]
        if not wanted:
            return refuse("Velg minst én oppgave. Kan du ikke komme, meld deg av vakten.")

        had = {s.oppgave_slot_id: s for s in mine}
        full = next((slots[i] for i in wanted if i not in had and slots[i].is_full), None)
        if full is not None:
            return refuse(f"{full.skill.name} er full på denne vakten.")

        # The order of the signups is the priority, so they are written again, keeping when the person first signed
        # up for the vakt and what they said about their experience.
        first = min(s.created_at for s in mine)
        experience = next((s for s in mine if s.has_relevant_experience is not None), mine[0])
        source = _signup_source(request)
        ShiftSignup.objects.filter(pk__in=[s.pk for s in mine]).delete()
        for place, slot_id in enumerate(wanted):
            made = ShiftSignup.objects.create(
                oppgave_slot=slots[slot_id],
                user=user,
                has_relevant_experience=experience.has_relevant_experience,
                experience_notes=experience.experience_notes,
            )
            ShiftSignup.objects.filter(pk=made.pk).update(created_at=first + datetime.timedelta(microseconds=place))
        for slot_id in had:
            if slot_id not in wanted:
                signup_log.record(user, had[slot_id].oppgave_slot, "withdraw", source)
        for slot_id in wanted:
            if slot_id not in had:
                signup_log.record(user, slots[slot_id], "signup", source)
        return Response({"slots": wanted})

    @action(detail=True, methods=["post", "delete"], url_path="cancel-request")
    @transaction.atomic
    def cancel_request(self, request, pk=None):
        """Where a signup is binding: POST {message} asks to be taken off this vakt, DELETE takes the request
        back. The volunteer stays on the vakt until a planner answers (signup_decide, release or keep)."""
        shift = self.get_object()
        User.objects.select_for_update(no_key=True).get(pk=request.user.pk)
        if not ShiftSignup.objects.filter(user=request.user, shift=shift).exists():
            return Response({"detail": "Du er ikke påmeldt denne vakten."}, status=status.HTTP_400_BAD_REQUEST)
        if request.method == "DELETE":
            decisions.retract(request.user, shift, _signup_source(request))
            return Response(status=status.HTTP_204_NO_CONTENT)
        if not shift.event.cancel_needs_approval:
            return Response({"detail": "Du kan melde deg av selv."}, status=status.HTTP_400_BAD_REQUEST)
        if shift.date < timezone.localdate():
            return Response({"detail": "Vakten er allerede over."}, status=status.HTTP_400_BAD_REQUEST)
        message = str(request.data.get("message") or "").strip()
        if not message:
            return Response({"detail": "Skriv hvorfor du ikke kan komme."}, status=status.HTTP_400_BAD_REQUEST)
        if len(message) > 1000:
            return Response({"detail": "Skriv inntil 1000 tegn."}, status=status.HTTP_400_BAD_REQUEST)
        row = decisions.ask_to_cancel(request.user, shift, message, _signup_source(request))
        return Response({"message": row.cancel_reason, "at": row.cancel_requested_at}, status=status.HTTP_201_CREATED)


class OppgaveSlotViewSet(viewsets.ModelViewSet):
    """Admin-curated (vakt, oppgave) combinations -- see OppgaveSlot.
    Signup and withdraw live here now (moved from
    ShiftViewSet) since a volunteer expresses interest in a specific
    oppgave on a vakt, not just the vakt itself."""

    queryset = OppgaveSlot.objects.select_related("event", "shift", "skill").prefetch_related("leaders").annotate(**_COUNTS)
    serializer_class = OppgaveSlotSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        event_id = self.request.query_params.get("event")
        if event_id:
            queryset = queryset.filter(event_id=event_id)
        shift_id = self.request.query_params.get("shift")
        if shift_id:
            queryset = queryset.filter(shift_id=shift_id)
        return queryset

    def perform_create(self, serializer):
        shift = serializer.validated_data["shift"]
        if not shift.event.is_admin(self.request.user):
            raise PermissionDenied("Only an admin can add oppgave slots.")
        _check_new_leaders(serializer, shift.event)
        serializer.save()

    def perform_update(self, serializer):
        # Was previously unguarded -- ModelViewSet's default perform_update
        # only requires IsAuthenticated, so any signed-in volunteer (not
        # just an event admin) could PATCH another event's oppgave slot's
        # capacity, or even repoint its shift/skill. Same admin-only gate
        # as perform_create/perform_destroy.
        event = serializer.instance.shift.event
        # Who leads an oppgave is part of running the event; the rest of the slot is its setup.
        only_leaders = set(serializer.validated_data) <= {"leaders"}
        if not (event.is_admin(self.request.user) or (only_leaders and event.can_run(self.request.user))):
            raise PermissionDenied("Only an admin can edit oppgave slots.")
        _check_new_leaders(serializer, serializer.instance.event)
        serializer.save()

    def perform_destroy(self, instance):
        if not instance.shift.event.is_admin(self.request.user):
            raise PermissionDenied("Only an admin can remove oppgave slots.")
        instance.delete()

    @action(detail=True, methods=["post"], url_path="signup")
    @transaction.atomic
    def signup(self, request, pk=None):
        """Express interest in this oppgave on this vakt. A user may hold
        several candidate signups for the same day, including more than
        one oppgave on the same vakt — the actual placement is resolved
        later, at check-in (see EventViewSet._resolve_checkin and .assign).
        If the oppgave is critical, the caller should ask for
        has_relevant_experience/experience_notes before submitting."""

        oppgave_slot = self.get_object()
        user = request.user
        # The checks below read before we save. Lock this person and this oppgave (always in that order), so
        # two requests at once can't both pass them.
        User.objects.select_for_update(no_key=True).get(pk=user.pk)
        oppgave_slot = OppgaveSlot.objects.select_for_update(no_key=True).get(pk=oppgave_slot.pk)
        shift = oppgave_slot.shift

        if oppgave_slot.is_full:
            return Response({"detail": "Denne oppgaven er full på denne vakten."}, status=status.HTTP_400_BAD_REQUEST)

        if ShiftSignup.objects.filter(oppgave_slot=oppgave_slot, user=user).exists():
            return Response(
                {"detail": "Allerede påmeldt denne oppgaven på denne vakten."}, status=status.HTTP_400_BAD_REQUEST
            )

        conflicting = _conflicting_signup(user, shift)
        if conflicting:
            return Response(
                {"detail": f"Denne vakten kan ikke kombineres med «{conflicting.title}», som du allerede er påmeldt til."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if _exceeds_consecutive_limit(user, shift):
            limit = shift.event.max_consecutive_shifts
            detail = (
                "Det er ikke mulig å melde seg på tre sammenhengende vakter."
                if limit == 2
                else f"Det er ikke mulig å melde seg på mer enn {_number_word(limit)} vakter på rad."
            )
            return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)

        refusal = _oppgave_choice_refusal(user, oppgave_slot)
        if refusal:
            return Response({"detail": refusal}, status=status.HTTP_400_BAD_REQUEST)

        has_experience = request.data.get("has_relevant_experience")
        if isinstance(has_experience, str):
            has_experience = has_experience.lower() in {"1", "true", "yes", "on"}
        elif has_experience is not None:
            has_experience = bool(has_experience)

        try:
            with transaction.atomic():
                signup = ShiftSignup.objects.create(
                    oppgave_slot=oppgave_slot,
                    user=user,
                    has_relevant_experience=has_experience,
                    experience_notes=request.data.get("experience_notes", ""),
                )
                signup_log.record(user, oppgave_slot, "signup", _signup_source(request))
                decisions.received(user, oppgave_slot)
        except IntegrityError:
            return Response(
                {"detail": "Allerede påmeldt denne oppgaven på denne vakten."}, status=status.HTTP_400_BAD_REQUEST
            )

        return Response(ShiftSignupSerializer(signup, context={"request": request}).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="withdraw")
    @transaction.atomic
    def withdraw(self, request, pk=None):
        """Take one oppgave back. Where a signup is binding, the last one on a vakt can't be taken back this way:
        that is a request the planners answer (ShiftViewSet.cancel_request)."""
        oppgave_slot = self.get_object()
        User.objects.select_for_update(no_key=True).get(pk=request.user.pk)  # the same lock a signup takes
        on_vakt = ShiftSignup.objects.filter(user=request.user, shift=oppgave_slot.shift)
        if (
            oppgave_slot.shift.event.cancel_needs_approval
            and on_vakt.filter(oppgave_slot=oppgave_slot).exists()
            and not on_vakt.exclude(oppgave_slot=oppgave_slot).exists()
        ):
            return Response(
                {"detail": decisions.CANCEL_NEEDS_REQUEST, "code": "cancel_request_required"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        deleted, _ = ShiftSignup.objects.filter(oppgave_slot=oppgave_slot, user=request.user).delete()
        if not deleted:
            return Response({"detail": "Not signed up for this oppgave."}, status=status.HTTP_400_BAD_REQUEST)
        signup_log.record(request.user, oppgave_slot, "withdraw", _signup_source(request))
        decisions.withdrawn(request.user, oppgave_slot)
        decisions.forget_placement(request.user, oppgave_slot.shift)
        return Response(OppgaveSlotSerializer(oppgave_slot, context={"request": request}).data)


class ShiftConflictViewSet(viewsets.ModelViewSet):
    """Admin-curated pairs of vakter that can't both be signed up for --
    see ShiftConflict for why this is data rather than a computed rule."""

    queryset = ShiftConflict.objects.select_related("shift_a", "shift_b")
    serializer_class = ShiftConflictSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        event_id = self.request.query_params.get("event")
        if event_id:
            queryset = queryset.filter(event_id=event_id)
        return queryset

    def perform_create(self, serializer):
        event = serializer.validated_data["event"]
        if not event.is_admin(self.request.user):
            raise PermissionDenied("Only an admin can declare vakt conflicts.")
        shift_a = serializer.validated_data["shift_a"]
        shift_b = serializer.validated_data["shift_b"]
        if shift_a == shift_b:
            raise ValidationError("A vakt can't conflict with itself.")
        if shift_a.event_id != event.id or shift_b.event_id != event.id:
            raise ValidationError("Both vakter must belong to the same event as the conflict.")
        serializer.save()

    def perform_destroy(self, instance):
        if not instance.event.is_admin(self.request.user):
            raise PermissionDenied("Only an admin can remove vakt conflicts.")
        instance.delete()


class X1SignupViewSet(viewsets.ModelViewSet):
    """A volunteer's own opt-in to serve as vaktleder (X1) for an event --
    see X1Signup's docstring for why this isn't a real time-bound vakt.
    Eligibility ("minst tre andre vakter, hvorav minst to fra vakt 5-10")
    is checked once, here, at creation time -- not re-validated later if
    the volunteer withdraws an underlying vakt signup."""

    queryset = X1Signup.objects.select_related("event", "user")
    serializer_class = X1SignupSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "post", "delete"]

    def get_queryset(self):
        queryset = super().get_queryset()
        event_id = self.request.query_params.get("event")
        if event_id:
            queryset = queryset.filter(event_id=event_id)
        if not _runs_systems_anywhere(self.request.user):
            queryset = queryset.filter(user=self.request.user)
        return queryset

    def perform_create(self, serializer):
        event = serializer.validated_data["event"]
        user = self.request.user
        if X1Signup.objects.filter(event=event, user=user).exists():
            raise ValidationError("Allerede meldt på som vaktleder (X1) for dette arrangementet.")
        shift_ids = set(
            ShiftSignup.objects.filter(event=event, user=user).values_list("shift_id", flat=True)
        )
        if len(shift_ids) < event.x1_min_shifts:
            raise ValidationError(f"Krever påmelding på minst {_number_word(event.x1_min_shifts)} andre vakter.")
        main_block_count = Shift.objects.filter(
            id__in=shift_ids, vakt_number__gte=event.x1_core_first, vakt_number__lte=event.x1_core_last
        ).count()
        if main_block_count < event.x1_min_core_shifts:
            raise ValidationError(
                f"Krever minst {_number_word(event.x1_min_core_shifts)} av vaktene "
                f"fra vakt {event.x1_core_first}–{event.x1_core_last}."
            )
        try:
            with transaction.atomic():
                serializer.save(user=user)
        except IntegrityError:  # two taps at once
            raise ValidationError("Allerede meldt på som vaktleder (X1) for dette arrangementet.")

    def perform_destroy(self, instance):
        if instance.user != self.request.user and not _runs_systems_anywhere(self.request.user):
            raise PermissionDenied("You can only withdraw your own X1 signup.")
        instance.delete()


class InventoryCategoryViewSet(viewsets.ModelViewSet):
    """The gift/donation catalogue -- not scoped to a single event, same
    shape and reasoning as SkillViewSet: list/retrieve stays open to any
    authenticated volunteer (they need to pick a category when logging an
    item), writes are admin-only."""

    queryset = InventoryCategory.objects.all()
    serializer_class = InventoryCategorySerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        if not _runs_systems_anywhere(self.request.user):
            raise PermissionDenied("Only an admin can add inventory categories.")
        serializer.save()

    def perform_update(self, serializer):
        if not _runs_systems_anywhere(self.request.user):
            raise PermissionDenied("Only an admin can edit inventory categories.")
        serializer.save()

    def perform_destroy(self, instance):
        if not _runs_systems_anywhere(self.request.user):
            raise PermissionDenied("Only an admin can delete inventory categories.")
        # InventoryItem.category is on_delete=PROTECT (see its docstring --
        # deleting a category should never silently take a whole history
        # of logged items with it), which raises a raw ProtectedError that
        # would otherwise surface as an unhandled 500. Turn it into a
        # normal 400 with a message the admin dashboard can show as-is.
        try:
            instance.delete()
        except ProtectedError:
            raise ValidationError(
                "Kan ikke slette en kategori som har registrerte gjenstander. Slett eller flytt loggføringene først."
            )


class InventoryItemViewSet(viewsets.ModelViewSet):
    """A single logged gift/donation movement -- see InventoryItem's
    docstring. Deliberately more open than most admin-curated data here:
    logging an *intake* (direction="in") is meant for the many different
    teams doing inventory, not just staff, mirroring how any signed-up
    volunteer can act on OppgaveSlotViewSet.signup. Logging a *distribution*
    (direction="out") and editing/deleting any entry (corrections) are
    admin-only, same event.is_admin(...) gate OppgaveSlotViewSet uses."""

    queryset = InventoryItem.objects.select_related("category", "logged_by", "event")
    serializer_class = InventoryItemSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        queryset = super().get_queryset()
        event_id = self.request.query_params.get("event")
        if event_id:
            queryset = queryset.filter(event_id=event_id)
        return queryset

    def perform_create(self, serializer):
        event = serializer.validated_data["event"]
        direction = serializer.validated_data.get("direction", InventoryItem.DIRECTION_IN)
        if direction == InventoryItem.DIRECTION_OUT and not event.can_run(self.request.user):
            raise PermissionDenied("Only an admin can log inventory given out.")
        with storing(), transaction.atomic():  # the photo goes to the bucket
            serializer.save(logged_by=self.request.user)

    def perform_update(self, serializer):
        if not serializer.instance.event.can_run(self.request.user):
            raise PermissionDenied("Only an admin can edit inventory entries.")
        with storing(), transaction.atomic():
            serializer.save()

    def perform_destroy(self, instance):
        if not instance.event.can_run(self.request.user):
            raise PermissionDenied("Only an admin can delete inventory entries.")
        instance.delete()

    @action(detail=False, methods=["get"], url_path="summary")
    def summary(self, request):
        """Net stock per category (in-total minus out-total) for an event
        -- computed on read via aggregation, not a running counter, so a
        later-corrected or deleted entry can never leave the total out of
        sync. Requires ?event=; mirrors the query-param filtering already
        used everywhere else on this viewset rather than being its own
        nested route."""

        event_id = request.query_params.get("event")
        if not event_id:
            return Response({"detail": "event is required."}, status=status.HTTP_400_BAD_REQUEST)

        rows = (
            self.get_queryset()
            .filter(event_id=event_id)
            .values("category_id", "category__name")
            .annotate(
                in_total=Sum("quantity", filter=Q(direction=InventoryItem.DIRECTION_IN), default=0),
                out_total=Sum("quantity", filter=Q(direction=InventoryItem.DIRECTION_OUT), default=0),
            )
            .order_by("category__name")
        )
        return Response(
            [
                {
                    "category": row["category_id"],
                    "category_name": row["category__name"],
                    "in_total": row["in_total"],
                    "out_total": row["out_total"],
                    "net": row["in_total"] - row["out_total"],
                }
                for row in rows
            ]
        )


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
@throttle_classes([InventoryIdentifyRateThrottle])
def identify_inventory_photo(request):
    """Best-effort AI suggestion for a photo of a donated item, by the AI the event has chosen (off means no
    suggestion) -- see api.ai.tasks.IdentifyInventoryPhoto. An empty answer means «fill it in yourself».
    Deliberately does not touch InventoryItem at all: this is a preview step, not a save. The photo is uploaded again
    as part of the actual POST /api/inventory-items/ call, which is what
    persists it (see the mobile app's Lager screen)."""

    photo = request.FILES.get("photo")
    if not photo:
        return Response({"detail": "photo is required."}, status=status.HTTP_400_BAD_REQUEST)

    # The event the lager screen registers on: the active one, else the newest.
    events = Event.objects.filter(is_rehearsal=False)
    event = events.filter(is_active=True).first() or events.order_by("-id").first()
    if not event:
        return Response({})
    media_type = photo.content_type if photo.content_type in ("image/png", "image/webp", "image/gif") else "image/jpeg"
    context = {
        "data": base64.b64encode(photo.read()).decode("ascii"),
        "media_type": media_type,
        "categories": dict(InventoryCategory.objects.values_list("name", "id")),
    }
    try:
        return Response(run_task(event, "identify_inventory_photo", context).data)
    except AIError:
        return Response({})


class SkillViewSet(viewsets.ModelViewSet):
    """The shared oppgave catalogue every volunteer picks from at signup
    and every event reads from -- list/retrieve stays open to any
    volunteer (they need to browse it), but writes used to be too, letting
    any authenticated user rename or delete a skill out from under
    everyone else."""

    queryset = Skill.objects.all()
    serializer_class = SkillSerializer
    permission_classes = [permissions.IsAuthenticated]

    def perform_create(self, serializer):
        if not _is_any_event_admin(self.request.user):
            raise PermissionDenied("Only an admin can add oppgaver.")
        serializer.save()

    def perform_update(self, serializer):
        if not _is_any_event_admin(self.request.user):
            raise PermissionDenied("Only an admin can edit oppgaver.")
        serializer.save()

    def perform_destroy(self, instance):
        if not _is_any_event_admin(self.request.user):
            raise PermissionDenied("Only an admin can delete oppgaver.")
        instance.delete()


class CommendationViewSet(viewsets.ModelViewSet):
    """Leaders' "fremhev" flags -- see Commendation. Internal only: the
    queryset is scoped to event admins (everything on their events) and to
    each leader's own flags, so a flagged volunteer -- or any other
    volunteer -- gets an empty list, never someone's flag on them.

    A leader can flag only someone with a confirmed Assignment on an oppgave
    they lead (admins: anyone assigned on their event's vakter). Flags are
    raised during the event, so there's no date window enforced here."""

    serializer_class = CommendationSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        user = self.request.user
        admin_event_ids = Membership.objects.filter(
            user=user, role__in=Membership.RUNNING_ROLES
        ).values("event_id")
        queryset = Commendation.objects.select_related(
            "user", "flagged_by", "shift", "oppgave_slot__skill"
        ).filter(Q(event_id__in=admin_event_ids) | Q(flagged_by=user))

        params = self.request.query_params
        for param, field in (("event", "event_id"), ("shift", "shift_id"), ("user", "user_id")):
            value = params.get(param)
            if value:
                queryset = queryset.filter(**{field: value})
        return queryset

    def perform_create(self, serializer):
        shift = serializer.validated_data["shift"]
        person = serializer.validated_data["user"]
        requester = self.request.user

        is_admin = shift.event.can_run(requester)
        if not (is_admin or shift.is_led_by(requester)):
            raise PermissionDenied("Only an admin or this oppgave's leader can flag someone.")
        if person.pk == requester.pk:
            raise ValidationError("You can't flag yourself.")

        assignment = Assignment.objects.filter(shift=shift, user=person).select_related("oppgave_slot").first()
        if not assignment:
            raise ValidationError("That person isn't assigned to this vakt.")
        if not (is_admin or assignment.oppgave_slot.is_led_by(requester)):
            raise PermissionDenied("That person isn't on an oppgave you lead.")

        serializer.save(event=shift.event, oppgave_slot=assignment.oppgave_slot, flagged_by=requester)

    def perform_update(self, serializer):
        flag = serializer.instance
        if not (flag.event.can_run(self.request.user) or flag.flagged_by_id == self.request.user.pk):
            raise PermissionDenied("Only an admin or the leader who flagged them can edit this.")
        # Only the note is editable -- who/where the flag is about is fixed
        # at creation, so a flag can't be re-pointed at someone else.
        if set(serializer.validated_data) - {"note"}:
            raise ValidationError("Only the note can be changed.")
        serializer.save()

    def perform_destroy(self, instance):
        if not (instance.event.can_run(self.request.user) or instance.flagged_by_id == self.request.user.pk):
            raise PermissionDenied("Only an admin or the leader who flagged them can remove this.")
        instance.delete()


class RatingViewSet(viewsets.ModelViewSet):
    """Post-event ratings of volunteers -- see Rating. Internal only: the
    queryset is scoped to event admins (everything on their events), each
    rater's own ratings and, when the event's rating_visibility is "team",
    ratings on oppgaver the viewer leads. A rated volunteer -- or anyone else
    -- gets an empty list, never a rating of themselves.

    A leader can rate only someone with an Assignment on an oppgave they lead
    (admins: anyone assigned on their event's vakter), and only once per
    vakt -- edit the existing rating to change it."""

    serializer_class = RatingSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        user = self.request.user
        admin_event_ids = Membership.objects.filter(
            user=user, role__in=Membership.RUNNING_ROLES
        ).values("event_id")
        queryset = Rating.objects.select_related("user", "rated_by", "shift", "oppgave_slot__skill").filter(
            Q(event_id__in=admin_event_ids)
            | Q(rated_by=user)
            | Q(event__rating_visibility=Event.RATING_VISIBILITY_TEAM, oppgave_slot__leaders=user)
        ).distinct()

        params = self.request.query_params
        for param, field in (("event", "event_id"), ("shift", "shift_id"), ("user", "user_id")):
            value = params.get(param)
            if value:
                queryset = queryset.filter(**{field: value})
        return queryset

    def perform_create(self, serializer):
        shift = serializer.validated_data["shift"]
        person = serializer.validated_data["user"]
        requester = self.request.user

        is_admin = shift.event.can_run(requester)
        if not (is_admin or shift.is_led_by(requester)):
            raise PermissionDenied("Only an admin or this oppgave's leader can rate someone.")
        if person.pk == requester.pk:
            raise ValidationError("You can't rate yourself.")

        assignment = Assignment.objects.filter(shift=shift, user=person).select_related("oppgave_slot").first()
        if not assignment:
            raise ValidationError("That person isn't assigned to this vakt.")
        if not (is_admin or assignment.oppgave_slot.is_led_by(requester)):
            raise PermissionDenied("That person isn't on an oppgave you lead.")
        if Rating.objects.filter(shift=shift, user=person, rated_by=requester).exists():
            raise ValidationError("You have already rated this person on this vakt -- edit the existing rating.")

        serializer.save(event=shift.event, oppgave_slot=assignment.oppgave_slot, rated_by=requester)

    def perform_update(self, serializer):
        rating = serializer.instance
        if not (rating.event.can_run(self.request.user) or rating.rated_by_id == self.request.user.pk):
            raise PermissionDenied("Only an admin or the leader who gave this rating can edit it.")
        # Only level and note are editable -- who/where the rating is about
        # is fixed at creation, so it can't be re-pointed at someone else.
        if set(serializer.validated_data) - {"level", "note"}:
            raise ValidationError("Only the level and note can be changed.")
        serializer.save()

    def perform_destroy(self, instance):
        if not (instance.event.can_run(self.request.user) or instance.rated_by_id == self.request.user.pk):
            raise PermissionDenied("Only an admin or the leader who gave this rating can remove it.")
        instance.delete()


class StandingViewSet(viewsets.ViewSet):
    """Internal volunteer standing -- see api/standing.py. Admin-only and
    read-mostly: standing is derived from ratings, check-ins and flags, and
    the only thing an admin can write is an override with a reason. Only
    data from events the requester administers is ever counted or listed;
    anyone who administers no event gets an empty list. The volunteer being
    described has no access at all (lookup is by user id, so a volunteer
    asking about themselves is just "not in your scope" -> 404)."""

    permission_classes = [permissions.IsAuthenticated]

    def _rows(self, request):
        admin_event_ids = list(
            Membership.objects.filter(
                user=request.user, role__in=Membership.RUNNING_ROLES
            ).values_list("event_id", flat=True)
        )
        if not admin_event_ids:
            return []
        rows = compute_standings(admin_event_ids)
        users = get_user_model().objects.in_bulk(list(rows))
        result = []
        for user_id, row in rows.items():
            person = users.get(user_id)
            if person is None:
                continue
            result.append(
                {
                    **row,
                    "user_email": person.email,
                    "user_name": f"{person.first_name} {person.last_name}".strip(),
                }
            )
        result.sort(key=lambda r: (r["user_name"] or r["user_email"]).lower())
        return result

    def list(self, request):
        rows = self._rows(request)
        wanted = request.query_params.get("standing")
        if wanted:
            rows = [r for r in rows if r["standing"] == wanted]
        return Response(rows)

    def retrieve(self, request, pk=None):
        for row in self._rows(request):
            if str(row["user"]) == str(pk):
                return Response(row)
        return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

    @action(detail=True, methods=["put", "delete"], url_path="override")
    def override(self, request, pk=None):
        """PUT {level: good|concern, note} sets the manual override; DELETE
        clears it, returning the person to their automatic standing."""
        if not any(str(r["user"]) == str(pk) for r in self._rows(request)):
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        target = get_object_or_404(get_user_model(), pk=pk)

        if request.method == "DELETE":
            StandingOverride.objects.filter(user=target).delete()
            return Response(status=status.HTTP_204_NO_CONTENT)

        level = request.data.get("level")
        note = str(request.data.get("note") or "").strip()
        if level not in dict(StandingOverride.LEVEL_CHOICES):
            raise ValidationError({"level": "Must be 'good' or 'concern'."})
        if not note:
            raise ValidationError({"note": "A note explaining the override is required."})
        if len(note) > 300:
            raise ValidationError({"note": "Keep the note under 300 characters."})
        StandingOverride.objects.update_or_create(
            user=target, defaults={"level": level, "note": note, "set_by": request.user}
        )
        return self.retrieve(request, pk=pk)
