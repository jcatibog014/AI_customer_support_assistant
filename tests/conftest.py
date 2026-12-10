import html
import os
import re

import pytest
from sqlalchemy import select

from penpal import auth, create_app, db, desks, seed
from penpal.models import ADMIN, AGENT, LEAD, User

# Tests use a fresh SQLite file per test. To check everything on PostgreSQL
# too, set TEST_DATABASE_URL to an EMPTY Neon branch (its tables are dropped
# and made again for every test, so never point it at the live one).
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

CSRF = "test-csrf-token"
PASSWORD = "correct horse"


@pytest.fixture(autouse=True)
def fast_passwords(monkeypatch):
    """The real password hash is slow on purpose (to slow down guessing). Tests make
    many users, so they use a quick setting of the same kind of hash."""
    from functools import partial

    from werkzeug.security import generate_password_hash

    quick = partial(generate_password_hash, method="pbkdf2:sha256:1000")
    monkeypatch.setattr(auth, "generate_password_hash", quick)
    monkeypatch.setattr(seed, "generate_password_hash", quick)
    monkeypatch.setattr(seed, "_NO_PASSWORD", None)


def make_app(tmp_path, with_desk=True, **config):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test",
        "DATABASE": str(tmp_path / "test.sqlite"),
        "DATABASE_URL": TEST_DATABASE_URL,
        "SERVER_NAME": "localhost",
        "BASE_URL": "http://localhost",
        # Never the real Claude, Voyage or the internet in tests: the practice stand-ins answer instead.
        "ANTHROPIC_API_KEY": "",
        "USE_SIGN_IN": False,      # never this computer's `ant auth login`
        "DEMO_DRAFTS": False,      # the demo's 20 practice drafts take a second: tests that need them turn them on
        "DEMO_EVALS": False,       # the demo's practice eval runs (60 drafts): the eval tests turn them on
        "DEMO_HISTORY": False,     # the demo's last four weeks (24 closed tickets): the Insights tests turn it on
        "VOYAGE_API_KEY": "",
        **config,
    })
    with app.app_context():
        if TEST_DATABASE_URL:
            db.drop_tables()
        db.create_tables()
        if with_desk:
            s = db.session()
            desks.create_desk(s)
            s.commit()
    return app


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


@pytest.fixture
def ctx(app):
    """An app context, for tests that use db.session() directly."""
    with app.app_context():
        yield db.session()


@pytest.fixture
def client(app):
    client = app.test_client()
    # Every POST needs the session's CSRF token. Put a known one in the session.
    with client.session_transaction() as session:
        session["csrf"] = CSRF
    return client


def post(client, url, data=None, **kwargs):
    """POST a form with the right CSRF token, like a real page would."""
    # Logging in or out starts a new session (and a new token), so set it every time.
    with client.session_transaction() as session:
        session["csrf"] = CSRF
    return client.post(url, data={"csrf_token": CSRF, **(data or {})}, **kwargs)


def main_desk_id(app):
    with app.app_context():
        return desks.main_desk(db.session()).id


def make_user(app, name="Maria Santos", email=None, role=AGENT, desk_id=None, **fields):
    """Put a user straight into the database. Returns the id."""
    with app.app_context():
        s = db.session()
        desk = s.get(desks.Desk, desk_id) if desk_id else desks.main_desk(s)
        email = email or f"{name.split()[0].lower()}@example.com"
        user = auth.create_user(s, desk, name, email, PASSWORD, role=role)
        for key, value in fields.items():
            setattr(user, key, value)
        s.commit()
        return user.id


def make_team(app):
    """One of each role on the main desk: {"agent": id, "lead": id, ...}."""
    return {
        "agent": make_user(app, "Ana Reyes", role=AGENT),
        "other_agent": make_user(app, "Carlo Diaz", role=AGENT),
        "lead": make_user(app, "Ben Torres", role=LEAD),
        "admin": make_user(app, "Sam Rivera", role=ADMIN),
    }


def log_in_as(client, user_id):
    """Skip the login form: put the user straight into the session."""
    with client.application.app_context():
        version = db.session().get(User, user_id).session_version
    with client.session_transaction() as session:
        session["user_id"] = user_id
        session["session_version"] = version
        session["csrf"] = CSRF
    return client


def browser(app, user_id=None):
    """A fresh client, logged in as this user if given."""
    client = app.test_client()
    with client.session_transaction() as session:
        session["csrf"] = CSRF
    return log_in_as(client, user_id) if user_id else client


@pytest.fixture
def agent(app):
    """A logged-in Agent. Returns (client, user id)."""
    user_id = make_user(app, "Ana Reyes", role=AGENT)
    return browser(app, user_id), user_id


@pytest.fixture
def lead(app):
    """A logged-in Team Lead. Returns (client, user id)."""
    user_id = make_user(app, "Ben Torres", role=LEAD)
    return browser(app, user_id), user_id


@pytest.fixture
def admin(app):
    """A logged-in Admin. Returns (client, user id)."""
    user_id = make_user(app, "Sam Rivera", role=ADMIN)
    return browser(app, user_id), user_id


@pytest.fixture
def demo(app):
    """A logged-in demo visitor (Try Demo). Returns (client, user id)."""
    client = browser(app)
    response = post(client, "/demo")
    assert response.status_code == 302, response.status_code
    with client.session_transaction() as session:
        user_id = session["user_id"]
    return client, user_id


def is_logged_in(client):
    """The real check: load_user() runs on every request and drops a session that
    is no longer valid, so ask after a request what is left in the cookie."""
    client.get("/settings")
    with client.session_transaction() as session:
        return "user_id" in session


def get_user(app, email):
    with app.app_context():
        return db.session().scalar(select(User).where(User.email == email))


def text(response):
    """A page's words the way a person reads them (&#39; back to ', &amp; to &)."""
    return html.unescape(response.get_data(as_text=True))


def words(response):
    """A page as plain words: no tags, single spaces (for sentences split by <strong> and such)."""
    return " ".join(re.sub(r"<[^>]+>", " ", text(response)).split())
