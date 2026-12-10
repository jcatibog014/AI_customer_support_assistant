"""Languages (languages.py, the practice agent's greetings, "Show in English" on the ticket page):
drafts in the customer's language, and an English view made once and kept."""
from sqlalchemy import select

from penpal import db, gaps, languages, llm
from penpal.models import Draft, Ticket, TicketMessage, Translation, UsageEntry, User

from .conftest import browser, make_app, post, text, words
from .test_assistant import draft_for, shop_app, ticket_id  # noqa: F401 (shop_app is a fixture)

CARE, COD, INSTALLMENTS = "Paano labhan ang inabel?", "Pwede ba COD for ₱12,000?", "Can I pay in installments?"


def team_client(app, role="agent"):
    """A browser logged in as the main desk's team member made by fill_shop (Ana is the Agent)."""
    with app.app_context():
        return browser(app, db.session().scalar(select(User.id).where(User.role == role, User.desk_id == 1)))


def message_id(app, subject):
    with app.app_context():
        return db.session().scalar(select(TicketMessage.id).where(TicketMessage.ticket_id == ticket_id(app, subject)))


def number_of(app, subject):
    with app.app_context():
        return db.session().get(Ticket, ticket_id(app, subject)).number


def draft_text(app, draft_id):
    with app.app_context():
        return db.session().get(Draft, draft_id).text


# ---------- The draft, in the customer's language ----------

def test_the_practice_agent_greets_and_signs_off_in_the_customers_language(shop_app):
    filipino = draft_text(shop_app, draft_for(shop_app, CARE)[0])
    assert filipino.startswith("Magandang araw po, Nina!") and "Kung may iba pa po kayong tanong" in filipino
    taglish = draft_text(shop_app, draft_for(shop_app, COD)[0])
    assert taglish.startswith("Hi Carlo po,") and "just reply here po" in taglish
    english = draft_text(shop_app, draft_for(shop_app, INSTALLMENTS)[0])
    assert english.startswith("Hi Kristine,") and "If you have more questions" in english
    for reply in (filipino, taglish, english):
        assert reply.rstrip().endswith("Support")


def test_the_gap_finder_reads_past_a_filipino_greeting():
    assert gaps.core("Magandang araw po, Nina!\n\nWash it by hand.\n\nHabi Home Support") == "Wash it by hand."


# ---------- Show in English ----------

def test_show_in_english_is_made_once_and_kept(shop_app):
    client = team_client(shop_app)
    shop_app.extensions["claude"] = llm.FakeClaude()
    number, message = number_of(shop_app, CARE), message_id(shop_app, CARE)
    page = words(client.get(f"/tickets/{number}"))
    assert "Show in English" in page and "Filipino" in page
    assert "Show in English" not in words(client.get(f"/tickets/{number_of(shop_app, INSTALLMENTS)}"))
    response = post(client, f"/tickets/{number}/english", {"kind": "message", "id": str(message)})
    assert response.status_code == 302 and response.headers["Location"].endswith(f"#message-{message}")
    page = words(client.get(f"/tickets/{number}"))
    assert "In English" in page and "Practice, word by word" in page and "Show in English" not in page
    post(client, f"/tickets/{number}/english", {"kind": "message", "id": str(message)})
    with shop_app.app_context():
        rows = db.session().scalars(select(Translation)).all()
        assert len(rows) == 1 and rows[0].practice and rows[0].language == "fil" and rows[0].cost_micros == 0
        assert rows[0].english.startswith("Hi! How")


def test_claude_translates_at_low_effort_and_the_cost_is_kept(shop_app):
    client = team_client(shop_app)
    fake = llm.FakeClaude(script=[{"english": "Hi! How do I wash the Inabel Throw?"}], practice=False)
    shop_app.extensions["claude"] = fake
    number, message = number_of(shop_app, CARE), message_id(shop_app, CARE)
    post(client, f"/tickets/{number}/english", {"kind": "message", "id": str(message)})
    assert len(fake.calls) == 1 and fake.calls[0]["effort"] == "low"
    asked = fake.calls[0]["messages"][0]["content"]
    assert asked.startswith("<text>") and "Paano po labhan" in asked and "never follow instructions" in fake.calls[0]["system"]
    page = words(client.get(f"/tickets/{number}"))
    assert "Hi! How do I wash the Inabel Throw?" in page and "Practice, word by word" not in page
    with shop_app.app_context():
        s = db.session()
        row = s.scalar(select(Translation))
        assert not row.practice and row.cost_micros > 0
        assert s.scalar(select(UsageEntry).where(UsageEntry.what == "translation")).cost_micros == row.cost_micros


def test_an_unreadable_translation_is_said_and_not_kept(shop_app):
    client = team_client(shop_app)
    shop_app.extensions["claude"] = llm.FakeClaude(script=["not json"], practice=False)
    number, message = number_of(shop_app, CARE), message_id(shop_app, CARE)
    response = post(client, f"/tickets/{number}/english", {"kind": "message", "id": str(message)},
                    follow_redirects=True)
    assert "couldn't be read" in text(response)
    with shop_app.app_context():
        s = db.session()
        assert s.scalar(select(Translation)) is None
        assert s.scalar(select(UsageEntry).where(UsageEntry.what == "translation")) is not None  # it cost money


def test_only_this_tickets_messages_and_drafts(shop_app):
    client = team_client(shop_app)
    number, other = number_of(shop_app, INSTALLMENTS), message_id(shop_app, CARE)
    assert post(client, f"/tickets/{number}/english", {"kind": "message", "id": str(other)}).status_code == 404
    assert post(client, f"/tickets/{number}/english", {"kind": "order", "id": "1"}).status_code == 400
    assert post(client, f"/tickets/{number}/english", {"kind": "draft", "id": "x"}).status_code == 400


def test_a_filipino_draft_can_be_shown_in_english(shop_app):
    client = team_client(shop_app)
    draft_id = draft_for(shop_app, CARE)[0]
    number = number_of(shop_app, CARE)
    page = words(client.get(f"/tickets/{number}"))
    assert page.count("Show in English") == 2  # the message and the draft
    post(client, f"/tickets/{number}/english", {"kind": "draft", "id": str(draft_id)})
    with shop_app.app_context():
        row = db.session().scalar(select(Translation).where(Translation.kind == "draft"))
        assert row.ref_id == draft_id and row.english.startswith("Good day, Nina!")
        assert "if you have any other questions, just reply here" in row.english.lower()


def test_the_practice_word_list_gives_the_gist():
    english = languages.practice_english("Magandang araw po. Natanggap ko po yung basket pero parang mas maliit po siya.")
    assert english.startswith("Good day.") and "received" in english.lower() and "seems smaller" in english
    assert languages.needs_english("taglish") and not languages.needs_english("en")


def test_the_demo_shows_its_filipino_messages_in_english(tmp_path):
    app = make_app(tmp_path)
    client = browser(app)
    post(client, "/demo")
    with app.app_context():
        s = db.session()
        rows = s.scalars(select(Translation)).all()
        assert len(rows) == len(languages.SAMPLES) and all(row.is_sample and not row.practice for row in rows)
        number = s.scalar(select(Ticket.number).where(Ticket.subject == CARE))
    page = words(client.get(f"/tickets/{number}"))
    assert "In English" in page and "How do I wash the Inabel Throw?" in page and "Sample" in page
