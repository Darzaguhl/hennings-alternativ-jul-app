"""Admin-only API for the donor/food CRM (see models.Donor and friends).

Everything here is limited to admins of *some* event: the data is
organisation-wide (relationships and the yearly plan span events), and it
holds business contacts' personal details and prices. Anyone else gets 403.
"""

from collections import Counter, defaultdict
from decimal import Decimal

from django.db import transaction
from django.db.models import Prefetch, Q
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action, api_view, parser_classes, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response

from . import plan_suggestions
from .crm import PIPELINE_VIEWS, donor_history, forecast, guest_totals, pipeline_counts, pipeline_queryset, plan_year
from .crm_import import ImportError_, import_workbook
from .crm_serializers import (
    DonorContactSerializer,
    DonorMessageSerializer,
    DonorNoteSerializer,
    DonorSerializer,
    FoodItemSerializer,
    GuestCountSerializer,
    PlanGoodSerializer,
    PlanLineSerializer,
    line_cost,
)
from . import donor_inbox, signup_mail
from .ai import AIError
from .models import Donor, DonorContact, DonorMessage, DonorNote, FoodItem, GuestCount, PlanLine
from .views import _runs_systems_anywhere

MAX_IMPORT_BYTES = 10 * 1024 * 1024


class IsCrmAdmin(permissions.BasePermission):
    message = "Only an admin can use the CRM."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and _runs_systems_anywhere(request.user))


def _year_param(request, default=None):
    value = request.query_params.get("year") or request.data.get("year")
    if value in (None, ""):
        if default is not None:
            return default
        raise ValidationError({"year": "year is required."})
    try:
        year = int(value)
    except (TypeError, ValueError):
        raise ValidationError({"year": "year must be a number."})
    if not 2000 <= year <= 2100:
        raise ValidationError({"year": "year is out of range."})
    return year


def _expected_guests(request):
    raw = request.query_params.get("expected_guests") or request.data.get("expected_guests")
    if raw in (None, ""):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ValidationError({"expected_guests": "must be a whole number."})
    if value <= 0:
        raise ValidationError({"expected_guests": "must be positive."})
    return value


class DonorViewSet(viewsets.ModelViewSet):
    serializer_class = DonorSerializer
    permission_classes = [IsCrmAdmin]

    def get_queryset(self):
        queryset = Donor.objects.prefetch_related(
            "contacts", Prefetch("lines", queryset=PlanLine.objects.select_related("item"))
        )
        params = self.request.query_params
        if params.get("search"):
            term = params["search"]
            queryset = queryset.filter(
                Q(name__icontains=term) | Q(contacts__name__icontains=term) | Q(contacts__email__icontains=term)
            ).distinct()
        if params.get("relationship"):
            queryset = queryset.filter(relationship=params["relationship"])
        if params.get("kind"):
            queryset = queryset.filter(kind=params["kind"])
        if params.get("active") in ("true", "1"):
            queryset = queryset.filter(is_active=True)
        return queryset

    @action(detail=True, methods=["get"], url_path="history")
    def history(self, request, pk=None):
        """GET: the donor's whole story, newest first: messages, notes about contact, and each gift line, plus a
        total per year (what arrived, and what it is worth)."""
        return Response(donor_history(self.get_object()))

    @action(detail=True, methods=["post"], url_path="thank")
    def thank(self, request, pk=None):
        """POST {year}: one thank-you for everything this donor gave that year. Marks each line that arrived and was
        not yet thanked, and counts as contact with the donor. Answers with what it changed, so it can be undone."""
        donor = self.get_object()
        year = _year_param(request)
        today = timezone.localdate()
        with transaction.atomic():
            lines = PlanLine.objects.select_for_update().filter(
                donor=donor, year=year, status=PlanLine.STATUS_DELIVERED, thanked_on__isnull=True
            )
            thanked = list(lines.values_list("id", flat=True))
            previous = donor.last_contacted_on
            if thanked:
                # .update() does not touch auto_now fields by itself.
                PlanLine.objects.filter(id__in=thanked).update(thanked_on=today, updated_at=timezone.now())
                if previous is None or previous < today:
                    donor.last_contacted_on = today
                    donor.save(update_fields=["last_contacted_on"])
        return Response({"thanked": thanked, "previous_last_contacted_on": previous})

    @action(detail=True, methods=["post"], url_path="thank-draft")
    def thank_draft(self, request, pk=None):
        """POST {year[, instruction]}: a draft thank-you for what arrived from this donor that year, to read and send
        oneself. Nothing is saved or sent."""
        year = _year_param(request)
        draft = donor_inbox.draft_thanks(self.get_object(), year, str(request.data.get("instruction") or ""))
        if draft is None:
            raise ValidationError({"detail": f"Det er ikke noe mottatt å takke for i {year}."})
        return Response(draft)

    @action(detail=True, methods=["post"], url_path="merge")
    def merge(self, request, pk=None):
        """POST {into: <donor id>}: fold this donor into another -- for the
        duplicates a spreadsheet import inevitably makes ("Bama" / "BAMA
        Dagligvare"). Contacts and lines move over; where both already have a
        line for the same item and year, the target's is kept and only its
        blank fields are filled from the other. The donor is then deleted."""
        source = self.get_object()
        try:
            target = Donor.objects.get(pk=request.data.get("into"))
        except (Donor.DoesNotExist, ValueError, TypeError):
            raise ValidationError({"into": "Choose the donor to merge into."})
        if target.pk == source.pk:
            raise ValidationError({"into": "A donor can't be merged into itself."})

        with transaction.atomic():
            for contact in source.contacts.all():
                duplicate = (
                    target.contacts.filter(email__iexact=contact.email).exists()
                    if contact.email
                    else target.contacts.filter(name__iexact=contact.name).exists()
                )
                if duplicate:
                    contact.delete()
                else:
                    contact.donor, contact.is_primary = target, False
                    contact.save()
            for line in source.lines.all():
                clash = PlanLine.objects.filter(year=line.year, item=line.item, donor=target).first()
                if clash is None:
                    line.donor = target
                    line.save()
                    continue
                for field in ("unit", "quantity_requested", "quantity_confirmed", "quantity_received", "quantity_note",
                              "unit_price", "price_note", "delivery_date", "ran_out_note", "comment", "next_year_note",
                              "leftover_quantity", "estimated_value", "pickup_from", "pickup_to", "pickup_address",
                              "pickup_driver", "pickup_vehicle", "expiry_date", "next_action", "next_action_on",
                              "accounted_on", "thanked_on"):
                    if getattr(clash, field) in (None, "") and getattr(line, field) not in (None, ""):
                        setattr(clash, field, getattr(line, field))
                clash.save()
                line.delete()
            source.lines_arranged.update(via_donor=target)
            # The history goes with them: messages would lose their donor, notes would be deleted with it.
            source.messages.update(donor=target)
            source.hotel_stays.update(hotel=target)
            source.hotel_bookings.update(sponsor=target)
            source.contact_notes.update(donor=target)
            if source.notes:
                target.notes = f"{target.notes}\n{source.notes}".strip()
            for field in ("owner_name", "next_contact_on", "last_contacted_on"):
                if not getattr(target, field) and getattr(source, field):
                    setattr(target, field, getattr(source, field))
            if target.relationship == Donor.REL_UNKNOWN:
                target.relationship = source.relationship
            elif source.relationship not in (Donor.REL_UNKNOWN, target.relationship):
                target.relationship = Donor.REL_BOTH
            target.save()
            source.delete()
        return Response(self.get_serializer(self.get_queryset().get(pk=target.pk)).data)


class DonorContactViewSet(viewsets.ModelViewSet):
    serializer_class = DonorContactSerializer
    permission_classes = [IsCrmAdmin]

    # A hotel's address also files earlier mail from it on the hotel.
    def perform_create(self, serializer):
        donor_inbox.pull_in_hotel_mail(serializer.save())

    def perform_update(self, serializer):
        donor_inbox.pull_in_hotel_mail(serializer.save())

    def get_queryset(self):
        queryset = DonorContact.objects.all()
        if self.request.query_params.get("donor"):
            queryset = queryset.filter(donor_id=self.request.query_params["donor"])
        return queryset


class DonorNoteViewSet(viewsets.ModelViewSet):
    """Notes about contact with a donor (a call, a meeting). Adding one also moves the donor's «sist kontaktet» date
    forward if the contact was after it."""

    serializer_class = DonorNoteSerializer
    permission_classes = [IsCrmAdmin]
    http_method_names = ["get", "post", "patch", "delete"]

    def get_queryset(self):
        queryset = DonorNote.objects.select_related("donor", "created_by")
        if self.request.query_params.get("donor"):
            queryset = queryset.filter(donor_id=self.request.query_params["donor"])
        return queryset

    def perform_create(self, serializer):
        note = serializer.save(created_by=self.request.user)
        donor = note.donor
        if note.occurred_on <= timezone.localdate() and (donor.last_contacted_on is None or note.occurred_on > donor.last_contacted_on):
            donor.last_contacted_on = note.occurred_on
            donor.save(update_fields=["last_contacted_on"])


class DonorMessageViewSet(viewsets.ModelViewSet):
    """The donor inbox. A message is added by pasting it in (here), by the public donation form, or by a feed
    from a mailbox. Sorting and drafting are suggestions; nothing is sent from here."""

    serializer_class = DonorMessageSerializer
    permission_classes = [IsCrmAdmin]
    http_method_names = ["get", "post", "patch", "delete"]

    def get_queryset(self):
        queryset = DonorMessage.objects.select_related("donor")
        wanted = self.request.query_params.get("status")
        if wanted in dict(DonorMessage.STATUS_CHOICES):
            queryset = queryset.filter(status=wanted)
        donor = self.request.query_params.get("donor")
        if donor:
            queryset = queryset.filter(donor_id=donor)
        topic = self.request.query_params.get("topic")
        if topic in dict(DonorMessage.TOPIC_CHOICES):
            queryset = queryset.filter(topic=topic)
        mailbox = self.request.query_params.get("mailbox")
        if mailbox:
            queryset = queryset.filter(mailbox__iexact=mailbox)
        return queryset

    @action(detail=False, methods=["get"], url_path="mailboxes")
    def mailboxes(self, request):
        """The mailboxes mail has come from, for the filter."""
        found = DonorMessage.objects.exclude(mailbox="").values_list("mailbox", flat=True).order_by("mailbox").distinct()
        return Response(list(found))

    @action(detail=True, methods=["post"], url_path="to-hotel")
    def to_hotel(self, request, pk=None):
        """This sender is a hotel: make (or find) it, with the sender as a contact, and file the mail on it."""
        message = self.get_object()
        donor_inbox.to_hotel(message)
        return Response(self.get_serializer(message).data)

    @action(detail=True, methods=["post"], url_path="to-artists")
    def to_artists(self, request, pk=None):
        """Move this mail to the artists by hand (when the AI is off, or got it wrong)."""
        message = self.get_object()
        donor_inbox.to_artists(message)
        return Response(self.get_serializer(message).data)

    def perform_create(self, serializer):
        data = serializer.validated_data
        if not str(data.get("body", "")).strip():
            raise ValidationError({"body": ["Lim inn teksten i meldingen."]})
        serializer.instance = donor_inbox.intake(
            DonorMessage.SOURCE_PASTED,
            body=data["body"], subject=data.get("subject", ""), from_name=data.get("from_name", ""),
            from_email=data.get("from_email", ""), organisation=data.get("organisation", ""),
            phone=data.get("phone", ""), donor=data.get("donor"),
        )

    def perform_update(self, serializer):
        message = serializer.instance
        was = message.status
        saved = serializer.save()
        if saved.status != was:
            saved.handled_by, saved.handled_at = (None, None) if saved.status == DonorMessage.STATUS_NEW else (self.request.user, timezone.now())
            saved.save(update_fields=["handled_by", "handled_at"])

    @action(detail=True, methods=["post"], url_path="sort")
    def sort_again(self, request, pk=None):
        """Let the AI read it again, in the background."""
        message = self.get_object()
        if message.direction == DonorMessage.DIR_OUT:
            raise ValidationError({"detail": "En sendt e-post blir ikke sortert."})
        message.ai_status = DonorMessage.AI_PENDING
        message.save(update_fields=["ai_status"])
        donor_inbox.start_sorting(message)
        return Response(self.get_serializer(message).data)

    def _line_id(self, request):
        line = request.data.get("line")
        if not isinstance(line, int):
            raise ValidationError({"line": "Velg hvilken linje det gjelder."})
        return line

    @action(detail=True, methods=["post"], url_path="apply-plan")
    def apply_plan(self, request, pk=None):
        """POST {line: id}: put what this mail says about one food line on that line."""
        message = self.get_object()
        try:
            message = plan_suggestions.apply(message, self._line_id(request), actor=request.user)
        except plan_suggestions.Refused as err:
            raise ValidationError({"detail": str(err)})
        return Response(self.get_serializer(message).data)

    @action(detail=True, methods=["post"], url_path="add-plan")
    def add_plan(self, request, pk=None):
        """POST {item, item_name, quantity, unit, donor_name}: a new food line for one of the mail's goods."""
        message = self.get_object()
        good = PlanGoodSerializer(data=request.data)
        good.is_valid(raise_exception=True)
        checked = dict(good.validated_data)
        try:
            message = plan_suggestions.add(message, checked.pop("item"), actor=request.user, **checked)
        except plan_suggestions.Refused as err:
            raise ValidationError({"detail": str(err)})
        return Response(self.get_serializer(message).data)

    @action(detail=True, methods=["post"], url_path="undo-plan")
    def undo_plan(self, request, pk=None):
        """POST {line: id}: take that back, if the line has not been edited since."""
        message = self.get_object()
        try:
            message = plan_suggestions.undo(message, self._line_id(request))
        except plan_suggestions.Refused as err:
            raise ValidationError({"detail": str(err)})
        return Response(self.get_serializer(message).data)

    @action(detail=True, methods=["post"], url_path="apply")
    def apply_signup(self, request, pk=None):
        """POST {actions: [index, …]}: do the chosen actions of a signup mail's plan (all or nothing), and tell the volunteer."""
        message = self.get_object()
        indexes = request.data.get("actions")
        if not isinstance(indexes, list):
            raise ValidationError({"actions": "Velg hvilke handlinger som skal utføres."})
        try:
            signup_mail.apply(message, indexes, actor=request.user)
        except signup_mail.SignupRefused as err:
            raise ValidationError({"detail": str(err)})
        return Response(self.get_serializer(message).data)

    @action(detail=True, methods=["post"], url_path="undo")
    def undo_signup(self, request, pk=None):
        """Take back what was done about a signup mail (all or nothing), and tell the volunteer."""
        message = self.get_object()
        try:
            signup_mail.undo(message, actor=request.user)
        except signup_mail.SignupRefused as err:
            raise ValidationError({"detail": str(err)})
        return Response(self.get_serializer(message).data)

    @action(detail=True, methods=["post"], url_path="draft")
    def draft(self, request, pk=None):
        """POST {instruction}: a reply draft, saved on the message. Takes a few seconds."""
        message = self.get_object()
        if message.direction == DonorMessage.DIR_OUT:
            raise ValidationError({"detail": "Det lages ikke svarutkast til en e-post vi har sendt."})
        try:
            donor_inbox.draft_reply(message, request.data.get("instruction", ""))
        except AIError as err:
            return Response({"detail": err.message}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response(self.get_serializer(message).data)


class FoodItemViewSet(viewsets.ModelViewSet):
    serializer_class = FoodItemSerializer
    permission_classes = [IsCrmAdmin]
    queryset = FoodItem.objects.all()

    def perform_destroy(self, instance):
        # Deleting an item would take every year's lines for it with it.
        if instance.lines.exists():
            raise ValidationError("This item has plan lines. Remove or cancel those first.")
        instance.delete()


class PlanLineViewSet(viewsets.ModelViewSet):
    serializer_class = PlanLineSerializer
    permission_classes = [IsCrmAdmin]

    def get_queryset(self):
        queryset = PlanLine.objects.select_related("item", "donor", "via_donor")
        params = self.request.query_params
        for param, field in (("year", "year"), ("donor", "donor_id"), ("item", "item_id"), ("status", "status")):
            if params.get(param):
                queryset = queryset.filter(**{field: params[param]})
        if params.get("search"):
            queryset = queryset.filter(Q(item__name__icontains=params["search"]) | Q(donor__name__icontains=params["search"]))
        if params.get("view"):
            if params["view"] not in PIPELINE_VIEWS:
                raise ValidationError({"view": "Unknown list."})
            queryset = pipeline_queryset(params["view"], queryset)
        return queryset


class GuestCountViewSet(viewsets.ModelViewSet):
    serializer_class = GuestCountSerializer
    permission_classes = [IsCrmAdmin]

    def get_queryset(self):
        queryset = GuestCount.objects.all()
        if self.request.query_params.get("year"):
            queryset = queryset.filter(date__year=_year_param(self.request))
        return queryset


@api_view(["GET"])
@permission_classes([IsCrmAdmin])
def crm_forecast(request):
    """GET ?year=2026[&expected_guests=N]: a suggested quantity per item for
    that year, learned from earlier years, each with its reasons and a
    comparison to what is already planned."""
    year = _year_param(request)
    return Response({"year": year, "guest_totals": guest_totals(), "items": forecast(year, _expected_guests(request))})


@api_view(["POST"])
@permission_classes([IsCrmAdmin])
def crm_plan_year(request):
    """POST {year[, expected_guests]}: start that year's plan from the latest
    earlier one, with the suggested quantities. Never touches existing lines."""
    year = _year_param(request)
    with transaction.atomic():
        result = plan_year(year, _expected_guests(request))
    return Response({"year": year, **result}, status=status.HTTP_201_CREATED if result["created"] else status.HTTP_200_OK)


@api_view(["GET"])
@permission_classes([IsCrmAdmin])
def crm_summary(request):
    """GET ?year=: headline numbers for one year's plan, plus which years exist."""
    years = sorted(set(PlanLine.objects.values_list("year", flat=True)), reverse=True)
    year = _year_param(request, default=years[0] if years else 0)
    lines = list(PlanLine.objects.filter(year=year).exclude(status__in=(PlanLine.STATUS_CANCELLED, PlanLine.STATUS_DECLINED)).select_related("item"))
    by_status = Counter(line.status for line in lines)
    by_acquisition = Counter(line.acquisition for line in lines)
    cost = sum((c for c in (line_cost(line) for line in lines) if c is not None), Decimal("0"))
    unpriced = sum(
        1 for line in lines if line.acquisition in ("purchase", "mixed") and line_cost(line) is None
    )
    outcomes = Counter(line.outcome for line in lines if line.outcome)
    return Response(
        {
            "years": years,
            "year": year,
            "lines": len(lines),
            "by_status": dict(by_status),
            "by_acquisition": dict(by_acquisition),
            "estimated_cost": cost,
            "unpriced_purchase_lines": unpriced,
            "outcomes": dict(outcomes),
            "pipeline": pipeline_counts(PlanLine.objects.filter(year=year)),
            "guests": guest_totals().get(year),
        }
    )


@api_view(["POST"])
@permission_classes([IsCrmAdmin])
@parser_classes([MultiPartParser])
def crm_import(request):
    """POST multipart {file, dry_run?}: read the food workbook into the CRM
    (see crm_import.py). With dry_run=true nothing is saved -- the report
    shows what *would* happen, including how supplier names were matched."""
    upload = request.FILES.get("file")
    if not upload:
        raise ValidationError({"file": "Choose an Excel file (.xlsx)."})
    if not upload.name.lower().endswith(".xlsx"):
        raise ValidationError({"file": "The file must be an Excel workbook (.xlsx)."})
    if upload.size > MAX_IMPORT_BYTES:
        raise ValidationError({"file": "The file is too large (limit 10 MB)."})
    dry_run = str(request.data.get("dry_run", "")).lower() in ("1", "true", "yes")
    try:
        report = import_workbook(upload, dry_run=dry_run)
    except ImportError_ as err:
        raise ValidationError({"file": str(err)})
    return Response(report)
