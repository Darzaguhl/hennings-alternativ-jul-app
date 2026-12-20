"""Øvelse: a practice event, so the organisers can try the whole thing (planning, publishing, check-in, «Hent hjelp»,
arbeidspakker) before the real days, on invented people, without anything reaching a real person.

What keeps it safe, in order of how much it matters:

* The volunteers are made up and their addresses end in ``@ovelse.invalid``. ``.invalid`` is reserved and can never be
  a real address, and the e-mail and push code refuse such addresses on their own (see ``is_invented``), whatever
  event they were reached from.
* An øvelse (Event.is_rehearsal) can never be made the active event, so the website and the app never show it.
* It lives in its own event; nothing here touches another event. Removing it removes only the invented people.

It is built around "now": one vakt just over, one running, the rest coming, so the live strip, the to-do list and
the checklist on Oversikt all have something to show on the day it is made. «Start på nytt» makes a fresh one.
"""

import datetime
import random

from django.db import transaction
from django.utils import timezone

from . import matserv
from .models import (
    Assignment,
    Event,
    EventCheckIn,
    HelpRequest,
    Membership,
    OppgaveSlot,
    PlacementPublication,
    PublishedPlacement,
    Shift,
    ShiftSignup,
    Skill,
    StaffingStandard,
    User,
    WorkPackage,
    WorkTask,
)

DOMAIN = "ovelse.invalid"
TITLE = "Øvelse – Hennings Alternativ Jul"

FIRST = [
    "Kari", "Ola", "Nora", "Emil", "Sofia", "Jon", "Liv", "Henrik", "Ella", "Ahmed", "Maria", "Lea", "Martin",
    "Anne", "Sara", "Tobias", "Ingrid", "Omar", "Hanna", "Magnus", "Selma", "Peder", "Amalie", "Jonas", "Thea",
]
LAST = ["Hansen", "Olsen", "Berg", "Nilsen", "Ali", "Larsen", "Dahl", "Lie", "Moe", "Haugen", "Strand", "Vik"]

# Used only when the catalogue is empty (a fresh database or a test). On the real site the real oppgaver are used.
FALLBACK_SKILLS = [
    ("Kjøkken", "critical"), ("Matservering", "important"), ("Vertskap", "important"), ("Oppvask", "important"),
    ("Garderobe", "reducible"), ("Helse", "critical"), ("Sikkerhet", "critical"),
]
PEOPLE = 60
LEADERS = 4
# (hours from now the vakt starts, hours long, profile, critical)
LAYOUT = [(-7, 4, "medium", False), (-2, 5, "high", False), (4, 5, "medium", False), (26, 5, "high", True), (33, 5, "medium", False), (50, 5, "low", False)]
STANDARDS = {"low": (1, 2), "medium": (1, 3), "high": (2, 4)}


def is_invented(address) -> bool:
    """Whether this address is one of the made-up ones. Checked wherever something is sent."""
    return isinstance(address, str) and address.strip().lower().endswith("@" + DOMAIN)


def existing():
    return Event.objects.filter(is_rehearsal=True).order_by("-pk").first()


def _skills():
    chosen = list(Skill.objects.filter(is_flexible=False).order_by("rank", "name")[:7])
    if not chosen:
        chosen = [Skill.objects.create(name=name, priority=priority) for name, priority in FALLBACK_SKILLS]
    flexible = Skill.objects.filter(is_flexible=True).first() or Skill.objects.create(name="Hva som helst", is_flexible=True)
    return chosen, flexible


def _clock(now, hours):
    return now + datetime.timedelta(hours=hours)


def _person(index, rng):
    first = FIRST[index % len(FIRST)]
    last = LAST[(index * 5 + index // len(FIRST)) % len(LAST)]
    address = f"deltaker{index + 1}@{DOMAIN}"
    user = User(username=address, email=address, first_name=first, last_name=last)
    user.set_unusable_password()
    user.save()
    return user


def build(creator):
    """Make the practice event, everything in it, and return it."""
    rng = random.Random(2026)
    now = timezone.localtime().replace(second=0, microsecond=0)
    skills, flexible = _skills()
    with transaction.atomic():
        event = Event.objects.create(
            title=TITLE,
            description="Øvelse: oppdiktede frivillige. Ingenting sendes til noen.",
            date=now,
            is_active=False,
            is_rehearsal=True,
            created_by=creator,
        )
        # The people who run the real event can run the practice too, in the same roles.
        source = Event.objects.filter(is_rehearsal=False).order_by("-is_active", "-pk").first()
        roles = {(m.user_id, m.role) for m in source.memberships.all()} if source else set()
        roles.add((creator.pk, Membership.ROLE_OWNER))
        for user_id, role in roles:
            Membership.objects.get_or_create(event=event, user_id=user_id, role=role)

        for profile, (minimum, target) in STANDARDS.items():
            for skill in skills:
                StaffingStandard.objects.create(event=event, profile=profile, skill=skill, minimum=minimum, target=target)

        people = [_person(i, rng) for i in range(PEOPLE)]
        leaders = people[:LEADERS]
        for person in leaders:  # only ledere can be oppgaveleder
            Membership.objects.get_or_create(event=event, user=person, role=Membership.ROLE_LEDER)

        shifts, slots = [], {}
        for number, (offset, length, profile, critical) in enumerate(LAYOUT, start=1):
            start = _clock(now, offset)
            end = start + datetime.timedelta(hours=length)
            shift = Shift.objects.create(
                event=event,
                title=f"Vakt {number}",
                date=start.date(),
                start_time=start.time(),
                end_time=end.time(),
                capacity=40,
                criticality=Shift.CRITICALITY_CRITICAL if critical else Shift.CRITICALITY_NORMAL,
                profile=profile,
                vakt_number=number,
                created_by=creator,
            )
            shifts.append(shift)
            for skill in skills + [flexible]:
                slots[(shift.pk, skill.pk)] = OppgaveSlot.objects.create(
                    event=event, shift=shift, skill=skill, capacity=None if skill.is_flexible else 8
                )
        # The first few oppgaver have a leader, so there are leaders to follow up and some are left without one.
        for leader, skill in zip(leaders, skills):
            for shift in shifts:
                slots[(shift.pk, skill.pk)].leaders.add(leader)

        signups = _sign_up(event, people, shifts, slots, skills, flexible, rng)
        _place(event, now, shifts, slots, signups, creator, rng)
        _help(event, shifts, slots, skills, leaders)
        _work(event, now, shifts, skills, leaders)
        _food(event)
    return event


def _sign_up(event, people, shifts, slots, skills, flexible, rng):
    """Everyone has said when they can come and what they would like to do. Returns {shift: [(user, slot)]}."""
    by_shift = {shift.pk: [] for shift in shifts}
    for person in people:
        for shift in rng.sample(shifts, rng.randint(2, 3)):
            if rng.random() < 0.15:
                chosen = [flexible]
            else:
                chosen = rng.sample(skills, min(len(skills), rng.randint(1, 2)))
            experience = None
            if shift.is_critical:
                experience = rng.random() < 0.6
            for skill in chosen:
                slot = slots[(shift.pk, skill.pk)]
                ShiftSignup.objects.create(
                    user=person,
                    oppgave_slot=slot,
                    has_relevant_experience=experience,
                    experience_notes="Har jobbet i helsevesenet." if experience else "",
                )
                by_shift[shift.pk].append((person, slot))
    return by_shift


def _place(event, now, shifts, slots, signups, creator, rng):
    """Placed and told on the vakter that are over or running; half placed on the next, so there is planning to do."""
    published = []
    for index, shift in enumerate(shifts):
        placed = {}
        if index >= 3:
            continue
        for person, slot in signups[shift.pk]:
            if person.pk in placed:
                continue
            if index == 2 and rng.random() < 0.5:
                continue  # waiting to be placed
            if slot.skill.is_flexible:
                continue  # waits in the pool until someone decides
            if slot.assignments.count() >= (slot.capacity or 99):
                continue
            Assignment.objects.create(oppgave_slot=slot, user=person, confirmed_by=creator)
            placed[person.pk] = slot
            if index < 2:
                published.append(
                    PublishedPlacement(event=event, shift=shift, user=person, oppgave_slot=slot, published_at=now - datetime.timedelta(hours=20))
                )
        if index < 2:
            for person_id in list(placed)[: int(len(placed) * (1 if index == 0 else 0.7))]:
                EventCheckIn.objects.create(event=event, user_id=person_id, shift=shift)
    PublishedPlacement.objects.bulk_create(published)
    PlacementPublication.objects.create(event=event, published_by=creator, new_count=len(published), recipients=len(published))


def _help(event, shifts, slots, skills, leaders):
    running = shifts[1]
    slot = slots[(running.pk, skills[1 % len(skills)].pk)]
    HelpRequest.objects.create(
        event=event, shift=running, oppgave_slot=slot, requested_by=leaders[1], needed=2, note="Køen til maten vokser."
    )


def _work(event, now, shifts, skills, leaders):
    """Three packages: one overdue, one under way, one nobody answers for."""
    kitchen, serving = skills[0], skills[1 % len(skills)]
    unled = skills[-1]
    over, running, coming = shifts[0], shifts[1], shifts[3]

    def package(title, area, skill, vakter, owner, due, tasks, done=0):
        pack = WorkPackage.objects.create(event=event, title=title, area=area, skill=skill, owner=owner, due_time=due)
        pack.shifts.set(vakter)
        for position, (name, how) in enumerate(tasks):
            WorkTask.objects.create(
                package=pack,
                title=name,
                instructions=how,
                position=position,
                done_at=now - datetime.timedelta(hours=1) if position < done else None,
                done_by=owner if position < done else None,
            )

    package(
        "Rigge kjøkkenet", "Kjøkken", kitchen, [over], leaders[0], over.end_time,
        [("Hente varer fra lageret", "Sjekk lista på døra."), ("Sette ut utstyr", "Gryter og kniver på stasjonene."), ("Merke allergener", "Skilt ved hver rett.")],
        done=1,
    )
    package(
        "Rigge matserveringen", "Servering", serving, [running], leaders[1], running.end_time,
        [("Dekke bordene", "Åtte til hver bord."), ("Sette fram juice", "")],
        done=1,
    )
    package(
        "Rydde og vaske ned", "Opprydding", unled, [coming], None, None,
        [("Samle søppel", "Sorter plast og rest."), ("Vaske gulv", "")],
    )


def _food(event):
    """MatServ with its starting layout and a few orders at different steps, so the kitchen has something to tap."""
    matserv.load_demo(event)
    stations = list(event.serving_stations.all())
    dishes = {d.name: d for d in event.dishes.all()}
    placed = [
        place(stations[0], dishes["Ribbe"]),
        place(stations[0], dishes["Poteter"]),
        place(stations[0], dishes["Pinnekjøtt"]),
        place(stations[2], dishes["Medisterkaker"]),
    ]
    matserv.place(stations[0], dishes["Poteter"])  # asked twice: urgent
    matserv.mark_ready(placed[2])


def place(station, dish):
    return matserv.place(station, dish)


def remove(event):
    """Throw the practice event away, with the invented people. Never touches anything else."""
    if not event.is_rehearsal:
        raise ValueError("Only an øvelse can be removed this way.")
    with transaction.atomic():
        event.delete()
        # The people are invented and belong to the practice alone. Never delete anyone else.
        User.objects.filter(email__iendswith="@" + DOMAIN).delete()


def start_over(event, creator):
    remove(event)
    return build(creator)
