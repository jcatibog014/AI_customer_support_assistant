"""Replay and Compare (replays.py, views/replays.py), the prompt versions and top-k:
a ticket drafted again on a hidden copy, never sent, and compared with its draft."""
from sqlalchemy import select

from penpal import assistant, db, insights, llm, replays, review, settings_store, tickets, tools
from penpal.dates import utcnow
from penpal.models import Desk, Draft, ProposedAction, Replay, Ticket, UsageEntry, User

from .conftest import browser, make_app, post, text, words
from .test_assistant import draft_for, shop_app, ticket_id  # noqa: F401 (shop_app is a fixture)
from .test_languages import number_of, team_client

INSTALLMENTS, BROKEN, CHAIR = "Can I pay in installments?", "Placemats arrived broken", "Returning the rattan chair"
V2 = {"prompt_version": "v2", "model": "claude-opus-5-5", "effort": "medium", "top_k": "3"}


def replay_of(app, subject, choice=V2, user_role="agent", client=None, note=""):
    """Replay the main desk's ticket (it needs a draft first). Returns the replay's id."""
    client = client or llm.FakeClaude()
    app.extensions["claude"] = client
    with app.app_context():
        s = db.session()
        ticket = s.get(Ticket, ticket_id(app, subject))
        user = s.scalar(select(User).where(User.role == user_role, User.desk_id == ticket.desk_id))
        replay = replays.start(app, s, s.get(Desk, ticket.desk_id), ticket, user, choice, utcnow(), note)
        return replay.id


def search_hits(call):
    """How many passages each search returned to Claude in this step's messages."""
    counts = []
    for message in call["messages"]:
        for block in message["content"] if isinstance(message["content"], list) else []:
            if block.get("type") == "tool_result" and isinstance(block.get("content"), list):
                counts.append(sum(1 for part in block["content"] if part.get("type") == "search_result"))
    return counts


# ---------- The replay ----------

def test_a_replay_drafts_a_hidden_copy_with_the_chosen_settings(shop_app):
    base_id = draft_for(shop_app, INSTALLMENTS)[0]
    fake = llm.FakeClaude()
    replay_id = replay_of(shop_app, INSTALLMENTS, client=fake)
    assert "lead with the answer" in fake.calls[0]["system"]  # prompts/v2/system.md
    assert all(count <= 3 for count in search_hits(fake.calls[-1])) and search_hits(fake.calls[-1])
    with shop_app.app_context():
        s = db.session()
        replay = s.get(Replay, replay_id)
        original, copy, draft = replay.ticket, replay.copy, replay.draft
        assert replay.base_draft_id == base_id and draft.status == "ready"
        assert (draft.prompt_version, draft.top_k, draft.effort) == ("v2", 3, "medium")
        assert copy.number == -(replays.COPY_BASE + replay.id) and copy.status == "closed"
        assert [m.body for m in copy.messages] == [m.body for m in original.messages]
        # Prompt v2: one cited sentence, no closing line. The ticket's own draft is untouched.
        base = s.get(Draft, base_id)
        assert len(draft.text.split()) < len(base.text.split()) and "If you have more questions" not in draft.text
        assert base.status == "ready" and assistant.latest(s, original).id == base_id


def test_the_copy_is_in_no_list_and_no_page(shop_app):
    draft_for(shop_app, BROKEN)
    replay_id = replay_of(shop_app, BROKEN, {**V2, "prompt_version": "v1"})
    client = team_client(shop_app)
    with shop_app.app_context():
        s = db.session()
        replay = s.get(Replay, replay_id)
        desk, copy = s.get(Desk, replay.desk_id), replay.copy
        assert replay.draft.actions  # the practice agent proposed a replacement on the copy...
        assert copy not in tickets.listing(s, desk, "all") and copy not in tickets.listing(s, desk, "closed")
        assert all(d.ticket_id != copy.id for d in review.queue(s, desk))  # ...which no one is asked to decide
        assert insights.report(s, desk, 30, utcnow()).made == 1  # only the ticket's own draft
        number = copy.number
    assert client.get(f"/tickets/{number}").status_code == 404
    assert "Review" in words(client.get("/review"))


def test_a_replays_past_tickets_leave_out_its_original(shop_app):
    with shop_app.app_context():
        s = db.session()
        ticket = s.get(Ticket, ticket_id(shop_app, "Follow up: HH-10458"))
        first = s.scalar(select(Ticket).where(Ticket.subject == "Delivered daw pero wala naman"))
        # Joy's follow-up has a draft; its replay must see her first ticket, not the follow-up itself.
        number = ticket.number
    draft_for(shop_app, "Follow up: HH-10458")
    replay_id = replay_of(shop_app, "Follow up: HH-10458", {**V2, "top_k": "5"})
    with shop_app.app_context():
        s = db.session()
        replay = s.get(Replay, replay_id)
        ctx = tools.Context(s=s, app=shop_app, desk=s.get(Desk, replay.desk_id), ticket=replay.copy,
                            draft=replay.draft, moment=utcnow())
        output, _ = tools.run(ctx, "past_tickets", {})
        assert first.subject in output.content and f'"number": {number}' not in output.content


def test_a_replays_cost_goes_to_the_ledger_as_a_replay(shop_app):
    draft_for(shop_app, INSTALLMENTS)
    replay_of(shop_app, INSTALLMENTS, client=llm.FakeClaude(practice=False))
    with shop_app.app_context():
        s = db.session()
        assert [row.what for row in s.scalars(select(UsageEntry))] == ["replay"]  # the first draft was free


# ---------- The pages ----------

def test_replay_from_the_lab_and_compare(shop_app):
    draft_for(shop_app, INSTALLMENTS)
    shop_app.extensions["claude"] = llm.FakeClaude()
    client = team_client(shop_app)
    number = number_of(shop_app, INSTALLMENTS)
    assert "Replay and Compare" in words(client.get("/lab"))
    assert "Replay with other settings" in words(client.get(f"/tickets/{number}"))
    page = words(client.get(f"/lab/replays?ticket={number}"))
    assert "New Replay" in page and f"#{number} {INSTALLMENTS}" in page and "No Replays Yet" in page
    response = post(client, "/lab/replays", {"ticket": str(number), **V2, "note": "Is v2 still complete?"})
    assert response.status_code == 302 and "/lab/replays/" in response.headers["Location"]
    page = words(client.get(response.headers["Location"]))
    assert "The Ticket's Draft" in page and "The Replay" in page and "Is v2 still complete?" in page
    assert "Changed" in page and "Prompt Changed v1 v2" in page and "Passages per search Changed 5 3" in page
    assert "What Changed in the Words" in page and "can't be sent" in page
    listing = words(client.get("/lab/replays"))
    assert "Prompt v2 · 3 passages per search" in listing and "Ready" in listing


def test_the_replay_form_checks_each_choice(shop_app):
    draft_for(shop_app, INSTALLMENTS)
    client = team_client(shop_app)
    number = number_of(shop_app, INSTALLMENTS)
    response = post(client, "/lab/replays", {"ticket": str(number), **V2, "model": "gpt", "top_k": "50"})
    assert response.status_code == 400
    page = text(response)
    assert "Choose a model from the list." in page and "Choose a passages per search from the list." in page
    response = post(client, "/lab/replays", {"ticket": str(number_of(shop_app, CHAIR)), **V2})
    assert response.status_code == 400 and "Choose a ticket that has a draft." in text(response)
    with shop_app.app_context():
        assert db.session().scalar(select(Replay)) is None


def test_another_desks_replay_is_not_found(shop_app, tmp_path):
    draft_for(shop_app, INSTALLMENTS)
    replay_id = replay_of(shop_app, INSTALLMENTS)
    demo = browser(shop_app)
    post(demo, "/demo")
    assert demo.get(f"/lab/replays/{replay_id}").status_code == 404


def test_the_demo_has_two_sample_replays(tmp_path):
    app = make_app(tmp_path, DEMO_DRAFTS=True)
    client = browser(app)
    post(client, "/demo")
    with app.app_context():
        s = db.session()
        rows = s.scalars(select(Replay)).all()
        assert len(rows) == 2 and all(r.is_sample and r.draft.status == "ready" and r.base_draft for r in rows)
        assert not s.scalars(select(ProposedAction).where(ProposedAction.ticket_id.in_([r.copy_id for r in rows])
                                                         ).filter(ProposedAction.status != "pending")).all()
        first = rows[0].id
    page = words(client.get("/lab/replays"))
    assert page.count("Sample") >= 2 and "Does prompt v2 keep the answer" in page
    page = words(client.get(f"/lab/replays/{first}"))
    assert "The Ticket's Draft" in page and "Sample" in page


# ---------- Prompt versions ----------

def test_the_desks_prompt_version_is_used_for_new_drafts(shop_app):
    with shop_app.app_context():
        s = db.session()
        settings_store.put(s, s.get(Desk, 1), "prompt_version", "v2")
        s.commit()
    draft_id, fake = draft_for(shop_app, INSTALLMENTS)
    assert "lead with the answer" in fake.calls[0]["system"]
    with shop_app.app_context():
        assert db.session().get(Draft, draft_id).prompt_version == "v2"
    assert set(assistant.PROMPT_VERSIONS) == {"v1", "v2"}
    for version in assistant.PROMPT_VERSIONS:
        assert (assistant.PROMPTS / version / "system.md").is_file()
