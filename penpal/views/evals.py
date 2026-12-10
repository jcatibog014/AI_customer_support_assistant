"""Lab > Evaluation: test sets, runs, one run's cases, two runs compared, the judge's agreement,
and "Add to a test set" from a reviewed draft. evals.py holds the rules and the scores.

Everyone on the team can look. Team Leads and Admins run tests and add cases
(permissions.can_run_evals): a run with the real Claude costs money.
"""
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .. import auth, db, evals
from .. import permissions as can
from ..dates import utcnow
from ..models import Draft
from . import lab

bp = Blueprint("evals", __name__, url_prefix="/lab/evals")

if not any(tool[0] == "evals.index" for tool in lab.tools):
    lab.tools.append(("evals.index", "Evaluation", "gauge",
                      "Run test sets through the whole drafting loop, check every draft, and compare runs."))


def _set(set_id):
    found = evals.get_set(db.session(), g.desk, set_id)
    if found is None:
        abort(404)
    return found


def _run(run_id):
    found = evals.get_run(db.session(), g.desk, run_id)
    if found is None:
        abort(404)
    return found


def _may_run():
    if not can.can_run_evals(g.user):
        abort(403)


@bp.get("")
@auth.login_required
def index():
    s = db.session()
    sets = evals.sets_of(s, g.desk)
    runs = evals.runs_of(s, g.desk, "cases")
    judged = evals.runs_of(s, g.desk, "judge")
    moment = utcnow()
    return render_template("lab_evals.html", sets=sets, runs=runs, judge_run=judged[0] if judged else None,
                           last_run=lambda test_set: evals.last_run(s, test_set), label=evals.label,
                           busy=any(r.status in ("queued", "running") and not evals.is_stale(r, moment)
                                    for r in runs + judged),
                           reviewed=len(evals.reviewed(s, g.desk)), percent=evals.percent)


@bp.get("/sets/<int:set_id>")
@auth.login_required
def test_set(set_id):
    s = db.session()
    found = _set(set_id)
    return render_template("eval_set.html", test_set=found, cases=found.cases, last=evals.last_run(s, found),
                           percent=evals.percent, practice_only=g.user.is_demo)


@bp.post("/sets/<int:set_id>/run")
@auth.login_required
def run_set(set_id):
    _may_run()
    s = db.session()
    found = _set(set_id)
    try:
        started = evals.start(current_app._get_current_object(), s, g.desk, g.user, "cases", utcnow(), found,
                              judge=bool(request.form.get("judge")), practice=bool(request.form.get("practice")))
    except evals.EvalProblem as problem:
        s.rollback()
        flash(str(problem), "error")
        return redirect(url_for("evals.test_set", set_id=set_id))
    return redirect(url_for("evals.run", run_id=started.id))


@bp.post("/judge")
@auth.login_required
def run_judge():
    _may_run()
    s = db.session()
    try:
        started = evals.start(current_app._get_current_object(), s, g.desk, g.user, "judge", utcnow(),
                              practice=bool(request.form.get("practice")))
    except evals.EvalProblem as problem:
        s.rollback()
        flash(str(problem), "error")
        return redirect(url_for("evals.index"))
    return redirect(url_for("evals.run", run_id=started.id))


@bp.get("/runs/<int:run_id>")
@auth.login_required
def run(run_id):
    found = _run(run_id)
    moment = utcnow()
    stale = evals.is_stale(found, moment)
    return render_template("eval_run.html", run=found, rows=evals.score_rows(found) if found.kind == "cases" else [],
                           label=evals.label(found), check_names=evals.CHECK_NAMES, percent=evals.percent,
                           going=found.status in ("queued", "running") and not stale, stale=stale)


@bp.get("/compare")
@auth.login_required
def compare():
    s = db.session()
    done = [r for r in evals.runs_of(s, g.desk, "cases") if r.status == "done"]
    if len(done) < 2:
        flash("Comparing needs two finished runs.", "error")
        return redirect(url_for("evals.index"))
    a = evals.get_run(s, g.desk, request.args.get("a", type=int) or 0) or done[1]
    b = evals.get_run(s, g.desk, request.args.get("b", type=int) or 0) or done[0]
    if a.id == b.id and not request.args.get("a"):
        a = next(r for r in done if r.id != b.id)
    if a.kind != "cases" or b.kind != "cases":
        abort(404)
    scores, cases = evals.compare(a, b)
    return render_template("eval_compare.html", a=a, b=b, scores=scores, cases=cases, runs=done, label=evals.label)


@bp.post("/add-draft/<int:draft_id>")
@auth.login_required
def add_draft(draft_id):
    _may_run()
    s = db.session()
    draft = s.get(Draft, draft_id)
    if draft is None or draft.desk_id != g.desk.id:
        abort(404)
    choice = request.form.get("set_id", "")
    moment = utcnow()
    target = evals.set_named(s, g.desk, evals.FROM_REVIEWS, moment, "Drafts people sent or rejected, with what they "
                             "did.") if choice == "new" else evals.get_set(s, g.desk, int(choice) if choice.isdigit()
                                                                           else 0)
    if target is None:
        abort(400, "Choose a test set.")
    try:
        evals.case_from_draft(s, g.desk, g.user, draft, target, moment)
    except evals.EvalProblem as problem:
        s.rollback()
        flash(str(problem), "error")
    else:
        s.commit()
        flash(f"Added to the test set {target.name}. The next run checks it.")
    return redirect(url_for("tickets.show", number=draft.ticket.number, _anchor="draft"))
