"""Artist applications («Artister»): the public «Vil du opptre?» form, and the list the organisers rate and decide
from. Admin and eier only, like the rest of the contact handling."""

from django.db import transaction
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action, api_view, authentication_classes, permission_classes, throttle_classes
from rest_framework.response import Response

from .crm_views import IsCrmAdmin
from .models import ArtistApplication, ArtistRating
from .throttling import ArtistFormEmailRateThrottle, ArtistFormRateThrottle


def _person(user):
    return (user.get_full_name().strip() or user.email or user.username) if user else ""


class ArtistSerializer(serializers.ModelSerializer):
    ratings = serializers.SerializerMethodField()
    average = serializers.SerializerMethodField()
    messages = serializers.SerializerMethodField()

    class Meta:
        model = ArtistApplication
        fields = [
            "id", "created_at", "year", "name", "contact_name", "email", "phone", "genre", "members", "description", "links",
            "preferred_days", "technical_needs", "fee", "needs_hotel", "status", "source", "notes",
            "ratings", "average", "messages",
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

    def get_messages(self, obj):
        return [
            {"id": m.id, "received_at": m.received_at, "direction": m.direction, "subject": m.subject, "body": m.body,
             "from_email": m.from_email, "mailbox": m.mailbox, "ai_summary": m.ai_summary}
            for m in sorted(obj.messages.all(), key=lambda m: (m.received_at, m.id), reverse=True)
        ]


class ArtistViewSet(viewsets.ModelViewSet):
    serializer_class = ArtistSerializer
    permission_classes = [IsCrmAdmin]
    http_method_names = ["get", "post", "patch", "delete"]

    def get_queryset(self):
        queryset = ArtistApplication.objects.prefetch_related("ratings__user", "messages")
        wanted = self.request.query_params.get("status")
        if wanted in dict(ArtistApplication.STATUS_CHOICES):
            queryset = queryset.filter(status=wanted)
        year = self.request.query_params.get("year")
        if year and year.isdigit():
            queryset = queryset.filter(year=year)
        return queryset

    def perform_destroy(self, instance):
        with transaction.atomic():
            instance.messages.all().delete()  # their mail is about nobody else
            instance.delete()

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
    then it looks like it worked and nothing is saved."""
    if str(request.data.get("website") or "").strip():
        return Response({"ok": True}, status=status.HTTP_201_CREATED)
    serializer = ArtistFormSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = dict(serializer.validated_data)
    data.pop("consent")
    ArtistApplication.objects.create(source=ArtistApplication.SOURCE_FORM, **data)
    return Response({"ok": True}, status=status.HTTP_201_CREATED)
