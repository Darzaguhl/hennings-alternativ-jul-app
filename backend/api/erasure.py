"""Erasing a person (the app's «Slett konto», and a GDPR request an admin handles).

The person is not removed: the account row stays as an anonymous «Slettet bruker» with no
name, contact details, notes or sign-ins, so that what happened still counts (who was
placed where, how many turned up) without pointing at anyone. What is *about* the person
rather than a record of what happened -- notes, ratings, commendations, standing,
excuses, what they wrote about their own experience -- is deleted.

Nothing here keeps a way back to the person: no hash of the e-mail address, no list of who
asked. If something must be kept for a lawful reason it is a separate, deliberate decision
and not a side effect of erasing."""

import logging

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

from .models import (
    SignupNote,
    VaktDecision,
    AbsenceExcuse,
    Commendation,
    DriveRun,
    HotelBooking,
    HotelRequest,
    Invite,
    Membership,
    PasswordSetupToken,
    FloorRequest,
    Message,
    PlacementFeedback,
    PlanLink,
    PublishedPlacement,
    PushDevice,
    Rating,
    ShiftSignup,
    SocialIdentity,
    StandingOverride,
    X1Signup,
)

log = logging.getLogger(__name__)

# What the account is called afterwards, wherever a name is shown.
FIRST_NAME, LAST_NAME = "Slettet", "bruker"


class ErasureError(Exception):
    """Someone who can't be erased, and why (shown to whoever asked)."""


def erase_user(user):
    if user.deleted_at is not None:
        return
    if user.is_superuser or user.is_staff:
        raise ErasureError("Kontoen har administratortilgang i systemet. Kontakt utvikleren.")
    if Membership.objects.filter(user=user, role__in=[Membership.ROLE_OWNER, Membership.ROLE_ADMIN]).exists():
        raise ErasureError("Kontoen er eier eller administrator. Fjern den rollen først under Roller.")

    address = user.email
    avatar = user.avatar.name if user.avatar else ""
    with transaction.atomic():
        # Sessions first, so nothing signed in survives.
        for token in OutstandingToken.objects.filter(user=user):
            BlacklistedToken.objects.get_or_create(token=token)

        SocialIdentity.objects.filter(user=user).delete()
        PushDevice.objects.filter(user=user).delete()
        PublishedPlacement.objects.filter(user=user).delete()
        Message.objects.filter(user=user).delete()
        PlacementFeedback.objects.filter(user=user).delete()
        FloorRequest.objects.filter(Q(user=user) | Q(mate=user)).delete()  # may hold what they wrote
        PlanLink.objects.filter(user=user).delete()
        PasswordSetupToken.objects.filter(user=user).delete()
        Membership.objects.filter(user=user).delete()  # check-in staff access
        X1Signup.objects.filter(user=user).delete()
        SignupNote.objects.filter(user=user).delete()
        DriveRun.objects.filter(driver=user).update(driver=None)
        user.drive_runs_helped.clear()
        for run in DriveRun.objects.filter(told=user):
            run.told.remove(user)
        VaktDecision.objects.filter(user=user).update(message="")
        if address:
            Invite.objects.filter(email__iexact=address).delete()

        # About the person, not a record of what happened.
        Commendation.objects.filter(user=user).delete()
        Rating.objects.filter(user=user).delete()
        StandingOverride.objects.filter(user=user).delete()
        AbsenceExcuse.objects.filter(user=user).delete()
        ShiftSignup.objects.filter(user=user).update(has_relevant_experience=None, experience_notes="")
        # The room stays in the count and the accounts, without a name or a note about the person.
        HotelRequest.objects.filter(user=user).delete()
        HotelBooking.objects.filter(guest=user).update(guest=None, guest_name=f"{FIRST_NAME} {LAST_NAME}", notes="")

        # The account itself. The e-mail address and username are freed, so the person
        # can sign up again later as someone new.
        user.username = f"slettet-{user.pk}"
        user.email = ""
        user.first_name, user.last_name = FIRST_NAME, LAST_NAME
        user.phone, user.address, user.birthdate = None, "", None
        user.about = user.experience_notes = user.admin_notes = ""
        user.avatar = None
        user.is_active = False
        user.set_unusable_password()
        user.deleted_at = timezone.now()
        user.save()
        user.skills.clear()
        user.groups.clear()
        user.user_permissions.clear()

    if avatar:
        try:
            user.avatar.storage.delete(avatar)
        except Exception:  # noqa: BLE001 -- the record is erased; a stray file is cleaned up later
            log.warning("Could not delete an avatar file", exc_info=True)
