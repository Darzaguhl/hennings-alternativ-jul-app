from django.db import transaction
from rest_framework import serializers

from . import work
from .models import Shift, Skill, User, WorkPackage, WorkTask
from .placement import _name


def person(user):
    return {"id": user.pk, "name": _name(user) or "Uten navn"} if user else None


class WorkTaskSerializer(serializers.ModelSerializer):
    done = serializers.BooleanField(required=False)
    done_by_name = serializers.SerializerMethodField()

    class Meta:
        model = WorkTask
        fields = ["id", "package", "title", "instructions", "position", "done", "done_at", "done_by_name"]
        read_only_fields = ["id", "package", "done_at", "done_by_name"]

    def get_done_by_name(self, task):
        return (_name(task.done_by) or "Uten navn") if task.done_by_id else None

    def to_representation(self, task):
        data = super().to_representation(task)
        data["done"] = task.done_at is not None
        return data


class WorkPackageSerializer(serializers.ModelSerializer):
    """An arbeidspakke as the dashboard sees it. `shift_ids` (write) is the vakter it runs over; `tasks` (write,
    on create only) is a list of titles or {title, instructions}."""

    shift_ids = serializers.PrimaryKeyRelatedField(source="shifts", queryset=Shift.objects.all(), many=True, write_only=True, required=False)
    tasks = serializers.ListField(child=serializers.JSONField(), write_only=True, required=False)
    skill = serializers.PrimaryKeyRelatedField(queryset=Skill.objects.all(), allow_null=True, required=False)
    owner = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), allow_null=True, required=False)
    description = serializers.CharField(allow_blank=True, max_length=1000, required=False)

    class Meta:
        model = WorkPackage
        fields = ["id", "event", "shift_ids", "skill", "area", "title", "description", "owner", "due_time", "position", "tasks"]
        read_only_fields = ["id", "event"]

    # ---- reading -------------------------------------------------------------------------------------------
    def _is_staff(self, package):
        """Whether the viewer runs this event, asked once per event however many packages are listed."""
        cache = self.context.setdefault("_staff", {})
        if package.event_id not in cache:
            cache[package.event_id] = work.staff(self.context["request"].user, package.event)
        return cache[package.event_id]

    def to_representation(self, package):
        done, total, status = work.progress(package)
        user = self.context["request"].user
        shifts = work.ordered_shifts(package)
        deadline = work.due(package)
        return {
            "id": package.pk,
            "event": package.event_id,
            "shifts": [
                {"id": s.pk, "title": s.title, "date": s.date, "start_time": s.start_time, "end_time": s.end_time} for s in shifts
            ],
            "skill": package.skill_id,
            "skill_name": package.skill.name if package.skill_id else None,
            "skill_color": package.skill.color if package.skill_id else "",
            "area": package.area,
            "title": package.title,
            "description": package.description,
            "owner": person(package.owner),
            "responsible": [person(u) for u in ([package.owner] if package.owner_id else work.leaders_of(package))],
            "due_time": package.due_time,
            "due_at": deadline,
            "position": package.position,
            "tasks": WorkTaskSerializer(package.tasks.all(), many=True, context=self.context).data,
            "done_count": done,
            "task_count": total,
            "status": status,
            "late": work.is_late(package, status),
            "unowned": work.unowned(package),
            "can_edit": work.can_edit(user, package, self._is_staff(package)),
            "can_tick": work.can_tick(user, package, self._is_staff(package)),
        }

    # ---- writing -------------------------------------------------------------------------------------------
    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Gi arbeidspakken en tittel.")
        return value

    def validate(self, attrs):
        shifts = attrs.get("shifts")
        if self.instance is None and not shifts:
            raise serializers.ValidationError({"shift_ids": "Velg minst én vakt."})
        if shifts is not None:
            if not shifts:
                raise serializers.ValidationError({"shift_ids": "Velg minst én vakt."})
            events = {s.event_id for s in shifts}
            if len(events) != 1:
                raise serializers.ValidationError({"shift_ids": "Vaktene må høre til samme arrangement."})
            if self.instance is not None and events != {self.instance.event_id}:
                raise serializers.ValidationError({"shift_ids": "Vaktene må høre til samme arrangement."})
        owner = attrs.get("owner")
        if owner is not None:
            event = shifts[0].event if shifts else self.instance.event
            if not work.can_own(event, owner):
                raise serializers.ValidationError({"owner": "Ansvarlig må være en leder eller en som kjører innsjekken."})
        return attrs

    @staticmethod
    def _tasks(raw):
        out = []
        for item in raw or []:
            if isinstance(item, str):
                title, instructions = item, ""
            elif isinstance(item, dict):
                title, instructions = str(item.get("title", "")), str(item.get("instructions", ""))
            else:
                continue
            title = title.strip()
            if title:
                out.append((title[:200], instructions.strip()[:1000]))
        return out

    @transaction.atomic
    def create(self, validated):
        shifts = validated.pop("shifts")
        tasks = self._tasks(validated.pop("tasks", None))
        package = WorkPackage.objects.create(event=shifts[0].event, **validated)
        package.shifts.set(shifts)
        for position, (title, instructions) in enumerate(tasks):
            package.tasks.create(title=title, instructions=instructions, position=position)
        return package

    @transaction.atomic
    def update(self, package, validated):
        shifts = validated.pop("shifts", None)
        validated.pop("tasks", None)
        for field, value in validated.items():
            setattr(package, field, value)
        package.save()
        if shifts is not None:
            package.shifts.set(shifts)
        return package
