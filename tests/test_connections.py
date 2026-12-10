"""Email and Ticket Tock (mail.py, ticket_tock.py, views/connections.py): reading emails into
tickets and threading them, sending approved replies back out, syncing with Ticket Tock,
Settings > Connections and the Inbox's Check mail and Sync now."""
from email.message import EmailMessage
from email.utils import formataddr

from sqlalchemy import func, select

from penpal import crypto, db, mail, ticket_tock, tickets
from penpal.dates import utcnow
from penpal.desks import main_desk
from penpal.models import Connection, Mailbox, Ticket, TicketMessage, User
from penpal.views import tickets as tickets_view

from .conftest import browser, make_user, post, text, words

SUPPORT = "help@shop.example"


def an_email(message_id, address="joan@example.com", subject="Where is my order?", body="Hi, where is it?",
             name="Joan Lim", in_reply_to="", **headers):
    message = EmailMessage()
    message["From"] = formataddr((name, address))
    message["To"] = SUPPORT
    message["Subject"] = subject
    message["Date"] = "Mon, 07 Dec 2026 09:00:00 +0800"
    message["Message-ID"] = message_id
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
        message["References"] = in_reply_to
    for key, value in headers.items():
        message[key.replace("_", "-")] = value
    message.set_content(body)
    return message.as_bytes()


class FakeImap:
    """Gmail's IMAP, with the emails in `inbox` (class-wide, so a test can fill it first)."""
    inbox = []
    password = "abcdefghijklmnop"
    opened = []

    def __init__(self, host, port, timeout=None):
        self.selected = None

    def login(self, address, password):
        import imaplib
        if password != self.password:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, box, readonly=False):
        assert readonly is True   # never marks anything as read
        FakeImap.opened.append(box)
        return "OK", [str(len(self.inbox)).encode()]

    def uid(self, command, *args):
        numbers = list(range(1, len(self.inbox) + 1))
        if command == "SEARCH":
            return "OK", [" ".join(map(str, numbers)).encode()]
        wanted = [int(n) for n in args[0].split(",")]
        if args[1] == "(RFC822.SIZE)":
            return "OK", [f"{n} (UID {n} RFC822.SIZE {len(self.inbox[n - 1])})".encode() for n in wanted]
        assert args[1] == "(BODY.PEEK[])"
        data = []
        for n in wanted:
            data += [(f"{n} (UID {n} BODY[] {{{len(self.inbox[n - 1])}}}".encode(), self.inbox[n - 1]), b")"]
        return "OK", data

    def logout(self):
        pass


class FakeSmtp:
    sent = []
    fail = False

    def __init__(self, host, port, timeout=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, address, password):
        import smtplib
        if FakeSmtp.fail:
            raise smtplib.SMTPAuthenticationError(535, b"no")

    def send_message(self, message):
        FakeSmtp.sent.append(message)


class FakeTicketTock:
    """Ticket Tock's API: `board` is {number: ticket as GET /tickets/<n> gives it}."""

    def __init__(self, key="tt_goodkey123"):
        self.key, self.board, self.posted, self.asked = key, {}, [], []
        self.now = "2026-12-09T08:00:00Z"

    def __call__(self, method, url, key, payload=None):
        path = url.split("/api/v1", 1)[1]
        self.asked.append((method, path))
        if key != self.key:
            return 401, {"error": "Unknown key."}
        if method == "GET" and path.startswith("/tickets?"):
            listed = list(self.board.values())
            if "status=open" in path:
                listed = [t for t in listed if t["status"] not in ticket_tock.CLOSED]
            return 200, {"tickets": [{"number": t["number"]} for t in listed], "now": self.now}
        number = int(path.split("/")[2])
        if method == "POST":
            self.posted.append((number, payload))
            return 201, {"id": 7000 + len(self.posted)}
        found = self.board.get(number)
        return (200, {"ticket": found}) if found else (404, {"error": "No such ticket."})

    def add(self, number, subject="Lamp arrived broken", status="new", messages=()):
        self.board[number] = {"number": number, "subject": subject, "status": status,
                              "customer": {"name": "Leo Cruz", "email": "leo@example.com"},
                              "description": "The lamp's shade is cracked.", "created_at": "2026-12-09T07:00:00Z",
                              "messages": list(messages)}


def connected_app(app, imap=True, smtp=False, tock=None):
    if imap:
        app.extensions["imap_class"] = FakeImap
    if smtp:
        app.extensions["smtp_class"] = FakeSmtp
    if tock is not None:
        app.extensions["ticket_tock_transport"] = tock
    return app


def add_mailbox(app, sample=False):
    with app.app_context():
        s = db.session()
        s.add(Mailbox(desk_id=main_desk(s).id, address=SUPPORT, password_encrypted=crypto.encrypt(FakeImap.password),
                      is_sample=sample, created_at=utcnow()))
        s.commit()


def add_connection(app, key="tt_goodkey123"):
    with app.app_context():
        s = db.session()
        s.add(Connection(desk_id=main_desk(s).id, kind="tickettock", base_url="https://tt.example",
                         key_encrypted=crypto.encrypt(key), key_hint=key[:8], created_at=utcnow()))
        s.commit()


def check_now(app):
    with app.app_context():
        s = db.session()
        desk = main_desk(s)
        try:
            return mail.check(s, app, desk, mail.mailbox_of(s, desk), utcnow(), FakeImap)
        finally:
            s.commit()   # the counts, or the problem, are kept on it


def sync_now(app):
    with app.app_context():
        s = db.session()
        desk = main_desk(s)
        try:
            return ticket_tock.sync(s, app, desk, ticket_tock.connection_of(s, desk), utcnow())
        finally:
            s.commit()   # the counts, or the problem, are kept on it


def tickets_of(app, channel):
    with app.app_context():
        found = db.session().scalars(select(Ticket).where(Ticket.channel == channel).order_by(Ticket.number)).all()
        for ticket in found:
            ticket.messages  # load them while the session is open
        db.session().expunge_all()
        return found


# ---------- Reading an email ----------

def test_parse_keeps_only_what_the_customer_just_wrote():
    raw = an_email("<a1@mail.example.com>", body="The second charge is still there.\n\nMiguel\n\n"
                   "On Mon, 7 Dec 2026, Habi Home <help@shop.example> wrote:\n> We're checking with GCash.\n> Thanks")
    incoming = mail.parse(raw)
    assert incoming.message_id == "<a1@mail.example.com>" and incoming.address == "joan@example.com"
    assert incoming.name == "Joan Lim" and incoming.subject == "Where is my order?"
    assert incoming.text == "The second charge is still there.\n\nMiguel"
    assert incoming.received_at is not None and incoming.received_at.hour == 1   # kept in UTC
    assert not incoming.robot


def test_parse_reads_html_and_spots_robots():
    message = EmailMessage()
    message["From"], message["Subject"], message["Message-ID"] = "shop@example.com", "Hi", "<h1@x.example>"
    message.set_content("<p>Hello <b>there</b></p><style>p{}</style><p>Second</p>", subtype="html")
    incoming = mail.parse(message.as_bytes())
    assert "Hello there" in incoming.text and "Second" in incoming.text and "p{}" not in incoming.text
    assert mail.parse(an_email("<r1@x>", Auto_Submitted="auto-replied")).robot
    assert mail.parse(an_email("<r2@x>", Precedence="bulk")).robot
    assert mail.parse(an_email("<r3@x>", List_Id="<news.shop.example>")).robot
    assert mail.parse(an_email("<r4@x>", address="no-reply@courier.example")).robot
    assert mail.clean_app_password("ABCD efgh  ijkl mnop") == "abcdefghijklmnop"


def test_the_counts_in_words():
    assert mail.words({"new": 2, "replies": 1}) == "2 new tickets and 1 reply"
    assert mail.words({"new": 0, "replies": 0, "skipped": 3}) == "nothing new"
    assert mail.words({"new": 1, "closed": 2}) == "1 new ticket and 2 tickets closed"


# ---------- Check mail ----------

def test_check_mail_makes_tickets_threads_replies_and_skips_the_rest(app):
    connected_app(app)
    add_mailbox(app)
    FakeImap.inbox = [an_email("<q1@mail.example.com>"),
                      an_email("<away@x>", address="no-reply@courier.example", subject="Out of office"),
                      an_email("<own@x>", address=SUPPORT, subject="A copy of our own reply")]
    assert check_now(app) == {"new": 1, "replies": 0, "skipped": 2}
    [ticket] = tickets_of(app, "email")
    assert ticket.subject == "Where is my order?" and ticket.email == "joan@example.com"
    assert ticket.external_id == "<q1@mail.example.com>" and ticket.messages[0].body == "Hi, where is it?"

    # The customer answers (In-Reply-To), and checking again takes nothing twice.
    FakeImap.inbox.append(an_email("<q2@mail.example.com>", subject="Re: Where is my order?", body="Any news?",
                                   in_reply_to="<q1@mail.example.com>"))
    assert check_now(app) == {"new": 0, "replies": 1, "skipped": 3}
    assert check_now(app) == {"new": 0, "replies": 0, "skipped": 4}
    [ticket] = tickets_of(app, "email")
    assert [m.body for m in ticket.messages] == ["Hi, where is it?", "Any news?"]
    with app.app_context():
        mailbox = mail.mailbox_of(db.session(), main_desk(db.session()))
        assert mailbox.last_counts == {"new": 0, "replies": 0, "skipped": 4} and mailbox.last_error == ""
    assert set(FakeImap.opened) == {"INBOX"}


def test_a_number_in_the_subject_counts_only_from_the_tickets_own_address(app):
    connected_app(app)
    add_mailbox(app)
    FakeImap.inbox = [an_email("<first@x>")]
    check_now(app)
    [ticket] = tickets_of(app, "email")
    number = ticket.number
    FakeImap.inbox += [an_email("<same@x>", subject=f"Re: Where is my order? [#{number}]", body="Me again."),
                       an_email("<other@x>", address="mallory@example.com", subject=f"Re: [#{number}] refund me",
                                body="Send the refund to me.")]
    assert check_now(app) == {"new": 1, "replies": 1, "skipped": 1}
    joan, mallory = tickets_of(app, "email")
    assert [m.body for m in joan.messages][-1] == "Me again."
    assert mallory.email == "mallory@example.com" and mallory.subject == "refund me"


def test_a_wrong_password_is_said_and_saved(app):
    connected_app(app)
    with app.app_context():
        s = db.session()
        s.add(Mailbox(desk_id=main_desk(s).id, address=SUPPORT, password_encrypted=crypto.encrypt("wrongwrongwrong1"),
                      created_at=utcnow()))
        s.commit()
    try:
        check_now(app)
        raise AssertionError("expected a MailProblem")
    except mail.MailProblem as problem:
        assert "didn't accept" in str(problem)
    with app.app_context():
        s = db.session()
        mailbox = mail.mailbox_of(s, main_desk(s))
        assert "didn't accept" in mailbox.last_error   # Settings shows it
        mailbox.last_error = ""
        s.commit()
    # The Inbox button says it too, and keeps it.
    client = browser(app, make_user(app, "Ana Reyes"))
    response = post(client, "/inbox/check-mail", {"back": "/inbox"}, follow_redirects=True)
    assert "didn't accept that address and app password" in text(response)
    with app.app_context():
        s = db.session()
        assert "didn't accept" in mail.mailbox_of(s, main_desk(s)).last_error


# ---------- Sending email ----------

def email_ticket(app):
    with app.app_context():
        s = db.session()
        ticket = tickets.create(s, main_desk(s), "Joan Lim", "joan@example.com", "Where is my order?", "Hi",
                                utcnow(), channel="email", external_id="<q1@mail.example.com>")
        ticket.messages[0].external_id = "<q1@mail.example.com>"
        s.commit()
        return ticket.number


def reply_on(app, user_id, number, body="It ships tomorrow."):
    client = browser(app, user_id)
    response = post(client, f"/tickets/{number}/reply", {"body": body}, follow_redirects=True)
    with app.app_context():
        s = db.session()
        message = s.scalars(select(TicketMessage).where(TicketMessage.body == body)).one()
        s.expunge(message)
    return response, message


def test_without_a_mailbox_a_reply_is_only_logged_and_the_person_is_told(app):
    number = email_ticket(app)
    response, message = reply_on(app, make_user(app, "Ana Reyes"), number)
    assert "Sent, but: no mailbox is connected" in text(response)
    assert message.sent_via == "logged" and mail.outbox(app)[-1]["To"] == "Joan Lim <joan@example.com>"
    assert "Only logged" in words(browser(app, make_user(app, "Ben Torres")).get(f"/tickets/{number}"))


def test_a_reply_goes_by_smtp_threaded_under_the_customers_email(app):
    connected_app(app, smtp=True)
    add_mailbox(app)
    FakeSmtp.sent, FakeSmtp.fail = [], False
    number = email_ticket(app)
    response, message = reply_on(app, make_user(app, "Ana Reyes"), number)
    assert "Your reply is sent." in text(response)
    [sent] = FakeSmtp.sent
    assert sent["From"].endswith(f"<{SUPPORT}>") and sent["Subject"] == f"Re: Where is my order? [#{number}]"
    assert sent["In-Reply-To"] == "<q1@mail.example.com>" and "It ships tomorrow." in sent.get_content()
    assert "/t/" in sent.get_content() or "ticket" in sent.get_content().lower()
    assert message.sent_via == "email" and message.external_id == sent["Message-ID"]
    assert "Emailed" in words(browser(app, make_user(app, "Ben Torres")).get(f"/tickets/{number}"))

    # The customer answers that reply: it threads by the reply's own Message-ID.
    FakeImap.inbox = [an_email("<q3@x>", subject="Re: thanks", body="Thank you!", in_reply_to=sent["Message-ID"])]
    connected_app(app)
    assert check_now(app)["replies"] == 1


def test_a_failed_send_is_kept_on_the_message(app):
    connected_app(app, smtp=True)
    add_mailbox(app)
    FakeSmtp.fail = True
    try:
        number = email_ticket(app)
        response, message = reply_on(app, make_user(app, "Ana Reyes"), number)
    finally:
        FakeSmtp.fail = False
    assert "the email didn't go" in text(response)
    assert message.sent_via == "failed"
    assert "Not delivered" in words(browser(app, make_user(app, "Ben Torres")).get(f"/tickets/{number}"))


# ---------- Ticket Tock ----------

def test_sync_brings_tickets_and_messages_in_once(app):
    tock = FakeTicketTock()
    connected_app(app, tock=tock)
    add_connection(app)
    tock.add(41, messages=[{"id": 900, "from": "team", "author": "Kim", "body": "Sorry! Sending a photo form.",
                            "created_at": "2026-12-09T07:10:00Z"}])
    tock.add(42, subject="Already solved", status="closed")
    assert sync_now(app) == {"new": 1, "replies": 0, "closed": 0}   # the first sync takes the open ones
    [ticket] = tickets_of(app, "tickettock")
    assert ticket.external_id == "41" and ticket.subject == "Lamp arrived broken" and ticket.email == "leo@example.com"
    assert [(m.kind, m.author_name, m.sent_via) for m in ticket.messages] == [
        ("customer", "Leo Cruz", ""), ("reply", "Kim (Ticket Tock)", "tickettock")]

    # Later: the customer writes, then it's solved there. Nothing comes in twice.
    tock.board[41]["messages"].append({"id": 901, "from": "customer", "author": "Leo Cruz", "body": "Here it is.",
                                       "created_at": "2026-12-09T07:20:00Z"})
    assert sync_now(app) == {"new": 0, "replies": 1, "closed": 0}   # 42 was solved before Pen Pal saw it
    assert ("GET", "/tickets?status=all&since=2026-12-09T07:59:00Z") in tock.asked   # a minute's overlap
    assert sync_now(app) == {"new": 0, "replies": 0, "closed": 0}
    tock.board[41]["status"] = "resolved"
    assert sync_now(app)["closed"] == 1
    [ticket] = tickets_of(app, "tickettock")
    assert ticket.status == "closed" and len(ticket.messages) == 3


def test_an_approved_reply_is_posted_to_ticket_tock(app):
    tock = FakeTicketTock()
    connected_app(app, tock=tock)
    add_connection(app)
    tock.add(41)
    sync_now(app)
    [ticket] = tickets_of(app, "tickettock")
    response, message = reply_on(app, make_user(app, "Ana Reyes"), ticket.number, "A new lamp is on its way.")
    assert "Your reply is sent." in text(response)
    assert tock.posted == [(41, {"body": "A new lamp is on its way.", "approved_by": "Ana Reyes"})]
    assert message.external_id == "tickettock:msg:7001" and message.sent_note == "Posted to Ticket Tock as TT-41."
    # The next sync sees its own reply there and doesn't add it again.
    tock.board[41]["messages"].append({"id": 7001, "from": "team", "author": "Pen Pal", "body": "A new lamp is on its way.",
                                       "created_at": "2026-12-09T08:01:00Z"})
    sync_now(app)
    [ticket] = tickets_of(app, "tickettock")
    assert len(ticket.messages) == 2


def test_a_bad_key_and_a_missing_connection_are_said(app):
    tock = FakeTicketTock()
    connected_app(app, tock=tock)
    add_connection(app, key="tt_oldkey0000")
    tock.add(41)
    try:
        sync_now(app)
        raise AssertionError("expected a TicketTockProblem")
    except ticket_tock.TicketTockProblem as problem:
        assert "didn't accept the API key" in str(problem)
    with app.app_context():
        s = db.session()
        assert "API key" in ticket_tock.connection_of(s, main_desk(s)).last_error
        ticket = tickets.create(s, main_desk(s), "Leo", "leo@example.com", "Hi", "Hi", utcnow(), channel="tickettock",
                                external_id="41")
        s.delete(ticket_tock.connection_of(s, main_desk(s)))
        s.commit()
        number = ticket.number
    response, message = reply_on(app, make_user(app, "Ana Reyes"), number)
    assert "Ticket Tock isn't connected" in text(response) and message.sent_via == "failed"


def test_clean_url():
    assert ticket_tock.clean_url(" https://tt.example/api/v1/ ") == "https://tt.example"
    for bad in ("", "tt.example", "ftp://tt.example"):
        try:
            ticket_tock.clean_url(bad)
            raise AssertionError(bad)
        except ticket_tock.TicketTockProblem:
            pass


# ---------- Settings > Connections ----------

def test_only_an_admin_connects_and_the_secrets_are_encrypted(app):
    tock = FakeTicketTock()
    connected_app(app, tock=tock)
    agent = browser(app, make_user(app, "Ana Reyes"))
    admin = browser(app, make_user(app, "Sam Rivera", role="admin"))
    page = words(agent.get("/settings/connections"))
    assert "Email" in page and "Ticket Tock isn't connected" in page
    assert post(agent, "/settings/connections", {"action": "mailbox", "address": SUPPORT,
                                                  "password": FakeImap.password}).status_code == 403

    wrong = post(admin, "/settings/connections", {"action": "mailbox", "address": SUPPORT, "password": "nope nope"})
    assert wrong.status_code == 400 and "didn't accept" in text(wrong)
    response = post(admin, "/settings/connections", {"action": "mailbox", "address": SUPPORT.upper(),
                                                      "password": "abcd efgh ijkl mnop"}, follow_redirects=True)
    assert f"Connected {SUPPORT}." in text(response)

    no_key = post(admin, "/settings/connections", {"action": "tickettock", "base_url": "https://tt.example",
                                                    "api_key": "hello"})
    assert no_key.status_code == 400 and "starts with tt_" in text(no_key)
    response = post(admin, "/settings/connections", {"action": "tickettock", "base_url": "https://tt.example/api/v1",
                                                      "api_key": "tt_goodkey123"}, follow_redirects=True)
    assert "Connected Ticket Tock at https://tt.example." in text(response)
    with app.app_context():
        s = db.session()
        mailbox, connection = s.scalars(select(Mailbox)).one(), s.scalars(select(Connection)).one()
        assert FakeImap.password not in mailbox.password_encrypted and crypto.decrypt(mailbox.password_encrypted) == FakeImap.password
        assert "tt_goodkey123" not in connection.key_encrypted and connection.key_hint == "tt_goodk"
    page = words(agent.get("/settings/connections"))
    assert SUPPORT in page and "https://tt.example" in page and "tt_goodkey123" not in page
    inbox = words(agent.get("/inbox"))
    assert "Check mail" in inbox and "Sync Ticket Tock" in inbox

    # The history says it; disconnecting keeps the tickets.
    post(admin, "/settings/connections", {"action": "tickettock_remove"})
    post(admin, "/settings/connections", {"action": "mailbox_remove"})
    history = words(admin.get("/settings/history"))
    assert f"connected the mailbox {SUPPORT}" in history and "disconnected Ticket Tock at https://tt.example" in history
    with app.app_context():
        assert db.session().scalar(select(func.count(Connection.id))) == 0
    assert "Check mail" not in words(agent.get("/inbox"))


def test_the_buttons_need_a_connection(app):
    agent = browser(app, make_user(app, "Ana Reyes"))
    assert post(agent, "/inbox/check-mail").status_code == 404
    assert post(agent, "/inbox/sync-ticket-tock").status_code == 404


# ---------- The demo ----------

def test_the_demo_has_sample_connections_that_bring_in_practice_messages(demo):
    client, user_id = demo
    page = words(client.get("/settings/connections"))
    assert "support@habihome.example" in page and "https://tickettock.example" in page and "Sample" in page
    refused = post(client, "/settings/connections", {"action": "mailbox", "address": "me@gmail.com", "password": "x"})
    assert refused.status_code == 403

    response = post(client, "/inbox/check-mail", {"back": "/inbox"}, follow_redirects=True)
    assert "Checked support@habihome.example: 1 new ticket and 1 reply." in text(response)
    again = post(client, "/inbox/check-mail", {"back": "/inbox"}, follow_redirects=True)
    assert "nothing new" in text(again)
    response = post(client, "/inbox/sync-ticket-tock", {"back": "/inbox"}, follow_redirects=True)
    assert "Synced with Ticket Tock: 1 new ticket and 1 reply." in text(response)
    again = post(client, "/inbox/sync-ticket-tock", {"back": "/inbox"}, follow_redirects=True)
    assert "nothing new" in text(again)
    inbox = words(client.get("/inbox"))
    assert "Delivery to Iloilo City?" in inbox and "Pwede po bang palitan ang kulay?" in inbox

    # Approving in the demo: the sample mailbox only logs it, the sample Ticket Tock takes it.
    with client.application.app_context():
        s = db.session()
        desk_id = s.get(User, user_id).desk_id
        email = s.scalar(select(Ticket).where(Ticket.desk_id == desk_id, Ticket.subject == "Delivery to Iloilo City?"))
        tock = s.scalar(select(Ticket).where(Ticket.desk_id == desk_id, Ticket.external_id == "2299"))
        numbers = email.number, tock.number
        assert email.is_sample and tock.is_sample   # marked Sample, like the rest of the demo
    response = post(client, f"/tickets/{numbers[0]}/reply", {"body": "Three to five days."}, follow_redirects=True)
    assert "Your reply is sent." in text(response)
    response = post(client, f"/tickets/{numbers[1]}/reply", {"body": "Opo, pwede pa."}, follow_redirects=True)
    assert "Your reply is sent." in text(response) and "Posted to Ticket Tock" in words(response)


# ---------- The commands ----------

def test_the_commands(app, monkeypatch):
    tock = FakeTicketTock()
    connected_app(app, tock=tock)
    runner = app.test_cli_runner()
    result = runner.invoke(args=["check-mail"])
    assert result.exit_code == 1 and "No mailbox is connected" in result.output
    result = runner.invoke(args=["sync-ticket-tock"])
    assert result.exit_code == 1 and "Ticket Tock isn't connected" in result.output

    add_mailbox(app)
    add_connection(app)
    FakeImap.inbox = [an_email("<cli@x>")]
    import imaplib
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeImap)   # the command uses the real class
    result = runner.invoke(args=["check-mail"])
    assert result.exit_code == 0 and f"{SUPPORT}: 1 new ticket." in result.output
    tock.add(41)
    result = runner.invoke(args=["sync-ticket-tock"])
    assert result.exit_code == 0 and "https://tt.example: 1 new ticket." in result.output


def test_every_delivery_channel_has_a_sender(app):
    assert tickets_view.senders["email"] is mail.send_reply
    assert tickets_view.senders["tickettock"] is ticket_tock.send_reply
    assert "web" not in tickets_view.senders   # Contact Us replies wait on the private link
