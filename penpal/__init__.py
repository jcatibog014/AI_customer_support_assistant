"""Pen Pal: an AI customer support assistant. "Replies written with a partner."

A customer writes in. Pen Pal reads the question, looks things up with TOOLS
(the help articles, the customer, their orders), finds the right passages of
the help articles (RETRIEVAL), and drafts a reply that cites them. A person on
the team checks every draft and approves, edits or rejects it: nothing reaches
a customer without a person's click (HUMAN OVERSIGHT). The Lab measures how
well each part works (EVALUATION).

Flask builds the app inside create_app() (the "app factory" pattern).
Tests call it with their own settings, so each test gets a fresh app and database.
"""
import os
from datetime import timedelta
from pathlib import Path

from flask import Flask, g, render_template
from werkzeug.middleware.proxy_fix import ProxyFix

APP_NAME = "Pen Pal"
TAGLINE = "Replies written with a partner."
DEV_SECRET_KEY = "dev-only-not-secret"
LOCAL_PORT = 5019


def content_security_policy():
    """What the browser may load. Scripts, styles and fonts come only from this site,
    so even if a customer's message had a <script> in it, the browser would refuse to run it."""
    return "; ".join([
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "font-src 'self'",
        "img-src 'self' data:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    on_render = bool(os.environ.get("RENDER"))  # Render sets RENDER=true on its servers
    app.config.from_mapping(
        # Signs the login cookie and the customers' ticket links. Never change it on the live site.
        SECRET_KEY=os.environ.get("SECRET_KEY", DEV_SECRET_KEY),
        # Encrypts the mailbox's app password and the Ticket Tock key (crypto.py). Without it,
        # SECRET_KEY is used. If it changes, the stored ones can't be read: connect them again.
        ENCRYPTION_KEY=os.environ.get("ENCRYPTION_KEY"),
        # Local SQLite file, in the instance/ folder (git ignores it).
        DATABASE=str(Path(app.instance_path) / "penpal.sqlite"),
        # Set on the live site: then we use PostgreSQL (Neon) instead of SQLite.
        DATABASE_URL=os.environ.get("DATABASE_URL"),
        ON_RENDER=on_render,
        BASE_URL=os.environ.get("BASE_URL", f"http://127.0.0.1:{LOCAL_PORT}").rstrip("/"),
        # Claude. Without a key the app runs in practice mode (llm.FakeClaude), clearly labelled.
        ANTHROPIC_API_KEY=os.environ.get("ANTHROPIC_API_KEY", ""),
        # Voyage AI, for embeddings. Without a key, the help articles use the free practice embedder.
        VOYAGE_API_KEY=os.environ.get("VOYAGE_API_KEY", ""),
        VOYAGE_MODEL=os.environ.get("VOYAGE_MODEL", "voyage-4"),
        # The most the whole site may spend on Claude and Voyage in one day (UTC), in US cents.
        DAILY_CAP_CENTS=env_int("DAILY_CAP_CENTS", 100),
        # Real drafts one person may ask for in a day, and one demo visitor.
        USER_DRAFTS_PER_DAY=env_int("USER_DRAFTS_PER_DAY", 30),
        DEMO_DRAFTS_PER_DAY=env_int("DEMO_DRAFTS_PER_DAY", 5),
        # Background work (drafting, indexing) runs in a thread. Tests run it straight away instead.
        RUN_IN_THREAD=True,
        # The login cookie has its own name. Browsers keep cookies per HOST, not per port,
        # and every Flask app calls its cookie "session": the owner's other apps on
        # 127.0.0.1 (ports 5000-5018) would overwrite Pen Pal's login.
        SESSION_COOKIE_NAME="penpal_session",
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=on_render,
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        MAX_CONTENT_LENGTH=5 * 1000 * 1000,
        CSRF_EXEMPT=set(),
    )
    if test_config:
        app.config.update(test_config)
    if app.testing:
        app.config["RUN_IN_THREAD"] = bool(test_config and test_config.get("RUN_IN_THREAD"))
    if on_render:
        # Render's proxy talks HTTPS to the visitor and HTTP to us: believe its X-Forwarded-* headers.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
        if app.config["SECRET_KEY"] == DEV_SECRET_KEY:
            raise RuntimeError("Set the SECRET_KEY environment variable on Render.")
        if not app.config["DATABASE_URL"]:
            raise RuntimeError("Set the DATABASE_URL environment variable on Render (Neon's connection string).")

    from . import audit, auth, db, formatting, seed
    from .models import A_ROLE, ROLE_NAMES
    from .views import articles as articles_view
    from .views import connections, contact, customers, drafts, help, home, lab, settings
    from .views import insights as insights_view
    from .views import evals as evals_view
    from .views import replays as replays_view
    from .views import review as review_view
    from .views import tickets as tickets_view

    db.init_app(app)
    auth.init_app(app)
    audit.init_app(app)
    formatting.init_app(app)
    # auth comes first: its before_request (load_user) must run before the others'.
    for blueprint in (auth.bp, home.bp, tickets_view.bp, drafts.bp, review_view.bp, customers.bp, articles_view.bp,
                      help.bp, contact.bp, lab.bp, evals_view.bp, replays_view.bp, insights_view.bp, settings.bp,
                      connections.bp):
        app.register_blueprint(blueprint)

    from .dates import utcnow
    from . import articles, indexing, shop_samples  # noqa: F401 (shop_samples registers the demo filler)
    indexing.init_app(app)
    from . import assistant, evals
    assistant.init_app(app)  # after indexing: the demo's drafts need the search index
    evals.init_app(app)      # after assistant: the demo's runs judge the drafts people decided
    from . import mail, ticket_tock
    mail.init_app(app)
    ticket_tock.init_app(app)
    connections.init_app(app)
    from . import languages, replays
    languages.init_app(app)
    replays.init_app(app)    # after assistant and review: a replay is compared with a draft made before
    insights_view.init_app(app)  # last: its demo history goes after every other sample
    app.jinja_env.filters["article_summary"] = articles.summary
    from . import shop
    app.jinja_env.filters["pesos"] = shop.pesos
    app.jinja_env.globals.update(
        APP_NAME=APP_NAME, TAGLINE=TAGLINE, now=utcnow, zip=zip, ROLE_NAMES=ROLE_NAMES, A_ROLE=A_ROLE,
        VIEW_AS_CHOICES=[(role, name.split()[0]) for role, name, _ in seed.PEOPLE],
        SETTING_NAMES={"desk_name": "Shop name", "embed_model": "Search embedder", "model": "Claude model", "draft_effort": "Effort for drafts",
                       "helper_effort": "Effort for helpers", "prompt_version": "Prompt for drafts",
                       "agent_refund_limit": "Agent refund limit"},
        has_page=lambda endpoint: endpoint in app.view_functions)

    @app.get("/healthz")
    def healthz():
        return "ok"

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("Content-Security-Policy", content_security_policy())
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if g.get("user") is not None:
            # Pages with customers' details on them are never kept by the browser or a proxy.
            response.headers.setdefault("Cache-Control", "no-store")
        if on_render:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    def error_page(code, message):
        return render_template("error.html", code=code, message=message), code

    @app.errorhandler(400)
    def bad_request(error):
        return error_page(400, error.description or "Something in that request was wrong.")

    @app.errorhandler(403)
    def forbidden(error):
        return error_page(403, error.description or "You can't do that.")

    @app.errorhandler(404)
    def not_found(error):
        return error_page(404, "We couldn't find that. It may have been deleted, or it isn't yours to see.")

    @app.errorhandler(409)
    def conflict(error):
        return error_page(409, error.description or "That can't be done right now.")

    @app.errorhandler(413)
    def too_big(error):
        return error_page(413, "That is too much at once.")

    @app.errorhandler(429)
    def too_many(error):
        return error_page(429, error.description or "Too many tries. Please wait a little and try again.")

    @app.errorhandler(503)
    def not_ready(error):
        return error_page(503, error.description or "Pen Pal isn't ready yet.")

    return app
