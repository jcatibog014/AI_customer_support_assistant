"""Replay and Compare, in the Lab (replays.py does the work).

The list of replays with the form for a new one, and the compare page: the
ticket's draft beside the replay's, with the settings that changed, the numbers,
the words that changed (red pen) and each draft's timeline. While the replay
runs, the compare page reloads itself (a <meta> refresh).
"""
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .. import auth, budget, db, desks, flags, replays, tickets
from .. import permissions as can
from ..dates import utcnow
from ..models import Replay
from . import drafts as drafts_view
from . import lab

bp = Blueprint("replays", __name__, url_prefix="/lab/replays")
STATUS_NAMES = {"queued": "Running", "running": "Running", "ready": "Ready", "failed": "Failed"}

TOOL = ("replays.index", "Replay and Compare", "compare",
        "Draft a ticket again with another prompt, model, effort or number of passages, and compare the two drafts.")
if TOOL not in lab.tools:
    lab.tools.append(TOOL)


def page(choice=None, errors=None, ticket_number=None, note="", status=200):
    s = db.session()
    rows = replays.tickets_to_replay(s, g.desk)
    if ticket_number is None:
        asked = request.args.get("ticket", "")
        ticket_number = int(asked) if asked.isdigit() else (rows[0].number if rows else None)
    chosen = next((ticket for ticket in rows if ticket.number == ticket_number), rows[0] if rows else None)
    base = replays.base_of(s, chosen) if chosen else None
    made = replays.listing(s, g.desk)
    return render_template("lab_replays.html", replays=made, busy=any(replays.is_running(r) for r in made),
                           tickets=rows, chosen=chosen,
                           base=base, choice=choice or replays.defaults(s, g.desk, base), choices=replays.choices(),
                           setting_names=replays.SETTING_NAMES, errors=errors or {}, note=note,
                           changed_words=replays.changed_words, is_running=replays.is_running,
                           status_names=STATUS_NAMES), status


@bp.get("")
@auth.login_required
def index():
    return page()


@bp.post("")
@auth.login_required
def start():
    auth.require(can.can_draft(g.user), "Only the support team can ask Pen Pal for drafts.")
    s = db.session()
    form = request.form
    number = form.get("ticket", "")
    ticket = tickets.by_number(s, g.desk, int(number)) if number.isdigit() else None
    choice = {name: form.get(name, "") for name in replays.SETTING_NAMES}
    note = form.get("note", "").strip()
    errors = replays.problems(choice)
    if ticket is None or replays.base_of(s, ticket) is None:
        errors["ticket"] = "Choose a ticket that has a draft."
    if errors:
        return page(choice, errors, ticket.number if ticket else None, note, 400)
    try:
        replay = replays.start(current_app._get_current_object(), s, g.desk, ticket, g.user, choice, utcnow(), note)
    except budget.OverBudget as stop:
        s.commit()
        flash(str(stop), "error")
        return redirect(url_for("replays.index", ticket=ticket.number))
    return redirect(url_for("replays.show", replay_id=replay.id))


@bp.get("/<int:replay_id>")
@auth.login_required
def show(replay_id):
    s = db.session()
    replay = desks.get_in_desk(s, Replay, replay_id, g.desk)
    if replay.ticket is None:
        abort(404)
    return render_template("lab_replay.html", replay=replay, running=replays.is_running(replay),
                           compare=replays.compare(replay), action_names=drafts_view.ACTION_NAMES,
                           category_names=drafts_view.CATEGORY_NAMES, language_names=drafts_view.LANGUAGE_NAMES,
                           flag_names=flags.KINDS)
