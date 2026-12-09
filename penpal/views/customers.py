"""Customers: the shop's people, their orders, shipments, refunds and tickets.

Read-only here: the shop's own systems own this data. Pen Pal's tools read the
same rows (for the ticket's own customer only), and a refund appears here once a
person approves one (stage 6).
"""
from flask import Blueprint, g, render_template, request
from sqlalchemy import func, or_, select

from .. import auth, db, desks, shop
from ..dates import utcnow
from ..models import Customer, Order, Ticket

bp = Blueprint("customers", __name__, url_prefix="/customers")


@bp.get("")
@auth.login_required
def index():
    s = db.session()
    query = request.args.get("q", "").strip()[:100]
    rows = select(Customer).where(Customer.desk_id == g.desk.id)
    if query:
        like = f"%{query.lower()}%"
        rows = rows.where(or_(func.lower(Customer.name).like(like), func.lower(Customer.email).like(like),
                              Customer.id.in_(select(Order.customer_id).where(
                                  Order.desk_id == g.desk.id, func.lower(Order.number).like(like)))))
    customers = s.scalars(rows.order_by(Customer.name)).all()
    open_tickets = dict(s.execute(select(Ticket.customer_id, func.count()).where(
        Ticket.desk_id == g.desk.id, Ticket.status == "open").group_by(Ticket.customer_id)).all())
    return render_template("customers.html", rows=customers, query=query, open_tickets=open_tickets)


@bp.get("/<int:customer_id>")
@auth.login_required
def show(customer_id):
    s = db.session()
    customer = desks.get_in_desk(s, Customer, customer_id, g.desk)
    their_tickets = s.scalars(select(Ticket).where(Ticket.desk_id == g.desk.id, Ticket.customer_id == customer.id,
                                                Ticket.number > 0)
                              .order_by(Ticket.updated_at.desc())).all()
    moment = utcnow()
    checks = {order.id: shop.eligibility(order, "changed_mind", moment) for order in customer.orders}
    return render_template("customer.html", customer=customer, tickets=their_tickets, checks=checks,
                           payment_names=shop.PAYMENT_NAMES, shipment_names=shop.SHIPMENT_NAMES, order_total=shop.total)
