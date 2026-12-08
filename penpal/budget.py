"""The spending guard: every real Claude or Voyage call costs the site's owner money, so limits stand in front of it.

1. **The site's daily cap** (`DAILY_CAP_CENTS`, $1 at first): the sum of every
   paid call today (UTC), from the `usage_ledger`, every desk together (demos
   too), Claude and Voyage alike. New work must fit under it, with its estimate.
2. **Each person's daily drafts** (`USER_DRAFTS_PER_DAY`, 30; a demo visitor has
   `DEMO_DRAFTS_PER_DAY`, 5): asking Pen Pal for a draft counts once, and so
   does a regenerate or a replay. Counted in limits.py under a key for this
   person and this day. It counts STARTS, so a failed draft doesn't give a turn back.

Practice mode (no API key) costs nothing, so no limit applies to it. Work
already running may go a little over the cap: it is never cut off halfway.
"""
from datetime import timedelta

from sqlalchemy import func, select

from . import limits, llm
from .models import ADMIN, RateLimit, UsageEntry

DAY_CHANGE = "the day changes at 8 AM in Manila"


class OverBudget(Exception):
    """Paid work can't start today. The message says why, in plain words."""


def cap_micros(app):
    return app.config["DAILY_CAP_CENTS"] * 10_000


def spent_today(s, moment):
    return s.scalar(select(func.coalesce(func.sum(UsageEntry.cost_micros), 0))
                    .where(UsageEntry.day == moment.date())) or 0


def is_owner(user):
    """The real desk's Admins are only held by the site's cap."""
    return user is not None and user.role == ADMIN and not user.is_demo


def allowed_per_day(app, user):
    return app.config["DEMO_DRAFTS_PER_DAY" if user.is_demo else "USER_DRAFTS_PER_DAY"]


def _key(user, moment):
    return f"drafts:{user.id}:{moment.date().isoformat()}"


def used_today(s, user, moment):
    row = s.get(RateLimit, _key(user, moment))
    return row.count if row is not None and row.window_start + timedelta(days=1) > moment else 0


def left_today(s, app, user, moment):
    """How many more drafts this person may ask for today. None = no limit (practice mode or an Admin)."""
    if llm.is_practice(app) or is_owner(user):
        return None
    return max(0, allowed_per_day(app, user) - used_today(s, user, moment))


def check_cap(s, app, moment, estimate_micros=0):
    """Raise OverBudget if the whole site has spent today's money."""
    if spent_today(s, moment) + estimate_micros > cap_micros(app):
        raise OverBudget("Pen Pal has reached today's spending limit. "
                         f"Drafts start again tomorrow ({DAY_CHANGE}).")


def check_draft(s, app, user, moment, estimate_micros=0):
    """Raise OverBudget if this person may not ask Claude for a draft now; else count one.
    The caller commits."""
    if llm.is_practice(app):
        return
    check_cap(s, app, moment, estimate_micros)
    if user is None or is_owner(user):
        return
    allowed = allowed_per_day(app, user)
    if not limits.hit(s, _key(user, moment), allowed, 86400, moment):
        if user.is_demo:
            raise OverBudget(f"The demo can ask for {allowed} real drafts a day, and you've used them. "
                             "The sample drafts are still there to review.")
        raise OverBudget(f"You can ask for {allowed} drafts a day, and you've used them today. "
                         f"Come back tomorrow ({DAY_CHANGE}).")


def record(s, desk_id, user, service, what, cost_micros, moment):
    """Write one paid call's cost to the ledger. Practice and sample work costs nothing and isn't written."""
    if cost_micros <= 0:
        return
    s.add(UsageEntry(desk_id=desk_id, user_id=user.id if user is not None else None, service=service, what=what,
                     day=moment.date(), is_demo=bool(user is not None and user.is_demo),
                     cost_micros=cost_micros, created_at=moment))
