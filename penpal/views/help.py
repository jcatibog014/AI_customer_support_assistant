"""The Help Center: the public side, for customers (no login).

It shows only PUBLISHED versions of live articles (articles.live_articles).
The desk is the real one; a demo visitor sees their own demo desk's shelf.
Later stages add Contact Us (a new ticket) under every page.
"""
from flask import Blueprint, abort, current_app, g, render_template, request
from sqlalchemy import select

from .. import articles, auth, db, retrieval, sentences
from ..models import ArticleCategory

bp = Blueprint("help", __name__, url_prefix="/help")
QUERY_MAX = 200


def search(s, desk, query):
    """The Help Center's search: a list of articles.Found (one per article), best first.

    It is Pen Pal's own hybrid retrieval (retrieval.py). A weak result keeps only the
    articles that share words with the question; if search can't run (Voyage down),
    the plain word match answers instead."""
    app = current_app._get_current_object()
    try:
        result = retrieval.search(s, app, desk, g.user, query, "hybrid", 10)
    except retrieval.SearchProblem:
        return articles.word_search(s, desk, query)
    s.commit()  # a Voyage search wrote its cost
    if result.searched == 0:  # nothing indexed yet (articles from before search existed)
        return articles.word_search(s, desk, query)
    found = []
    for hit in retrieval.best_articles(result):
        if result.weak and hit.keyword_rank is None:
            continue
        found.append(articles.Found(hit.article, hit.fused or hit.vector or hit.keyword or 0,
                                    snippet(hit.chunk.text, result.query_terms)))
    return found


def snippet(text, query_terms, most=200):
    """The first sentence of the passage that holds a question word (else its first one)."""
    wanted = set(query_terms)
    parts = sentences.split(text)  # a list item's "- " is left out
    chosen = next((part for part in parts if wanted & set(retrieval.terms(part))), parts[0] if parts else "")
    return chosen if len(chosen) <= most else chosen[:most].rsplit(" ", 1)[0] + "…"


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
