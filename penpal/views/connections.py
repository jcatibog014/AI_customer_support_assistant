"""Settings > Connections (stage 8): the email inbox and Ticket Tock, and the Inbox's
"Check mail" and "Sync now" buttons. mail.py and ticket_tock.py do the work.

Everyone on the team sees what is connected and can check mail or sync (that only
brings tickets in). Only an Admin connects or disconnects (can_change_settings): the
mailbox's app password and the Ticket Tock key give access to customers' messages.
The demo has a sample mailbox and a sample Ticket Tock that bring in made-up messages;
it can't connect real ones.
"""
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, g, redirect, request, url_for

from .. import auth, db, mail, seed, ticket_tock
from .. import permissions as can
from ..dates import utcnow
from ..models import Connection, Mailbox
from . import settings as settings_view

bp = Blueprint("connections", __name__)


def values(s, user):
    return {"mailbox": mail.mailbox_of(s, g.desk), "connection": ticket_tock.connection_of(s, g.desk),
            "count_words": mail.words}


def _admin(user):
    auth.require(can.can_change_settings(user), "Only an Admin can change connections.")
    auth.not_for_demo("The demo can't connect a real mailbox or Ticket Tock. Its sample ones show how it works.")


def save_mailbox(s, user):
    _admin(user)
    form = {"address": request.form.get("address", "")}
    try:
        found = mail.connect(s, g.desk, user, form["address"], request.form.get("password", ""), utcnow(),
                             current_app.extensions.get("imap_class"))
    except mail.MailProblem as problem:
        s.rollback()
        return settings_view.show("connections", errors={"address": str(problem)}, form=form, status=400)
    s.commit()
    flash(f"Connected {found.address}. Check mail brings in the last week's emails.")
    return settings_view.to("connections", anchor="email")


def remove_mailbox(s, user):
    _admin(user)
    mail.disconnect(s, g.desk, user, utcnow())
    s.commit()
    flash("The mailbox is disconnected. Email tickets stay; replies to them are only logged now.")
    return settings_view.to("connections", anchor="email")


def save_tickettock(s, user):
    _admin(user)
    form = {"base_url": request.form.get("base_url", "")}
    app = current_app._get_current_object()
    try:
        found = ticket_tock.connect(s, app, g.desk, user, form["base_url"], request.form.get("api_key", ""),
                                    utcnow())
    except ticket_tock.TicketTockProblem as problem:
        s.rollback()
        return settings_view.show("connections", errors={"base_url": str(problem)}, form=form, status=400)
    s.commit()
    flash(f"Connected Ticket Tock at {found.base_url}. Sync now brings in its open tickets.")
    return settings_view.to("connections", anchor="tickettock")


def remove_tickettock(s, user):
    _admin(user)
    ticket_tock.disconnect(s, g.desk, user, utcnow())
    s.commit()
    flash("Ticket Tock is disconnected. Its tickets stay here; replies to them can't be posted now.")
    return settings_view.to("connections", anchor="tickettock")


def _back():
    target = request.form.get("back", "")
    return redirect(target if target.startswith("/") and not target.startswith("//") else url_for("tickets.index"))


@bp.post("/inbox/check-mail")
@auth.login_required
def check_mail():
    auth.require(can.is_agent(g.user))
    s = db.session()
    found = mail.mailbox_of(s, g.desk)
    if found is None:
        abort(404)
    try:
        counts = mail.check(s, current_app._get_current_object(), g.desk, found, utcnow(),
                            current_app.extensions.get("imap_class"))
    except mail.MailProblem as problem:
        s.commit()
        flash(str(problem), "error")
        return _back()
    s.commit()
    flash(f"Checked {found.address}: {mail.words(counts)}.")
    return _back()


@bp.post("/inbox/sync-ticket-tock")
@auth.login_required
def sync():
    auth.require(can.is_agent(g.user))
    s = db.session()
    found = ticket_tock.connection_of(s, g.desk)
    if found is None:
        abort(404)
    try:
        counts = ticket_tock.sync(s, current_app._get_current_object(), g.desk, found, utcnow())
    except ticket_tock.TicketTockProblem as problem:
        s.commit()
        flash(str(problem), "error")
        return _back()
    s.commit()
    flash(f"Synced with Ticket Tock: {mail.words(counts)}.")
    return _back()


def fill_demo(s, desk, people, moment):
    """The demo's sample mailbox and Ticket Tock: Check mail and Sync now bring in made-up messages."""
    from ..models import ADMIN
    liza = people.get(ADMIN)
    s.add(Mailbox(desk_id=desk.id, address="support@habihome.example", is_sample=True,
                  created_by_id=liza.id if liza else None, created_at=moment - timedelta(days=60),
                  last_checked_at=moment - timedelta(hours=3), last_counts={"new": 1, "replies": 2, "skipped": 0}))
    s.add(Connection(desk_id=desk.id, kind="tickettock", base_url="https://tickettock.example", key_hint="tt_Hb1x",
                     is_sample=True, created_by_id=liza.id if liza else None, created_at=moment - timedelta(days=60),
                     last_synced_at=moment - timedelta(hours=2), synced_until=moment - timedelta(hours=2),
                     last_counts={"new": 1, "replies": 1, "closed": 0}))


def init_app(app):
    if ("connections", "_settings_connections.html", values) not in settings_view.sections:
        settings_view.sections.append(("connections", "_settings_connections.html", values))
    settings_view.handlers.update({"mailbox": ("connections", save_mailbox),
                                   "mailbox_remove": ("connections", remove_mailbox),
                                   "tickettock": ("connections", save_tickettock),
                                   "tickettock_remove": ("connections", remove_tickettock)})
    if fill_demo not in seed.fillers:
        seed.fillers.append(fill_demo)
