"""Tickets: Contact Us, the customer's private link, the Inbox, the ticket page, Customers."""
import re

from sqlalchemy import select

from penpal import audit, db, shop_samples, tickets
from penpal.dates import utcnow
from penpal.desks import main_desk
from penpal.models import AuditEvent, Customer, Desk, Ticket, User

from .conftest import browser, make_team, post, text, words

FORM = {"name": "Maria Santos", "email": "maria.santos@example.com", "subject": "Where is my order?",
        "message": "Hi, where is HH-10482?", "order_number": "hh-10482"}


def fill_shop(app):
    """The sample customers, orders and tickets, in the main desk. Returns the team's ids."""
    team = make_team(app)
    with app.app_context():
        s = db.session()
        people = {"agent": s.get(User, team["agent"]), "lead": s.get(User, team["lead"])}
        shop_samples.fill_demo(s, main_desk(s), people, utcnow())
        s.commit()
    return team


def ticket_where(app, **where):
    with app.app_context():
        s = db.session()
        found = s.scalar(select(Ticket).filter_by(**where))
        s.expunge(found)
        return found


def link_of(app, ticket):
    with app.test_request_context():
        return tickets.link(ticket, external=False)


# ---------- Contact Us and the private link ----------

def test_contact_us_makes_a_ticket_and_opens_its_private_link(app, client):
    with app.app_context():
        s = db.session()
        s.add(Customer(desk_id=main_desk(s).id, name="Maria Santos", email="maria.santos@example.com"))
        s.commit()
    response = post(client, "/contact", FORM)
    assert response.status_code == 302 and response.location.startswith("/t/")
    ticket = ticket_where(app, subject="Where is my order?")
    assert ticket.number == 1001 and ticket.channel == "web" and ticket.status == "open"
    assert ticket.order_number == "HH-10482" and ticket.customer_id is not None  # matched by email
    page = client.get(response.location)
    assert page.status_code == 200 and "Hi, where is HH-10482?" in text(page)
    assert page.headers["Cache-Control"] == "no-store" and page.headers["Referrer-Policy"] == "no-referrer"
    assert post(client, "/contact", FORM | {"subject": "Second"}).status_code == 302
    assert ticket_where(app, subject="Second").number == 1002


def test_contact_us_says_what_is_missing(client):
    response = post(client, "/contact", {"name": "", "email": "nope", "subject": "", "message": "",
                                         "order_number": "HH-1"})
    page = text(response)
    assert response.status_code == 400
    assert "Tell us your name." in page and "Write your message." in page and 'value="HH-1"' in page


def test_the_robot_trap_and_the_hourly_limit(app, client):
    assert post(client, "/contact", FORM | {"website": "http://spam.example"}).status_code == 400
    for _ in range(5):
        assert post(client, "/contact", FORM).status_code == 302
    assert post(client, "/contact", FORM).status_code == 429
    with app.app_context():
        assert len(db.session().scalars(select(Ticket)).all()) == 5


def test_a_changed_or_replaced_link_stops_working(app, client):
    post(client, "/contact", FORM)
    ticket = ticket_where(app, number=1001)
    good = link_of(app, ticket)
    assert client.get(good).status_code == 200
    assert client.get(good[:-2] + ("aa" if not good.endswith("aa") else "bb")).status_code == 404
    assert client.get("/t/1001").status_code == 404
    with app.app_context():
        s = db.session()
        s.get(Ticket, ticket.id).link_nonce = "new-nonce"
        s.commit()
    gone = client.get(good)
    assert gone.status_code == 404 and "This Link Doesn't Work" in text(gone)


def test_the_customer_sees_replies_but_never_notes_and_can_write_back(app):
    team = fill_shop(app)
    ticket = ticket_where(app, subject="WHERE IS MY ORDER?? 2 weeks na")
    staff = browser(app, team["agent"])
    post(staff, f"/tickets/{ticket.number}/reply", {"kind": "reply", "body": "We asked J&T to check, Ramon."})
    customer = browser(app)
    page = text(customer.get(link_of(app, ticket)))
    assert "We asked J&amp;T to check, Ramon." in page or "We asked J&T to check, Ramon." in page
    assert "He called too" not in page and "Note for the team" not in page  # the sample note
    assert "We replied. Write back any time." in page
    response = post(customer, link_of(app, ticket), {"message": "Thank you, waiting po."})
    assert response.status_code == 302
    after = ticket_where(app, id=ticket.id)
    assert after.status == "open"  # the customer wrote again: it needs a reply
    assert post(customer, link_of(app, ticket), {"message": " "}).status_code == 400


def test_the_link_page_wears_the_tickets_shop(app, demo):
    client, user_id = demo
    with app.app_context():
        s = db.session()
        desk = s.get(User, user_id).desk
        ticket = s.scalar(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.subject == "Where is my order?"))
        s.expunge(ticket)
    page = text(browser(app).get(link_of(app, ticket)))
    assert "Habi Home" in page and "HH-10482" in page


# ---------- The Inbox and the ticket page ----------

def test_the_inbox_needs_a_login(client):
    assert client.get("/inbox").status_code == 302


def test_the_inbox_lists_open_tickets_oldest_first(app):
    team = fill_shop(app)
    page = text(browser(app, team["agent"]).get("/inbox"))
    assert "Open <span class=\"tab-count\">23</span>" in page
    assert page.index("WHERE IS MY ORDER??") < page.index("Cancel ko sana order ko")
    assert "Do you ship to Batanes?" not in page  # closed
    assert "He called too" not in page  # a note never shows as the snippet


def test_inbox_filters(app):
    team = fill_shop(app)
    client = browser(app, team["agent"])
    assert "Do you ship to Batanes?" in text(client.get("/inbox?status=closed"))
    waiting = text(client.get("/inbox?status=waiting"))
    assert "Voucher HABI200" in waiting and "Where is my order?" not in waiting
    email = words(client.get("/inbox?channel=email"))
    assert "Charged twice on GCash" in email and "Cancel ko sana order ko" not in email
    assert "Ilang araw bago dumating sa Cebu?" in text(client.get("/inbox?q=cebu"))
    assert "Delivered daw pero wala naman" in text(client.get("/inbox?q=HH-10458"))
    by_number = text(client.get("/inbox?status=all&q=%231001"))
    assert "Do you ship to Batanes?" in by_number and "Voucher" not in by_number
    assert "Nothing Found" in text(client.get("/inbox?q=zzzz"))


def test_an_empty_inbox_says_so(agent):
    client, _ = agent
    assert "Nothing Waiting" in text(client.get("/inbox"))
    assert "No Customers Yet" in text(client.get("/customers"))


def test_the_ticket_page_shows_the_thread_and_the_customer(app):
    team = fill_shop(app)
    ticket = ticket_where(app, subject="WHERE IS MY ORDER?? 2 weeks na")
    page = words(browser(app, team["agent"]).get(f"/tickets/{ticket.number}"))
    assert "This is unacceptable" in page and "He called too" in page and "Note for the team" in page
    assert "Ramon Castillo" in page and "HH-10440" in page and "Ticket Tock" in page
    assert "See what the customer sees" in page


def test_an_order_that_isnt_the_customers_isnt_shown_as_theirs(app):
    team = fill_shop(app)
    ticket = ticket_where(app, subject="Status of HH-10482?")  # Dan Uy asks about Maria's order
    page = words(browser(app, team["agent"]).get(f"/tickets/{ticket.number}"))
    assert "No shop customer has the email dan.uy@example.com" in page
    assert "which isn't theirs or doesn't exist" in page
    assert "Quezon City" not in page  # nothing of Maria's


def test_a_reply_is_saved_sent_and_logged(app):
    team = fill_shop(app)
    ticket = ticket_where(app, subject="Where is my order?")
    client = browser(app, team["agent"])
    response = post(client, f"/tickets/{ticket.number}/reply", {"kind": "reply", "body": "It arrives tomorrow."})
    assert response.status_code == 302
    after = ticket_where(app, id=ticket.id)
    assert after.status == "waiting"
    with app.app_context():
        s = db.session()
        message = s.get(Ticket, ticket.id).messages[-1]
        assert (message.kind, message.author_name, message.user_id) == ("reply", "Ana Reyes", team["agent"])
        event = s.scalar(select(AuditEvent).where(AuditEvent.verb == audit.REPLY_SENT))
        assert event.new_value == str(ticket.number) and event.actor_name == "Ana Reyes"


def test_a_note_stays_inside_the_team(app):
    team = fill_shop(app)
    ticket = ticket_where(app, subject="Where is my order?")
    post(browser(app, team["agent"]), f"/tickets/{ticket.number}/reply", {"kind": "note", "body": "Checking J&T."})
    assert ticket_where(app, id=ticket.id).status == "open"
    assert "Checking J&T." not in text(browser(app).get(link_of(app, ticket)))
    with app.app_context():
        assert db.session().scalar(select(AuditEvent).where(AuditEvent.verb == audit.REPLY_SENT)) is None


def test_an_empty_reply_is_refused(app):
    team = fill_shop(app)
    ticket = ticket_where(app, subject="Where is my order?")
    client = browser(app, team["agent"])
    post(client, f"/tickets/{ticket.number}/reply", {"kind": "reply", "body": "   "})
    with app.app_context():
        assert len(db.session().get(Ticket, ticket.id).messages) == 1


def test_close_and_reopen_are_logged(app):
    team = fill_shop(app)
    ticket = ticket_where(app, subject="Where is my order?")
    client = browser(app, team["agent"])
    post(client, f"/tickets/{ticket.number}/status", {"status": "closed"})
    assert ticket_where(app, id=ticket.id).status == "closed"
    post(client, f"/tickets/{ticket.number}/status", {"status": "open"})
    post(client, f"/tickets/{ticket.number}/status", {"status": "deleted"})  # not a status: ignored
    assert ticket_where(app, id=ticket.id).status == "open"
    with app.app_context():
        events = db.session().scalars(select(AuditEvent).where(AuditEvent.verb == audit.TICKET_STATUS)).all()
        assert [(e.old_value, e.new_value) for e in events] == [("open", "closed"), ("closed", "open")]


# ---------- Customers ----------

def test_customers_list_search_and_page(app):
    team = fill_shop(app)
    client = browser(app, team["agent"])
    listing = words(client.get("/customers"))
    assert "Maria Santos" in listing and "Rico Valdez" in listing and "Dan Uy" not in listing
    found = words(client.get("/customers?q=HH-10496"))
    assert "Mark Bautista" in found and "Maria Santos" not in found
    with app.app_context():
        ana = db.session().scalar(select(Customer).where(Customer.name == "Ana Villanueva")).id
    page = words(client.get(f"/customers/{ana}"))
    assert "HH-10431" in page and "HH-10488" in page and "Made to order" in page
    assert "Refunded ₱1,300" in page and "approved by Ana Reyes" in page
    assert "weaving has started" in page  # the daybed's rule, in plain words
    assert "When will my GCash refund arrive?" in page


# ---------- Desks never mix ----------

def test_another_desks_tickets_and_customers_are_not_found(app, demo):
    client, user_id = demo
    team = fill_shop(app)  # the main desk has tickets 1001 to 1025 too
    with app.app_context():
        s = db.session()
        main_customer = s.scalar(select(Customer).where(Customer.desk_id == main_desk(s).id))
        demo_desk = s.get(User, user_id).desk_id
        demo_customer = s.scalar(select(Customer).where(Customer.desk_id == demo_desk)).id
        main_customer_id = main_customer.id
    staff = browser(app, team["agent"])
    assert staff.get(f"/customers/{demo_customer}").status_code == 404
    assert client.get(f"/customers/{main_customer_id}").status_code == 404
    # The same number in the demo desk is the demo's own ticket, never the main desk's.
    with app.app_context():
        s = db.session()
        s.execute(Ticket.__table__.update().where(Ticket.desk_id == main_desk(s).id, Ticket.number == 1010)
                  .values(subject="Main desk only"))
        s.commit()
    assert "Main desk only" not in text(client.get("/tickets/1010"))
    assert client.get("/tickets/9999").status_code == 404


def test_the_demo_has_an_inbox_customers_and_every_link_works(app, demo):
    client, user_id = demo
    inbox = text(client.get("/inbox?status=all"))
    numbers = sorted(set(re.findall(r"/tickets/(\d+)", inbox)))
    assert len(numbers) == len(shop_samples.TICKETS) == 25
    assert "Sample" in inbox
    for number in numbers:
        assert client.get(f"/tickets/{number}").status_code == 200
    assert "Kristine Aquino" in text(client.get("/customers"))
    with app.app_context():
        s = db.session()
        desk = s.get(Desk, s.get(User, user_id).desk_id)
        assert desk.ticket_seq == 1025
        rows = s.scalars(select(Ticket).where(Ticket.desk_id == desk.id)).all()
        assert all(ticket.is_sample for ticket in rows)
        assert {ticket.channel for ticket in rows} == {"web", "email", "tickettock"}
        for ticket in rows:
            s.expunge(ticket)
    for ticket in rows[:3]:
        assert browser(app).get(link_of(app, ticket)).status_code == 200
