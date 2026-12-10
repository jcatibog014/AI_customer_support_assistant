"""The Review queue, and the decisions on a draft (review.py holds the rules).

/review lists the drafts waiting for a person. On the ticket page, the draft panel
sends the draft (as written or edited), rejects it with a reason, and approves or
declines each proposal. Every form here comes back to the ticket's draft.
"""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .. import assistant, auth, db, flags, review
from .. import permissions as can
from ..dates import utcnow
from ..models import Draft, ProposedAction
from . import drafts as drafts_view
from . import tickets as tickets_view

bp = Blueprint("review", __name__)


@bp.get("/review")
@auth.login_required
def index():
    s = db.session()
    rows = review.queue(s, g.desk)
    return render_template("review.html", rows=rows, flag_names=flags.KINDS,
                           action_names=drafts_view.ACTION_NAMES, category_names=drafts_view.CATEGORY_NAMES,
                           wrote_again=review.wrote_again)


def _draft(draft_id):
    draft = db.session().get(Draft, draft_id)
    if draft is None or draft.desk_id != g.desk.id:
        abort(404)
    if not can.can_review(g.user):
        abort(403)
    return draft


def _back(draft, anchor="draft"):
    return redirect(url_for("tickets.show", number=draft.ticket.number, _anchor=anchor))


@bp.post("/drafts/<int:draft_id>/send")
@auth.login_required
def send(draft_id):
    s = db.session()
    draft = _draft(draft_id)
    try:
        result, message = review.send(s, g.desk, draft, g.user, request.form.get("body", draft.text), utcnow(),
                                      latest=assistant.latest(s, draft.ticket))
    except review.Refused as refused:
        s.rollback()
        flash(str(refused), "error")
        return _back(draft)
    problem = tickets_view.send(s, draft.ticket, message)
    s.commit()
    words = ("Sent, as Pen Pal wrote it." if result.decision == "approved"
             else f"Sent, with your changes ({result.changed}% changed).")
    flash(f"{words} But: {problem}" if problem else words, "error" if problem else "message")
    return _back(draft)


@bp.post("/drafts/<int:draft_id>/reject")
@auth.login_required
def reject(draft_id):
    s = db.session()
    draft = _draft(draft_id)
    try:
        review.reject(s, g.desk, draft, g.user, request.form.get("reason", ""), request.form.get("note", ""),
                      utcnow(), latest=assistant.latest(s, draft.ticket))
    except review.Refused as refused:
        s.rollback()
        flash(str(refused), "error")
        return _back(draft)
    s.commit()
    flash("Rejected. Write the reply yourself, or ask Pen Pal again with an instruction.")
    return _back(draft)


@bp.post("/actions/<int:action_id>/decide")
@auth.login_required
def decide(action_id):
    s = db.session()
    action = s.get(ProposedAction, action_id)
    if action is None or action.desk_id != g.desk.id:
        abort(404)
    if not can.can_review(g.user):
        abort(403)
    approve = request.form.get("decision") == "approve"
    try:
        review.decide(s, g.desk, action, g.user, approve, request.form.get("note", ""), utcnow())
    except review.Refused as refused:
        s.rollback()
        flash(str(refused), "error")
        return _back(action.draft, "proposals")
    s.commit()
    flash(f"Approved: {review.summary(action)}." if approve else f"Declined: {review.summary(action)}. "
          "Change the reply so it doesn't promise it.")
    return _back(action.draft, "proposals")
