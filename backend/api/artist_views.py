"""Artists («Booking → Artister»): a profile for each act, like a donor's, with contacts, dated notes, its mail and an
application for each Christmas it wants to play; and the public «Vil du opptre?» form. Admin and eier only, like the
rest of the contact handling."""

from django.db import transaction
from django.utils import timezone
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action, api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.response import Response

from . import artist_lookup, donor_inbox
from .ai import AIError
from .crm_views import IsCrmAdmin
from .models import Artist, ArtistApplication, ArtistContact, ArtistNote, ArtistRating, current_year
from .throttling import ArtistFormEmailRateThrottle, ArtistFormRateThrottle, ArtistLookupRateThrottle


def _person(user):
    return (user.get_full_name().strip() or user.email or user.username) if user else ""


class ArtistApplicationSerializer(serializers.ModelSerializer):
    ratings = serializers.SerializerMethodField()
    average = serializers.SerializerMethodField()

    class Meta:
        model = ArtistApplication
        fields = [
            "id", "artist", "created_at", "year", "status", "source", "contact_name", "email", "phone", "genre", "members",
            "description", "links", "preferred_days", "technical_needs", "fee", "needs_hotel", "ratings", "average",
        ]
        read_only_fields = ["created_at", "source"]

    def get_ratings(self, obj):
        viewer = self.context["request"].user
        return [
            {"name": _person(r.user), "stars": r.stars, "comment": r.comment, "mine": r.user_id == viewer.id}
            for r in obj.ratings.all()
        ]

    def get_average(self, obj):
        stars = [r.stars for r in obj.ratings.all()]
        return round(sum(stars) / len(stars), 1) if stars else None


class ArtistContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = ArtistContact
        fields = ["id", "artist", "name", "role", "email", "phone", "is_primary"]

    def validate_artist(self, value):
        if self.instance and value != self.instance.artist:
            raise serializers.ValidationError("En kontakt kan ikke flyttes til en annen artist.")
        return value

    def validate(self, attrs):
        current = lambda field: attrs[field] if field in attrs else getattr(self.instance, field, "")
        if not (current("name").strip() or current("email").strip() or current("phone").strip()):
            raise serializers.ValidationError("Skriv minst navn, e-post eller telefon.")
        return attrs


class ArtistSerializer(serializers.ModelSerializer):
    contacts = ArtistContactSerializer(many=True, read_only=True)
    applications = serializers.SerializerMethodField()
    lookup = serializers.SerializerMethodField()

    class Meta:
        model = Artist
        fields = ["id", "name", "genre", "links", "notes", "is_active", "created_at", "contacts", "applications", "lookup"]
        read_only_fields = ["created_at"]

    def get_applications(self, obj):
        rows = sorted(obj.applications.all(), key=lambda a: (a.year, a.created_at, a.id), reverse=True)
        return ArtistApplicationSerializer(rows, many=True, context=self.context).data

    def get_lookup(self, obj):
        newest = max(obj.lookups.all(), key=lambda x: (x.created_at, x.id), default=None)
        return artist_lookup.as_dict(newest) if newest else None


class ArtistNoteSerializer(serializers.ModelSerializer):
    class Meta:
        model = ArtistNote
        fields = ["id", "artist", "occurred_on", "kind", "text", "created_at"]
        read_only_fields = ["created_at"]
        extra_kwargs = {"text": {"max_length": 2000}}

    def validate_text(self, value):
        if not value.strip():
            raise serializers.ValidationError("Skriv hva som skjedde.")
        return value.strip()


def history(artist):
    """Everything about one act, newest first: applications, mail both ways, and notes about calls and meetings."""
    events = []
    for a in artist.applications.all():
        made = timezone.localtime(a.created_at)
        events.append({"type": "application", "id": a.id, "date": made.date().isoformat(), "at": made.isoformat(),
                       "year": a.year, "status": a.status, "source": a.source})
    for m in artist.messages.all():
        received = timezone.localtime(m.received_at)
        events.append({"type": "message", "id": m.id, "date": received.date().isoformat(), "at": received.isoformat(),
                       "direction": m.direction, "subject": m.subject, "body": m.body, "summary": m.ai_summary,
                       "from_email": m.from_email, "to_email": m.to_email, "mailbox": m.mailbox})
    for n in artist.contact_notes.select_related("created_by"):
        events.append({"type": "note", "id": n.id, "date": n.occurred_on.isoformat(), "at": n.created_at.isoformat(),
                       "kind": n.kind, "text": n.text, "by": _person(n.created_by)})
    for s in artist.slots.all():
        events.append({"type": "slot", "id": s.id, "date": s.date.isoformat(), "at": s.created_at.isoformat(),
                       "start_time": s.start_time.strftime("%H:%M"), "end_time": s.end_time.strftime("%H:%M"), "stage": s.stage})
    for h in artist.hotel_bookings.all():
        events.append({"type": "hotel", "id": h.id, "date": h.check_in.isoformat(), "at": h.created_at.isoformat(),
                       "check_out": h.check_out.isoformat(), "hotel": h.hotel.name if h.hotel else "", "guest_name": h.guest_name, "status": h.status})
    events.sort(key=lambda e: (e["date"], e["at"]), reverse=True)
    return {"events": events}


class ArtistViewSet(viewsets.ModelViewSet):
    serializer_class = ArtistSerializer
    permission_classes = [IsCrmAdmin]
    http_method_names = ["get", "post", "patch", "delete"]

    def get_queryset(self):
        return Artist.objects.prefetch_related("contacts", "applications__ratings__user", "lookups")

    def perform_create(self, serializer):
        """Added by hand: it gets an application for this Christmas, so it has a status to work with."""
        with transaction.atomic():
            artist = serializer.save()
            ArtistApplication.objects.create(artist=artist, name=artist.name, genre=artist.genre)

    def perform_destroy(self, instance):
        with transaction.atomic():
            instance.messages.all().delete()  # their mail is about nobody else
            instance.delete()

    @action(detail=True, methods=["post"], url_path="lookup", throttle_classes=[ArtistLookupRateThrottle])
    def lookup(self, request, pk=None):
        """Search the web for this act, in the background. The result is on the artist when it is done."""
        artist = self.get_object()
        try:
            artist_lookup.start(artist, request.user)
        except AIError as err:
            return Response({"detail": err.message}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response(self.get_serializer(self.get_queryset().get(pk=artist.pk)).data, status=status.HTTP_202_ACCEPTED)

    @action(detail=True, methods=["get"], url_path="history")
    def history(self, request, pk=None):
        return Response(history(self.get_object()))

    @action(detail=True, methods=["post"], url_path="merge")
    def merge(self, request, pk=None):
        """POST {into: <artist id>}: fold this profile into another, for the same act entered twice."""
        source = self.get_object()
        try:
            target = Artist.objects.get(pk=request.data.get("into"))
        except (Artist.DoesNotExist, ValueError, TypeError):
            raise serializers.ValidationError({"into": "Velg artisten den skal slås sammen med."})
        if target.pk == source.pk:
            raise serializers.ValidationError({"into": "En artist kan ikke slås sammen med seg selv."})
        with transaction.atomic():
            for contact in source.contacts.all():
                if contact.email and target.contacts.filter(email__iexact=contact.email).exists():
                    contact.delete()
                else:
                    contact.artist, contact.is_primary = target, False
                    contact.save()
            source.applications.update(artist=target)
            source.messages.update(artist=target)
            source.contact_notes.update(artist=target)
            source.slots.update(artist=target)
            source.hotel_bookings.update(artist=target)
            source.lookups.update(artist=target)
            target.genre = target.genre or source.genre
            target.links = "\n".join(dict.fromkeys(f"{target.links}\n{source.links}".split()))[:2000]
            target.notes = f"{target.notes}\n{source.notes}".strip()[:2000]
            target.save()
            source.delete()
        return Response(self.get_serializer(self.get_queryset().get(pk=target.pk)).data)


class ArtistApplicationViewSet(viewsets.ModelViewSet):
    serializer_class = ArtistApplicationSerializer
    permission_classes = [IsCrmAdmin]
    http_method_names = ["get", "post", "patch", "delete"]

    def get_queryset(self):
        return ArtistApplication.objects.select_related("artist").prefetch_related("ratings__user")

    def perform_create(self, serializer):
        artist = serializer.validated_data["artist"]
        year = serializer.validated_data.get("year") or current_year()
        if artist.applications.filter(year=year).exists():
            raise serializers.ValidationError({"year": "Artisten har allerede en søknad for det året."})
        serializer.save(name=artist.name, year=year)

    def perform_update(self, serializer):
        serializer.save(artist=serializer.instance.artist)  # an application stays with its act

    @action(detail=True, methods=["post"], url_path="rate")
    def rate(self, request, pk=None):
        """POST {stars: 1-5, comment?}: your own rating; sending again replaces it. stars 0 removes it."""
        application = self.get_object()
        try:
            stars = int(request.data.get("stars"))
        except (TypeError, ValueError):
            stars = -1
        if not 0 <= stars <= 5:
            raise serializers.ValidationError({"stars": "Velg fra 1 til 5 stjerner."})
        if stars == 0:
            ArtistRating.objects.filter(application=application, user=request.user).delete()
        else:
            ArtistRating.objects.update_or_create(
                application=application, user=request.user,
                defaults={"stars": stars, "comment": str(request.data.get("comment") or "").strip()[:500]},
            )
        return Response(self.get_serializer(self.get_queryset().get(pk=application.pk)).data)


class ArtistContactViewSet(viewsets.ModelViewSet):
    """Saving a contact's address also files earlier mail from it on the act."""

    serializer_class = ArtistContactSerializer
    permission_classes = [IsCrmAdmin]
    http_method_names = ["get", "post", "patch", "delete"]
    queryset = ArtistContact.objects.select_related("artist")

    def perform_create(self, serializer):
        donor_inbox.pull_in_mail(serializer.save())

    def perform_update(self, serializer):
        donor_inbox.pull_in_mail(serializer.save())


class ArtistNoteViewSet(viewsets.ModelViewSet):
    serializer_class = ArtistNoteSerializer
    permission_classes = [IsCrmAdmin]
    http_method_names = ["get", "post", "delete"]
    queryset = ArtistNote.objects.all()

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


# --- The public form -----------------------------------------------------------------------------------------------


class ArtistFormSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    contact_name = serializers.CharField(max_length=150)
    email = serializers.EmailField(max_length=254)
    phone = serializers.CharField(max_length=40, required=False, allow_blank=True, default="")
    genre = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    members = serializers.IntegerField(min_value=1, max_value=500, required=False, allow_null=True, default=None)
    description = serializers.CharField(max_length=3000)
    links = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    preferred_days = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    technical_needs = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")
    fee = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    needs_hotel = serializers.BooleanField(required=False, default=False)
    consent = serializers.BooleanField()

    def validate_consent(self, value):
        if value is not True:
            raise serializers.ValidationError("Du må godta at vi lagrer opplysningene for at vi kan kontakte deg.")
        return value


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([ArtistFormRateThrottle, ArtistFormEmailRateThrottle])
def artist_application(request):
    """POST from the website's «Vil du opptre?» page. `website` is a field people never see: a robot fills it in, and
    then it looks like it worked and nothing is saved.

    The same act coming back (same address and same name) gets a new application on its profile; anything else gets a
    profile of its own. The form is open to anyone, so it never changes what an existing profile says."""
    if str(request.data.get("website") or "").strip():
        return Response({"ok": True}, status=status.HTTP_201_CREATED)
    serializer = ArtistFormSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = dict(serializer.validated_data)
    data.pop("consent")
    with transaction.atomic():
        known = ArtistContact.objects.filter(email__iexact=data["email"], artist__name__iexact=data["name"]).select_related("artist").first()
        if known:
            artist = known.artist
        else:
            artist = Artist.objects.create(name=data["name"], genre=data["genre"], links=data["links"])
            ArtistContact.objects.create(
                artist=artist, name=data["contact_name"], email=data["email"], phone=data["phone"], is_primary=True
            )
        ArtistApplication.objects.create(artist=artist, source=ArtistApplication.SOURCE_FORM, **data)
    return Response({"ok": True}, status=status.HTTP_201_CREATED)
