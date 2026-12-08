"""Logging in and out, invite links, recovery codes and create-owner."""
import re

from penpal import auth, db, desks, invites
from penpal.dates import utcnow
from penpal.models import ADMIN, AGENT, LEAD, User

from .conftest import PASSWORD, browser, get_user, is_logged_in, make_app, make_user, post, text


def test_the_front_page_sends_you_to_log_in(client):
    response = client.get("/")
    assert response.status_code == 302 and "/login" in response.headers["Location"]


def test_log_in_with_email_and_password(app, client):
    make_user(app, "Maria Santos", email="maria@example.com")
    response = post(client, "/login", {"email": " Maria@Example.com ", "password": PASSWORD})
    assert response.status_code == 302 and response.headers["Location"].endswith("/home")
    assert is_logged_in(client)


def test_a_wrong_password_says_so_without_saying_which_part(app, client):
    make_user(app, "Maria Santos", email="maria@example.com")
    for email, password in (("maria@example.com", "wrong one"), ("nobody@example.com", PASSWORD)):
        response = post(client, "/login", {"email": email, "password": password})
        assert response.status_code == 401
        assert "email or password" in text(response).lower()
    assert not is_logged_in(client)


def test_too_many_wrong_passwords_lock_the_account_for_a_while(app, client):
    make_user(app, "Maria Santos", email="maria@example.com")
    for _ in range(12):
        post(client, "/login", {"email": "maria@example.com", "password": "wrong one"})
    response = post(client, "/login", {"email": "maria@example.com", "password": PASSWORD})
    assert response.status_code == 401 and not is_logged_in(client)


def test_a_switched_off_account_cant_log_in_and_is_logged_out(app):
    user_id = make_user(app, "Maria Santos", email="maria@example.com")
    client = browser(app, user_id)
    with app.app_context():
        s = db.session()
        user = s.get(User, user_id)
        user.is_active = False
        s.commit()
    assert not is_logged_in(client)
    response = post(client, "/login", {"email": "maria@example.com", "password": PASSWORD})
    assert response.status_code == 401


def test_log_out(agent):
    client, _ = agent
    response = post(client, "/logout")
    assert response.status_code == 302 and not is_logged_in(client)


def test_a_form_without_the_csrf_token_is_refused(app, client):
    make_user(app, "Maria Santos", email="maria@example.com")
    response = client.post("/login", data={"email": "maria@example.com", "password": PASSWORD})
    assert response.status_code == 400 and "expired" in text(response)


def test_next_only_goes_to_this_site(app, client):
    make_user(app, "Maria Santos", email="maria@example.com")
    response = post(client, "/login", {"email": "maria@example.com", "password": PASSWORD,
                                       "next": "https://evil.example/home"})
    assert response.headers["Location"].endswith("/home")


def test_pages_need_a_login(client):
    response = client.get("/settings/account")
    assert response.status_code == 302 and "/login?next=" in response.headers["Location"]


def test_logging_in_before_the_owner_exists_says_how_to_set_up(tmp_path):
    app = make_app(tmp_path, with_desk=False)
    client = browser(app)
    response = post(client, "/login", {"email": "a@example.com", "password": PASSWORD})
    assert response.status_code == 503 and "create-owner" in text(response)


def test_create_owner_makes_the_desk_and_an_admin(tmp_path, monkeypatch):
    app = make_app(tmp_path, with_desk=False)
    monkeypatch.setattr(auth, "ask_password", lambda: PASSWORD)
    result = app.test_cli_runner().invoke(args=["create-owner", "--name", "Sam Rivera", "--email", "Sam@Example.com"])
    assert result.exit_code == 0, result.output
    assert "recovery code" in result.output
    owner = get_user(app, "sam@example.com")
    assert owner.role == ADMIN
    with app.app_context():
        assert desks.main_desk(db.session()).id == owner.desk_id
    again = app.test_cli_runner().invoke(args=["create-owner", "--name", "Sam", "--email", "sam@example.com"])
    assert again.exit_code != 0 and "already has an account" in again.output


def make_invite(app, role=AGENT):
    admin_id = make_user(app, "Sam Rivera", role=ADMIN)
    with app.app_context():
        s = db.session()
        token = invites.create(s, desks.main_desk(s), role, s.get(User, admin_id), utcnow())
        s.commit()
    return token


def test_an_invite_link_makes_an_account_with_its_role(app, client):
    token = make_invite(app, LEAD)
    assert "Team Lead" in text(client.get(f"/join/{token}"))
    response = post(client, f"/join/{token}", {"name": "Ben Torres", "email": "ben@example.com",
                                                "password": PASSWORD, "confirm_password": PASSWORD})
    assert response.status_code == 302 and response.headers["Location"].endswith("/recovery-code")
    assert get_user(app, "ben@example.com").role == LEAD
    page = text(client.get("/recovery-code"))
    assert re.search(r"[A-Z0-9]{4}-[A-Z0-9]{4}", page)
    assert client.get("/recovery-code").status_code == 302  # shown only once


def test_an_invite_link_works_only_once(app, client):
    token = make_invite(app)
    form = {"name": "Ben Torres", "email": "ben@example.com", "password": PASSWORD, "confirm_password": PASSWORD}
    post(client, f"/join/{token}", form)
    other = browser(app)
    assert other.get(f"/join/{token}").status_code == 404
    assert post(other, f"/join/{token}", {**form, "email": "carlo@example.com"}).status_code == 404


def test_a_made_up_invite_link_is_not_found(client):
    assert client.get("/join/not-a-real-token").status_code == 404


def test_forgot_password_with_the_recovery_code(app, client):
    user_id = make_user(app, "Maria Santos", email="maria@example.com")
    with app.app_context():
        s = db.session()
        code = auth.new_recovery_code(s.get(User, user_id))
        s.commit()
    new = "a brand new password"
    response = post(client, "/forgot", {"email": "maria@example.com", "code": code.lower(),
                                        "new_password": new, "confirm_password": new})
    assert response.status_code == 302 and is_logged_in(client)
    post(client, "/logout")
    response = post(client, "/forgot", {"email": "maria@example.com", "code": code,
                                        "new_password": new, "confirm_password": new})
    assert response.status_code == 400  # each code works once
    assert post(client, "/login", {"email": "maria@example.com", "password": new}).status_code == 302
