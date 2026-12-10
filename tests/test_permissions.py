"""Every rule in permissions.py as a table of role x action."""
from types import SimpleNamespace

import pytest

from penpal import permissions as can
from penpal.models import ADMIN, AGENT, LEAD


def person(role, active=True, id=1):
    return SimpleNamespace(id=id, role=role, is_active=active)


RULES = [
    # rule,                 agent, lead,  admin
    (can.is_agent,           True,  True,  True),
    (can.is_lead,            False, True,  True),
    (can.is_admin,           False, False, True),
    (can.can_manage_team,    False, False, True),
    (can.can_change_settings, False, False, True),
    (can.can_view_history,   False, True,  True),
    (can.can_draft,          True,  True,  True),
    (can.can_review,         True,  True,  True),
    (can.can_run_evals,      False, True,  True),
    (lambda user: can.can_approve_action(user, False), True, True, True),
    (lambda user: can.can_approve_action(user, True), False, True, True),
]


@pytest.mark.parametrize("rule, agent, lead, admin", RULES, ids=[rule.__name__ for rule, *_ in RULES[:-2]] + ["small_action", "big_action"])
def test_each_role(rule, agent, lead, admin):
    assert [rule(person(role)) for role in (AGENT, LEAD, ADMIN)] == [agent, lead, admin]


@pytest.mark.parametrize("rule", [rule for rule, *_ in RULES])
def test_a_switched_off_account_may_do_nothing(rule):
    assert not rule(person(ADMIN, active=False))
    assert not rule(None)


def test_admins_change_other_peoples_roles_but_never_their_own():
    admin, other = person(ADMIN, id=1), person(AGENT, id=2)
    assert can.can_change_role(admin, other) and can.can_switch_off(admin, other)
    assert not can.can_change_role(admin, admin) and not can.can_switch_off(admin, admin)
    assert not can.can_change_role(person(LEAD, id=3), other)
    assert can.roles_you_can_give(admin) and not can.roles_you_can_give(person(LEAD))
