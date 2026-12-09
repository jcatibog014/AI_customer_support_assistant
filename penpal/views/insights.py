"""Insights (stage 9): Quality (how people decide on Pen Pal's drafts) and the Article Gap
Finder (questions no article answers). insights.py and gaps.py do the work.

Everyone on the team can look. Drafting an article from a gap, or setting a gap aside,
is for those who edit articles (Team Leads and Admins).
"""
from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for

from .. import auth, budget, db, gaps, insights, llm, review, seed
from .. import permissions as can
from ..dates import utcnow
from .drafts import CATEGORY_NAMES, LANGUAGE_NAMES

bp = Blueprint("insights", __name__, url_prefix="/insights")


def _tabs(s):
    return {"gap_count": sum(len(gap.items) for gap in gaps.open_gaps(s, g.desk))}


@bp.get("")
@auth.login_required
def index():
    auth.require(can.is_agent(g.user))
    s = db.session()
    try:
        days = int(request.args.get("days", insights.DEFAULT_DAYS))
    except ValueError:
        days = insights.DEFAULT_DAYS
    found = insights.report(s, g.desk, days, utcnow())
    names = {"category": CATEGORY_NAMES, "language": LANGUAGE_NAMES, "prompt": {}}
    return render_template("insights.html", report=found, periods=insights.PERIODS, splits=insights.SPLITS,
                           split=request.args.get("by") if request.args.get("by") in names else "category",
                           names=names, reasons=review.REASONS, bar_max=insights.bar_max, **_tabs(s))


@bp.get("/gaps")
@auth.login_required
def gap_list():
    auth.require(can.is_agent(g.user))
    s = db.session()
    found = gaps.open_gaps(s, g.desk)
    return render_template("insights_gaps.html", gaps=found, drafted=gaps.drafted(s, g.desk), why=gaps.WHY,
                           category_names=CATEGORY_NAMES, gap_count=sum(len(gap.items) for gap in found),
                           practice=llm.is_practice(current_app._get_current_object()))


def _picked(s):
    auth.require(can.can_edit_articles(g.user), "Only Team Leads and Admins write help articles.")
    items = gaps.pick(s, g.desk, request.form.getlist("ticket"))
    if not items:
        flash("Those tickets aren't open gaps any more.", "error")
    return items


@bp.post("/gaps/draft")
@auth.login_required
def draft_article():
    s = db.session()
    items = _picked(s)
    if not items:
        return redirect(url_for("insights.gap_list"))
    app = current_app._get_current_object()
    try:
        article, _ = gaps.draft_article(s, app, g.desk, g.user, items, utcnow())
    except budget.OverBudget as problem:
        s.rollback()
        flash(str(problem), "error")
        return redirect(url_for("insights.gap_list"))
    except llm.LLMError as problem:
        s.commit()   # Claude was asked: the try counts, and what it cost is in the ledger
        flash(problem.message, "error")
        return redirect(url_for("insights.gap_list"))
    s.commit()
    marks = article.body.count("[Check:")
    things = f" Fill in the {'part' if marks == 1 else f'{marks} parts'} marked [Check: ...]." if marks else ""
    flash(f"Pen Pal drafted this article from {len(items)} {'ticket' if len(items) == 1 else 'tickets'}."
          f"{things} Customers see it only once you publish it.")
    return redirect(url_for("articles.edit", article_id=article.id))


@bp.post("/gaps/dismiss")
@auth.login_required
def dismiss():
    s = db.session()
    items = _picked(s)
    if items:
        gaps.dismiss(s, g.desk, g.user, items, utcnow())
        s.commit()
        flash(f"Set aside {len(items)} {'ticket' if len(items) == 1 else 'tickets'}. "
              f"{'It' if len(items) == 1 else 'They'} won't come back here.")
    return redirect(url_for("insights.gap_list"))


def init_app(app):
    from .. import insights_samples
    if insights_samples.fill_demo not in seed.fillers:
        seed.fillers.append(insights_samples.fill_demo)
