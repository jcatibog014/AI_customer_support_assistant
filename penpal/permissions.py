"""EVERY rule about who may do what lives here.

There are three roles, stored on the user (models.ROLES):

    Agent      works the Review queue: asks for drafts, edits, approves or rejects
               them, and approves small actions (refunds up to the agent limit)
    Team Lead  an Agent who can also approve bigger actions and see the history
    Admin      everything, plus the team, Settings, connections and evaluations

Views and templates never compare roles themselves: they call these plain
functions (in a template: can.can_manage_team(g.user)), so
tests/test_permissions.py can check every rule as a table of role x action.

A switched-off account (is_active False) may do nothing at all.
"""
from .models import ADMIN, AGENT, LEAD, RANK, ROLES


def _active(user):
    return user is not None and user.is_active


def at_least(user, lowest):
    return _active(user) and RANK[user.role] >= RANK[lowest]


def is_agent(user):
    return at_least(user, AGENT)


def is_lead(user):
    """Team Leads and Admins."""
    return at_least(user, LEAD)


def is_admin(user):
    return at_least(user, ADMIN)


# ---------- The team ----------

def can_manage_team(user):
    """Invite people, change their roles, switch accounts off."""
    return is_admin(user)


def roles_you_can_give(user):
    return ROLES if can_manage_team(user) else ()


def can_change_role(user, other):
    """An Admin changes someone else's role. Never their own: the desk must keep an Admin."""
    return can_manage_team(user) and other.id != user.id


def can_switch_off(user, other):
    return can_manage_team(user) and other.id != user.id


# ---------- The desk ----------

def can_change_settings(user):
    """The Claude model, effort levels, the refund limit, connections."""
    return is_admin(user)


def can_view_history(user):
    """The desk's history (the audit log): who approved, edited, rejected or sent what."""
    return is_lead(user)


# ---------- Help articles ----------

def can_edit_articles(user):
    """Write, publish, unpublish and delete help articles, and change the categories.
    Agents read them (and Pen Pal cites them), but what customers read is a Team Lead's call."""
    return is_lead(user)


# ---------- Drafts ----------

def can_draft(user):
    """Ask Pen Pal for a draft. Anyone on the team: drafting sends nothing."""
    return is_agent(user)


def can_review(user):
    """Send a draft (as written or edited), reject it, decline Pen Pal's proposals."""
    return is_agent(user)


def can_approve_action(user, needs_lead):
    """Approve one of Pen Pal's proposals. Refunds and cancellations above the agent limit
    (review.needs_lead) need a Team Lead; the rest, anyone on the team."""
    return is_lead(user) if needs_lead else is_agent(user)


# ---------- Evaluation ----------

def can_run_evals(user):
    """Run test sets and the judge check, and add reviewed drafts to a test set. A run with the
    real Claude costs money, so Team Leads and Admins (everyone can look at the results)."""
    return is_lead(user)

