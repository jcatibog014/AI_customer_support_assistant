"""The desk's own choices, kept in the `settings` table as text (key -> value per desk).

The Admin changes them in Settings. Code asks with get(s, desk, key), and an
unset key gives its default from DEFAULTS, so a new desk works at once.
"""
from .models import Setting

EFFORTS = ("low", "medium", "high")
EFFORT_NAMES = {"low": "Low", "medium": "Medium", "high": "High"}

DEFAULTS = {
    "model": "claude-opus-5-5",
    # How hard Claude thinks. Drafts need care; judging and translating are simpler.
    "draft_effort": "medium",
    "helper_effort": "low",
    # Which system prompt drafts use (prompts/<version>/system.md); assistant.PROMPT_VERSIONS lists them.
    "prompt_version": "v1",
    # Refunds above this (in pesos) need a Team Lead or an Admin to approve them.
    "agent_refund_limit": "2000",
}


def get(s, desk, key, default=None):
    row = s.get(Setting, (desk.id, key)) if desk is not None else None
    if row is not None:
        return row.value
    return DEFAULTS.get(key, default) if default is None else default


def get_int(s, desk, key):
    try:
        return int(get(s, desk, key))
    except (TypeError, ValueError):
        return int(DEFAULTS[key])


def put(s, desk, key, value):
    """Save a choice (the caller commits)."""
    row = s.get(Setting, (desk.id, key))
    if row is None:
        s.add(Setting(desk_id=desk.id, key=key, value=str(value)))
    else:
        row.value = str(value)
