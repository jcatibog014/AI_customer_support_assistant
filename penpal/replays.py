"""Replay and Compare: draft a ticket again with other settings, and see both drafts side by side.

    the ticket ─▶ a hidden copy ─▶ the tool loop, with the replay's settings ─▶ the replay's draft
         └──▶ the draft it had ───────────────────────── compared, word by word ─────┘

What a replay may change: the prompt version (prompts/<version>/system.md), the
model, the effort, and how many passages each search returns (top-k).

Why a copy: a replay's draft must never be sent, and what it proposes must
never reach a person's queue. The copy is a closed ticket with a number below 0,
like an eval's, so it is in no list (the Inbox, Review, Insights and the tools
all skip it) and no route opens it. It has the messages the first draft saw:
the ones written before that draft was made.

A replay runs now, not when the first draft was made: anything that depends on
the date (a parcel that is late by now) may come out differently. The compare
page says so.
"""
from sqlalchemy import select

from . import assistant, budget, llm, pricing, review, settings_store, tools
from .models import Draft, Replay, Ticket, TicketMessage

COPY_BASE = 1_500_000_000   # a copy's number is -(COPY_BASE + the replay's id): far below any eval's
FINISHED = ("ready", "sent", "rejected")
SETTING_NAMES = {"prompt_version": "Prompt", "model": "Model", "effort": "Effort", "top_k": "Passages per search"}


def choices():
    """What each setting may be: {name: {value: label}}."""
    return {"prompt_version": dict(assistant.PROMPT_VERSIONS),
            "model": {m.id: m.label for m in pricing.MODELS.values()},
            "effort": dict(settings_store.EFFORT_NAMES),
            "top_k": {str(k): f"{k} passages" for k in tools.TOP_KS}}


def base_of(s, ticket):
    """The draft a replay is compared with: the ticket's newest finished draft (or None)."""
    return s.scalar(select(Draft).where(Draft.ticket_id == ticket.id, Draft.status.in_(FINISHED))
                    .order_by(Draft.id.desc()).limit(1))


def tickets_to_replay(s, desk, most=40):
    """Tickets with a finished draft, newest first."""
    drafted = select(Draft.ticket_id).where(Draft.desk_id == desk.id, Draft.status.in_(FINISHED))
    return s.scalars(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.number > 0, Ticket.id.in_(drafted))
                     .order_by(Ticket.updated_at.desc()).limit(most)).all()


def defaults(s, desk, base):
    """The form's starting values: the first draft's settings (or the desk's)."""
    if base is not None:
        return {"prompt_version": base.prompt_version, "model": base.model, "effort": base.effort,
                "top_k": str(base.top_k or tools.SEARCH_K)}
    return {"prompt_version": assistant.prompt_version_of(s, desk), "model": llm.current_model(s, desk),
            "effort": settings_store.get(s, desk, "draft_effort"), "top_k": str(tools.SEARCH_K)}


def problems(choice):
    """{setting: what is wrong} for a choice from the form."""
    allowed = choices()
    return {name: f"Choose a {SETTING_NAMES[name].lower()} from the list."
            for name in SETTING_NAMES if str(choice.get(name, "")) not in allowed[name]}


def new(s, app, desk, ticket, user, choice, moment, note="", client=None, sample=False):
    """Save a replay, its hidden copy of the ticket, and a queued draft with the chosen settings.
    Raises budget.OverBudget. The caller commits, then launches the draft (start does both)."""
    client = client or llm.client_for(app)
    if not sample:
        budget.check_draft(s, app, user, moment)
    base = base_of(s, ticket)
    replay = Replay(desk_id=desk.id, ticket_id=ticket.id, base_draft_id=base.id if base else None,
                    prompt_version=choice["prompt_version"], model=choice["model"], effort=choice["effort"],
                    top_k=int(choice["top_k"]), note=note[:300], is_sample=sample,
                    created_by_id=user.id if user else None, created_at=moment)
    s.add(replay)
    s.flush()
    copy = Ticket(desk_id=desk.id, number=-(COPY_BASE + replay.id), channel=ticket.channel, status="closed",
                  customer_id=ticket.customer_id, name=ticket.name, email=ticket.email, subject=ticket.subject,
                  order_number=ticket.order_number, link_nonce="replay", is_sample=sample,
                  created_at=ticket.created_at, updated_at=moment)
    s.add(copy)
    s.flush()
    for message in ticket.messages:
        if base is None or message.created_at <= base.created_at:
            s.add(TicketMessage(ticket_id=copy.id, kind=message.kind, user_id=message.user_id,
                                author_name=message.author_name, body=message.body, created_at=message.created_at))
    s.flush()
    draft = assistant.new_draft(s, app, desk, copy, user, moment, instruction=base.instruction if base else "",
                                sample=sample, client=client)
    draft.prompt_version, draft.model, draft.effort = replay.prompt_version, replay.model, replay.effort
    draft.top_k = replay.top_k
    replay.copy_id, replay.draft_id = copy.id, draft.id
    s.flush()
    return replay


def start(app, s, desk, ticket, user, choice, moment, note=""):
    """The button: save the replay and run its draft in the background. Raises budget.OverBudget. Commits."""
    replay = new(s, app, desk, ticket, user, choice, moment, note)
    s.commit()
    assistant.launch(app, replay.draft_id)
    return replay


def listing(s, desk, most=50):
    return s.scalars(select(Replay).where(Replay.desk_id == desk.id).order_by(Replay.id.desc()).limit(most)).all()


def is_running(replay):
    return replay.draft is not None and assistant.is_running(replay.draft)


def settings_rows(replay):
    """[(name, the first draft's value, the replay's, changed?)] with labels, for the compare table."""
    allowed, base = choices(), replay.base_draft
    # Short words, so the table fits a phone: "v2" (not its description), "3" (not "3 passages").
    allowed["prompt_version"] = {key: key for key in allowed["prompt_version"]}
    allowed["top_k"] = {key: key for key in allowed["top_k"]}
    rows = []
    for name, label in SETTING_NAMES.items():
        mine = str(getattr(replay, name))
        theirs = str(getattr(base, name) or tools.SEARCH_K) if base is not None else ""
        rows.append((label, allowed[name].get(theirs, theirs) if theirs else "-", allowed[name].get(mine, mine),
                     bool(theirs) and theirs != mine))
    return rows


def changed_words(replay):
    """What the replay changed, in a few words ("Prompt v2 · 3 passages per search"), for the list."""
    words = []
    for (label, _, mine, differs), name in zip(settings_rows(replay), SETTING_NAMES):
        if differs:
            words.append(f"{replay.top_k} passages per search" if name == "top_k"
                         else f"{label} {mine}")
    return " · ".join(words) or "The same settings"


def measures(draft):
    """The numbers to compare, for one draft: [(label, value as words, value as a number or None)]."""
    if draft is None or draft.status not in FINISHED:
        return []
    return [("Words", f"{len(draft.text.split())}", len(draft.text.split())),
            ("Sources cited", f"{len(draft.citations)}", len(draft.citations)),
            ("Flags", f"{len(draft.flags or [])}", len(draft.flags or [])),
            ("Proposed actions", f"{len(draft.actions)}", len(draft.actions)),
            ("Tool calls", f"{len(draft.tool_calls)} in {draft.steps} steps", len(draft.tool_calls)),
            ("Tokens", f"{draft.input_tokens:,} in, {draft.output_tokens:,} out", draft.input_tokens + draft.output_tokens),
            ("Time", f"{draft.seconds} s" if draft.seconds is not None else "-", draft.seconds),
            ("Cost", "free (practice)" if draft.practice else f"${draft.cost_micros / 1_000_000:.4f}", draft.cost_micros)]


def compare(replay):
    """Everything the compare page shows beside the two drafts."""
    base, mine = replay.base_draft, replay.draft
    ready = base is not None and mine is not None and base.status in FINISHED and mine.status in FINISHED
    rows = []
    if ready:
        for (label, before, _), (_, after, _) in zip(measures(base), measures(mine)):
            rows.append((label, before, after, before != after))
    return {"settings": settings_rows(replay), "measures": rows,
            "diff": review.diff(base.text, mine.text) if ready else [],
            "same_text": ready and base.text == mine.text,
            "tools_before": [c.name for c in base.tool_calls] if base is not None else [],
            "tools_after": [c.name for c in mine.tool_calls] if mine is not None else []}


# ---------- The demo ----------

# (the ticket's subject, the settings that change, why Rina tried it)
SAMPLES = (
    ("Can I pay in installments?", {"prompt_version": "v2", "top_k": "3"},
     "Does prompt v2 keep the answer while it cuts the length?"),
    ("Paano labhan ang inabel?", {"model": "claude-sonnet-5-5", "effort": "low", "top_k": "8"},
     "Is Sonnet at low effort good enough for care questions in Filipino?"),
)


def fill_demo(s, desk, people, moment):
    """Two replays Rina (the demo's Team Lead) has already made, run by the free practice agent."""
    from flask import current_app

    from .models import LEAD
    app = current_app._get_current_object()
    if not app.config.get("DEMO_DRAFTS", True):
        return  # they need the demo's drafts
    for subject, change, note in SAMPLES:
        ticket = s.scalar(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.subject == subject))
        base = ticket and base_of(s, ticket)
        if base is None:
            continue
        client = llm.FakeClaude()
        replay = new(s, app, desk, ticket, people.get(LEAD), defaults(s, desk, base) | change, moment, note,
                     client=client, sample=True)
        assistant.run(s, app, replay.draft, client)


def init_app(app):
    from . import seed
    if fill_demo not in seed.fillers:
        seed.fillers.append(fill_demo)
