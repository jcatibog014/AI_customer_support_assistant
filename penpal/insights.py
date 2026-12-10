"""Quality Insights (stage 9): how people decide on Pen Pal's drafts, worked out from the
`reviews`, `drafts` and `proposed_actions` tables. Nothing here is stored: the page asks
again each time, for the last 7, 30 or 90 days.

- Decisions: sent as written ("approved"), edited then sent, rejected. Each is a share of
  the drafts a person decided in the period.
- Edit size: how much of an edited draft a person changed (`Review.changed`, a percent of
  its words), in three sizes.
- Reject reasons, and how often Pen Pal's proposals (refunds and so on) were approved.
- Cost and time per draft: real drafts only (practice drafts are free and instant).
- Each split by the draft's category and language (its triage) and its prompt version.
- The trend: decisions per day (7 days) or per week (30 and 90 days), newest last.

Eval tickets (negative numbers) are left out: they aren't customers.
"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from .models import Draft, ProposedAction, Review, Ticket

PERIODS = (7, 30, 90)
DEFAULT_DAYS = 30
DECISIONS = ("approved", "edited", "rejected")
FINISHED = ("ready", "sent", "rejected", "replaced")
# (key, name, what it means, the largest change that still counts as this size)
EDIT_SIZES = (("small", "Small", "a few words, up to 10% changed", 10),
              ("medium", "Medium", "11 to 30% changed", 30),
              ("large", "Large", "more than 30% changed", 100))
SPLITS = (("category", "Category"), ("language", "Language"), ("prompt", "Prompt version"))


@dataclass
class Row:
    """One line of a split, or one bar of the trend: how many drafts were decided which way."""
    key: str
    counts: Counter = field(default_factory=Counter)
    changes: list = field(default_factory=list)   # the edited ones' percent changed
    label: str = ""

    @property
    def total(self):
        return sum(self.counts[d] for d in DECISIONS)

    def share(self, decision):
        return self.counts[decision] / self.total if self.total else 0.0

    @property
    def average_change(self):
        return round(sum(self.changes) / len(self.changes)) if self.changes else None


@dataclass
class Report:
    days: int
    since: object
    until: object
    made: int = 0                 # drafts finished in the period
    decided: Row = None           # every decision in the period
    sizes: list = field(default_factory=list)      # [(key, name, note, count)]
    reasons: list = field(default_factory=list)    # [(key, count)], most first
    actions: Counter = field(default_factory=Counter)   # approved / declined
    real_drafts: int = 0
    cost_micros: int | None = None   # per real draft
    seconds: float | None = None     # the middle (median) time a real draft took
    splits: dict = field(default_factory=dict)     # {"category": [Row], ...}
    trend: list = field(default_factory=list)      # [Row] oldest first, key = the bucket's first day
    trend_days: int = 7

    @property
    def action_share(self):
        total = self.actions["approved"] + self.actions["declined"]
        return self.actions["approved"] / total if total else None


def _split_key(draft, split):
    if split == "prompt":
        return draft.prompt_version or "v1"
    return (draft.triage or {}).get(split) or "unknown"


def report(s, desk, days, moment):
    days = days if days in PERIODS else DEFAULT_DAYS
    since = moment - timedelta(days=days)
    out = Report(days=days, since=since, until=moment, decided=Row("all"))

    drafts = s.scalars(select(Draft).join(Ticket, Draft.ticket_id == Ticket.id)
                       .where(Draft.desk_id == desk.id, Ticket.number > 0, Draft.status.in_(FINISHED),
                              Draft.created_at >= since, Draft.created_at <= moment)).all()
    out.made = len(drafts)
    real = [d for d in drafts if not d.practice]
    out.real_drafts = len(real)
    if real:
        out.cost_micros = round(sum(d.cost_micros for d in real) / len(real))
        times = [(d.finished_at - d.started_at).total_seconds() for d in real if d.finished_at and d.started_at]
        out.seconds = median(times) if times else None

    reviews = s.scalars(select(Review).join(Ticket, Review.ticket_id == Ticket.id)
                        .where(Review.desk_id == desk.id, Ticket.number > 0, Review.created_at >= since,
                               Review.created_at <= moment)
                        .options(selectinload(Review.draft)).order_by(Review.created_at)).all()
    splits = {key: {} for key, _ in SPLITS}
    out.trend_days = 1 if days <= 7 else 7
    buckets = []
    start = moment
    while start > since:
        start -= timedelta(days=out.trend_days)
        buckets.append(Row(max(start, since).date()))
    buckets.reverse()
    reasons, sizes = Counter(), Counter()
    for item in reviews:
        if item.decision not in DECISIONS:
            continue
        rows = [out.decided]
        for split, _ in SPLITS:
            key = _split_key(item.draft, split)
            rows.append(splits[split].setdefault(key, Row(key)))
        back = (moment - item.created_at) // timedelta(days=out.trend_days)
        if 0 <= back < len(buckets):
            rows.append(buckets[len(buckets) - 1 - back])
        for row in rows:
            row.counts[item.decision] += 1
            if item.decision == "edited":
                row.changes.append(item.changed)
        if item.decision == "rejected":
            reasons[item.reason or "other"] += 1
        if item.decision == "edited":
            sizes[next(key for key, _, _, most in EDIT_SIZES if item.changed <= most)] += 1
    out.splits = {split: sorted(rows.values(), key=lambda row: (-row.total, row.key)) for split, rows in splits.items()}
    out.trend = buckets
    out.reasons = reasons.most_common()
    out.sizes = [(key, name, note, sizes[key]) for key, name, note, _ in EDIT_SIZES]

    decided = s.scalars(select(ProposedAction.status).join(Ticket, ProposedAction.ticket_id == Ticket.id)
                        .where(ProposedAction.desk_id == desk.id, Ticket.number > 0,
                               ProposedAction.status.in_(("approved", "declined")),
                               ProposedAction.decided_at >= since, ProposedAction.decided_at <= moment)).all()
    out.actions = Counter(decided)
    return out


def bar_max(rows):
    """The scale for bars that share an axis: the biggest total (at least 1)."""
    return max([row.total for row in rows] + [1])
