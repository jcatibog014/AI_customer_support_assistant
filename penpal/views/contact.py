"""Contact Us and the customer's private ticket link (public, no login).

The form makes a ticket and sends the customer straight to its private link,
/t/<signed token>. That page shows their messages and the team's replies (never
the team's notes or Pen Pal's drafts), and lets them write again.
"""
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .. import auth, db, limits, tickets
from ..dates import utcnow
from ..models import Desk

bp = Blueprint("contact", __name__)
TICKETS_PER_IP_PER_HOUR = 5
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}  # the address is the key


def form_problems(form):
    name = " ".join(form.get("name", "").split())[:80]
    email = auth.clean_email(form.get("email", ""))
    subject = " ".join(form.get("subject", "").split())[:tickets.SUBJECT_MAX]
    message = form.get("message", "").strip()
    errors = {}
    if not name:
        errors["name"] = "Tell us your name."
    problem = auth.email_problem(email)
    if problem:
        errors["email"] = problem
    if not subject:
        errors["subject"] = "Say in a few words what it is about."
    if not message:
        errors["message"] = "Write your message."
    elif len(message) > tickets.BODY_MAX:
        errors["message"] = f"Use at most {tickets.BODY_MAX:,} characters."
    return name, email, subject, message, errors


@bp.route("/contact", methods=["GET", "POST"])
def new():
    auth.need_desk()
    errors, form = {}, {}
    if request.method == "POST":
        form = request.form
        if form.get("website"):  # a hidden field only robots fill in
            abort(400, "Something in that request was wrong.")
        name, email, subject, message, errors = form_problems(form)
        if not errors:
            s = db.session()
            moment = utcnow()
            if not current_app.debug and not limits.hit(s, f"contact-ip:{limits.client_ip()}",
                                                         TICKETS_PER_IP_PER_HOUR, 3600, moment):
                s.commit()
                abort(429, "Many messages were sent from your network in the last hour. Please try again later.")
            ticket = tickets.create(s, g.desk, name, email, subject, message, moment,
                                    order_number=form.get("order_number", ""))
            s.commit()
            flash("We got your message. Keep this page's link: it is your private way back to this conversation.")
            return redirect(tickets.link(ticket, external=False))
    return render_template("contact.html", form=form, errors=errors), 400 if errors else 200


@bp.route("/t/<token>", methods=["GET", "POST"])
def ticket(token):
    s = db.session()
    found = tickets.from_link(s, token)
    if found is None:
        return render_template("ticket_link_gone.html"), 404, NO_STORE
    g.desk = s.get(Desk, found.desk_id)  # the page wears the ticket's shop, whoever opens it
    errors = {}
    if request.method == "POST":
        message = request.form.get("message", "").strip()
        if not message:
            errors["message"] = "Write your message."
        elif len(message) > tickets.BODY_MAX:
            errors["message"] = f"Use at most {tickets.BODY_MAX:,} characters."
        else:
            tickets.add_message(s, found, "customer", None, found.name, message, utcnow())
            s.commit()
            flash("Sent. We will reply here, usually within 1 business day.")
            return redirect(url_for("contact.ticket", token=token))
    return render_template("ticket_public.html", ticket=found, messages=tickets.public_messages(found),
                           errors=errors), 400 if errors else 200, NO_STORE
