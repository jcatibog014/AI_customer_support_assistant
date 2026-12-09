"""The Inbox and the ticket page (the team's side).

Everyone on the team works tickets. A person can write a reply themselves, add a
note for the team, and close or reopen a ticket. (Stage 5 adds "Draft a reply"
and stage 6 the review of Pen Pal's drafts, on this same page.)
"""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .. import audit, auth, db, mail, shop, ticket_tock, tickets
from ..dates import utcnow

bp = Blueprint("tickets", __name__)
# Later stages add cards to the ticket page's side column: (template, function(s, ticket) -> dict).
side_cards = []
# Later stages send a reply out (email, Ticket Tock): function(s, ticket, message) -> problem or None.
senders = {}


def load(number):
    found = tickets.by_number(db.session(), g.desk, number)
    if found is None:
        abort(404)
    return found


@bp.get("/inbox")
@auth.login_required
def index():
    s = db.session()
    status = request.args.get("status", "open")
    status = status if status in tickets.STATUSES or status == "all" else "open"
    query = request.args.get("q", "").strip()[:100]
    channel = request.args.get("channel", "")
    rows = tickets.listing(s, g.desk, status, query, channel)
    return render_template("inbox.html", rows=rows, status=status, query=query, channel=channel,
                           counts=tickets.counts(s, g.desk), statuses=tickets.STATUSES, channels=tickets.CHANNELS,
                           mailbox=mail.mailbox_of(s, g.desk), connection=ticket_tock.connection_of(s, g.desk))


@bp.get("/tickets/<int:number>")
@auth.login_required
def show(number):
    s = db.session()
    ticket = load(number)
    values = {}
    for _, values_of in side_cards:
        values.update(values_of(s, ticket))
    order = shop.find_order(s, g.desk, ticket.order_number) if ticket.order_number else None
    if order is not None and order.customer_id != ticket.customer_id:
        order = None  # an order number that isn't this customer's: don't show it as theirs
    return render_template("ticket.html", ticket=ticket, order=order, side_templates=[name for name, _ in side_cards],
                           customer_link=tickets.link(ticket), channels=tickets.CHANNELS, **values)


def send(s, ticket, message):
    """Send a reply out through the ticket's channel (Contact Us replies wait on the private link)."""
    sender = senders.get(ticket.channel)
    return sender(s, ticket, message) if sender else None


@bp.post("/tickets/<int:number>/reply")
@auth.login_required
def reply(number):
    s = db.session()
    ticket = load(number)
    body = request.form.get("body", "").strip()
    kind = "note" if request.form.get("kind") == "note" else "reply"
    if not body:
        flash("Write something first.", "error")
        return redirect(url_for("tickets.show", number=number, _anchor="write"))
    moment = utcnow()
    message = tickets.add_message(s, ticket, kind, g.user, g.user.name, body, moment)
    if kind == "reply":
        audit.log(s, g.desk.id, g.user, audit.REPLY_SENT, moment, field="ticket", new=ticket.number,
                  note="written by a person")
        problem = send(s, ticket, message)
        s.commit()
        flash(f"Sent, but: {problem}" if problem else "Your reply is sent.", "error" if problem else "message")
    else:
        s.commit()
        flash("Note added. Only the team sees it.")
    return redirect(url_for("tickets.show", number=number))


@bp.post("/tickets/<int:number>/status")
@auth.login_required
def change_status(number):
    s = db.session()
    ticket = load(number)
    new = request.form.get("status", "")
    if new not in tickets.STATUSES:
        abort(400, "Choose a status from the list.")
    if new != ticket.status:
        old, ticket.status, ticket.updated_at = ticket.status, new, utcnow()
        audit.log(s, g.desk.id, g.user, audit.TICKET_STATUS, ticket.updated_at, field="ticket", old=old, new=new,
                  note=f"#{ticket.number}")
        s.commit()
        flash(f"Ticket #{ticket.number} is {tickets.STATUSES[new].lower()}.")
    return redirect(url_for("tickets.show", number=number))
