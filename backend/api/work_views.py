from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from . import work
from .models import Event, WorkPackage, WorkTask
from .work_serializers import WorkPackageSerializer, WorkTaskSerializer

NO_ACCESS = "Du kan ikke endre denne arbeidspakken."


def _packages():
    return WorkPackage.objects.select_related("event", "skill", "owner").prefetch_related(
        "shifts__oppgave_slots__leaders", "tasks__done_by"
    )


class WorkPackageViewSet(viewsets.ModelViewSet):
    """Arbeidspakker (see api/work.py). Staff manage all of them; the leader of an oppgave manages the packages on
    it. Whoever may not see a package gets a 404, not a 403."""

    serializer_class = WorkPackageSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]
    queryset = _packages()

    def list(self, request, *args, **kwargs):
        """?event=<id> (required), optionally &shift=<id>: the packages the viewer may read, soonest vakt first."""
        event = get_object_or_404(Event, pk=request.query_params.get("event") or 0)
        visible = work.visible_to(event, request.user)
        shift = request.query_params.get("shift")
        if shift:
            visible = visible.filter(shifts__pk=shift)
        packages = list(self.get_queryset().filter(pk__in=visible.values("pk")))

        def first(package):
            shifts = work.ordered_shifts(package)
            return ((shifts[0].date, shifts[0].start_time) if shifts else (None, None), package.area, package.position, package.pk)

        packages.sort(key=lambda p: (first(p)[0][0] is None, first(p)))
        return Response(self.get_serializer(packages, many=True).data)

    def get_object(self):
        package = get_object_or_404(self.get_queryset(), pk=self.kwargs["pk"])
        if not work.can_see(self.request.user, package):
            raise Http404
        return package

    def perform_create(self, serializer):
        shifts = serializer.validated_data["shifts"]
        if not work.may_create(self.request.user, shifts, serializer.validated_data.get("skill")):
            raise PermissionDenied("Du kan bare lage arbeidspakker for oppgaver du leder.")
        serializer.save()

    def perform_update(self, serializer):
        package = serializer.instance
        if not work.can_edit(self.request.user, package):
            raise PermissionDenied(NO_ACCESS)
        data = serializer.validated_data
        shifts = data.get("shifts", list(package.shifts.all()))
        skill = data["skill"] if "skill" in data else package.skill
        if not work.may_create(self.request.user, shifts, skill):
            raise PermissionDenied("Du kan bare legge arbeidspakker på oppgaver du leder.")
        serializer.save()

    def perform_destroy(self, package):
        if not work.can_edit(self.request.user, package):
            raise PermissionDenied(NO_ACCESS)
        package.delete()

    @action(detail=True, methods=["post"], url_path="tasks")
    def add_task(self, request, pk=None):
        """POST {title, instructions}: add a task at the end."""
        package = self.get_object()
        if not work.can_edit(request.user, package):
            raise PermissionDenied(NO_ACCESS)
        title = str(request.data.get("title") or "").strip()
        if not title:
            return Response({"detail": "Gi oppgaven en tittel."}, status=status.HTTP_400_BAD_REQUEST)
        last = package.tasks.order_by("-position").values_list("position", flat=True).first()
        task = package.tasks.create(
            title=title[:200],
            instructions=str(request.data.get("instructions") or "").strip()[:1000],
            position=0 if last is None else last + 1,
        )
        return Response(WorkTaskSerializer(task, context={"request": request}).data, status=status.HTTP_201_CREATED)


class WorkTaskViewSet(viewsets.GenericViewSet):
    """The tasks of a package: tick one off or back, edit it, remove it. Ticking is for whoever may tick (the leader,
    the owner, staff); editing and removing are for whoever may edit the package."""

    serializer_class = WorkTaskSerializer
    permission_classes = [permissions.IsAuthenticated]
    queryset = WorkTask.objects.select_related("package__event", "package__skill", "done_by").prefetch_related(
        "package__shifts__oppgave_slots__leaders"
    )

    def get_object(self):
        task = get_object_or_404(self.get_queryset(), pk=self.kwargs["pk"])
        if not work.can_see(self.request.user, task.package):
            raise Http404
        return task

    def partial_update(self, request, pk=None):
        task = self.get_object()
        package = task.package
        edits = [field for field in ("title", "instructions", "position") if field in request.data]
        if edits and not work.can_edit(request.user, package):
            raise PermissionDenied(NO_ACCESS)
        if "done" in request.data and not work.can_tick(request.user, package):
            raise PermissionDenied("Du kan ikke krysse av denne.")
        if "title" in request.data:
            title = str(request.data["title"]).strip()
            if not title:
                return Response({"detail": "Gi oppgaven en tittel."}, status=status.HTTP_400_BAD_REQUEST)
            task.title = title[:200]
        if "instructions" in request.data:
            task.instructions = str(request.data["instructions"] or "").strip()[:1000]
        if "position" in request.data:
            try:
                task.position = max(0, int(request.data["position"]))
            except (TypeError, ValueError):
                return Response({"detail": "Ugyldig rekkefølge."}, status=status.HTTP_400_BAD_REQUEST)
        if "done" in request.data:
            if request.data["done"] and task.done_at is None:
                task.done_at, task.done_by = timezone.now(), request.user
            elif not request.data["done"]:
                task.done_at, task.done_by = None, None
        task.save()
        return Response(self.get_serializer(task).data)

    def destroy(self, request, pk=None):
        task = self.get_object()
        if not work.can_edit(request.user, task.package):
            raise PermissionDenied(NO_ACCESS)
        task.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
