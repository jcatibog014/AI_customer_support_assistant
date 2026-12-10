"""Tickets: making them, adding messages, the customer's private link.

Every way in (Contact Us, email, Ticket Tock) calls create(). The ticket is
matched to a shop customer by email, numbered per desk, and gets a random
`link_nonce`: the customer's link is tokens.make("ticket", ticket.id, nonce).
"""
import secrets

from flask import url_for
from sqlalchemy import func, or_, select, update

from . import shop, tokens
from .models import Desk, Ticket, TicketMessage

SUBJECT_MAX = 200
BODY_MAX = 10_000
STATUSES = {"open": "Open", "waiting": "Waiting", "closed": "Closed"}
CHANNELS = {"web": "Contact Us", "email": "Email", "tickettock": "Ticket Tock"}


def _next_number(s, desk_id):
    """The UPDATE locks the desk's row, so two new tickets never get the same number."""
    s.flush()
    s.execute(update(Desk).where(Desk.id == desk_id).values(ticket_seq=Desk.ticket_seq + 1))
    return s.scalar(select(Desk.ticket_seq).where(Desk.id == desk_id))


def create(s, desk, name, email, subject, body, moment, channel="web", order_number="", external_id="",
           sample=False):
    """A new open ticket with the customer's first message. The caller commits."""
    customer = shop.find_customer(s, desk, email)
    ticket = Ticket(desk_id=desk.id, number=_next_number(s, desk.id), channel=channel, external_id=external_id[:200],
                    customer_id=customer.id if customer else None, name=name[:80], email=email[:254].lower(),
                    subject=subject[:SUBJECT_MAX], order_number=order_number.strip().upper()[:20], status="open",
                    link_nonce=secrets.token_urlsafe(9), is_sample=sample, created_at=moment, updated_at=moment)
    s.add(ticket)
    s.flush()
    add_message(s, ticket, "customer", None, name, body, moment)
    return ticket


def add_message(s, ticket, kind, user, author_name, body, moment):
    message = TicketMessage(ticket_id=ticket.id, kind=kind, user_id=user.id if user else None,
                            author_name=author_name[:80], body=body[:BODY_MAX], created_at=moment)
    s.add(message)
    ticket.updated_at = moment
    if kind == "customer":
        ticket.status = "open"
    elif kind == "reply":
        ticket.status = "waiting"
    s.flush()
    s.expire(ticket, ["messages"])
    return message


def link(ticket, external=True):
    """The customer's private link to this ticket."""
    return url_for("contact.ticket", token=tokens.make("ticket", ticket.id, ticket.link_nonce), _external=external)


def from_link(s, token):
    """The ticket a link opens, or None (a changed, made-up or replaced link)."""
    parts = tokens.read("ticket", token, 2)
    if not parts or not parts[0].isdigit():
        return None
    ticket = s.get(Ticket, int(parts[0]))
    if ticket is None or not secrets.compare_digest(ticket.link_nonce, parts[1]):
        return None
    return ticket


def by_number(s, desk, number):
    return s.scalar(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.number == number))


def listing(s, desk, status="open", query="", channel=""):
    """Tickets for the Inbox: open ones oldest first (they have waited longest), others newest first."""
    rows = select(Ticket).where(Ticket.desk_id == desk.id, Ticket.number > 0)  # below 0: an eval's, for a moment
    if status in STATUSES:
        rows = rows.where(Ticket.status == status)
    if channel in CHANNELS:
        rows = rows.where(Ticket.channel == channel)
    query = query.strip()
    if query:
        like = f"%{query.lower()}%"
        number = query.lstrip("#")
        rows = rows.where(or_(func.lower(Ticket.subject).like(like), func.lower(Ticket.name).like(like),
                              func.lower(Ticket.email).like(like), func.lower(Ticket.order_number).like(like),
                              Ticket.number == (int(number) if number.isdigit() else -1)))
    order = Ticket.updated_at.asc() if status == "open" else Ticket.updated_at.desc()
    return s.scalars(rows.order_by(order, Ticket.id)).all()


def counts(s, desk):
    found = dict(s.execute(select(Ticket.status, func.count()).where(Ticket.desk_id == desk.id, Ticket.number > 0)
                           .group_by(Ticket.status)).all())
    return {status: found.get(status, 0) for status in STATUSES} | {"all": sum(found.values())}


def last_customer_message(ticket):
    for message in reversed(ticket.messages):
        if message.kind == "customer":
            return message
    return None


def public_messages(ticket):
    """What the customer sees: their messages and the replies, never the team's notes."""
    return [message for message in ticket.messages if message.kind in ("customer", "reply")]
