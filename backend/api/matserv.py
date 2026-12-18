"""MatServ: refills of food while it is served.

A serving station asks for more of a dish with one tap. The kitchen that makes the dish sees the order and says it
is ready in the cabinet; the runner takes it to the station and says it is delivered. Nobody signs in: each tablet
opens a secret link for one role (see models.MatScreen), which works for this event until it expires or staff cut it
off, and can do nothing but this role's taps.

ordered → ready → delivered (or cancelled). Only one order is open per station and dish: asking again makes it urgent.
"""

import datetime
import hashlib
import secrets

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Dish, FoodOrder, Kitchen, MatScreen, ServingStation, StationDish

DEFAULT_HOURS = 24
MAX_HOURS = 72
MAX_ACTIVE = 30
NAME_MAX = 80

# A starting layout to edit, after the reference site's demo (Marmorsalen, Restauranten, two kitchens).
DEMO = {
    "kitchens": [{"id": "k1", "name": "Hovedkjøkken"}, {"id": "k2", "name": "Kjøkken Restaurant"}],
    "dishes": [
        ("Ribbe", "k1"), ("Pinnekjøtt", "k1"), ("Medisterkaker", "k1"), ("Julepølse", "k1"), ("Poteter", "k1"),
        ("Kålrotstappe", "k1"), ("Surkål", "k1"), ("Rødkål", "k1"), ("Vegetarkaker", "k1"), ("Soppstuing", "k1"),
        ("Tyttebær", "k1"), ("Sennep", "k1"), ("Røkelaks", "k1"), ("Eggerøre", "k1"), ("Sild", "k1"),
        ("Potetsalat", "k1"), ("Spekemat", "k1"), ("Brød og smør", "k1"),
        ("Brun saus", "k2"), ("Pinnekjøttsjy", "k2"), ("Rosenkål", "k2"), ("Gulrøtter", "k2"), ("Brokkoli", "k2"),
    ],
    "stations": [
        (
            "Marmorsalen · Varmmat",
            ["Ribbe", "Pinnekjøtt", "Medisterkaker", "Julepølse", "Poteter", "Kålrotstappe", "Surkål", "Rødkål",
             "Brun saus", "Pinnekjøttsjy", "Rosenkål", "Gulrøtter", "Brokkoli", "Vegetarkaker", "Soppstuing",
             "Tyttebær", "Sennep"],
        ),
        ("Marmorsalen · Koldtbord", ["Røkelaks", "Eggerøre", "Sild", "Potetsalat", "Spekemat", "Brød og smør"]),
        (
            "Restauranten",
            ["Ribbe", "Pinnekjøtt", "Medisterkaker", "Julepølse", "Rosenkål", "Poteter", "Surkål", "Kålrotstappe",
             "Brun saus", "Vegetarkaker"],
        ),
    ],
}


class MatError(Exception):
    """Something the caller can be told, in Norwegian."""


# ---------------------------------------------------------------- the layout (staff)


def layout(event):
    return {
        "kitchens": [{"id": k.pk, "name": k.name} for k in event.kitchens.all()],
        "dishes": [{"id": d.pk, "name": d.name, "kitchen": d.kitchen_id} for d in event.dishes.all()],
        "stations": [
            {"id": s.pk, "name": s.name, "dishes": [sd.dish_id for sd in s.station_dishes.all()]}
            for s in event.serving_stations.prefetch_related("station_dishes")
        ],
    }


def _name(value, what):
    name = str(value or "").strip()
    if not name:
        raise MatError(f"{what} må ha et navn.")
    return name[:NAME_MAX]


def _sync(model, existing, items, make, update):
    """Keep `existing` (a queryset) in step with `items` (dicts, some with the id of an existing row). Returns
    {the id in the payload (as text): the saved row}. Rows left out are deleted."""
    by_id = {str(row.pk): row for row in existing}
    kept, saved = set(), {}
    for position, item in enumerate(items):
        key = str(item.get("id"))
        row = by_id.get(key)
        if row is None:
            row = make(item, position)
        else:
            update(row, item, position)
            kept.add(key)
        saved[key] = row
    return saved, [row for key, row in by_id.items() if key not in kept]


@transaction.atomic
def save_layout(event, data):
    """Replace the layout with `data` ({kitchens, dishes, stations}). New items carry any id that isn't an existing
    one; dishes and stations point at kitchens and dishes by those ids. Refuses to remove what has open orders."""
    if not isinstance(data, dict):
        raise MatError("Ugyldig oppsett.")
    kitchens_in, dishes_in, stations_in = (data.get(key) or [] for key in ("kitchens", "dishes", "stations"))
    if not all(isinstance(x, list) for x in (kitchens_in, dishes_in, stations_in)):
        raise MatError("Ugyldig oppsett.")
    for item in kitchens_in:
        item["name"] = _name(item.get("name"), "Kjøkkenet")
    for item in dishes_in:
        item["name"] = _name(item.get("name"), "Retten")
    for item in stations_in:
        item["name"] = _name(item.get("name"), "Serveringsstedet")

    kitchens, gone_kitchens = _sync(
        Kitchen,
        event.kitchens.all(),
        kitchens_in,
        lambda i, p: Kitchen.objects.create(event=event, name=i["name"], position=p),
        lambda r, i, p: _save(r, name=i["name"], position=p),
    )
    kitchen_for = lambda item: kitchens.get(str(item.get("kitchen")))  # noqa: E731
    for item in dishes_in:
        if kitchen_for(item) is None:
            raise MatError(f"«{item['name']}» må høre til et kjøkken.")
    dishes, gone_dishes = _sync(
        Dish,
        event.dishes.all(),
        dishes_in,
        lambda i, p: Dish.objects.create(event=event, name=i["name"], kitchen=kitchen_for(i), position=p),
        lambda r, i, p: _save(r, name=i["name"], kitchen=kitchen_for(i), position=p),
    )
    stations, gone_stations = _sync(
        ServingStation,
        event.serving_stations.all(),
        stations_in,
        lambda i, p: ServingStation.objects.create(event=event, name=i["name"], position=p),
        lambda r, i, p: _save(r, name=i["name"], position=p),
    )

    for removed in (*gone_stations, *gone_dishes, *gone_kitchens):
        if _has_open_orders(removed):
            raise MatError(f"«{removed.name}» har åpne bestillinger. Fullfør eller avbryt dem først.")

    for item in stations_in:
        station = stations[str(item.get("id"))]
        wanted = []
        for dish_key in item.get("dishes") or []:
            dish = dishes.get(str(dish_key))
            if dish is None:
                raise MatError(f"«{station.name}» har en rett som ikke finnes.")
            if dish.pk not in wanted:
                wanted.append(dish.pk)
        StationDish.objects.filter(station=station).exclude(dish_id__in=wanted).delete()
        for position, dish_id in enumerate(wanted):
            StationDish.objects.update_or_create(station=station, dish_id=dish_id, defaults={"position": position})

    for removed in (*gone_stations, *gone_dishes, *gone_kitchens):
        removed.delete()
    return layout(event)


def _save(row, **fields):
    for key, value in fields.items():
        setattr(row, key, value)
    row.save()


def _has_open_orders(row):
    if isinstance(row, ServingStation):
        return row.orders.filter(status__in=FoodOrder.OPEN).exists()
    if isinstance(row, Dish):
        return row.orders.filter(status__in=FoodOrder.OPEN).exists()
    return FoodOrder.objects.filter(dish__kitchen=row, status__in=FoodOrder.OPEN).exists()


@transaction.atomic
def load_demo(event):
    """Fill an empty layout with the starting one. Refuses if there already is something."""
    if event.kitchens.exists() or event.dishes.exists() or event.serving_stations.exists():
        raise MatError("Det finnes allerede et oppsett.")
    kitchens = {k["id"]: Kitchen.objects.create(event=event, name=k["name"], position=i) for i, k in enumerate(DEMO["kitchens"])}
    dishes = {
        name: Dish.objects.create(event=event, name=name, kitchen=kitchens[kitchen], position=i)
        for i, (name, kitchen) in enumerate(DEMO["dishes"])
    }
    for position, (name, names) in enumerate(DEMO["stations"]):
        station = ServingStation.objects.create(event=event, name=name, position=position)
        for place, dish_name in enumerate(names):
            StationDish.objects.create(station=station, dish=dishes[dish_name], position=place)
    return layout(event)


# ---------------------------------------------------------------- the orders


def open_orders(event):
    return event.food_orders.filter(status__in=FoodOrder.OPEN).select_related("dish__kitchen", "station")


def order_json(order, now=None):
    now = now or timezone.now()
    return {
        "id": order.pk,
        "dish": order.dish.name,
        "dish_id": order.dish_id,
        "station": order.station.name,
        "station_id": order.station_id,
        "kitchen": order.dish.kitchen.name,
        "kitchen_id": order.dish.kitchen_id,
        "status": order.status,
        "urgent": order.urgent,
        "created_at": order.created_at,
        "ready_at": order.ready_at,
        "delivered_at": order.delivered_at,
        "waiting_seconds": int(((order.delivered_at or now) - order.created_at).total_seconds()),
    }


def place(station, dish):
    """Ask for more of this dish. Asking again for one already asked for makes it urgent."""
    if not station.station_dishes.filter(dish=dish).exists():
        raise MatError("Retten hører ikke til dette serveringsstedet.")
    with transaction.atomic():
        current = FoodOrder.objects.select_for_update().filter(station=station, dish=dish, status__in=FoodOrder.OPEN).first()
        if current:
            if current.status == FoodOrder.STATUS_ORDERED and not current.urgent:
                current.urgent = True
                current.save(update_fields=["urgent"])
            return current
        try:
            with transaction.atomic():  # so the look-up below still works after a clash
                return FoodOrder.objects.create(event=station.event, station=station, dish=dish)
        except IntegrityError:  # two taps at once: the other one made it
            return FoodOrder.objects.get(station=station, dish=dish, status__in=FoodOrder.OPEN)


def _lock(order):
    """Two screens can tap the same order at once: read it again, under a lock, before changing it."""
    order.refresh_from_db(from_queryset=FoodOrder.objects.select_for_update(no_key=True))


@transaction.atomic
def cancel(order):
    _lock(order)
    if order.status == FoodOrder.STATUS_ORDERED:
        order.status = FoodOrder.STATUS_CANCELLED
        order.save(update_fields=["status"])
    elif order.status != FoodOrder.STATUS_CANCELLED:
        raise MatError("Den er allerede på vei og kan ikke avbrytes.")
    return order


@transaction.atomic
def mark_ready(order):
    _lock(order)
    if order.status == FoodOrder.STATUS_ORDERED:
        order.status = FoodOrder.STATUS_READY
        order.ready_at = timezone.now()
        order.save(update_fields=["status", "ready_at"])
    elif order.status != FoodOrder.STATUS_READY:
        raise MatError("Bestillingen er ikke lenger åpen.")
    return order


@transaction.atomic
def deliver(order):
    _lock(order)
    if order.status == FoodOrder.STATUS_READY:
        order.status = FoodOrder.STATUS_DELIVERED
        order.delivered_at = timezone.now()
        order.save(update_fields=["status", "delivered_at"])
    elif order.status == FoodOrder.STATUS_ORDERED:
        raise MatError("Kjøkkenet har ikke sagt at den er klar ennå.")
    elif order.status != FoodOrder.STATUS_DELIVERED:
        raise MatError("Bestillingen er ikke lenger åpen.")
    return order


ACTIONS = {"cancel": cancel, "ready": mark_ready, "deliver": deliver}


# ---------------------------------------------------------------- the screens


def hash_token(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def create_screen(event, by, role, *, station=None, kitchen=None, label="", hours=DEFAULT_HOURS):
    """A new screen. Returns it with the raw token, which is not kept and is shown once."""
    if role == MatScreen.ROLE_SERVING and station is None:
        raise MatError("Velg serveringssted.")
    if role == MatScreen.ROLE_KITCHEN and kitchen is None:
        raise MatError("Velg kjøkken.")
    raw = secrets.token_urlsafe(32)
    screen = MatScreen.objects.create(
        event=event,
        role=role,
        station=station if role == MatScreen.ROLE_SERVING else None,
        kitchen=kitchen if role == MatScreen.ROLE_KITCHEN else None,
        token_hash=hash_token(raw),
        label=(label or "").strip()[:60],
        created_by=by,
        expires_at=timezone.now() + datetime.timedelta(hours=hours),
    )
    return screen, raw


def active_screens(event):
    return event.mat_screens.filter(revoked_at__isnull=True, expires_at__gt=timezone.now()).select_related("station", "kitchen")


def lookup(raw):
    if not isinstance(raw, str) or not 20 <= len(raw) <= 200:
        return None
    screen = MatScreen.objects.select_related("event", "station", "kitchen").filter(token_hash=hash_token(raw)).first()
    return screen if screen and screen.is_active else None


def screen_title(screen):
    return screen.label or (screen.station.name if screen.station else screen.kitchen.name if screen.kitchen else "Runner")


def feed(screen):
    """What this screen shows now."""
    now = timezone.now()
    base = {"role": screen.role, "event": {"title": screen.event.title}, "name": screen_title(screen), "screen_expires_at": screen.expires_at}
    if screen.role == MatScreen.ROLE_SERVING:
        open_by_dish = {o.dish_id: o for o in open_orders(screen.event).filter(station=screen.station)}
        base["dishes"] = [
            {
                "id": sd.dish_id,
                "name": sd.dish.name,
                "order": (
                    {"id": o.pk, "status": o.status, "urgent": o.urgent, "waiting_seconds": int((now - o.created_at).total_seconds())}
                    if (o := open_by_dish.get(sd.dish_id))
                    else None
                ),
            }
            for sd in screen.station.station_dishes.select_related("dish")
        ]
    elif screen.role == MatScreen.ROLE_KITCHEN:
        orders = open_orders(screen.event).filter(dish__kitchen=screen.kitchen)
        base["orders"] = [order_json(o, now) for o in sorted(orders, key=lambda o: (o.status != "ordered", not o.urgent, o.created_at))]
    else:
        orders = list(open_orders(screen.event))
        base["orders"] = [order_json(o, now) for o in sorted((o for o in orders if o.status == "ready"), key=lambda o: (not o.urgent, o.ready_at or o.created_at))]
        base["coming"] = sum(1 for o in orders if o.status == "ordered")
    return base


def overview(event):
    """For the dashboard: everything open, and the last that were delivered."""
    now = timezone.now()
    done = event.food_orders.filter(status=FoodOrder.STATUS_DELIVERED).select_related("dish__kitchen", "station").order_by("-delivered_at")[:15]
    return {
        "open": [order_json(o, now) for o in sorted(open_orders(event), key=lambda o: (o.status != "ordered", not o.urgent, o.created_at))],
        "delivered": [order_json(o, now) for o in done],
    }
