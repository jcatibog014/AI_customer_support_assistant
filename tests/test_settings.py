"""Settings: each page, who may open it, and every save."""
import pytest

from penpal import db, settings_store
from penpal.desks import main_desk
from penpal.models import AGENT, LEAD, User

from .conftest import PASSWORD, browser, get_user, is_logged_in, make_user, post, text, words


@pytest.mark.parametrize("name, agent_sees, lead_sees, admin_sees", [
    ("account", True, True, True), ("preferences", True, True, True), ("desk", True, True, True),
    ("team", False, False, True), ("history", False, True, True), ("usage", True, True, True),
])
def test_who_may_open_each_page(app, name, agent_sees, lead_sees, admin_sees):
    from .conftest import make_team
    team = make_team(app)
    for role, sees in (("agent", agent_sees), ("lead", lead_sees), ("admin", admin_sees)):
        status = browser(app, team[role]).get(f"/settings/{name}").status_code
        assert status == (200 if sees else 404), (name, role, status)


def test_the_menu_shows_only_your_pages(agent):
    client, _ = agent
    page = text(client.get("/settings/account"))
    assert "Preferences" in page and "/settings/team" not in page and "/settings/history" not in page


def test_change_your_name(agent, app):
    client, user_id = agent
    response = post(client, "/settings/account", {"action": "account", "name": "  Ana  Reyes-Cruz "})
    assert response.status_code == 302
    with app.app_context():
        assert db.session().get(User, user_id).name == "Ana Reyes-Cruz"
    assert post(client, "/settings/account", {"action": "account", "name": ""}).status_code == 400


def test_change_your_time_zone(agent, app):
    client, user_id = agent
    post(client, "/settings/preferences", {"action": "preferences", "time_zone": "Asia/Tokyo"})
    with app.app_context():
        assert db.session().get(User, user_id).time_zone == "Asia/Tokyo"
    assert post(client, "/settings/preferences", {"action": "preferences", "time_zone": "Mars/Base"}).status_code == 400


def test_the_theme_choice_is_on_the_preferences_page(agent):
    client, _ = agent
    assert "data-theme-settings" in text(client.get("/settings/preferences"))


def test_change_your_password_logs_out_other_devices(app, agent):
    client, user_id = agent
    other_device = browser(app, user_id)
    new = "another good password"
    response = post(client, "/settings/account", {"action": "password", "current_password": PASSWORD,
                                                  "new_password": new, "confirm_password": new})
    assert response.status_code == 302
    assert is_logged_in(client) and not is_logged_in(other_device)
    wrong = post(client, "/settings/account", {"action": "password", "current_password": "nope",
                                               "new_password": new, "confirm_password": new})
    assert wrong.status_code == 400


def test_the_desk_page_shows_the_model_and_only_admins_change_it(app, admin, agent):
    agent_client, _ = agent
    page = words(agent_client.get("/settings/desk"))
    assert "Claude model" in page or "Model" in page
    form = {"action": "desk", "desk_name": "Habi Home", "model": "claude-opus-5-5", "draft_effort": "high", "helper_effort": "low",
            "prompt_version": "v2", "agent_refund_limit": "2,500"}
    assert post(agent_client, "/settings/desk", form).status_code == 403
    admin_client, _ = admin
    assert post(admin_client, "/settings/desk", form).status_code == 302
    with app.app_context():
        s = db.session()
        desk = main_desk(s)
        assert settings_store.get(s, desk, "draft_effort") == "high"
        assert settings_store.get(s, desk, "prompt_version") == "v2"
        assert settings_store.get_int(s, desk, "agent_refund_limit") == 2500
        assert desk.name == "Habi Home"
    history = words(admin_client.get("/settings/history"))
    assert "Effort for drafts" in history and "Agent refund limit" in history


def test_the_desk_form_checks_each_choice(admin):
    client, _ = admin
    response = post(client, "/settings/desk", {"action": "desk", "model": "gpt", "draft_effort": "max",
                                               "helper_effort": "low", "prompt_version": "v9",
                                               "agent_refund_limit": "-5"})
    assert response.status_code == 400
    page = text(response)
    assert "Choose a model from the list." in page and "Choose an effort level" in page and "whole number" in page
    assert "Choose a prompt version from the list." in page


def test_admins_make_invite_links_and_change_roles(app, admin):
    client, admin_id = admin
    response = post(client, "/settings/team", {"action": "invite", "role": LEAD})
    assert response.status_code == 302 and "/join/" in response.headers["Location"].replace("%2F", "/")
    other = make_user(app, "Carlo Diaz", role=AGENT)
    post(client, "/settings/team", {"action": "role", "user_id": other, "role": LEAD})
    assert get_user(app, "carlo@example.com").role == LEAD
    assert post(client, "/settings/team", {"action": "role", "user_id": admin_id, "role": AGENT}).status_code == 403


def test_switching_someone_off_logs_them_out(app, admin):
    client, _ = admin
    other = make_user(app, "Carlo Diaz", role=AGENT)
    their_browser = browser(app, other)
    post(client, "/settings/team", {"action": "switch", "user_id": other, "active": "0"})
    assert not is_logged_in(their_browser)
    assert not get_user(app, "carlo@example.com").is_active


def test_a_person_from_another_desk_is_not_found(app, admin):
    from penpal import desks
    client, _ = admin
    with app.app_context():
        s = db.session()
        other_desk = desks.create_desk(s, name="Other")
        s.commit()
        other_desk_id = other_desk.id
    stranger = make_user(app, "Zed Cruz", desk_id=other_desk_id)
    assert post(client, "/settings/team", {"action": "role", "user_id": stranger, "role": LEAD}).status_code == 404


def test_usage_shows_drafts_left_today(agent):
    client, _ = agent
    page = words(client.get("/settings/usage"))
    assert "practice mode" in page.lower() or "drafts" in page.lower()
