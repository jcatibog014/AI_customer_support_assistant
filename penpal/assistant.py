"""Drafting a reply: the tool loop, written by hand.

    the ticket ─▶ Claude ─▶ tool calls ─▶ Pen Pal runs them ─▶ results ─▶ Claude ─▶ ... ─▶ the draft

Why by hand, and not the SDK's Tool Runner: every call is checked, timed and
saved for the "What Pen Pal did" timeline, and some calls (the propose tools)
never run at all: they wait for a person.

One draft:

1. The request starts with the versioned system prompt (prompts/<version>/system.md)
   and the tools in a fixed order, so that part is the same for every ticket and
   is read back from the prompt cache. Then the ticket: each customer message
   inside <customer_message> tags (their text escaped, so it can't close the tag),
   and today's date.
2. One step = one call to client.step(). Its content blocks (thinking, text,
   tool_use) go back into the conversation UNCHANGED: Opus 5.5 checks that the
   earlier turns, thinking included, come back exactly as they were.
3. Every tool_use runs (tools.run checks its input first), and ALL the results
   go back in ONE user message. A tool that fails answers with is_error: true.
4. No tool_use: the turn's text is the draft. If set_triage was never called,
   Pen Pal asks once more (Opus 5.5 can't be forced to call a tool).
5. At most MAX_STEPS steps. A refusal or a cut-off answer stops the draft
   (llm.check_stop runs before anything in the turn is used).

The draft's citations come back on its text blocks as search_result_location
objects. Pen Pal maps each one back by its `source` (the passage's key,
"<slug>#p<position>"), not by search_result_index: results come from several
tool calls, so an index alone would be ambiguous.
"""
import html
import logging
import threading
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from . import budget, db, flags, llm, settings_store, tools
from .dates import to_zone, utcnow
from .models import Desk, Draft, DraftCitation, Ticket, ToolCall

log = logging.getLogger(__name__)

PROMPT_VERSION = "v1"   # the default; an Admin may choose another in Settings, and a replay may try one
PROMPT_VERSIONS = {"v1": "v1: the first prompt",
                   "v2": "v2: answer first, at most four sentences, no closing filler"}
PROMPTS = Path(__file__).parent / "prompts"
MAX_STEPS = 8
STALE_AFTER = timedelta(minutes=10)
NUDGE = ("You haven't called set_triage. Call it now, then write your reply to the customer again, in full, "
         "as your final message.")
CHANNEL_NAMES = {"web": "Contact Us", "email": "Email", "tickettock": "Ticket Tock"}


class StepLimit(Exception):
    pass


# ---------- The request ----------

def system_prompt(s, desk, version=PROMPT_VERSION):
    text = (PROMPTS / version / "system.md").read_text(encoding="utf-8")
    return (text.replace("{{shop}}", desk.name)
            .replace("{{refund_limit}}", f"{settings_store.get_int(s, desk, 'agent_refund_limit'):,}"))


def _when(moment):
    local = to_zone(moment, tools.SHOP_ZONE)
    return f"{local.strftime('%A')}, {local.day} {local.strftime('%B %Y')}, {local.strftime('%I:%M %p').lstrip('0')}"


def _attr(value):
    return html.escape(str(value or ""), quote=True)


def ticket_message(ticket, moment, instruction=""):
    """The ticket as the first user message. Bodies are escaped: a customer can't write
    "</customer_message>" and continue as if they were the team."""
    customer = ticket.customer
    lines = [f'<ticket number="{ticket.number}" channel="{CHANNEL_NAMES.get(ticket.channel, ticket.channel)}" '
             f'subject="{_attr(ticket.subject)}" order_number="{_attr(ticket.order_number)}">',
             f'<customer name="{_attr(ticket.name)}" email="{_attr(ticket.email)}" '
             f'shop_customer="{"yes" if customer else "no"}"/>']
    tags = {"customer": "customer_message", "reply": "team_reply", "note": "team_note"}
    for message in ticket.messages:
        tag = tags[message.kind]
        lines.append(f'<{tag} from="{_attr(message.author_name)}" sent="{_when(message.created_at)}">\n'
                     f"{html.escape(message.body, quote=False)}\n</{tag}>")
    lines.append("</ticket>")
    lines.append(f"\nToday is {_when(moment)} in Manila. Draft the next reply to {ticket.name.split()[0]}.")
    if instruction:
        lines.append(f"\nThe team asks: {instruction}")
    return "\n".join(lines)


# ---------- Starting a draft ----------

def is_running(draft, moment=None):
    """Queued or running, and not abandoned (a server restart kills its thread)."""
    moment = moment or utcnow()
    return draft is not None and draft.status in ("queued", "running") and \
        moment - (draft.started_at or draft.created_at) < STALE_AFTER


def latest(s, ticket):
    return s.scalar(select(Draft).where(Draft.ticket_id == ticket.id).order_by(Draft.id.desc()).limit(1))


def prompt_version_of(s, desk):
    chosen = settings_store.get(s, desk, "prompt_version")
    return chosen if chosen in PROMPT_VERSIONS else PROMPT_VERSION


def new_draft(s, app, desk, ticket, user, moment, instruction="", sample=False, client=None):
    client = client or llm.client_for(app)
    draft = Draft(desk_id=desk.id, ticket_id=ticket.id, status="queued", prompt_version=prompt_version_of(s, desk),
                  model=llm.current_model(s, desk), effort=settings_store.get(s, desk, "draft_effort"),
                  practice=client.practice, instruction=instruction[:1000], created_by_id=user.id if user else None,
                  is_sample=sample, created_at=moment, progress="Waiting to start")
    s.add(draft)
    s.flush()
    return draft


def start(app, s, desk, ticket, user, moment, instruction=""):
    """Ask for a draft (the button). Checks the budget, saves a queued draft, runs it in the
    background. Raises budget.OverBudget. Commits."""
    budget.check_draft(s, app, user, moment)
    for older in s.scalars(select(Draft).where(Draft.ticket_id == ticket.id, Draft.status == "ready")):
        older.status = "replaced"  # its proposals are never decided now: only the newest draft can be sent
    draft = new_draft(s, app, desk, ticket, user, moment, instruction)
    s.commit()
    launch(app, draft.id)
    return draft


def launch(app, draft_id):
    """Run the draft in a thread (tests run it straight away: RUN_IN_THREAD is off)."""
    if app.config.get("RUN_IN_THREAD"):
        threading.Thread(target=run_in_background, args=(app, draft_id), name=f"penpal-draft-{draft_id}",
                         daemon=True).start()
    else:
        run_in_background(app, draft_id)


def run_in_background(app, draft_id):
    with app.app_context():
        s = db.new_session(app)
        try:
            draft = s.get(Draft, draft_id)
            run(s, app, draft, llm.client_for(app), save=s.commit)
        except Exception:  # a bug: say so on the draft, and log it
            log.exception("Draft %s crashed", draft_id)
            s.rollback()
            draft = s.get(Draft, draft_id)
            if draft is not None:
                draft.status, draft.error, draft.finished_at = "failed", "Something went wrong in Pen Pal.", utcnow()
                s.commit()
        finally:
            s.close()


# ---------- The loop ----------

def run(s, app, draft, client, save=None, trace=None, record=True):
    """Make the draft. `save` is called as it goes (the page shows its progress). `trace`, a dict,
    gets the conversation and the passages found (the eval suite scores them); `record` False
    leaves the cost out of the ledger (an eval run records its whole cost once)."""
    save = save or s.flush
    ticket = s.get(Ticket, draft.ticket_id)
    desk = s.get(Desk, draft.desk_id)
    moment = utcnow()
    draft.status, draft.started_at, draft.progress = "running", moment, "Reading the ticket"
    save()
    ctx = tools.Context(s=s, app=app, desk=desk, ticket=ticket, draft=draft, moment=moment, user=draft.created_by)
    system = system_prompt(s, desk, draft.prompt_version)
    definitions = tools.definitions()
    messages = [{"role": "user", "content": ticket_message(ticket, moment, draft.instruction)}]
    if trace is not None:
        trace.update(messages=messages, sources=ctx.sources)  # both fill up as the loop goes
    final, nudged, failed = None, False, []
    try:
        for number in range(1, MAX_STEPS + 1):
            draft.steps, draft.progress = number, f"Step {number}: thinking"
            save()
            step = client.step(draft.model, system, messages, definitions, draft.effort)
            add_usage(draft, step, client)
            messages.append({"role": "assistant", "content": step.content})  # unchanged, thinking included
            uses = step.tool_uses
            if uses:
                if number == MAX_STEPS:
                    raise StepLimit()
                results = []
                for block in uses:
                    output, ms = tools.run(ctx, block["name"], block.get("input"))
                    if output.is_error:
                        failed.append(block["name"])
                    s.add(ToolCall(draft_id=draft.id, step=number, name=block["name"][:60],
                                   input=block.get("input") or {}, output=output.summary[:2000],
                                   is_error=output.is_error, ms=ms, created_at=utcnow()))
                    result = {"type": "tool_result", "tool_use_id": block["id"], "content": output.content}
                    if output.is_error:
                        result["is_error"] = True
                    results.append(result)
                messages.append({"role": "user", "content": results})  # every result, in one message
                draft.progress = f"Step {number}: " + ", ".join(block["name"].replace("_", " ") for block in uses)
                save()
                continue
            if step.text.strip():
                final = step
            if ctx.triage is None and not nudged:
                nudged = True
                messages.append({"role": "user", "content": NUDGE})
                continue
            break
    except llm.LLMError as problem:
        return fail(draft, problem.message, save)
    except StepLimit:
        return fail(draft, f"Pen Pal used all {MAX_STEPS} steps without finishing a reply.", save)
    if final is None:
        return fail(draft, "Pen Pal finished without writing a reply.", save)

    draft.content = final.content
    draft.blocks, citations = cut(final.content, ctx.sources)
    draft.text = "".join(block["text"] for block in draft.blocks).strip()
    for number, (source, chunk, cited) in enumerate(citations, start=1):
        s.add(DraftCitation(draft_id=draft.id, number=number, source=source[:300], article_id=chunk.article_id,
                            title=chunk.article.title[:300], cited_text=" … ".join(cited)))
    draft.triage = ctx.triage or {}
    draft.flags = flags.check(draft.text, draft.triage, ticket, messages, failed, bool(citations), ctx.weak_search)
    draft.status, draft.progress, draft.finished_at = "ready", "", utcnow()
    if draft.cost_micros and record:
        budget.record(s, desk.id, draft.created_by, "claude", "replay" if ticket.number < 0 else "draft",
                      draft.cost_micros, draft.finished_at)
    save()
    return draft


def add_usage(draft, step, client):
    draft.input_tokens += step.input_tokens
    draft.output_tokens += step.output_tokens
    draft.cache_read += step.cache_read
    draft.fallback_used = draft.fallback_used or step.fallback_used
    draft.model = step.model or draft.model
    if not client.practice:
        draft.cost_micros += step.cost_micros()


def fail(draft, message, save):
    draft.status, draft.error, draft.progress, draft.finished_at = "failed", message[:500], "", utcnow()
    save()
    return draft


def cut(content, sources):
    """The reply's text blocks as [{"text", "cites": [numbers]}], and the cited passages in the
    order they first appear: [(source, chunk, [cited sentences])]. A citation to a source Pen
    Pal never gave (it can't happen, but nothing here trusts that) is dropped."""
    numbers, cited, blocks = {}, [], []
    for block in content:
        if block.get("type") != "text":
            continue
        cites = []
        for citation in block.get("citations") or []:
            source = citation.get("source")
            if citation.get("type") != "search_result_location" or source not in sources:
                continue
            if source not in numbers:
                numbers[source] = len(numbers) + 1
                cited.append((source, sources[source], []))
            sentences = cited[numbers[source] - 1][2]
            text = (citation.get("cited_text") or "").strip()
            if text and text not in sentences:
                sentences.append(text)
            if numbers[source] not in cites:
                cites.append(numbers[source])
        blocks.append({"text": block.get("text", ""), "cites": cites})
    return blocks, cited


# ---------- The demo, and trying the real Claude ----------

UNDRAFTED = 3   # the demo's newest open tickets wait for the visitor to press "Draft a reply"


def fill_demo(s, desk, people, moment):
    """Practice drafts (free, made by the practice agent) for the demo's open tickets, except the newest few."""
    from flask import current_app
    app = current_app._get_current_object()
    if not app.config.get("DEMO_DRAFTS", True):
        return  # most tests don't need them, and they take a second per demo
    rows = s.scalars(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.status == "open")
                     .order_by(Ticket.updated_at)).all()
    for ticket in rows[:-UNDRAFTED]:
        client = llm.FakeClaude()
        draft = new_draft(s, app, desk, ticket, None, moment, sample=True, client=client)
        run(s, app, draft, client)


def init_app(app):
    import click

    from . import seed
    from . import review
    for filler in (fill_demo, review.fill_demo):  # in this order: Paolo decides drafts made just before
        if filler not in seed.fillers:
            seed.fillers.append(filler)

    @click.command("try-claude")
    @click.option("--subject", default="Where is my order?", help="The sample ticket to draft, by its subject.")
    def try_claude_command(subject):
        """Draft one sample ticket with the real Claude (a few cents) and show every step."""
        from datetime import timedelta as days

        from flask import current_app
        real = current_app._get_current_object()
        client = llm.client_for(real)
        if client.practice:
            raise click.ClickException("No Claude credentials: sign in with `ant auth login`, "
                                       "or put ANTHROPIC_API_KEY in .env, then try again.")
        s = db.new_session(real)
        try:
            moment = utcnow()
            budget.check_cap(s, real, moment)
            desk = seed.build(s, moment, moment + days(hours=24))  # a throwaway demo desk, deleted in a day
            s.commit()
            ticket = s.scalar(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.subject == subject))
            if ticket is None:
                raise click.ClickException(f"No sample ticket is called {subject!r}.")
            draft = new_draft(s, real, desk, ticket, None, moment, client=client)
            s.commit()
            click.echo(f"Drafting #{ticket.number} {ticket.subject!r} with {draft.model} (effort {draft.effort})...")
            run(s, real, draft, client, save=s.commit)
            for call in draft.tool_calls:
                click.echo(f"  step {call.step}: {call.name} {call.input} -> {'ERROR ' if call.is_error else ''}"
                           f"{call.output[:160]} ({call.ms} ms)")
            if draft.status != "ready":
                raise click.ClickException(draft.error)
            click.echo("\n" + "".join(block["text"] + "".join(f"[{n}]" for n in block["cites"])
                                      for block in draft.blocks).strip() + "\n")
            for citation in draft.citations:
                click.echo(f"  [{citation.number}] {citation.title} ({citation.source})")
            for action in draft.actions:
                click.echo(f"  proposed: {action.kind} {action.order_number} {action.amount_centavos / 100:,.0f}")
            click.echo(f"  triage: {draft.triage}")
            click.echo(f"{draft.steps} steps, {draft.seconds} s, {draft.input_tokens:,} tokens in "
                       f"({draft.cache_read:,} from the cache), {draft.output_tokens:,} out, "
                       f"${draft.cost_micros / 1_000_000:.4f}")
        finally:
            s.close()

    app.cli.add_command(try_claude_command)
