"""What an email from a giver would change in the food plan.

The AI reads the mail (api/ai); this turns that reading into one suggestion per food line. Nothing changes until a
person presses «Bruk», and what was changed can be taken back as long as the line has not been edited since. The
values are worked out here, on the server, so a request can only say which line."""

import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .models import DonorMessage, PlanLine

_ASKING = (PlanLine.STATUS_PLANNED, PlanLine.STATUS_ASKED, PlanLine.STATUS_DISCUSSING)
_UNITS = {"liter": "l", "kilo": "kg", "stykk": "stk", "stykker": "stk", "stk.": "stk", "eske": "esker", "kasse": "kasser"}


class Refused(Exception):
    pass


def plan_year_of(moment) -> int:
    """The Christmas a mail is about: after the 26th of December it is the next one."""
    day = timezone.localtime(moment).date()
    return day.year + 1 if (day.month, day.day) >= (12, 27) else day.year


def open_lines(donor, year):
    return list(
        PlanLine.objects.filter(donor=donor, year=year, status__in=PlanLine.OPEN_STATUSES)
        .select_related("item")
        .order_by("item__name", "pk")
    )


def lines_for_ai(message):
    """The lines the AI may point at, for this message."""
    if message.donor_id is None:
        return []
    out = []
    for line in open_lines(message.donor, plan_year_of(message.received_at))[:30]:
        amount = line.quantity_confirmed if line.quantity_confirmed is not None else line.quantity_requested
        text = line.item.name
        if amount is not None:
            text += f" ({_number(amount)} {line.unit})".replace(" )", ")")
        out.append({"id": line.pk, "text": text})
    return out


def _number(value) -> str:
    return f"{Decimal(value).normalize():f}"


def _unit(value) -> str:
    value = (value or "").strip().lower()
    return _UNITS.get(value, value)


def _plain(value):
    """A field's value as it is stored in the record and sent to the browser."""
    if isinstance(value, Decimal):
        return _number(value)
    if isinstance(value, datetime.datetime):
        return timezone.localtime(value).isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    return value


def _stored(field, value):
    """The reverse of _plain, for writing it to the line."""
    if value in (None, "") and field in ("quantity_confirmed", "pickup_from", "delivery_date", "expiry_date"):
        return None
    if field == "quantity_confirmed":
        return Decimal(value)
    if field == "pickup_from":
        return datetime.datetime.fromisoformat(value)
    if field in ("delivery_date", "expiry_date"):
        return datetime.date.fromisoformat(value)
    return value


def _day(value):
    try:
        return datetime.date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _changes(line, answer, item, pickup):
    """(what would change, a warning to show with it)."""
    changes, warning = {}, ""
    if answer == "nei":
        changes["status"] = PlanLine.STATUS_DECLINED
        return changes, warning
    if answer != "ja":
        if line.status in (PlanLine.STATUS_PLANNED, PlanLine.STATUS_ASKED):
            changes["status"] = PlanLine.STATUS_DISCUSSING
        return changes, warning

    if line.status in _ASKING:
        changes["status"] = PlanLine.STATUS_CONFIRMED
    quantity = (item or {}).get("quantity")
    if quantity is not None:
        unit = _unit(item.get("unit"))
        if unit and line.unit and unit != _unit(line.unit):
            warning = f"E-posten sier {quantity:g} {item['unit']}, linjen telles i {line.unit}. Skriv mengden selv."
        else:
            try:
                amount = Decimal(str(quantity)).quantize(Decimal("0.01"))
            except InvalidOperation:
                amount = None
            if amount is not None and amount != line.quantity_confirmed:
                changes["quantity_confirmed"] = _number(amount)

    day = _day(pickup.get("date"))
    if day:
        try:
            clock = datetime.time.fromisoformat(pickup.get("time") or "")
        except ValueError:
            clock = None
        if clock:
            start = timezone.make_aware(datetime.datetime.combine(day, clock))
            if start != line.pickup_from:
                changes["pickup_from"] = _plain(start)
        elif not line.pickup_from and day != line.delivery_date:
            changes["delivery_date"] = day.isoformat()
    if pickup.get("address") and pickup["address"] != line.pickup_address:
        changes["pickup_address"] = pickup["address"][:200]
    if pickup.get("needs_cold") and not line.needs_cold:
        changes["needs_cold"] = True
    expiry = _day(pickup.get("expiry_date"))
    if expiry and expiry != line.expiry_date:
        changes["expiry_date"] = expiry.isoformat()
    return changes, warning


def _readable(message) -> bool:
    # A mail from an earlier year has nothing to say about lines that are history now.
    return plan_year_of(message.received_at) >= timezone.localdate().year and (
        message.direction == DonorMessage.DIR_IN
        and message.topic == DonorMessage.TOPIC_DONOR
        and message.status != DonorMessage.STATUS_DISMISSED
        and message.donor_id is not None
        and message.ai_status == DonorMessage.AI_DONE
    )


def _proposals(message, lines):
    """{line id: (line, changes, warning)} from what the AI read, for the lines that are still open."""
    extracted = message.ai_extracted or {}
    items = extracted.get("items") or []
    answer = extracted.get("answer") or "uklart"
    by_id = {line.pk: line for line in lines}
    about = {}
    for item in items:
        line = by_id.get(item.get("line_id"))
        if line:
            about[line.pk] = (item.get("answer") or answer, item)
    # A mail that names no goods: a plain no covers everything they were down for, a plain yes only a single line.
    if not items:
        if answer == "nei" and message.ai_category == "avslag":
            about = {line.pk: ("nei", None) for line in lines}
        elif answer == "ja" and len(lines) == 1:
            about = {lines[0].pk: ("ja", None)}
    out = {}
    for pk, (said, item) in about.items():
        changes, warning = _changes(by_id[pk], said, item, extracted.get("pickup") or {})
        if changes or warning:
            out[pk] = (by_id[pk], changes, warning)
    return out


def _has_newer(message, line_id) -> bool:
    newer = DonorMessage.objects.filter(
        donor_id=message.donor_id, direction=DonorMessage.DIR_IN, received_at__gt=message.received_at
    ).values_list("ai_extracted", flat=True)
    return any(item.get("line_id") == line_id for extracted in newer for item in (extracted or {}).get("items") or [])


def suggestions(message) -> list:
    """For the screen: what has been applied from this mail, then what it still suggests."""
    done = message.plan_result or {}
    out = [
        {
            "line": int(key),
            "item_name": row["item_name"],
            "unit": row["unit"],
            "year": row["year"],
            "changes": row["changes"],
            "warning": "",
            "applied": {"by": row["by"], "at": row["at"]},
        }
        for key, row in done.items()
    ]
    if _readable(message):
        year = plan_year_of(message.received_at)
        for pk, (line, changes, warning) in _proposals(message, open_lines(message.donor, year)).items():
            if str(pk) in done:
                continue
            if _has_newer(message, pk):
                warning = f"Det har kommet en nyere e-post om denne varen. {warning}".strip()
            out.append(
                {"line": pk, "item_name": line.item.name, "unit": line.unit, "year": line.year,
                 "changes": changes, "warning": warning, "applied": None}
            )
    return out


def unmatched(message) -> list:
    """Goods the mail names that no planned line was found for."""
    if not _readable(message):
        return []
    known = {line.pk for line in PlanLine.objects.filter(donor_id=message.donor_id)}
    return [item["what"] for item in (message.ai_extracted or {}).get("items") or [] if item.get("line_id") not in known]


@transaction.atomic
def apply(message, line_id, *, actor):
    message = DonorMessage.objects.select_for_update().get(pk=message.pk)
    done = dict(message.plan_result or {})
    if str(line_id) in done:
        raise Refused("Forslaget er allerede brukt.")
    if not _readable(message):
        raise Refused("Denne meldingen har ingen forslag til matplanen.")
    lines = open_lines(message.donor, plan_year_of(message.received_at))
    PlanLine.objects.select_for_update().filter(pk=line_id).first()
    found = _proposals(message, lines).get(line_id)
    if not found or not found[1]:
        raise Refused("Forslaget finnes ikke lenger. Last siden på nytt.")
    line, changes, _ = found
    before = {field: _plain(getattr(line, field)) for field in changes}
    for field, value in changes.items():
        setattr(line, field, _stored(field, value))
    line.save()
    done[str(line.pk)] = {
        "item_name": line.item.name,
        "unit": line.unit,
        "year": line.year,
        "changes": changes,
        "before": before,
        "by": (actor.get_full_name().strip() or actor.email or actor.username),
        "at": timezone.now().isoformat(),
    }
    message.plan_result = done
    message.save(update_fields=["plan_result"])
    return message


@transaction.atomic
def undo(message, line_id):
    message = DonorMessage.objects.select_for_update().get(pk=message.pk)
    done = dict(message.plan_result or {})
    row = done.pop(str(line_id), None)
    if row is None:
        raise Refused("Det er ingenting å angre.")
    line = PlanLine.objects.select_for_update().filter(pk=line_id).first()
    if line is None:
        raise Refused("Linjen er slettet.")
    if any(_plain(getattr(line, field)) != value for field, value in row["changes"].items()):
        raise Refused("Linjen er endret etterpå, så den kan ikke angres herfra.")
    for field, value in row["before"].items():
        setattr(line, field, _stored(field, value))
    line.save()
    message.plan_result = done
    message.save(update_fields=["plan_result"])
    return message
