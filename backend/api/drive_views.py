import datetime

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import permissions, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from . import drives
from .models import DriveRun, DriveStop, Event, User
from .placement import _name

_NO = "Bare eiere og administratorer kan lage og endre kjørelister."


class DriveStopSerializer(serializers.ModelSerializer):
    class Meta:
        model = DriveStop
        fields = ["id", "kind", "time_from", "time_to", "place", "address", "contact", "load", "needs_cold"]

    def validate_place(self, value):
        if not value.strip():
            raise serializers.ValidationError("Skriv hvor stoppet er.")
        return value.strip()

    def validate(self, attrs):
        start = attrs.get("time_from", getattr(self.instance, "time_from", None))
        end = attrs.get("time_to", getattr(self.instance, "time_to", None))
        if end and not start:
            raise serializers.ValidationError({"time_to": "Skriv også når tidsrommet starter."})
        if start and end and end < start:
            raise serializers.ValidationError({"time_to": "Sluttiden er før starttiden."})
        return attrs


def _person(user):
    return {"id": user.pk, "name": _name(user) or "Uten navn"}


def _run_view(run):
    return {
        "id": run.pk,
        "event": run.event_id,
        "date": run.date,
        "title": run.title,
        "vehicle": run.vehicle,
        "note": run.note,
        "driver": _person(run.driver) if run.driver else None,
        "helpers": [_person(u) for u in run.helpers.all()],
        "sent_at": run.sent_at,
        "needs_sending": drives.needs_sending(run),
        "stops": [{**drives.stop_view(s), "outdated": drives.outdated(s)} for s in run.stops.all()],
    }


def _runs():
    return DriveRun.objects.select_related("event", "driver").prefetch_related(
        "helpers", "told", "stops__lines", "stops__run"
    )


class DriveRunSerializer(serializers.ModelSerializer):
    title = serializers.CharField(max_length=150)
    note = serializers.CharField(max_length=1000, allow_blank=True, required=False)
    driver = serializers.PrimaryKeyRelatedField(queryset=User.objects.filter(deleted_at__isnull=True), allow_null=True, required=False)
    helpers = serializers.PrimaryKeyRelatedField(queryset=User.objects.filter(deleted_at__isnull=True), many=True, required=False)

    class Meta:
        model = DriveRun
        fields = ["date", "title", "vehicle", "note", "driver", "helpers"]

    def validate(self, attrs):
        event = self.context["event"]
        chosen = [*attrs.get("helpers", []), *([attrs["driver"]] if attrs.get("driver") else [])]
        if chosen:
            date = attrs.get("date") or self.instance.date
            allowed = {p["id"] for p in drives.people(event, date)}
            if self.instance is not None:  # whoever is on it already may stay
                allowed |= {u.pk for u in drives.on_run(self.instance)}
            if any(u.pk not in allowed for u in chosen):
                raise serializers.ValidationError({"helpers": "Velg blant frivillige og ledere på dette arrangementet."})
        return attrs


class DriveRunViewSet(viewsets.ViewSet):
    """Kjørelister, for eiere and admins (they carry donors' addresses and contacts)."""

    permission_classes = [permissions.IsAuthenticated]

    def _event(self, pk):
        event = get_object_or_404(Event, pk=pk if str(pk).isdigit() else 0)
        if not event.is_admin(self.request.user):
            raise PermissionDenied(_NO)
        return event

    def _run(self, pk):
        run = get_object_or_404(_runs(), pk=pk)
        if not run.event.is_admin(self.request.user):
            raise PermissionDenied(_NO)
        return run

    def _fresh(self, run, code=status.HTTP_200_OK):
        return Response(_run_view(_runs().get(pk=run.pk)), status=code)

    def list(self, request):
        event = self._event(request.query_params.get("event"))
        return Response([_run_view(r) for r in _runs().filter(event=event)])

    @transaction.atomic
    def create(self, request):
        event = self._event(request.data.get("event"))
        data = DriveRunSerializer(data=request.data, context={"event": event})
        data.is_valid(raise_exception=True)
        return self._fresh(data.save(event=event), status.HTTP_201_CREATED)

    @transaction.atomic
    def partial_update(self, request, pk=None):
        run = self._run(pk)
        data = DriveRunSerializer(run, data=request.data, partial=True, context={"event": run.event})
        data.is_valid(raise_exception=True)
        seen = (run.date, run.title, run.vehicle, run.note)
        data.save()
        if (run.date, run.title, run.vehicle, run.note) != seen:
            drives.touch(run)
        return self._fresh(run)

    @transaction.atomic
    def destroy(self, request, pk=None):
        run = self._run(pk)
        drives.cancelled(run)
        run.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=["get"])
    def people(self, request):
        event = self._event(request.query_params.get("event"))
        return Response(drives.people(event, _date(request.query_params.get("date"))))

    @action(detail=False, methods=["get", "post"])
    def generate(self, request):
        """GET ?event=&date=: how many agreed pickups and deliveries are not on a list yet. POST: put them on."""
        source = request.data if request.method == "POST" else request.query_params
        event = self._event(source.get("event"))
        date = _date(source.get("date"))
        if request.method == "GET":
            return Response({"waiting": len(drives.candidates(date))})
        return Response({"added": drives.generate(event, date)})

    @action(detail=True, methods=["post"])
    def send(self, request, pk=None):
        run = self._run(pk)
        if not drives.on_run(run) and not run.told.exists():
            return Response({"detail": "Sett opp en sjåfør eller medhjelper først."}, status=status.HTTP_400_BAD_REQUEST)
        told = drives.send(run)
        return Response({"told": told, "run": _run_view(_runs().get(pk=run.pk))})

    @action(detail=True, methods=["post"])
    def stops(self, request, pk=None):
        run = self._run(pk)
        data = DriveStopSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        data.save(run=run)
        drives.touch(run)
        return self._fresh(run, status.HTTP_201_CREATED)


class DriveStopViewSet(viewsets.ViewSet):
    """Change or remove a stop (admins), or tick it off (admins and the people on the list)."""

    permission_classes = [permissions.IsAuthenticated]

    def _stop(self, pk):
        return get_object_or_404(DriveStop.objects.select_related("run__event"), pk=pk)

    @transaction.atomic
    def partial_update(self, request, pk=None):
        stop = self._stop(pk)
        admin = stop.run.event.is_admin(request.user)
        if not admin and not drives.visible_to(request.user).filter(pk=stop.run_id).exists():
            raise PermissionDenied(_NO)
        edits = {k: v for k, v in request.data.items() if k in DriveStopSerializer.Meta.fields and k != "id"}
        if edits:
            if not admin:
                raise PermissionDenied(_NO)
            data = DriveStopSerializer(stop, data=edits, partial=True)
            data.is_valid(raise_exception=True)
            data.save()
            drives.touch(stop.run)
        if "done" in request.data:
            drives.tick(stop, request.user, bool(request.data["done"]))
        return Response({**drives.stop_view(stop), "outdated": drives.outdated(stop)})

    @transaction.atomic
    def destroy(self, request, pk=None):
        stop = self._stop(pk)
        if not stop.run.event.is_admin(request.user):
            raise PermissionDenied(_NO)
        run = stop.run
        stop.delete()
        drives.touch(run)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _date(value):
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError:
        raise serializers.ValidationError({"date": "Velg en dato."})
