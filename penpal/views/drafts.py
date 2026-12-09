"""Asking Pen Pal for a draft, and the draft on the ticket page.

"Draft a reply" saves a queued Draft and runs the tool loop in the background
(assistant.py). The ticket page shows the newest draft: while it runs, the page
reloads itself every 2 seconds (a <meta> refresh: no JavaScript needed). The forms to
send, edit, reject and decide proposals post to views/review.py.
"""
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy import select

from .. import assistant, auth, budget, db, evals, flags, review, tickets
from .. import permissions as can
from ..dates import utcnow
from ..models import Review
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
    result = draft.review if draft is not None else None
    reviews = s.scalars(select(Review).where(Review.ticket_id == ticket.id, Review.message_id.is_not(None))).all()
    return {"draft": draft, "draft_running": assistant.is_running(draft), "action_names": ACTION_NAMES,
            "category_names": CATEGORY_NAMES, "language_names": LANGUAGE_NAMES, "flag_names": flags.KINDS,
            "reasons": review.REASONS, "decision_names": review.DECISION_NAMES,
            "needs_lead": lambda action: review.needs_lead(s, g.desk, action),
            "refund_limit": review.limit_centavos(s, g.desk),
            "wrote_again": draft is not None and draft.status == "ready" and review.wrote_again(draft),
            "diff": review.diff(draft.text, result.final_text) if result and result.decision == "edited" else [],
            "drafted": {item.message_id: item for item in reviews},
            "test_sets": evals.sets_of(s, g.desk) if result and can.can_run_evals(g.user) else [],
            "reviews_set": evals.FROM_REVIEWS}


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

