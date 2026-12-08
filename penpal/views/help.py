"""The Help Center: the public side, for customers (no login).

It shows only PUBLISHED versions of live articles (articles.live_articles).
The desk is the real one; a demo visitor sees their own demo desk's shelf.
Later stages add Contact Us (a new ticket) under every page.
"""
from flask import Blueprint, abort, g, render_template, request
from sqlalchemy import select

from .. import articles, auth, db
from ..models import ArticleCategory

bp = Blueprint("help", __name__, url_prefix="/help")
QUERY_MAX = 200


def search(s, desk, query):
    """The Help Center's search: a list of articles.Found, best first.
    (Stage 3 points this at the real retrieval: help.search = ...)"""
    return articles.word_search(s, desk, query)


@bp.before_request
def need_a_desk():
    auth.need_desk()


@bp.get("")
def index():
    s = db.session()
    shelf = []
    for category in articles.categories(s, g.desk):
        live = articles.live_articles(s, g.desk, category)
        if live:
            shelf.append((category, live))
    loose = [article for article in articles.live_articles(s, g.desk) if article.category_id is None]
    return render_template("help_index.html", shelf=shelf, loose=loose)


@bp.get("/search")
def search_page():
    s = db.session()
    query = " ".join(request.args.get("q", "").split())[:QUERY_MAX]
    found = search(s, g.desk, query) if query else []
    return render_template("help_search.html", query=query, found=found)


@bp.get("/c/<slug>")
def category(slug):
    s = db.session()
    found = s.scalar(select(ArticleCategory).where(ArticleCategory.desk_id == g.desk.id, ArticleCategory.slug == slug))
    if found is None:
        abort(404)
    return render_template("help_category.html", category=found,
                           rows=articles.live_articles(s, g.desk, found))


@bp.get("/a/<slug>")
def article(slug):
    s = db.session()
    found = articles.live_by_slug(s, g.desk, slug)
    if found is None:
        abort(404)
    related = []
    if found.category is not None:
        related = [other for other in articles.live_articles(s, g.desk, found.category) if other.id != found.id][:5]
    return render_template("help_article.html", article=found, version=found.latest,
                           body=articles.render(found.latest.body), related=related)
