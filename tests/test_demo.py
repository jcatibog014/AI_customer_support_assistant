"""Try Demo: a private sample desk per visitor, View As, and clean-up after 24 hours."""
from datetime import timedelta

from sqlalchemy import func, select

from penpal import auth, db, seed
from penpal.dates import utcnow
from penpal.models import ADMIN, AGENT, LEAD, Desk, User

from .conftest import browser, is_logged_in, post, text, words


def test_the_demo_makes_a_desk_and_logs_you_in_as_the_team_lead(app, demo):
    client, user_id = demo
    with app.app_context():
        user = db.session().get(User, user_id)
        assert user.role == LEAD and user.name == seed.VISITOR_NAME
        assert user.desk.is_demo and user.desk.name == seed.SHOP_NAME
    page = words(client.get("/home"))
    assert "Demo" in page and seed.VISITOR_NAME in page


def test_each_visitor_gets_their_own_desk(app, demo):
    _, first = demo
    other = browser(app)
    post(other, "/demo")
    with other.session_transaction() as session:
        second = session["user_id"]
    with app.app_context():
        s = db.session()
        assert s.get(User, first).desk_id != s.get(User, second).desk_id


def test_view_as_switches_the_role(app, demo):
    client, _ = demo
    for role in (AGENT, ADMIN, LEAD):
        response = post(client, "/demo/view-as", {"role": role})
        assert response.status_code == 302
        with client.session_transaction() as session:
            user_id = session["user_id"]
        with app.app_context():
            assert db.session().get(User, user_id).role == role
    assert post(client, "/demo/view-as", {"role": "owner"}).status_code == 400


def test_view_as_is_only_for_the_demo(agent):
    client, _ = agent
    assert post(client, "/demo/view-as", {"role": ADMIN}).status_code == 403


def test_the_demo_cant_change_its_account_or_make_invites(demo):
    client, _ = demo
    assert post(client, "/settings/account", {"action": "account", "name": "Hacker"}).status_code == 403
    post(client, "/demo/view-as", {"role": ADMIN})
    assert post(client, "/settings/team", {"action": "invite", "role": AGENT}).status_code == 403


def test_a_demo_runs_out_after_24_hours_and_is_deleted(app, demo):
    client, user_id = demo
    with app.app_context():
        s = db.session()
        desk = s.get(User, user_id).desk
        desk.demo_expires_at = utcnow() - timedelta(minutes=1)
        s.commit()
    assert not is_logged_in(client)
    with app.app_context():
        s = db.session()
        assert auth.purge_demos(s, utcnow()) == 1
        s.commit()
        assert s.scalar(select(func.count()).select_from(Desk).where(Desk.is_demo.is_(True))) == 0
        assert s.get(User, user_id) is None


def test_the_demo_never_touches_the_real_desk(app, demo):
    with app.app_context():
        s = db.session()
        real = s.scalar(select(Desk).where(Desk.is_demo.is_(False)))
        assert s.scalar(select(func.count()).select_from(User).where(User.desk_id == real.id)) == 0


def test_the_login_page_offers_the_demo(client):
    assert "Try the demo" in text(client.get("/login"))
