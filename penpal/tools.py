"""Pen Pal's tools: what Claude may look up or propose while it drafts a reply.

Each tool is a Pydantic class (its input) plus a function (what it does). The
class gives Claude the JSON schema (`strict: true`, no extra fields), and the
same class checks the input again here before anything runs: a tool never sees
input that doesn't fit.

Three kinds:

- **Look up** (runs at once): search_help_articles, find_customer, list_orders,
  get_order, track_shipment, past_tickets, check_refund_eligibility.
- **Propose** (never runs): propose_refund, propose_cancel_order,
  propose_replacement, propose_address_change, propose_escalation. Each saves a
  `ProposedAction` that a person approves or declines (stage 6).
- **Triage**: set_triage. Opus 5.5 can't be forced to call a tool, so the loop
  asks again if it is missing (assistant.py).

**Scoping is code, not the prompt.** Every order tool works only on the orders of
the customer who wrote the ticket (matched by the ticket's email when it was
made). Asking for anyone else's order gets the same answer as an order that
doesn't exist, so a tool can't even confirm that someone else ordered.

A tool that fails raises ToolError: the loop sends its message back to Claude
with `is_error: true`, and Claude can try something else.
"""
import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from . import retrieval, settings_store, shop
from .dates import to_zone
from .models import ProposedAction, Replay, Ticket

SHOP_ZONE = "Asia/Manila"
SEARCH_K = 5          # passages per search; a replay may try another (TOP_KS)
TOP_KS = (3, 5, 8)
REASON = Literal["changed_mind", "damaged_or_wrong", "late_or_lost"]


class ToolError(Exception):
    """What went wrong, in words for Claude (sent back with is_error: true)."""


@dataclass
class Output:
    content: object          # what goes in the tool_result: a str, or a list of blocks
    summary: str             # one line for the "What Pen Pal did" timeline
    is_error: bool = False


@dataclass
class Context:
    """What the tools may see: one desk, one ticket, its customer (or None)."""
    s: object
    app: object
    desk: object
    ticket: Ticket
    draft: object
    moment: datetime
    user: object = None
    sources: dict = field(default_factory=dict)   # source key -> Chunk, for mapping citations back
    triage: dict | None = None
    weak_search: bool = False

    @property
    def customer(self):
        return self.ticket.customer


class Shape(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------- Words for dates and money ----------

def day(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        value = to_zone(value, SHOP_ZONE).date()
    return f"{value.strftime('%A')}, {value.day} {value.strftime('%B %Y')}"


def as_json(data):
    return json.dumps(data, ensure_ascii=False, indent=1)


def own_order(ctx, number):
    """The order, if it is this ticket's customer's. Anything else gets the same answer."""
    if ctx.customer is None:
        raise ToolError(f"The ticket's email ({ctx.ticket.email}) isn't a shop customer, so no orders can be "
                        "looked up. Ask the customer which email they ordered with, and the team will check.")
    order = shop.find_order(ctx.s, ctx.desk, number)
    if order is None or order.customer_id != ctx.customer.id:
        raise ToolError(f"No order {number.strip()} belongs to this customer. You can see only the orders of the "
                        "person who wrote this ticket.")
    return order


def order_facts(order):
    return {
        "order_number": order.number, "status": shop.STATUS_NAMES[order.status],
        "payment": shop.PAYMENT_NAMES.get(order.payment, order.payment), "placed": day(order.placed_at),
        "delivered": day(order.delivered_at),
        "items": [{"name": item.name, "quantity": item.quantity, "price": shop.pesos(item.price_centavos),
                   "final_sale": item.final_sale, "made_to_order": item.made_to_order} for item in order.items],
        "shipping_fee": shop.pesos(order.shipping_centavos), "total": shop.pesos(shop.total(order)),
        "refunded": shop.pesos(shop.refunded(order)), "delivery_address": order.address,
    }


def shipment_facts(order, moment):
    shipment = order.shipment
    if shipment is None:
        return {"order_number": order.number, "shipped": False,
                "note": f"Not shipped yet: the order is {shop.STATUS_NAMES[order.status].lower()}."}
    return {"order_number": order.number, "shipped": True, "courier": shipment.courier,
            "tracking_number": shipment.tracking_number, "status": shop.SHIPMENT_NAMES[shipment.status],
            "shipped_on": day(shipment.shipped_at), "due_by": day(shipment.expected_by),
            "delivered_on": day(shipment.delivered_at), "last_update": shipment.last_update,
            "overdue": bool(shipment.expected_by and shipment.delivered_at is None
                            and to_zone(moment, SHOP_ZONE).date() > shipment.expected_by)}


# ---------- Look up ----------

class SearchHelpArticles(Shape):
    query: str = Field(description="What to look for, in English (the articles are in English), "
                                   "e.g. 'how long does a GCash refund take'.")


def search_help_articles(ctx, args):
    try:
        result = retrieval.search(ctx.s, ctx.app, ctx.desk, ctx.user, args.query, "hybrid",
                                  getattr(ctx.draft, "top_k", None) or SEARCH_K, ctx.moment)
    except retrieval.SearchProblem as problem:
        raise ToolError(f"The search failed: {problem}") from problem
    if not result.hits:
        ctx.weak_search = True
        return Output("No help article matches this.", "nothing found")
    blocks = []
    if result.weak:
        ctx.weak_search = True
        blocks.append({"type": "text", "text": "Weak match: none of these passages clearly answers the question. "
                                               "Use them only if they really do."})
    from . import sentences
    for hit in result.hits:
        chunk = hit.chunk
        ctx.sources[chunk.source] = chunk
        parts = [chunk.text[a:b] for a, b in sentences.spans(chunk.text)] or [chunk.text]
        title = chunk.article.title + (f": {chunk.heading}" if chunk.heading else "")
        blocks.append({"type": "search_result", "source": chunk.source, "title": title,
                       "content": [{"type": "text", "text": part} for part in parts],
                       "citations": {"enabled": True}})
    titles = list(dict.fromkeys(hit.chunk.article.title for hit in result.hits))
    return Output(blocks, f"{len(result.hits)} passages from {', '.join(titles)}" + (" (weak)" if result.weak else ""))


class FindCustomer(Shape):
    email: str = Field(description="The email of the customer who wrote this ticket.")


def find_customer(ctx, args):
    email = args.email.strip().lower()
    if email != ctx.ticket.email.lower():
        raise ToolError(f"You can look up only the customer who wrote this ticket ({ctx.ticket.email}).")
    if ctx.customer is None:
        return Output(as_json({"found": False, "note": "This email has no orders with the shop."}), "not a customer")
    customer = ctx.customer
    return Output(as_json({"found": True, "name": customer.name, "email": customer.email, "city": customer.city,
                           "customer_since": day(customer.created_at), "orders": len(customer.orders)}),
                  f"{customer.name}, {len(customer.orders)} orders")


class ListOrders(Shape):
    pass


def list_orders(ctx, args):
    if ctx.customer is None:
        raise ToolError(f"The ticket's email ({ctx.ticket.email}) isn't a shop customer, so it has no orders.")
    rows = [{"order_number": order.number, "placed": day(order.placed_at), "status": shop.STATUS_NAMES[order.status],
             "total": shop.pesos(shop.total(order)), "items": [item.name for item in order.items]}
            for order in ctx.customer.orders]
    return Output(as_json(rows), f"{len(rows)} orders")


class OrderNumber(Shape):
    order_number: str = Field(description="Like HH-10482.")


def get_order(ctx, args):
    order = own_order(ctx, args.order_number)
    facts = order_facts(order) | {"shipment": shipment_facts(order, ctx.moment)}
    return Output(as_json(facts), f"{order.number}: {facts['status']}, {facts['total']}")


def track_shipment(ctx, args):
    order = own_order(ctx, args.order_number)
    facts = shipment_facts(order, ctx.moment)
    return Output(as_json(facts), f"{order.number}: {facts.get('status') or 'not shipped yet'}")


class PastTickets(Shape):
    pass


def past_tickets(ctx, args):
    if ctx.customer is None:
        return Output("[]", "none (not a customer)")
    skip = {ctx.ticket.id}
    if ctx.ticket.number < 0:  # a replay's copy: its original ticket isn't a past ticket either
        skip |= set(ctx.s.scalars(select(Replay.ticket_id).where(Replay.copy_id == ctx.ticket.id)))
    rows = ctx.s.scalars(select(Ticket).where(Ticket.desk_id == ctx.desk.id, Ticket.customer_id == ctx.customer.id,
                                              Ticket.number > 0,  # below 0: an eval's or a replay's hidden copy
                                              Ticket.id.not_in(skip)).order_by(Ticket.created_at.desc())).all()
    out = []
    for ticket in rows[:10]:
        replies = [m for m in ticket.messages if m.kind == "reply"]
        out.append({"number": ticket.number, "subject": ticket.subject, "status": ticket.status,
                    "opened": day(ticket.created_at),
                    "our_last_reply": replies[-1].body[:400] if replies else None})
    return Output(as_json(out), f"{len(out)} other tickets")


class CheckRefundEligibility(Shape):
    order_number: str = Field(description="Like HH-10482.")
    reason: REASON = Field(description="changed_mind (a return), damaged_or_wrong (damaged, faulty or the wrong "
                                       "item), late_or_lost (not delivered on time).")


def check_refund_eligibility(ctx, args):
    order = own_order(ctx, args.order_number)
    check = shop.eligibility(order, args.reason, ctx.moment)
    return Output(as_json(check.as_dict()),
                  f"{order.number}, {args.reason}: " + (f"{check.action}, up to {shop.pesos(check.max_refund_centavos)}"
                                                        if check.eligible else "not eligible"))


# ---------- Propose (a person decides) ----------

def propose(ctx, kind, order_number="", amount=0, data=None, check=None, summary=""):
    already = [a for a in ctx.draft.actions if a.kind == kind and a.order_number == order_number]
    if already:
        raise ToolError("You already proposed this in this draft.")
    action = ProposedAction(desk_id=ctx.desk.id, draft_id=ctx.draft.id, ticket_id=ctx.ticket.id, kind=kind,
                            order_number=order_number, amount_centavos=amount, input=data or {}, check=check or {},
                            created_at=ctx.moment)
    ctx.s.add(action)
    ctx.draft.actions.append(action)
    ctx.s.flush()
    return Output(f"Proposed: {summary}. A person on the team will decide; nothing has happened yet.", summary)


class ProposeRefund(Shape):
    order_number: str = Field(description="Like HH-10482.")
    amount_pesos: float = Field(description="The refund in pesos, at most check_refund_eligibility's max_refund.")
    reason: REASON
    note: str = Field(description="One line for the person who decides: why.")


def propose_refund(ctx, args):
    order = own_order(ctx, args.order_number)
    check = shop.eligibility(order, args.reason, ctx.moment)
    amount = round(args.amount_pesos * 100)
    if not check.eligible or check.max_refund_centavos == 0:
        raise ToolError(f"The rules don't allow a refund: {check.explanation} Don't promise one.")
    if amount <= 0:
        raise ToolError("The amount must be more than ₱0.")
    if amount > check.max_refund_centavos:
        raise ToolError(f"The rules allow at most {shop.pesos(check.max_refund_centavos)}: {check.explanation} "
                        "Propose that amount or less.")
    limit = settings_store.get_int(ctx.s, ctx.desk, "agent_refund_limit") * 100
    needs = " (above the agent limit: a Team Lead decides)" if amount > limit else ""
    return propose(ctx, "refund", order.number, amount, args.model_dump(), check.as_dict(),
                   f"refund {shop.pesos(amount)} for {order.number}{needs}")


class ProposeCancelOrder(Shape):
    order_number: str = Field(description="Like HH-10482.")
    note: str = Field(description="One line for the person who decides: why.")


def propose_cancel_order(ctx, args):
    order = own_order(ctx, args.order_number)
    check = shop.eligibility(order, "changed_mind", ctx.moment)
    if check.action != "cancel":
        raise ToolError(f"It can't be cancelled: {check.explanation}")
    return propose(ctx, "cancel_order", order.number, check.max_refund_centavos, args.model_dump(), check.as_dict(),
                   f"cancel {order.number} and refund {shop.pesos(check.max_refund_centavos)}")


class ProposeReplacement(Shape):
    order_number: str = Field(description="Like HH-10482.")
    items: list[str] = Field(description="The items to send again, by name.")
    note: str = Field(description="One line for the person who decides: why.")


def propose_replacement(ctx, args):
    order = own_order(ctx, args.order_number)
    for reason in ("damaged_or_wrong", "late_or_lost"):
        check = shop.eligibility(order, reason, ctx.moment)
        if check.action == "replace_or_refund":
            break
    else:
        raise ToolError(f"A free replacement isn't allowed: {check.explanation}")
    names = {item.name for item in order.items}
    unknown = [name for name in args.items if name not in names]
    if unknown or not args.items:
        raise ToolError(f"Name items from the order: {', '.join(sorted(names))}.")
    return propose(ctx, "replacement", order.number, 0, args.model_dump(), check.as_dict(),
                   f"send {', '.join(args.items)} again for {order.number}")


class ProposeAddressChange(Shape):
    order_number: str = Field(description="Like HH-10482.")
    new_address: str = Field(description="The full new address, as the customer wrote it.")
    note: str = Field(description="One line for the person who decides.")


def propose_address_change(ctx, args):
    order = own_order(ctx, args.order_number)
    if order.status not in ("paid", "packed"):
        raise ToolError(f"The order is {shop.STATUS_NAMES[order.status].lower()}: the address can change only before "
                        "it ships. After that the courier decides.")
    if len(args.new_address.strip()) < 10:
        raise ToolError("Give the full new address.")
    return propose(ctx, "address_change", order.number, 0, args.model_dump(), {},
                   f"send {order.number} to {args.new_address.strip()[:80]}")


class ProposeEscalation(Shape):
    to: Literal["lead", "admin"] = Field(description="lead: a Team Lead; admin: the shop's Admin.")
    reason: str = Field(description="Why a senior person must handle it.")


def propose_escalation(ctx, args):
    who = {"lead": "a Team Lead", "admin": "an Admin"}[args.to]
    return propose(ctx, "escalation", "", 0, args.model_dump(), {}, f"hand this ticket to {who}")


# ---------- Triage ----------

class SetTriage(Shape):
    category: Literal["order_status", "shipping", "returns_refunds", "payments", "order_changes", "product_care",
                      "warranty", "account", "other"]
    priority: Literal["low", "normal", "high", "urgent"]
    sentiment: Literal["positive", "neutral", "negative", "angry"]
    language: Literal["en", "fil", "taglish", "other"] = Field(
        description="The customer's language: en (English), fil (Filipino), taglish (both mixed), other.")
    confidence: float = Field(ge=0, le=1, description="0 to 1: how sure you are the draft is right and complete.")
    needs_human: bool = Field(description="True when a person must look closely before anything is sent.")
    reason: str = Field(description="One short line: why this triage, and any risk you saw.")


def set_triage(ctx, args):
    ctx.triage = args.model_dump()
    return Output("Saved.", f"{args.category}, {args.priority}, {args.language}, "
                            f"{round(args.confidence * 100)}% sure" + (", needs a person" if args.needs_human else ""))


# ---------- The registry ----------

@dataclass(frozen=True)
class Tool:
    name: str
    kind: str          # look_up, propose, triage
    shape: type
    run: object
    description: str

    def definition(self):
        from .llm import json_schema
        return {"name": self.name, "description": self.description, "input_schema": json_schema(self.shape),
                "strict": True}


# A fixed order: the tools are part of the cached prompt prefix.
TOOLS = (
    Tool("search_help_articles", "look_up", SearchHelpArticles, search_help_articles,
         "Search the shop's published help articles. Returns the best passages, which you can cite. "
         "Search before stating any rule, fee, time or policy."),
    Tool("find_customer", "look_up", FindCustomer, find_customer,
         "The shop's record of the customer who wrote this ticket: name, city, how long they have been a customer."),
    Tool("list_orders", "look_up", ListOrders, list_orders, "This ticket's customer's orders, newest first."),
    Tool("get_order", "look_up", OrderNumber, get_order,
         "One of this customer's orders: items, prices, total, payment, status, refunds, delivery."),
    Tool("track_shipment", "look_up", OrderNumber, track_shipment,
         "Where one of this customer's orders is: courier, tracking number, status, due date."),
    Tool("past_tickets", "look_up", PastTickets, past_tickets,
         "This customer's earlier tickets and our last reply to each."),
    Tool("check_refund_eligibility", "look_up", CheckRefundEligibility, check_refund_eligibility,
         "What the refund rules allow for one of this customer's orders, today: eligible or not, the action "
         "(refund, cancel, replace_or_refund, wait, none), the most that may be refunded, and why."),
    Tool("propose_refund", "propose", ProposeRefund, propose_refund,
         "Ask a person to approve a refund. Call check_refund_eligibility first. Nothing happens until they do."),
    Tool("propose_cancel_order", "propose", ProposeCancelOrder, propose_cancel_order,
         "Ask a person to cancel an order that isn't packed yet, with a full refund."),
    Tool("propose_replacement", "propose", ProposeReplacement, propose_replacement,
         "Ask a person to send damaged, wrong or lost items again, for free."),
    Tool("propose_address_change", "propose", ProposeAddressChange, propose_address_change,
         "Ask a person to change the delivery address of an order that hasn't shipped."),
    Tool("propose_escalation", "propose", ProposeEscalation, propose_escalation,
         "Ask a senior person to take over: legal threats, complaints to an agency, safety, chargebacks, "
         "or a very upset customer after our mistake."),
    Tool("set_triage", "triage", SetTriage, set_triage,
         "Record the ticket's triage. Call it exactly once, before your final reply."),
)
BY_NAME = {tool.name: tool for tool in TOOLS}
KIND_NAMES = {"look_up": "Looks up", "propose": "Proposes (a person decides)", "triage": "Triage"}


def definitions():
    return [tool.definition() for tool in TOOLS]


def run(ctx, name, raw_input):
    """Run one tool call. Returns (Output, milliseconds). Never raises for Claude's mistakes."""
    clock = time.perf_counter()
    tool = BY_NAME.get(name)
    try:
        if tool is None:
            raise ToolError(f"There is no tool called {name}.")
        try:
            args = tool.shape.model_validate(raw_input or {})
        except ValidationError as problem:
            details = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}"
                                for e in problem.errors())
            raise ToolError(f"The input doesn't fit the tool: {details}.") from problem
        output = tool.run(ctx, args)
    except ToolError as problem:
        output = Output(str(problem), str(problem), is_error=True)
    return output, round((time.perf_counter() - clock) * 1000)
