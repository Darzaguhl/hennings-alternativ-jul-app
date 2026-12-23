"""A volunteer's choices on one vakt, in priority order: up to Event.max_oppgaver_per_vakt specific oppgaver in the
order they picked them (first choice first), and then «Hva som helst» as a fallback, which does not count among
them. The order they were signed up in is the priority; to change it, a choice is removed and picked again."""


def in_priority_order(signups):
    return sorted(signups, key=lambda s: (s.oppgave_slot.skill.is_flexible, s.created_at, s.pk))


def choice_numbers(signups):
    """{signup pk: 1, 2, 3} for the specific choices, counted per person and vakt. «Hva som helst» has no number."""
    numbers, count = {}, {}
    for signup in in_priority_order(signups):
        if signup.oppgave_slot.skill.is_flexible:
            continue
        key = (signup.user_id, signup.shift_id)
        count[key] = count.get(key, 0) + 1
        numbers[signup.pk] = count[key]
    return numbers
