"""Settings: several small pages with their own menu (a "master-detail" layout).

    Account          your name, password, recovery code, log out
    Preferences      time zone and theme
    Desk             the shop's name, the Claude model, effort levels, the search embedder, the agent refund limit (Admins change them)
    Team             people, roles, invite links (Admins)
    Connections      the email inbox and Ticket Tock (views/connections.py; Admins connect them)
    History          who did what, with the hash chain checked (Team Leads and Admins)
    Usage            your drafts today, and what the desk has spent

The menus elsewhere only navigate: the theme and Log out live here (the owner's
rule). Every page has its own Save button. Other modules add to a page through
`sections` (page, template, function(s, user) -> dict of values) and handle their
own form actions through `handlers` ({"action": (page, function(s, user) -> response)}).
"""
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy import func, select
from werkzeug.security import check_password_hash

from .. import assistant, audit, auth, budget, db, desks, embeddings, indexing, invites, llm, pricing, settings_store
from .. import permissions as can
from ..dates import is_zone, utcnow, zone_names
from ..models import A_ROLE, ROLE_NAMES, ROLES, Invite, UsageEntry, User

bp = Blueprint("settings", __name__)
# (name, title, icon, who may open it)
PAGES = (("account", "Account", "user", can.is_agent),
         ("preferences", "Preferences", "settings", can.is_agent),
         ("desk", "Desk", "desk", can.is_agent),
         ("team", "Team", "team", can.can_manage_team),
         ("connections", "Connections", "link", can.is_agent),
         ("history", "History", "history", can.can_view_history),
         ("usage", "Usage", "gauge", can.is_agent))
sections = []   # (page, template name, function(s, user) -> dict of template values)
handlers = {}   # {"action": (page, function(s, user) -> response)}
REFUND_LIMIT_MAX = 1_000_000


def pages_for(user):
    return [(name, title, icon) for name, title, icon, allowed in PAGES if allowed(user)]


def to(page, anchor=None, **args):
    return redirect(url_for("settings.page", name=page, _anchor=anchor, **args))


def show(name, errors=None, form=None, status=200):
    s = db.session()
    app = current_app._get_current_object()
    values = {"zones": sorted(zone_names()), "page_templates": []}
    for page, template, values_of in sections:
        if page == name:
            values["page_templates"].append(template)
            values.update(values_of(s, g.user))
    if name == "desk":
        values.update(practice=llm.is_practice(app), models=pricing.MODELS,
                      model=llm.current_model(s, g.desk), efforts=settings_store.EFFORT_NAMES,
                      draft_effort=settings_store.get(s, g.desk, "draft_effort"),
                      helper_effort=settings_store.get(s, g.desk, "helper_effort"),
                      prompt_versions=assistant.PROMPT_VERSIONS, prompt_version=assistant.prompt_version_of(s, g.desk),
                      refund_limit=settings_store.get_int(s, g.desk, "agent_refund_limit"),
                      embed_choices=embeddings.choices(app, g.desk), index=indexing.status(s, app, g.desk))
    elif name == "team":
        values.update(team=s.scalars(select(User).where(User.desk_id == g.desk.id)
                                     .order_by(User.is_active.desc(), User.name)).all(),
                      invites=invites.waiting(s, g.desk, utcnow()), roles=ROLES, role_names=ROLE_NAMES,
                      new_link=request.args.get("link"))
    elif name == "history":
        ok, count, problem = audit.verify(s, g.desk)
        values.update(lines=audit.recent(s, g.desk), chain_ok=ok, chain_count=count, chain_problem=problem)
    elif name == "usage":
        moment = utcnow()
        values.update(practice=llm.is_practice(app), drafts_left=budget.left_today(s, app, g.user, moment),
                      per_day=budget.allowed_per_day(app, g.user),
                      model_label=pricing.model(llm.current_model(s, g.desk)).label,
                      desk_spent=s.scalar(select(func.coalesce(func.sum(UsageEntry.cost_micros), 0))
                                          .where(UsageEntry.desk_id == g.desk.id, UsageEntry.day == moment.date())))
    return render_template("settings.html", page=name, pages=pages_for(g.user), errors=errors or {},
                           form=form or {}, **values), status


@bp.route("/settings", methods=["GET", "POST"])
@auth.login_required
def index():
    if request.method == "POST":  # older forms post here: they still work
        return act()
    return to("account")


@bp.route("/settings/<name>", methods=["GET", "POST"])
@auth.login_required
def page(name):
    if name not in {page_name for page_name, _, _ in pages_for(g.user)}:
        abort(404)
    if request.method == "POST":
        return act()
    return show(name)


def _person(s, user_id):
    try:
        return desks.get_in_desk(s, User, int(user_id), g.desk)
    except (TypeError, ValueError):
        abort(404)


def act():
    s = db.session()
    action = request.form.get("action")
    user = g.user
    errors = {}
    now = utcnow()

    if action == "account":
        auth.not_for_demo("The demo can't change its account.")
        name = auth.clean_name(request.form.get("name", ""))
        problem = auth.name_problem(name)
        if problem:
            return show("account", {"name": problem}, request.form, 400)
        user.name = name
        s.commit()
        flash("Your account is saved.")
        return to("account")

    if action == "preferences":
        zone = request.form.get("time_zone", "")
        if not is_zone(zone):
            return show("preferences", {"time_zone": "Choose a time zone from the list."}, request.form, 400)
        user.time_zone = zone
        s.commit()
        flash("Your preferences are saved.")
        return to("preferences")

    if action == "password":
        auth.not_for_demo("The demo can't change its password.")
        if not check_password_hash(user.password_hash, request.form.get("current_password", "")):
            errors["current_password"] = "That isn't your current password."
        problem = auth.password_problem(request.form.get("new_password", ""), request.form.get("confirm_password", ""))
        if problem:
            errors["new_password"] = problem
        if errors:
            return show("account", errors, {}, 400)
        auth.set_password(user, request.form["new_password"])
        s.commit()
        auth.log_in(user)  # this device stays logged in; every other one is logged out
        flash("Your password is changed. Other devices are logged out.")
        return to("account")

    if action == "recovery":
        auth.not_for_demo("The demo has no recovery code.")
        code = auth.new_recovery_code(user)
        s.commit()
        auth.show_recovery_code(code)
        return redirect(url_for("auth.recovery_code"))

    if action == "desk":
        auth.require(can.can_change_settings(user), "Only an Admin can change the desk's settings.")
        form = request.form
        desk_name = auth.clean_name(form.get("desk_name", ""))
        if not desk_name or len(desk_name) > 80:
            errors["desk_name"] = "Give the shop a name of at most 80 characters."
        model = form.get("model", "")
        if model not in pricing.MODELS:
            errors["model"] = "Choose a model from the list."
        for key in ("draft_effort", "helper_effort"):
            if form.get(key, "") not in settings_store.EFFORTS:
                errors[key] = "Choose an effort level from the list."
        if form.get("prompt_version", "") not in assistant.PROMPT_VERSIONS:
            errors["prompt_version"] = "Choose a prompt version from the list."
        try:
            limit = int(form.get("agent_refund_limit", "").replace(",", "").strip())
            if not 0 <= limit <= REFUND_LIMIT_MAX:
                raise ValueError
        except ValueError:
            errors["agent_refund_limit"] = f"Use a whole number of pesos from 0 to {REFUND_LIMIT_MAX:,}."
        if errors:
            return show("desk", errors, form, 400)
        if desk_name != g.desk.name:
            audit.log(s, g.desk.id, user, audit.SETTING_CHANGED, now, field="desk_name", old=g.desk.name, new=desk_name)
            g.desk.name = desk_name
        for key, value in (("model", model), ("draft_effort", form["draft_effort"]),
                           ("helper_effort", form["helper_effort"]), ("prompt_version", form["prompt_version"]),
                           ("agent_refund_limit", limit)):
            old = settings_store.get(s, g.desk, key)
            if str(old) != str(value):
                settings_store.put(s, g.desk, key, value)
                audit.log(s, g.desk.id, user, audit.SETTING_CHANGED, now, field=key, old=old, new=value)
        s.commit()
        flash("The desk's settings are saved.")
        return to("desk")

    if action == "search":
        auth.require(can.can_change_settings(user), "Only an Admin can change how Pen Pal searches.")
        app = current_app._get_current_object()
        model = request.form.get("embed_model", "")
        if model not in {choice for choice, _, _ in embeddings.choices(app, g.desk)}:
            return show("desk", {"embed_model": "Choose an embedder from the list."}, request.form, 400)
        old = indexing.current_model(s, app, g.desk)
        if model != old:
            settings_store.put(s, g.desk, "embed_model", model)
            audit.log(s, g.desk.id, user, audit.SETTING_CHANGED, now, field="embed_model", old=old, new=model)
        problem = indexing.reindex_desk(s, app, g.desk, user, now)
        s.commit()
        if problem:
            flash(f"Saved, but some passages couldn't be embedded: {problem} Words search still finds them.", "error")
        else:
            flash(f"Every article is indexed again with {embeddings.label(model)}.")
        return to("desk", anchor="search")

    if action == "invite":
        auth.require(can.can_manage_team(user), "Only an Admin can invite people.")
        auth.not_for_demo("The demo can't make invite links.")
        role = request.form.get("role", "")
        if role not in can.roles_you_can_give(user):
            abort(400, "Choose a role from the list.")
        token = invites.create(s, g.desk, role, user, now)
        audit.log(s, g.desk.id, user, audit.INVITE_MADE, now, field="role", new=role)
        s.commit()
        flash(f"Made an invite link for {A_ROLE[role]}. Copy it now: it is shown only once.")
        return to("team", anchor="new-link", link=url_for("auth.join", token=token, _external=True))

    if action == "cancel_invite":
        auth.require(can.can_manage_team(user), "Only an Admin can cancel invite links.")
        try:
            invite = desks.get_in_desk(s, Invite, int(request.form.get("invite_id", "")), g.desk)
        except ValueError:
            abort(404)
        audit.log(s, g.desk.id, user, audit.INVITE_CANCELLED, now, field="role", old=invite.role)
        invites.cancel(s, invite)
        s.commit()
        flash("The invite link no longer works.")
        return to("team")

    if action == "role":
        person = _person(s, request.form.get("user_id"))
        auth.require(can.can_change_role(user, person), "You can't change this person's role.")
        role = request.form.get("role", "")
        if role not in can.roles_you_can_give(user):
            abort(400, "Choose a role from the list.")
        if role != person.role:
            audit.log(s, g.desk.id, user, audit.ROLE_CHANGED, now, field="role", old=person.role, new=role,
                      note=person.name)
            person.role = role
            s.commit()
            flash(f"{person.name} is now {A_ROLE[role]}.")
        return to("team")

    if action == "switch":
        person = _person(s, request.form.get("user_id"))
        auth.require(can.can_switch_off(user, person), "You can't switch this account off.")
        active = request.form.get("active") == "1"
        if active != person.is_active:
            person.is_active = active
            person.session_version += 1  # logged out everywhere at once
            audit.log(s, g.desk.id, user, audit.SWITCHED_ON if active else audit.SWITCHED_OFF, now, note=person.name)
            s.commit()
            flash(f"{person.name} can log in again." if active else f"{person.name} can't log in any more.")
        return to("team")

    if action in handlers:
        return handlers[action][1](s, user)
    return to("account")
