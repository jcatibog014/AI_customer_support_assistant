"""Help Articles (the team's side): the list, an article with its versions, the editor,
publishing, and the categories. The customers' side is views/help.py.

Everyone on the team reads articles. Team Leads and Admins change them
(permissions.can_edit_articles). Saving changes only the working copy; Publish
makes it what customers and Pen Pal see, as a new numbered version.
"""
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .. import articles, audit, auth, db, desks
from .. import permissions as can
from ..dates import utcnow
from ..models import Article, ArticleCategory

bp = Blueprint("articles", __name__, url_prefix="/articles")
# Later stages listen here (re-index the passages): function(s, app, article, what) after a
# publish ("published"), an unpublish ("unpublished") or before a delete ("deleted").
on_change = []

STATUS_NAMES = {"draft": "Draft", "live": "Published", "changed": "Unpublished changes", "off": "Off the Help Center"}


def changed(s, article, what):
    for listener in on_change:
        listener(s, current_app._get_current_object(), article, what)


def must_edit():
    auth.require(can.can_edit_articles(g.user), "Only a Team Lead or an Admin can change help articles.")


def load(article_id):
    return desks.get_in_desk(db.session(), Article, article_id, g.desk)


def category_from(s, value):
    """The category chosen in a form ("" = none). Another desk's category is "not found"."""
    if not value:
        return None
    try:
        return desks.get_in_desk(s, ArticleCategory, int(value), g.desk)
    except ValueError:
        abort(404)


def category_choices(s):
    return [("", "No category")] + [(category.id, category.name) for category in articles.categories(s, g.desk)]


@bp.app_template_global()
def article_status_name(article):
    return STATUS_NAMES[article.status]


@bp.get("")
@auth.login_required
def index():
    s = db.session()
    shelf = articles.categories(s, g.desk)
    chosen = request.args.get("category", "")
    query = request.args.get("q", "").strip()
    rows = articles.all_articles(s, g.desk)
    if chosen == "none":
        rows = [article for article in rows if article.category_id is None]
    elif chosen:
        rows = [article for article in rows if str(article.category_id) == chosen]
    if query:
        wanted = query.lower()
        rows = [article for article in rows if wanted in article.title.lower() or wanted in article.body.lower()]
    total = len(articles.all_articles(s, g.desk)) if (chosen or query) else len(rows)
    return render_template("articles.html", rows=rows, shelf=shelf, chosen=chosen, query=query, total=total,
                           live_count=articles.count_live(s, g.desk), status_names=STATUS_NAMES)


@bp.post("/samples")
@auth.login_required
def add_samples():
    """An empty desk can start from the Habi Home shelf (to try Pen Pal on the real desk)."""
    must_edit()
    s = db.session()
    if articles.all_articles(s, g.desk):
        abort(409, "This desk already has articles.")
    made = articles.add_samples(s, g.desk, g.user, utcnow())
    for article in made.values():
        changed(s, article, "published")
    s.commit()
    flash(f"Added {len(made)} sample articles, published. Edit or delete them as you like.")
    return redirect(url_for("articles.index"))


@bp.route("/new", methods=["GET", "POST"])
@auth.login_required
def new():
    must_edit()
    s = db.session()
    form, errors = {"category_id": request.args.get("category", "")}, {}
    if request.method == "POST":
        form = request.form
        title, body = " ".join(form.get("title", "").split()), articles.clean_body(form.get("body", ""))
        category = category_from(s, form.get("category_id", ""))
        errors = articles.form_problems(title, body)
        if not errors:
            moment = utcnow()
            article = articles.create(s, g.desk, g.user, title, body, category, moment)
            if form.get("publish") == "1":
                return _publish(s, article, moment, "The first version.")
            s.commit()
            flash("The draft is saved. Customers see it once you publish it.")
            return redirect(url_for("articles.show", article_id=article.id))
    return render_template("article_form.html", article=None, form=form, errors=errors,
                           category_choices=category_choices(s)), 400 if errors else 200


@bp.get("/<int:article_id>")
@auth.login_required
def show(article_id):
    article = load(article_id)
    return render_template("article.html", article=article, body=articles.render(article.body))


@bp.route("/<int:article_id>/edit", methods=["GET", "POST"])
@auth.login_required
def edit(article_id):
    must_edit()
    s = db.session()
    article = load(article_id)
    form = {"title": article.title, "body": article.body, "category_id": article.category_id or ""}
    errors = {}
    if request.method == "POST":
        form = request.form
        title, body = " ".join(form.get("title", "").split()), articles.clean_body(form.get("body", ""))
        category = category_from(s, form.get("category_id", ""))
        errors = articles.form_problems(title, body)
        if not errors:
            moment = utcnow()
            articles.save(article, g.user, title, body, category, moment)
            if form.get("publish") == "1":
                return _publish(s, article, moment, form.get("note", "").strip())
            s.commit()
            flash("Saved. Customers still see the published version until you publish this one."
                  if article.latest else "The draft is saved.")
            return redirect(url_for("articles.show", article_id=article.id))
    return render_template("article_form.html", article=article, form=form, errors=errors,
                           category_choices=category_choices(s)), 400 if errors else 200


def _publish(s, article, moment, note):
    before = article.latest.number if article.latest else 0
    was_live = article.is_live
    version = articles.publish(s, article, g.user, moment, note)
    if version.number != before or not was_live:
        audit.log(s, g.desk.id, g.user, audit.ARTICLE_PUBLISHED, moment, field="version",
                  new=version.number, note=article.title)
        changed(s, article, "published")
    s.commit()
    flash(f"Published version {version.number}. Customers and Pen Pal see it now.")
    return redirect(url_for("articles.show", article_id=article.id))


@bp.post("/<int:article_id>/publish")
@auth.login_required
def publish(article_id):
    must_edit()
    s = db.session()
    article = load(article_id)
    if not article.has_changes and article.is_live:
        flash("Nothing new to publish.")
        return redirect(url_for("articles.show", article_id=article.id))
    return _publish(s, article, utcnow(), request.form.get("note", "").strip())


@bp.post("/<int:article_id>/unpublish")
@auth.login_required
def unpublish(article_id):
    must_edit()
    s = db.session()
    article = load(article_id)
    if article.is_live:
        articles.unpublish(article)
        audit.log(s, g.desk.id, g.user, audit.ARTICLE_UNPUBLISHED, utcnow(), note=article.title)
        changed(s, article, "unpublished")
        s.commit()
        flash("Taken off the Help Center. Pen Pal no longer cites it. Publish it again any time.")
    return redirect(url_for("articles.show", article_id=article.id))


@bp.post("/<int:article_id>/delete")
@auth.login_required
def delete(article_id):
    must_edit()
    s = db.session()
    article = load(article_id)
    title = article.title
    changed(s, article, "deleted")
    if article.latest is not None:
        audit.log(s, g.desk.id, g.user, audit.ARTICLE_DELETED, utcnow(), note=title)
    s.delete(article)
    s.commit()
    flash(f"Deleted “{title}” and all its versions.")
    return redirect(url_for("articles.index"))


@bp.get("/<int:article_id>/versions/<int:number>")
@auth.login_required
def version(article_id, number):
    article = load(article_id)
    found = articles.version_of(article, number)
    if found is None:
        abort(404)
    return render_template("article_version.html", article=article, version=found,
                           body=articles.render(found.body))


@bp.post("/<int:article_id>/versions/<int:number>/restore")
@auth.login_required
def restore(article_id, number):
    must_edit()
    s = db.session()
    article = load(article_id)
    found = articles.version_of(article, number)
    if found is None:
        abort(404)
    articles.restore(article, found, g.user, utcnow())
    s.commit()
    flash(f"Version {number} is back in the working copy. Publish it to make it live.")
    return redirect(url_for("articles.show", article_id=article.id))


# ---------- Categories ----------

@bp.route("/categories", methods=["GET", "POST"])
@auth.login_required
def categories():
    s = db.session()
    errors = {}
    if request.method == "POST":
        must_edit()
        action = request.form.get("action")
        name = " ".join(request.form.get("name", "").split())
        description = " ".join(request.form.get("description", "").split())[:200]
        if action in ("add", "rename") and not name:
            errors["name"] = "Give the category a name."
        elif action in ("add", "rename") and len(name) > articles.CATEGORY_MAX:
            errors["name"] = f"Use at most {articles.CATEGORY_MAX} characters."
        if not errors:
            if action == "add":
                articles.add_category(s, g.desk, name, description)
                flash(f"Added the category “{name}”.")
            elif action in ("rename", "delete"):
                category = category_from(s, request.form.get("category_id", "")) or abort(404)
                if action == "rename":
                    category.name, category.description = name, description
                    flash("The category is saved.")
                else:
                    flash(f"Deleted the category “{category.name}”. Its articles are now without a category.")
                    s.delete(category)
            s.commit()
            return redirect(url_for("articles.categories"))
    shelf = articles.categories(s, g.desk)
    return render_template("article_categories.html", shelf=shelf, errors=errors,
                           form=request.form if errors else {}), 400 if errors else 200
