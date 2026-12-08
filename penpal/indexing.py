"""Keeping the search index in step with the published articles.

Publishing an article cuts its newest version into passages (chunking.py) and
embeds them with the desk's model (embeddings.py). Taking it off the Help Center
or deleting it removes its passages. So search never finds a draft or an old text.

Articles are short (a handful of passages), so this runs right away, inside the
request: no background thread. With Voyage, one request embeds a whole article.
If Voyage fails, the passages are saved WITHOUT vectors: words search still finds
them, and "Embed the waiting passages" (Find Passages, or Settings > Desk) tries again.

The desk's embedding model is a desk setting ("embed_model"). Changing it
re-embeds every passage, because vectors of two models can't be compared.
"""
import click
from flask.cli import with_appcontext
from sqlalchemy import delete, func, select

from . import articles, budget, chunking, embeddings, pricing, settings_store
from .models import Article, Chunk


def current_model(s, app, desk):
    return settings_store.get(s, desk, "embed_model") or embeddings.default_model(app, desk)


def _embed(s, app, desk, user, chunks, model, moment):
    """Give these passages vectors. Returns a problem in plain words, or None.
    The cost goes to the ledger (Voyage only), after checking the site's daily cap."""
    if not chunks:
        return None
    try:
        embedder = embeddings.embedder_for(app, model)
        texts = [chunking.embed_text(chunk.article.title, chunk.heading, chunk.text) for chunk in chunks]
        if not embedder.practice:
            estimate = pricing.voyage_cost_micros(model, sum(chunking.approx_tokens(text) for text in texts))
            budget.check_cap(s, app, moment, estimate)
        embedded = embedder.embed(texts, "document")
    except embeddings.EmbedError as problem:
        return problem.message
    except budget.OverBudget as stop:
        return str(stop)
    for chunk, vector in zip(chunks, embedded.vectors):
        chunk.embedding, chunk.embed_model = embeddings.to_blob(vector), model
    if not embedder.practice:
        budget.record(s, desk.id, user, "voyage", "index", pricing.voyage_cost_micros(model, embedded.tokens), moment)
    return None


def unindex(s, article):
    s.execute(delete(Chunk).where(Chunk.article_id == article.id).execution_options(synchronize_session=False))


def index_article(s, app, desk, article, user, moment):
    """Cut the newest published version into passages and embed them. Returns a problem or None.
    An article that isn't live has no passages."""
    unindex(s, article)
    version = article.latest
    if not article.is_live or version is None:
        return None
    model = current_model(s, app, desk)
    made = []
    for piece in chunking.chunk(version.body):
        chunk = Chunk(desk_id=desk.id, article_id=article.id, version_id=version.id, position=piece.position,
                      heading=piece.heading[:300], text=piece.text, tokens=piece.tokens, embed_model=model,
                      created_at=moment)
        chunk.article = article
        s.add(chunk)
        made.append(chunk)
    s.flush()
    return _embed(s, app, desk, user, made, model, moment)


def reindex_desk(s, app, desk, user, moment):
    """Every live article cut and embedded again (after changing the model). Returns a problem or None."""
    problems = [index_article(s, app, desk, article, user, moment) for article in articles.live_articles(s, desk)]
    return next((problem for problem in problems if problem), None)


def waiting(s, desk, model):
    """Passages without a vector of the desk's model."""
    return s.scalars(select(Chunk).where(Chunk.desk_id == desk.id)
                     .where((Chunk.embedding.is_(None)) | (Chunk.embed_model != model)).order_by(Chunk.id)).all()


def embed_waiting(s, app, desk, user, moment):
    model = current_model(s, app, desk)
    return _embed(s, app, desk, user, waiting(s, desk, model), model, moment)


def status(s, app, desk):
    """{"passages", "embedded", "waiting", "articles", "model", "label"} for the pages."""
    model = current_model(s, app, desk)
    total, done = s.execute(
        select(func.count(Chunk.id), func.count(Chunk.embedding).filter(Chunk.embed_model == model))
        .where(Chunk.desk_id == desk.id)).one()
    indexed = s.scalar(select(func.count(func.distinct(Chunk.article_id))).where(Chunk.desk_id == desk.id))
    return {"passages": total, "embedded": done, "waiting": total - done, "articles": indexed,
            "model": model, "label": embeddings.label(model)}


# ---------- Hooks ----------

def on_article_change(s, app, article, what):
    """views/articles.py calls this after a publish or unpublish, and before a delete."""
    from flask import flash, g
    from .dates import utcnow
    if what == "deleted":
        unindex(s, article)
        return
    problem = index_article(s, app, g.desk, article, g.user, utcnow())
    if problem:
        flash(f"Saved, but the passages couldn't be embedded: {problem} Words search still finds them.", "error")


def fill_demo(s, desk, people, moment):
    """The demo's index: every live sample article, with the free practice embedder."""
    from flask import current_app
    app = current_app._get_current_object()
    s.flush()
    for article in s.scalars(select(Article).where(Article.desk_id == desk.id)).all():
        index_article(s, app, desk, article, None, moment)


def init_app(app):
    from . import seed
    from .views import articles as articles_view
    if on_article_change not in articles_view.on_change:
        articles_view.on_change.append(on_article_change)
    if fill_demo not in seed.fillers:
        seed.fillers.append(fill_demo)  # after the articles' filler (articles.py registers on import)
    app.cli.add_command(try_voyage_command)
    app.cli.add_command(reindex_command)


@click.command("try-voyage")
@with_appcontext
def try_voyage_command():
    """Embed one sentence with Voyage, to check VOYAGE_API_KEY (costs a tiny fraction of a cent)."""
    from flask import current_app
    app = current_app._get_current_object()
    if not embeddings.has_voyage(app):
        raise click.ClickException("There is no VOYAGE_API_KEY. Put it in .env first.")
    model = app.config.get("VOYAGE_MODEL") or pricing.DEFAULT_EMBED_MODEL
    try:
        result = embeddings.embedder_for(app, model).embed(["How long does a GCash refund take?"], "query")
    except embeddings.EmbedError as problem:
        raise click.ClickException(problem.message) from problem
    click.echo(f"Voyage works: {model} made a vector of {result.vectors.shape[1]} numbers from {result.tokens} tokens.")


@click.command("reindex")
@with_appcontext
def reindex_command():
    """Cut and embed every live article of the real desk again."""
    from flask import current_app
    from . import db, desks
    from .dates import utcnow
    s = db.session()
    desk = desks.main_desk(s)
    if desk is None:
        raise click.ClickException("There is no desk yet. Run create-owner first.")
    problem = reindex_desk(s, current_app._get_current_object(), desk, None, utcnow())
    s.commit()
    if problem:
        raise click.ClickException(problem)
    found = status(s, current_app._get_current_object(), desk)
    click.echo(f"Indexed {found['articles']} articles: {found['passages']} passages with {found['label']}.")
