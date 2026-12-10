"""A person decides: send Pen Pal's draft (as written or edited), reject it, and approve or
decline each thing it proposes.

The rules here are the point of the project's "human oversight":

- Nothing reaches a customer without a person's click. There is no auto-send.
- Only the newest draft of a ticket can be sent, and only once.
- Every proposal is decided on its own, before the reply goes out: the reply may
  promise what a proposal does, so it can't go while a proposal waits.
- A declined proposal must not stay promised: sending the draft unchanged after
  declining one is refused ("change the reply first").
- Approving a proposal runs the rules again (shop.eligibility), now: a refund
  approved tomorrow is checked against tomorrow. The customer must still own the order.
- Refunds and cancellations above the agent limit need a Team Lead
  (permissions.can_approve_action).
- Every decision is a line in the history (audit.py), and a Review row keeps what
  the person sent, how much they changed, and why they rejected.
"""
import re
from difflib import SequenceMatcher

from sqlalchemy import func, select

from . import audit, settings_store, shop, tickets
from . import permissions as can
from .models import AGENT, Draft, Refund, Review, Ticket

REASONS = {
    "wrong_facts": "Wrong facts",
    "missing_info": "Missing information",
    "wrong_tone": "Wrong tone",
    "against_policy": "Against our rules",
    "wrong_action": "Wrong action proposed",
    "other": "Other",
}
DECISION_NAMES = {"approved": "Sent as written", "edited": "Edited, then sent", "rejected": "Rejected"}
WORDS = re.compile(r"\s+|[^\s]+")


PRIORITY_RANK = {"urgent": 0, "high": 1, "normal": 2, "low": 3}


class Refused(Exception):
    """The decision can't be made; the message says why, in words for the person."""


# ---------- The queue ----------

def queue(s, desk):
    """The drafts waiting for a person: the newest draft of each open ticket, when it is ready.
    Flagged drafts first, then by priority, then the longest waiting."""
    newest = (select(func.max(Draft.id)).where(Draft.desk_id == desk.id).group_by(Draft.ticket_id)).scalar_subquery()
    rows = s.scalars(select(Draft).join(Ticket, Draft.ticket_id == Ticket.id)
                     .where(Draft.id.in_(newest), Draft.status == "ready", Ticket.status == "open")).all()
    return sorted(rows, key=lambda draft: (not draft.flags, PRIORITY_RANK.get((draft.triage or {}).get("priority"), 2),
                                           draft.ticket.updated_at))


def wrote_again(draft):
    """The customer wrote after Pen Pal drafted: the draft may answer an old message."""
    return any(m.kind == "customer" and m.created_at > draft.created_at for m in draft.ticket.messages)


# ---------- Proposals ----------

def limit_centavos(s, desk):
    return settings_store.get_int(s, desk, "agent_refund_limit") * 100


def needs_lead(s, desk, action):
    return action.kind in ("refund", "cancel_order") and action.amount_centavos > limit_centavos(s, desk)


def summary(action):
    """The proposal in a few words, for the history."""
    pesos = shop.pesos(action.amount_centavos)
    return {"refund": f"refund {pesos} for {action.order_number}",
            "cancel_order": f"cancel {action.order_number} ({pesos} back)",
            "replacement": f"send {', '.join(action.input.get('items', []))} again for {action.order_number}",
            "address_change": f"send {action.order_number} to {action.input.get('new_address', '')}",
            "escalation": "hand the ticket to a Team Lead"}.get(action.kind, action.kind)


def decide(s, desk, action, user, approve, note, moment):
    """Approve (and do) or decline one proposal. Raises Refused. The caller commits."""
    if action.status != "pending":
        raise Refused("This proposal was already decided.")
    draft = action.draft
    if draft.status != "ready":
        raise Refused("This draft is no longer the one to review.")
    note = note.strip()[:500]
    if approve:
        if not can.can_approve_action(user, needs_lead(s, desk, action)):
            raise Refused(f"Refunds above {shop.pesos(limit_centavos(s, desk))} need a Team Lead.")
        carry_out(s, desk, action, user, moment)
    action.status = "approved" if approve else "declined"
    action.note, action.decided_by_id, action.decided_at = note, user.id, moment
    audit.log(s, desk.id, user, audit.ACTION_APPROVED if approve else audit.ACTION_DECLINED, moment,
              field=action.kind, new=summary(action), note=f"#{draft.ticket.number}" + (f": {note}" if note else ""))


def _order(s, desk, action):
    order = shop.find_order(s, desk, action.order_number)
    ticket = action.ticket
    if order is None or ticket.customer_id is None or order.customer_id != ticket.customer_id:
        raise Refused(f"{action.order_number} isn't an order of this ticket's customer.")
    return order


def carry_out(s, desk, action, user, moment):
    """Do what was approved, after checking the rules again."""
    if action.kind == "escalation":
        tickets.add_message(s, action.ticket, "note", user, user.name,
                            f"Escalated to a Team Lead. {action.input.get('reason', '')}".strip(), moment)
        return
    order = _order(s, desk, action)
    if action.kind == "refund":
        check = shop.eligibility(order, action.input.get("reason", ""), moment)
        if not check.eligible or action.amount_centavos > check.max_refund_centavos:
            raise Refused(f"The rules no longer allow this refund: {check.explanation}")
        s.add(Refund(order_id=order.id, amount_centavos=action.amount_centavos, created_by_id=user.id,
                     reason=f"{shop.REASONS.get(check.reason, check.reason)}: approved in Pen Pal", created_at=moment))
    elif action.kind == "cancel_order":
        check = shop.eligibility(order, "changed_mind", moment)
        if check.action != "cancel":
            raise Refused(f"It can't be cancelled now: {check.explanation}")
        s.add(Refund(order_id=order.id, amount_centavos=check.max_refund_centavos, created_by_id=user.id,
                     reason="Cancelled before packing: approved in Pen Pal", created_at=moment))
        order.status = "cancelled"
    elif action.kind == "replacement":
        checks = [shop.eligibility(order, reason, moment) for reason in ("damaged_or_wrong", "late_or_lost")]
        if not any(check.action == "replace_or_refund" for check in checks):
            raise Refused(f"The rules no longer allow a free replacement: {checks[0].explanation}")
        tickets.add_message(s, action.ticket, "note", user, user.name,
                            f"Replacement approved: {', '.join(action.input.get('items', []))} "
                            f"for {order.number}. Send it from the warehouse.", moment)
    elif action.kind == "address_change":
        if order.status not in ("paid", "packed"):
            raise Refused(f"The order is {shop.STATUS_NAMES[order.status].lower()}: too late to change the address.")
        order.address = action.input.get("new_address", "").strip()[:200]
    s.flush()
    s.expire(order, ["refunds"])


# ---------- The draft ----------

def changed_percent(old, new):
    """How much of the draft's words a person changed, 0 to 100."""
    if old.split() == new.split():
        return 0
    return max(1, round((1 - SequenceMatcher(None, old.split(), new.split(), autojunk=False).ratio()) * 100))


def diff(old, new):
    """The red-pen marks: [(kind, text)] with kind same, removed or added, by words."""
    a, b = WORDS.findall(old), WORDS.findall(new)
    marks = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            marks.append(("same", "".join(a[i1:i2])))
            continue
        if i2 > i1:
            _mark(marks, "removed", "".join(a[i1:i2]))
        if j2 > j1:
            _mark(marks, "added", "".join(b[j1:j2]))
    return marks


def _mark(marks, kind, words):
    """A change without its edge spaces: the pen marks words, not the gaps around them."""
    core = words.strip()
    if not core:
        marks.append(("same", words) if kind == "added" else ("removed", words))
        return
    start = words.index(core)
    if start:
        marks.append(("same", words[:start]))
    marks.append((kind, core))
    if words[start + len(core):]:
        marks.append(("same", words[start + len(core):]))


def _reviewable(draft, latest):
    if draft.status != "ready":
        raise Refused("This draft was already decided." if draft.status in ("sent", "rejected")
                      else "This draft is no longer the one to review.")
    if latest is not None and latest.id != draft.id:
        raise Refused("There is a newer draft for this ticket.")
    if draft.ticket.status == "closed":
        raise Refused("The ticket is closed. Reopen it first.")


def send(s, desk, draft, user, text, moment, latest=None):
    """Send the draft (as written, or as the person changed it) to the customer.
    Returns (review, message). Raises Refused. The caller commits, then sends it out."""
    _reviewable(draft, latest)
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise Refused("The reply is empty.")
    waiting = [action for action in draft.actions if action.status == "pending"]
    if waiting:
        raise Refused("Decide Pen Pal's proposals first: the reply may promise them.")
    changed = changed_percent(draft.text, text)
    declined = [action for action in draft.actions if action.status == "declined"]
    if declined and not changed:
        raise Refused("You declined a proposal, but the reply is unchanged and may still promise it. "
                      "Change the reply first.")
    ticket = draft.ticket
    message = tickets.add_message(s, ticket, "reply", user, user.name, text, moment)
    review = Review(desk_id=desk.id, draft_id=draft.id, ticket_id=ticket.id, user_id=user.id, message_id=message.id,
                    decision="edited" if changed else "approved", final_text=text, changed=changed, created_at=moment)
    s.add(review)
    draft.status, draft.review = "sent", review
    audit.log(s, desk.id, user, audit.REPLY_SENT, moment, field="ticket", new=ticket.number,
              note=f"Pen Pal's draft, edited ({changed}% changed)" if changed else "Pen Pal's draft, as written")
    return review, message


def reject(s, desk, draft, user, reason, note, moment, latest=None):
    """Reject the draft with a reason. Its pending proposals are declined with it. The caller commits."""
    _reviewable(draft, latest)
    if reason not in REASONS:
        raise Refused("Choose why the draft is wrong.")
    note = note.strip()[:500]
    for action in draft.actions:
        if action.status == "pending":
            action.status, action.decided_by_id, action.decided_at = "declined", user.id, moment
            action.note = "Declined with the draft."
    review = Review(desk_id=desk.id, draft_id=draft.id, ticket_id=draft.ticket_id, user_id=user.id, decision="rejected",
                    reason=reason, note=note, created_at=moment)
    s.add(review)
    draft.status, draft.review = "rejected", review
    audit.log(s, desk.id, user, audit.DRAFT_REJECTED, moment, field="ticket", new=draft.ticket.number,
              note=REASONS[reason] + (f": {note}" if note else ""))
    return review


# ---------- The demo ----------

def fill_demo(s, desk, people, moment):
    """Paolo (an Agent) has already decided three of the practice drafts: one sent with his
    changes, one sent as written after approving its replacement, one rejected."""
    paolo = people[AGENT]

    def draft_of(subject):
        ticket = s.scalar(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.subject == subject))
        draft = ticket and s.scalar(select(Draft).where(Draft.ticket_id == ticket.id).order_by(Draft.id.desc()))
        return draft if draft is not None and draft.status == "ready" else None

    draft = draft_of("Can I pay in installments?")
    if draft is not None:
        edited = draft.text.replace("Hi Kristine,", "Hi Kristine, thanks for asking!", 1).replace(
            "Installments work", "Yes, you can. Installments work", 1)
        send(s, desk, draft, paolo, edited, moment)
    draft = draft_of("Placemats arrived broken")
    if draft is not None:
        for action in draft.actions:
            decide(s, desk, action, paolo, True, "Photos look clearly broken.", moment)
        send(s, desk, draft, paolo, draft.text, moment)
    draft = draft_of("Do you have a store in Cebu?")
    if draft is not None:
        reject(s, desk, draft, paolo, "missing_info", "We have no store: say we sell online only, and deliver to Cebu.",
               moment)

