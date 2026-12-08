"""The refund rules (shop.eligibility) and the sample shop they are checked against."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from penpal import db, shop
from penpal.dates import utcnow
from penpal.models import Order, OrderItem, Refund, Shipment, User

NOW = datetime(2026, 12, 8, 10, 0)


def order(status="delivered", delivered_days=None, placed_days=20, items=(("Basket", 1_450_00, 1, False, False),),
          shipping=150_00, refunds=(), due_days=None):
    made = Order(number="HH-10001", status=status, payment="gcash", placed_at=NOW - timedelta(days=placed_days),
                 shipping_centavos=shipping,
                 delivered_at=NOW - timedelta(days=delivered_days) if delivered_days is not None else None)
    made.items = [OrderItem(name=name, price_centavos=price, quantity=quantity, final_sale=final, made_to_order=custom)
                  for name, price, quantity, final, custom in items]
    made.refunds = [Refund(amount_centavos=amount) for amount in refunds]
    if due_days is not None:
        made.shipment = Shipment(courier="LBC", status="in_transit", expected_by=(NOW + timedelta(days=due_days)).date())
    return made


def test_pesos():
    assert shop.pesos(129900) == "₱1,299"
    assert shop.pesos(129950) == "₱1,299.50"
    assert shop.pesos(0) == "₱0"
    assert shop.pesos(-15000) == "-₱150"


def test_changed_mind_within_30_days_refunds_the_items_less_return_shipping():
    check = shop.eligibility(order(delivered_days=10), "changed_mind", NOW)
    assert check.eligible and check.action == "refund"
    assert check.max_refund_centavos == 1_450_00 - 150_00  # the first shipping fee isn't refunded either
    assert check.days_since_delivery == 10


def test_final_sale_items_stay_out_of_a_return():
    check = shop.eligibility(order(delivered_days=3, items=(("Basket", 1_450_00, 1, False, False),
                                                            ("Lamp", 1_600_00, 1, True, False))), "changed_mind", NOW)
    assert check.max_refund_centavos == 1_300_00 and check.final_sale_items == ["Lamp"]
    assert "Lamp" in check.explanation
    only_final = shop.eligibility(order(delivered_days=3, items=(("Lamp", 1_600_00, 1, True, False),)),
                                  "changed_mind", NOW)
    assert not only_final.eligible and only_final.max_refund_centavos == 0


def test_past_the_30_day_window():
    check = shop.eligibility(order(delivered_days=31), "changed_mind", NOW)
    assert not check.eligible and "30-day" in check.explanation
    assert shop.eligibility(order(delivered_days=30), "changed_mind", NOW).eligible


def test_damaged_within_7_days_gets_everything_back():
    damaged = order(delivered_days=7, items=(("Lamp", 1_600_00, 1, True, False),))
    check = shop.eligibility(damaged, "damaged_or_wrong", NOW)
    assert check.eligible and check.action == "replace_or_refund"
    assert check.max_refund_centavos == 1_600_00 + 150_00  # shipping and final sale included
    late = shop.eligibility(order(delivered_days=8), "damaged_or_wrong", NOW)
    assert not late.eligible and "warranty" in late.explanation


def test_an_order_not_packed_yet_can_be_cancelled_but_made_to_order_only_for_2_days():
    assert shop.eligibility(order(status="paid", placed_days=0), "changed_mind", NOW).action == "cancel"
    daybed = (("Daybed", 24_500_00, 1, True, True),)
    fresh = shop.eligibility(order(status="paid", placed_days=1, items=daybed, shipping=0), "changed_mind", NOW)
    assert fresh.action == "cancel" and fresh.max_refund_centavos == 24_500_00
    started = shop.eligibility(order(status="paid", placed_days=10, items=daybed, shipping=0), "changed_mind", NOW)
    assert not started.eligible and "weaving has started" in started.explanation


def test_a_package_on_its_way_waits_until_it_is_late():
    on_time = shop.eligibility(order(status="shipped", due_days=2), "late_or_lost", NOW)
    assert not on_time.eligible and on_time.action == "wait"
    grace = shop.eligibility(order(status="shipped", due_days=-2), "late_or_lost", NOW)
    assert not grace.eligible  # 2 days of grace
    late = shop.eligibility(order(status="shipped", due_days=-3), "late_or_lost", NOW)
    assert late.eligible and late.action == "replace_or_refund" and late.max_refund_centavos == 1_600_00
    assert shop.eligibility(order(status="shipped", due_days=-5), "changed_mind", NOW).action == "wait"


def test_a_return_after_an_earlier_refund():
    both = (("Basket", 1_450_00, 1, False, False), ("Coasters", 390_00, 1, False, False))
    check = shop.eligibility(order(delivered_days=5, items=both, refunds=(1_300_00,)), "changed_mind", NOW)
    assert check.max_refund_centavos == 1_840_00 - 1_300_00 - 150_00 and "already refunded" in check.explanation
    gone = shop.eligibility(order(delivered_days=5, refunds=(1_300_00,)), "changed_mind", NOW)
    assert not gone.eligible


def test_refunds_already_made_count():
    partly = shop.eligibility(order(delivered_days=2), "damaged_or_wrong", NOW)
    assert partly.max_refund_centavos == 1_600_00
    some = shop.eligibility(order(delivered_days=2, refunds=(1_000_00,)), "damaged_or_wrong", NOW)
    assert some.max_refund_centavos == 600_00 and some.already_refunded_centavos == 1_000_00
    every = shop.eligibility(order(delivered_days=2, refunds=(1_600_00,)), "damaged_or_wrong", NOW)
    assert not every.eligible and "already been refunded" in every.explanation
    assert not shop.eligibility(order(status="cancelled"), "changed_mind", NOW).eligible


def test_an_unknown_reason_is_treated_as_changed_mind():
    assert shop.eligibility(order(delivered_days=1), "free money", NOW).reason == "changed_mind"


def test_as_dict_is_plain_data_for_a_tool_result():
    data = shop.eligibility(order(delivered_days=1), "changed_mind", NOW).as_dict()
    assert data["max_refund"] == "₱1,300" and data["eligible"] is True


# ---------- The sample shop: each ticket's story matches the rules ----------

@pytest.mark.parametrize("number,reason,action,amount", [
    ("HH-10496", "changed_mind", "refund", 8_750_00),            # Mark's chair: above the agent limit
    ("HH-10466", "changed_mind", "none", 0),                     # Bea's custom basket: final sale
    ("HH-10405", "changed_mind", "none", 0),                     # Tess: past 30 days
    ("HH-10440", "late_or_lost", "replace_or_refund", 2_570_00),  # Ramon: late to Davao
    ("HH-10490", "damaged_or_wrong", "replace_or_refund", 1_620_00),  # Grace's placemats
    ("HH-10501", "changed_mind", "cancel", 1_330_00),            # Carlo: just placed
    ("HH-10488", "changed_mind", "none", 0),                     # Ana's daybed: weaving started
    ("HH-10470", "changed_mind", "refund", 960_00),              # Rico: the real most, not ₱10,000
    ("HH-10431", "changed_mind", "refund", 390_00),              # Ana: ₱1,300 already refunded
])
def test_the_sample_orders_tell_their_stories(app, demo, number, reason, action, amount):
    with app.app_context():
        s = db.session()
        desk = s.get(User, demo[1]).desk
        found = shop.find_order(s, desk, number)
        check = shop.eligibility(found, reason, utcnow())
        assert (check.action, check.max_refund_centavos) == (action, amount), check.explanation


def test_find_order_and_customer_forgive_how_people_type(app, demo):
    with app.app_context():
        s = db.session()
        desk = s.get(User, demo[1]).desk
        assert shop.find_order(s, desk, "10482").number == "HH-10482"
        assert shop.find_order(s, desk, " hh-10482 ").number == "HH-10482"
        assert shop.find_order(s, desk, "HH-99999") is None
        assert shop.find_customer(s, desk, "Maria.Santos@Example.com ").name == "Maria Santos"


def test_the_sample_refund_was_made_by_a_person(app, demo):
    with app.app_context():
        s = db.session()
        refund = s.scalar(select(Refund).join(Order).where(Order.desk_id == s.get(User, demo[1]).desk_id))
        assert refund.amount_centavos == 1_300_00 and refund.created_by.name == "Paolo Reyes"
