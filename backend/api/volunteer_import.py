"""Import of volunteers who signed up somewhere else (the organisers' old
system): an Excel or CSV file with one row per person, or per person and vakt.

The signups are already approved there, so none of the signup rules apply
(capacity, conflicts, oppgaver per vakt). No email is ever sent: new people
get an account without a password."""

import csv
import io
import re

import openpyxl
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import transaction

from . import signup_log
from .inarow import breaches
from .models import OppgaveSlot, ShiftSignup, Skill, User, X1Signup

MAX_ROWS = 5000

# Column titles we recognise, lower case.
HEADERS = {
    "personalia": "personalia",
    "navn": "name",
    "fullt navn": "name",
    "navn - alder": "name",
    "name": "name",
    "fornavn": "first_name",
    "etternavn": "last_name",
    "e-post": "email",
    "epost": "email",
    "e-postadresse": "email",
    "email": "email",
    "mail": "email",
    "telefon": "phone",
    "mobil": "phone",
    "mobilnummer": "phone",
    "tlf": "phone",
    "alder": "age",
    "kvalifikasjoner": "qualifications",
    "vakt": "vakter",
    "vakter": "vakter",
    "oppgave": "oppgaver",
    "oppgaver": "oppgaver",
    "melding fra frivillig": "message",
    "melding": "message",
    "intern kommentar": "internal",
    "status": "status",
}

# Statuses in the old system that mean the person is not coming.
NOT_COMING = {"avslått", "kansellert", "under behandling"}

FLEXIBLE_NAME = "Hva som helst"


class ImportFileError(Exception):
    """The file itself can't be used; the message is shown to the admin."""


def _text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _key(value):
    return " ".join(str(value).split()).casefold()


def _split(value):
    return [part.strip() for part in re.split(r"[\n;,]+", value) if part.strip()]


def _read_table(upload):
    name = upload.name.lower()
    if name.endswith(".xlsx"):
        try:
            book = openpyxl.load_workbook(upload, data_only=True, read_only=True)
            return [[_text(c) for c in row] for row in book.worksheets[0].iter_rows(values_only=True)]
        except Exception:
            raise ImportFileError("Kunne ikke lese Excel-filen.")
    raw = upload.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    head = "\n".join(text.splitlines()[:5])
    delimiter = max(";,\t", key=head.count)
    try:
        return [[_text(c) for c in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
    except csv.Error:
        raise ImportFileError("Kunne ikke lese CSV-filen.")


def _find_header(table):
    """The column titles aren't always on the first line (a printout has a
    title above them), so look for the first row with an email column."""
    for index, row in enumerate(table[:10]):
        columns = {}
        ignored = []
        for position, cell in enumerate(row):
            field = HEADERS.get(_key(cell))
            if field and field not in columns:
                columns[field] = position
            elif cell:
                ignored.append(cell)
        if "email" in columns or "personalia" in columns:
            return index, columns, ignored
    raise ImportFileError("Fant ingen kolonne for e-post. Filen må ha «E-post» eller «Personalia».")


def _parse_row(row, columns):
    def get(field):
        position = columns.get(field)
        return row[position] if position is not None and position < len(row) else ""

    name, email, phone, age = get("name"), get("email"), get("phone"), get("age")
    # "Personalia" is one cell holding name, email and phone on separate lines.
    for line in get("personalia").splitlines():
        line = line.strip()
        if not line:
            continue
        if "@" in line:
            email = email or line
        elif re.fullmatch(r"\+?[\d ]{6,}", line):
            phone = phone or line
        else:
            name = name or line
    with_age = re.fullmatch(r"(.*?)\s*-\s*(\d{1,3})\s*år", name)
    if with_age:
        name, age = with_age.group(1), age or with_age.group(2)
    if get("first_name") or get("last_name"):
        first, last = get("first_name"), get("last_name")
    else:
        first, _, last = name.partition(" ")
    return {
        "first_name": first.strip()[:150],
        "last_name": last.strip()[:150],
        "email": email.strip().lower(),
        "phone": phone.replace(" ", "")[:20],
        "age": re.sub(r"\s*år$", "", age),
        "qualifications": get("qualifications"),
        # The old system writes attendance after the vakt: "Vakt 5 - Oppmøtt".
        "vakter": [re.sub(r"\s*-\s*(oppmøtt|ikke møtt)$", "", v, flags=re.I) for v in _split(get("vakter"))],
        "oppgaver": _split(get("oppgaver")),
        "message": get("message"),
        "internal": get("internal"),
        "status": _key(get("status")),
    }


def _merge(target, extra):
    for field, value in extra.items():
        if isinstance(value, list):
            target[field] += [v for v in value if v not in target[field]]
        elif not target[field]:
            target[field] = value


class _Vakter:
    """Match what the file calls a vakt ("Vakt 8", "8", "Vakt 1.F") to ours."""

    def __init__(self, event):
        self.by_title = {}
        self.by_number = {}
        for shift in event.shifts.all():
            self.by_title.setdefault(self._short(shift.title), shift)
            if shift.vakt_number is not None:
                self.by_number.setdefault(str(shift.vakt_number), shift)

    @staticmethod
    def _short(name):
        # Ours often carry a description: "Vakt 1.F – Pepperkakeby og prepping".
        name = re.split(r"\s[–-]\s", _key(name))[0]
        return re.sub(r"^vakt", "", name.replace(" ", ""))

    def find(self, name):
        short = self._short(name)
        return self.by_title.get(short) or self.by_number.get(short)


class _Oppgaver:
    """Look up oppgaver by name, creating the ones we don't have yet."""

    def __init__(self):
        self.by_name = {_key(skill.name): skill for skill in Skill.objects.all()}
        self.flexible = next((s for s in self.by_name.values() if s.is_flexible), None)
        self.created = []

    def is_flexible_name(self, name):
        skill = self.by_name.get(_key(name))
        return _key(name) == _key(FLEXIBLE_NAME) or bool(skill and skill.is_flexible)

    def get(self, name):
        name = name[:100]
        skill = self.by_name.get(_key(name))
        if not skill:
            skill = self.by_name[_key(name)] = Skill.objects.create(name=name)
            self.created.append(name)
        return skill

    def get_flexible(self):
        if not self.flexible:
            self.flexible = self.get(FLEXIBLE_NAME)
            self.flexible.is_flexible = True
            self.flexible.save(update_fields=["is_flexible"])
        return self.flexible


def _get_or_update_user(person):
    """Find the account by email, or make one without a password. An existing
    profile only has its empty fields filled in."""
    user = User.objects.filter(email__iexact=person["email"]).first()
    created = user is None
    if created:
        username = person["email"][:150]
        if User.objects.filter(username=username).exists():
            username = f"import-{User.objects.count()}-{username}"[:150]
        user = User(username=username, email=person["email"])
        user.first_name, user.last_name = person["first_name"], person["last_name"]
        user.set_unusable_password()
    for field, value in (
        ("phone", person["phone"]),
        ("experience_notes", person["qualifications"]),
        ("about", person["message"]),
    ):
        if value and not getattr(user, field):
            setattr(user, field, value)
    notes = [
        note
        for note in (
            f"Alder ved import: {person['age']}" if person["age"] else "",
            f"Intern kommentar: {person['internal']}" if person["internal"] else "",
        )
        if note and note not in (user.admin_notes or "")
    ]
    if notes:
        user.admin_notes = "\n".join(filter(None, [user.admin_notes, *notes]))
    user.save()
    return user, created


def import_volunteers(event, upload, dry_run=False):
    table = _read_table(upload)
    if len(table) > MAX_ROWS:
        raise ImportFileError(f"Filen har for mange rader (høyst {MAX_ROWS}).")
    header, columns, ignored = _find_header(table)

    report = {
        "dry_run": dry_run,
        "people_new": 0,
        "people_existing": 0,
        "signups_created": 0,
        "signups_existing": 0,
        "x1_created": 0,
        "new_oppgaver": [],
        "slots_created": 0,
        "unknown_vakter": {},
        "skipped": [],
        "ignored_columns": ignored,
        "rule_breaks": [],
        "rule_breaks_total": 0,
    }

    people = {}
    for number, row in enumerate(table[header + 1 :], start=header + 2):
        if not any(row):
            continue
        person = _parse_row(row, columns)
        if person["status"] in NOT_COMING:
            report["skipped"].append({"row": number, "reason": f"Status «{person['status']}»"})
            continue
        try:
            validate_email(person["email"])
        except DjangoValidationError:
            reason = "Mangler e-post" if not person["email"] else "Ugyldig e-postadresse"
            report["skipped"].append({"row": number, "reason": reason})
            continue
        if person["email"] in people:
            _merge(people[person["email"]], person)
        else:
            people[person["email"]] = person

    # A preview does exactly the same work and then rolls it back, so it can't
    # drift from what the real import does.
    with transaction.atomic():
        vakter = _Vakter(event)
        oppgaver = _Oppgaver()
        touched = []
        for person in people.values():
            user, created = _get_or_update_user(person)
            touched.append(user)
            report["people_new" if created else "people_existing"] += 1

            wishes = [oppgaver.get(n) for n in person["oppgaver"] if not oppgaver.is_flexible_name(n)]
            if wishes:
                user.skills.add(*wishes)
            # Exactly one oppgave: sign up for it. Otherwise the person waits
            # in the pool as "hva som helst" and their wishes are shown there.
            only_one = len(wishes) == 1 and len(person["oppgaver"]) == 1

            for name in person["vakter"]:
                if _Vakter._short(name) == "x1":
                    _, made = X1Signup.objects.get_or_create(event=event, user=user)
                    report["x1_created"] += made
                    continue
                shift = vakter.find(name)
                if not shift:
                    report["unknown_vakter"][name] = report["unknown_vakter"].get(name, 0) + 1
                    continue
                if ShiftSignup.objects.filter(shift=shift, user=user).exists():
                    report["signups_existing"] += 1
                    continue
                skill = wishes[0] if only_one else oppgaver.get_flexible()
                slot, made = OppgaveSlot.objects.get_or_create(shift=shift, skill=skill, defaults={"event": event})
                report["slots_created"] += made
                ShiftSignup.objects.create(oppgave_slot=slot, user=user)
                signup_log.record(user, slot, "signup", "import")
                report["signups_created"] += 1

        # The signup rules don't apply here, but the organisers should know who
        # breaks them: too many vakter in a row, or two that clash.
        broken = breaches(event, touched)
        report["rule_breaks_total"] = len(broken)
        report["rule_breaks"] = [
            {"name": f"{u.first_name} {u.last_name}".strip() or u.email, "reason": why} for u, why in broken[:100]
        ]
        report["new_oppgaver"] = oppgaver.created
        if dry_run:
            transaction.set_rollback(True)
    return report
