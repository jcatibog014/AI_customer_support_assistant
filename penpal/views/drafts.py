"""Asking Pen Pal for a draft, and the draft on the ticket page.

"Draft a reply" saves a queued Draft and runs the tool loop in the background
(assistant.py). The ticket page shows the newest draft: while it runs, the page
reloads itself every 2 seconds (a <meta> refresh: no JavaScript needed). Approving,
editing and sending come in stage 6.
"""
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .. import assistant, auth, budget, db, tickets
from .. import permissions as can
from ..dates import utcnow
from . import tickets as tickets_view

bp = Blueprint("drafts", __name__)

ACTION_NAMES = {"refund": "Refund", "cancel_order": "Cancel the order", "replacement": "Send a replacement",
                "address_change": "Change the address", "escalation": "Escalate"}
CATEGORY_NAMES = {"order_status": "Order status", "shipping": "Shipping", "returns_refunds": "Returns and refunds",
                  "payments": "Payments", "order_changes": "Order changes", "product_care": "Product care",
                  "warranty": "Warranty", "account": "Account", "other": "Other"}
LANGUAGE_NAMES = {"en": "English", "fil": "Filipino", "taglish": "Taglish", "other": "Other language"}


def panel_values(s, ticket):
    draft = assistant.latest(s, ticket)
    return {"draft": draft, "draft_running": assistant.is_running(draft), "action_names": ACTION_NAMES,
            "category_names": CATEGORY_NAMES, "language_names": LANGUAGE_NAMES}


if ("_draft_panel.html", panel_values) not in tickets_view.side_cards:
    tickets_view.side_cards.insert(0, ("_draft_panel.html", panel_values))


@bp.post("/tickets/<int:number>/draft")
@auth.login_required
def start(number):
    if not can.can_draft(g.user):
        abort(403)
    s = db.session()
    ticket = tickets.by_number(s, g.desk, number)
    if ticket is None:
        abort(404)
    moment = utcnow()
    if assistant.is_running(assistant.latest(s, ticket), moment):
        flash("Pen Pal is already drafting this reply.")
        return redirect(url_for("tickets.show", number=number, _anchor="draft"))
    try:
        assistant.start(current_app._get_current_object(), s, g.desk, ticket, g.user, moment,
                        request.form.get("instruction", "").strip())
    except budget.OverBudget as stop:
        s.commit()
        flash(str(stop), "error")
    return redirect(url_for("tickets.show", number=number, _anchor="draft"))

