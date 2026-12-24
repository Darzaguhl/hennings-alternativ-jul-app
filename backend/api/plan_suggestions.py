"""What an email from a giver would change in the food plan, or add to it.

The AI reads the mail (api/ai); this turns that reading into one suggestion per food line. Nothing changes until a
person presses a button, and it can be taken back as long as the line has not been edited since.

For a line that exists the values are worked out here, on the server, so a request can only say which line. For goods
without a line («Legg til i matplanen») the person checks the name and amount first, since the mail's wording is not
our list's."""

import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .models import Donor, DonorContact, DonorMessage, FoodItem, PlanLine

_ASKING = (PlanLine.STATUS_PLANNED, PlanLine.STATUS_ASKED, PlanLine.STATUS_DISCUSSING)
_UNITS = {"liter": "l", "kilo": "kg", "stykk": "stk", "stykker": "stk", "stk.": "stk", "eske": "esker", "kasse": "kasser"}


class Refused(Exception):
    pass


def plan_year_of(moment) -> int:
    """The Christmas a mail is about: after the 26th of December it is the next one."""
    day = timezone.localtime(moment).date()
    return day.year + 1 if (day.month, day.day) >= (12, 27) else day.year


def _stem(name) -> str:
    """So that «bløtkaker» in a mail is found as «Bløtkake» in the list."""
    word = (name or "").strip().lower()
    for ending in ("ene", "er", "en", "r", "e"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word


def _line_for(item, lines):
    """The line an item is about: the one the AI pointed at, else the only one of that name."""
    for line in lines:
        if line.pk == item.get("line_id"):
            return line
    same = [line for line in lines if _stem(line.item.name) == _stem(item.get("what"))]
    return same[0] if len(same) == 1 else None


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
    if value in (None, "") and field in ("quantity_confirmed", "quantity_requested", "pickup_from", "delivery_date", "expiry_date"):
        return None
    if field in ("quantity_confirmed", "quantity_requested"):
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


def _about_the_plan(message) -> bool:
    # A mail from an earlier year has nothing to say about lines that are history now.
    return plan_year_of(message.received_at) >= timezone.localdate().year and (
        message.direction == DonorMessage.DIR_IN
        and message.topic == DonorMessage.TOPIC_DONOR
        and message.status != DonorMessage.STATUS_DISMISSED
        and message.ai_status == DonorMessage.AI_DONE
    )


def _readable(message) -> bool:
    """Whether there can be lines to suggest changes to: we must know who it is from."""
    return _about_the_plan(message) and message.donor_id is not None


def _proposals(message, lines):
    """{line id: (line, changes, warning)} from what the AI read, for the lines that are still open."""
    extracted = message.ai_extracted or {}
    items = extracted.get("items") or []
    answer = extracted.get("answer") or "uklart"
    by_id = {line.pk: line for line in lines}
    about = {}
    for item in items:
        line = _line_for(item, lines)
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


def _has_newer(message, line) -> bool:
    newer = DonorMessage.objects.filter(
        donor_id=message.donor_id, direction=DonorMessage.DIR_IN, received_at__gt=message.received_at
    ).values_list("ai_extracted", flat=True)
    return any(_line_for(item, [line]) for extracted in newer for item in (extracted or {}).get("items") or [])


def suggestions(message) -> list:
    """For the screen: what has been applied from this mail, then what it still suggests."""
    done = message.plan_result or {}
    there = set(PlanLine.objects.filter(pk__in=[int(key) for key in done]).values_list("pk", flat=True)) if done else set()
    out = [
        {
            "line": int(key),
            "item_name": row["item_name"],
            "unit": row["unit"],
            "year": row["year"],
            "changes": row["changes"],
            "warning": "",
            "applied": {"by": row["by"], "at": row["at"]},
            "created": row.get("created", False),
        }
        for key, row in done.items()
        if int(key) in there
    ]
    if _readable(message):
        year = plan_year_of(message.received_at)
        for pk, (line, changes, warning) in _proposals(message, open_lines(message.donor, year)).items():
            if str(pk) in done:
                continue
            if _has_newer(message, line):
                warning = f"Det har kommet en nyere e-post om denne varen. {warning}".strip()
            out.append(
                {"line": pk, "item_name": line.item.name, "unit": line.unit, "year": line.year,
                 "changes": changes, "warning": warning, "applied": None, "created": False}
            )
    return out


# Mail that is about something other than a gift, even when it names goods.
_NOT_GIFTS = ("faktura", "frivillig", "artist", "hotell")


def new_goods(message) -> list:
    """Goods the mail offers that there is no food line for, each with a filled in start for making one."""
    if not _about_the_plan(message) or message.ai_category in _NOT_GIFTS:
        return []
    extracted = message.ai_extracted or {}
    items = extracted.get("items") or []
    if not items:
        return []
    year = plan_year_of(message.received_at)
    lines = []
    if message.donor_id:
        lines = list(PlanLine.objects.filter(donor_id=message.donor_id, year=year).select_related("item"))
    foods = list(FoodItem.objects.all())
    out = []
    for index, item in enumerate(items):
        answer = item.get("answer") or extracted.get("answer") or "uklart"
        if answer == "nei" or _line_for(item, lines):
            continue
        same = [food for food in foods if food.name.lower() == item["what"].lower()]
        same = same or [food for food in foods if _stem(food.name) == _stem(item["what"])]
        name = same[0].name if len(same) == 1 else item["what"][:1].upper() + item["what"][1:]
        unit = _unit(item.get("unit"))
        if not unit and len(same) == 1:
            unit = PlanLine.objects.filter(item=same[0]).exclude(unit="").order_by("-year").values_list("unit", flat=True).first()
        out.append(
            {
                "item": index,
                "what": item["what"],
                "item_name": name,
                "quantity": None if item.get("quantity") is None else _number(Decimal(str(item["quantity"])).quantize(Decimal("0.01"))),
                "unit": unit or "",
                "status": PlanLine.STATUS_CONFIRMED if answer == "ja" else PlanLine.STATUS_DISCUSSING,
                "year": year,
                "donor_name": "" if message.donor_id else (message.organisation or message.from_name).strip()[:150],
            }
        )
    return out


def _donor_for(message, name):
    """The giver of that name, or a new one, with the sender as a contact."""
    name = name.strip()
    if not name:
        raise Refused("Skriv hvem giveren er.")
    donor = Donor.objects.exclude(kind=Donor.KIND_HOTEL).filter(name__iexact=name).first() or Donor.objects.create(name=name)
    if message.from_email and not donor.contacts.filter(email__iexact=message.from_email).exists():
        DonorContact.objects.create(
            donor=donor, name=message.from_name[:150], email=message.from_email, phone=message.phone[:40]
        )
    message.donor = donor
    return donor


def _who(actor) -> str:
    return actor.get_full_name().strip() or actor.email or actor.username


@transaction.atomic
def add(message, index, *, actor, item_name, quantity=None, unit="", donor_name=""):
    """Make a food line for one of the mail's goods."""
    message = DonorMessage.objects.select_for_update().get(pk=message.pk)
    offered = {row["item"]: row for row in new_goods(message)}
    if index not in offered:
        raise Refused("Varen er allerede i matplanen, eller meldingen er lest på nytt. Last siden på nytt.")
    extracted = dict(message.ai_extracted)
    items = [dict(item) for item in extracted["items"]]
    donor = message.donor or _donor_for(message, donor_name)
    food = FoodItem.objects.filter(name__iexact=item_name).first() or FoodItem.objects.create(name=item_name)
    year = offered[index]["year"]
    if PlanLine.objects.filter(year=year, item=food, donor=donor).exists():
        raise Refused(f"{donor.name} har allerede en linje for {food.name} i {year}.")

    line = PlanLine(year=year, item=food, donor=donor, unit=_unit(unit))
    answer = "ja" if offered[index]["status"] == PlanLine.STATUS_CONFIRMED else "uklart"
    changes, _ = _changes(line, answer, None, extracted.get("pickup") or {})
    if quantity is not None:
        changes["quantity_confirmed" if answer == "ja" else "quantity_requested"] = _number(quantity)
    for field, value in changes.items():
        setattr(line, field, _stored(field, value))
    line.save()

    # From now on the mail's item is about this line.
    items[index]["line_id"] = line.pk
    message.ai_extracted = {**extracted, "items": items}
    message.plan_result = {
        **(message.plan_result or {}),
        str(line.pk): {
            "item_name": food.name,
            "unit": line.unit,
            "year": year,
            "changes": changes,
            "before": {},
            "created": True,
            "updated_at": line.updated_at.isoformat(),
            "by": _who(actor),
            "at": timezone.now().isoformat(),
        },
    }
    message.save(update_fields=["donor", "ai_extracted", "plan_result"])
    return message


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
        "by": _who(actor),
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
    if row.get("created"):
        if line.updated_at != datetime.datetime.fromisoformat(row["updated_at"]):
            raise Refused("Linjen er endret etterpå, så den kan ikke fjernes herfra.")
        extracted = dict(message.ai_extracted or {})
        extracted["items"] = [
            {**item, "line_id": None} if item.get("line_id") == line.pk else item for item in extracted.get("items") or []
        ]
        line.delete()
        message.ai_extracted, message.plan_result = extracted, done
        message.save(update_fields=["ai_extracted", "plan_result"])
        return message
    if any(_plain(getattr(line, field)) != value for field, value in row["changes"].items()):
        raise Refused("Linjen er endret etterpå, så den kan ikke angres herfra.")
    for field, value in row["before"].items():
        setattr(line, field, _stored(field, value))
    line.save()
    message.plan_result = done
    message.save(update_fields=["plan_result"])
    return message
