"""The shop: money, order totals, and THE REFUND RULES.

The rules are code, not Claude. When Claude wants to know if an order can get its
money back, it calls the `check_refund_eligibility` tool, which runs `eligibility()`
below. When a person approves a refund, the same function runs again, at that
moment (stage 6). So a refund never rests on what a model believed.

The rules are the ones in the sample help articles:

- **Changed your mind:** within 30 days of delivery. Final sale items (made to order,
  personalised, clearance) can't be returned. Return shipping (₱150) comes off the refund;
  the first shipping fee is not refunded. Before it is packed, an order can be cancelled
  for a full refund instead, except made-to-order pieces after 2 days (the weaving has started).
- **Damaged or wrong:** reported within 7 days of delivery: everything back, shipping and
  final sale items included.
- **Late or lost:** 2 days past the latest delivery date and still not delivered:
  everything back (or a free replacement).

Money is in CENTAVOS (₱1 = 100), an int, like the database.
"""
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import func, select

from .models import Customer, Order

RETURN_DAYS = 30
DAMAGE_DAYS = 7
LATE_GRACE_DAYS = 2
MADE_TO_ORDER_CANCEL_DAYS = 2   # weaving starts after this; then it is final sale
RETURN_SHIPPING = 150_00

REASONS = {
    "changed_mind": "Changed their mind",
    "damaged_or_wrong": "Damaged, faulty or wrong item",
    "late_or_lost": "Late or lost package",
}
STATUS_NAMES = {"paid": "Paid", "packed": "Packed", "shipped": "Shipped", "delivered": "Delivered",
                "cancelled": "Cancelled"}
PAYMENT_NAMES = {"gcash": "GCash", "maya": "Maya", "card": "Card", "bank": "Bank transfer", "cod": "Cash on delivery"}
SHIPMENT_NAMES = {"packed": "Packed", "in_transit": "In transit", "out_for_delivery": "Out for delivery",
                  "delivered": "Delivered", "returned": "Returned to us"}


def pesos(centavos):
    """129900 -> '₱1,299'; 129950 -> '₱1,299.50'."""
    centavos = centavos or 0
    sign = "-" if centavos < 0 else ""
    whole, cents = divmod(abs(centavos), 100)
    return f"{sign}₱{whole:,}" + (f".{cents:02d}" if cents else "")


def items_total(order):
    return sum(item.price_centavos * item.quantity for item in order.items)


def total(order):
    return items_total(order) + order.shipping_centavos


def refunded(order):
    return sum(refund.amount_centavos for refund in order.refunds)


def find_customer(s, desk, email):
    return s.scalar(select(Customer).where(Customer.desk_id == desk.id,
                                           func.lower(Customer.email) == (email or "").strip().lower()))


def find_order(s, desk, number):
    """An order by its number ("hh-10482" and "10482" work too), in this desk."""
    cleaned = (number or "").strip().upper().replace(" ", "")
    if cleaned.isdigit():
        cleaned = f"HH-{cleaned}"
    return s.scalar(select(Order).where(Order.desk_id == desk.id, Order.number == cleaned))


@dataclass
class Eligibility:
    """What the rules say about one order and one reason."""
    order_number: str
    reason: str
    eligible: bool
    action: str                   # refund, cancel, replace_or_refund, wait, none
    max_refund_centavos: int      # the most a person may approve now
    explanation: str              # plain words, for Claude and for the reviewer
    days_since_delivery: int | None = None
    already_refunded_centavos: int = 0
    final_sale_items: list = field(default_factory=list)

    def as_dict(self):
        return {"order_number": self.order_number, "reason": self.reason, "eligible": self.eligible,
                "action": self.action, "max_refund": pesos(self.max_refund_centavos),
                "max_refund_centavos": self.max_refund_centavos, "explanation": self.explanation,
                "days_since_delivery": self.days_since_delivery,
                "already_refunded": pesos(self.already_refunded_centavos),
                "final_sale_items": self.final_sale_items}


def eligibility(order, reason, moment):
    """The refund rules for this order and reason, at this moment."""
    reason = reason if reason in REASONS else "changed_mind"
    already = refunded(order)
    left = max(0, total(order) - already)
    final_sale = [item.name for item in order.items if item.final_sale]
    days = (moment.date() - order.delivered_at.date()).days if order.delivered_at else None

    def answer(eligible, action, amount, explanation):
        return Eligibility(order.number, reason, eligible, action, max(0, min(amount, left)), explanation, days,
                           already, final_sale)

    if order.status == "cancelled":
        return answer(False, "none", 0, "The order is already cancelled.")
    if left == 0:
        return answer(False, "none", 0, f"The whole order ({pesos(total(order))}) has already been refunded.")

    if order.status == "paid":
        made_to_order = [item.name for item in order.items if item.made_to_order]
        if made_to_order and moment - order.placed_at > timedelta(days=MADE_TO_ORDER_CANCEL_DAYS):
            return answer(False, "none", 0, f"Made-to-order pieces ({', '.join(made_to_order)}) can be cancelled "
                          f"only within {MADE_TO_ORDER_CANCEL_DAYS} days of ordering; the weaving has started.")
        return answer(True, "cancel", left, "The order isn't packed yet, so it can be cancelled for a full refund.")

    if order.status != "delivered":
        expected = order.shipment.expected_by if order.shipment else None
        if reason == "late_or_lost" and expected and moment.date() > expected + timedelta(days=LATE_GRACE_DAYS):
            return answer(True, "replace_or_refund", left,
                          f"It was due by {expected:%B} {expected.day} and is more than {LATE_GRACE_DAYS} days late: "
                          "the customer may choose a free replacement or a full refund.")
        if reason == "late_or_lost" and expected:
            return answer(False, "wait", 0, f"It is due by {expected:%B} {expected.day}. A late package counts as "
                          f"lost {LATE_GRACE_DAYS} days after that.")
        return answer(False, "wait", 0, "The order is packed or on its way, so it can't be cancelled now. "
                      "It can be returned after delivery.")

    if reason == "damaged_or_wrong":
        if days <= DAMAGE_DAYS:
            return answer(True, "replace_or_refund", left,
                          f"Delivered {days} days ago, within the {DAMAGE_DAYS} days for damaged or wrong items: "
                          "a free replacement or a full refund, shipping and final sale items included.")
        return answer(False, "none", 0, f"Delivered {days} days ago. Damage must be reported within {DAMAGE_DAYS} "
                      "days of delivery. The product warranty may still cover a fault.")

    if reason == "late_or_lost":
        return answer(False, "none", 0, "The courier marked it delivered. If the customer doesn't have it, "
                      "open a claim with the courier (within 3 days of delivery).")

    # Changed their mind, after delivery.
    if days > RETURN_DAYS:
        return answer(False, "none", 0, f"Delivered {days} days ago, past the {RETURN_DAYS}-day return window.")
    returnable = sum(item.price_centavos * item.quantity for item in order.items if not item.final_sale)
    if returnable == 0:
        return answer(False, "none", 0, "Every item in the order is final sale: "
                      f"{', '.join(final_sale)}. Final sale items can't be returned.")
    # Money already refunded counts as items already returned.
    amount = max(0, returnable - already - RETURN_SHIPPING)
    if amount == 0:
        return answer(False, "none", 0, f"The returnable items were already refunded ({pesos(already)}).")
    note = f" Final sale items stay out: {', '.join(final_sale)}." if final_sale else ""
    note += f" {pesos(already)} was already refunded and is taken off." if already else ""
    return answer(True, "refund", amount,
                  f"Delivered {days} days ago, within the {RETURN_DAYS}-day return window. Refund the items' price "
                  f"less {pesos(RETURN_SHIPPING)} return shipping; the first shipping fee isn't refunded.{note}")
