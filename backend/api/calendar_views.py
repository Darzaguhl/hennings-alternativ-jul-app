"""The booking calendar: the programme (who plays where and when) and hotel bookings. Admin and eier only."""

from django.db import transaction
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from . import hotel as hotel_rooms
from .crm_views import IsCrmAdmin
from .models import Donor, HotelBooking, HotelRequest, ProgrammeSlot


class ProgrammeSlotSerializer(serializers.ModelSerializer):
    artist_name = serializers.CharField(source="artist.name", read_only=True)
    clashes = serializers.SerializerMethodField()

    class Meta:
        model = ProgrammeSlot
        fields = ["id", "artist", "artist_name", "date", "start_time", "end_time", "stage", "note", "clashes"]

    def validate(self, attrs):
        start = attrs.get("start_time", getattr(self.instance, "start_time", None))
        end = attrs.get("end_time", getattr(self.instance, "end_time", None))
        if start == end:
            raise serializers.ValidationError({"end_time": "Start og slutt kan ikke være like."})
        return attrs

    def get_clashes(self, obj):
        """What overlaps it: something else on the same stage, or the same act somewhere else. A warning only."""
        everything = self.context.get("slots")
        if everything is None:  # one row, after a save
            everything = self.context["slots"] = list(ProgrammeSlot.objects.select_related("artist"))
        start, end = obj.period
        found = []
        for other in everything:
            if other.id == obj.id:
                continue
            begins, ends = other.period
            if not (begins < end and start < ends):
                continue
            if other.artist_id == obj.artist_id:
                found.append(f"{other.artist.name} har en annen opptreden {other.start_time:%H:%M}–{other.end_time:%H:%M}")
            elif obj.stage and other.stage.strip().lower() == obj.stage.strip().lower():
                found.append(f"{other.artist.name} er på {obj.stage} {other.start_time:%H:%M}–{other.end_time:%H:%M}")
        return found


class ProgrammeSlotViewSet(viewsets.ModelViewSet):
    serializer_class = ProgrammeSlotSerializer
    permission_classes = [IsCrmAdmin]
    http_method_names = ["get", "post", "patch", "delete"]
    queryset = ProgrammeSlot.objects.select_related("artist")

    def list(self, request, *args, **kwargs):
        slots = list(self.get_queryset())  # read once, and compared with each other in memory
        context = {**self.get_serializer_context(), "slots": slots}
        return Response(ProgrammeSlotSerializer(slots, many=True, context=context).data)


class HotelBookingSerializer(serializers.ModelSerializer):
    artist_name = serializers.CharField(source="artist.name", read_only=True, default=None)
    sponsor_name = serializers.CharField(source="sponsor.name", read_only=True, default=None)
    hotel_name = serializers.CharField(source="hotel.name", read_only=True, default=None)
    artist_email = serializers.SerializerMethodField()

    class Meta:
        model = HotelBooking
        extra_kwargs = {"guest_name": {"required": False, "allow_blank": True}}
        fields = [
            "id", "guest", "guest_name", "guest_type", "artist", "artist_name", "hotel", "hotel_name", "rooms", "check_in", "check_out", "status",
            "cancel_by", "payment", "price", "sponsor", "sponsor_name", "notes", "told_at", "artist_email",
        ]
        read_only_fields = ["told_at"]

    def get_artist_email(self, obj):
        """Where news about an artist's room goes."""
        if obj.guest_id or not obj.artist_id:
            return ""
        contact = hotel_rooms.artist_contact(obj.artist)
        return contact.email if contact else ""

    def validate_hotel(self, value):
        if value and value.kind != Donor.KIND_HOTEL:
            raise serializers.ValidationError("Velg et hotell.")
        return value

    def validate_guest(self, value):
        if value and value.deleted_at is not None:
            raise serializers.ValidationError("Den personen finnes ikke lenger.")
        return value

    def validate(self, attrs):
        current = lambda field: attrs[field] if field in attrs else getattr(self.instance, field, None)
        person = current("guest")
        if person:
            if current("guest_type") == "artist":
                raise serializers.ValidationError({"guest": "En artist har ingen profil: skriv navnet i stedet."})
            # The name shown in the list is the person's own.
            attrs["guest_name"] = (person.get_full_name().strip() or person.email or person.username)[:150]
        elif not str(current("guest_name") or "").strip():
            raise serializers.ValidationError({"guest_name": "Skriv hvem rommet er til."})
        check_in = attrs.get("check_in", getattr(self.instance, "check_in", None))
        check_out = attrs.get("check_out", getattr(self.instance, "check_out", None))
        if check_in and check_out and check_out <= check_in:
            raise serializers.ValidationError({"check_out": "Utsjekk må være etter innsjekk."})
        if check_in and check_out and (check_out - check_in).days > 60:
            raise serializers.ValidationError({"check_out": "Oppholdet kan ikke være lengre enn 60 netter."})
        if attrs.get("rooms") == 0:
            raise serializers.ValidationError({"rooms": "Minst ett rom."})
        return attrs


class HotelBookingViewSet(viewsets.ModelViewSet):
    serializer_class = HotelBookingSerializer
    permission_classes = [IsCrmAdmin]
    http_method_names = ["get", "post", "patch", "delete"]
    queryset = HotelBooking.objects.select_related("artist", "sponsor", "hotel", "guest")

    # A person with a confirmed room is told when they get it, when it changes and when it goes.
    def perform_create(self, serializer):
        with transaction.atomic():
            hotel_rooms.tell(None, hotel_rooms.snapshot(serializer.save()))

    def perform_update(self, serializer):
        with transaction.atomic():
            before = hotel_rooms.snapshot(serializer.instance)
            hotel_rooms.tell(before, hotel_rooms.snapshot(serializer.save()))

    def perform_destroy(self, instance):
        with transaction.atomic():
            before = hotel_rooms.snapshot(instance)
            instance.delete()
            hotel_rooms.tell(before, None)

    @action(detail=True, methods=["post"], url_path="send")
    def send(self, request, pk=None):
        """E-mail the artist about a confirmed room again (the first one goes by itself)."""
        booking = self.get_object()
        contact = None if booking.guest_id else hotel_rooms.artist_contact(booking.artist)
        if booking.status != HotelBooking.STATUS_CONFIRMED or contact is None:
            raise serializers.ValidationError({"detail": "Bare bekreftede rom til en artist med e-postadresse kan sendes."})
        news = hotel_rooms.snapshot(booking)
        line = f"Vi har bestilt hotellrom til {news['name']}: {hotel_rooms._describe(news['what'])}."
        if not hotel_rooms.mail_artist(booking.pk, contact.email, contact.name, "Hotellrom – Hennings Alternativ Jul", line):
            return Response({"detail": "E-posten kunne ikke sendes. Sjekk oppsettet hos Resend."}, status=status.HTTP_502_BAD_GATEWAY)
        booking.refresh_from_db()
        return Response(self.get_serializer(booking).data)


class HotelRequestSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    email = serializers.CharField(source="user.email", read_only=True)
    status = serializers.SerializerMethodField()

    class Meta:
        model = HotelRequest
        fields = ["id", "user", "name", "email", "check_in", "check_out", "note", "status", "created_at"]

    def get_name(self, obj):
        return obj.user.get_full_name().strip() or obj.user.email or obj.user.username

    def get_status(self, obj):
        return hotel_rooms.request_status(obj)


class HotelRequestViewSet(viewsets.ReadOnlyModelViewSet):
    """Who has asked for a room for the current arrangement."""

    serializer_class = HotelRequestSerializer
    permission_classes = [IsCrmAdmin]

    def get_queryset(self):
        return HotelRequest.objects.filter(event=hotel_rooms.active_event()).select_related("user", "event")

    @action(detail=True, methods=["post"], url_path="decline")
    def decline(self, request, pk=None):
        asked = self.get_object()
        with transaction.atomic():
            hotel_rooms.decline(asked)
        return Response(self.get_serializer(asked).data)

