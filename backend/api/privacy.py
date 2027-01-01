"""Who may see whose details.

- Eiere, admins and koordinators see everyone: they run the event.
- Ledere see their own team, like any oppgave leader. The check-in search is the exception: there they are
  given everyone's name and e-mail, to find the person in front of them (UserViewSet.list with ?door=1).
- A role counts only for a current arrangement (see Membership.current).
- An oppgave leader sees their own team: the people signed up for, or placed
  on, an oppgave they lead in the active arrangement.
- Everyone else sees only themselves. Where another person has to be shown at
  all (who leads an oppgave), it is by name only.
- A profile picture follows the same rules. The one exception: those on an
  oppgave are shown their oppgaveleder's picture beside the name. And the night
  view (live.py) has it beside every name it shows, so a leder sees those too.
- A person's «Beskjeder» (the messages sent to them) are theirs alone: no role
  is shown another's.
"""

from .models import Assignment, Membership, ShiftSignup

STAFF_ROLES = Membership.RUNNING_ROLES


def _scope(request):
    """(sees everyone, ids they may see), worked out once per request."""
    scope = getattr(request, "_people_scope", None)
    if scope is None:
        user = request.user
        if not user.is_authenticated:
            scope = (False, frozenset())
        elif Membership.objects.current().filter(user=user, role__in=STAFF_ROLES).exists():
            scope = (True, frozenset())
        else:
            ids = {user.pk}
            for model in (ShiftSignup, Assignment):
                # Only this year's team: leading something once gives no lasting access.
                team = model.objects.filter(oppgave_slot__leaders=user, event__is_active=True)
                ids.update(team.values_list("user_id", flat=True))
            scope = (False, frozenset(ids))
        request._people_scope = scope
    return scope


def sees_everyone(request) -> bool:
    return _scope(request)[0]


def sees_private_details(request) -> bool:
    """Address, birthdate and what someone wrote about themselves."""
    known = getattr(request, "_private_scope", None)
    if known is None:
        user = request.user
        known = user.is_authenticated and Membership.objects.current().filter(user=user, role__in=STAFF_ROLES).exists()
        request._private_scope = known
    return known


def can_see(request, user_id) -> bool:
    everyone, ids = _scope(request)
    return everyone or user_id in ids


def visible_ids(request):
    """The ids they may see; only meaningful when not sees_everyone."""
    return _scope(request)[1]
