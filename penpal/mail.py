"""Email (stage 8): customers write to the desk's mailbox, and approved replies go out from it.

Reading (ported from Hire Wire's gmail.py): IMAP with a Gmail app password (made in the
Google account after turning on 2-Step Verification; "Sign in with Google" for Gmail needs
Google's long security review). The inbox is opened read-only and fetched with BODY.PEEK, so
nothing is marked as read: the person's own Gmail looks the same. "Check mail" (the Inbox,
or `flask check-mail`) looks at the last week, at most LIMIT emails, never one over MAX_SIZE.
The free plan has no timer, so nothing checks by itself.

Threading: every email has a Message-ID. A customer's email is kept on its message
(`TicketMessage.external_id`), and so is the id of every reply Pen Pal sends. A new email
whose In-Reply-To or References names one of them belongs to that ticket; one with "[#1004]"
in the subject from the ticket's own address does too. Anything else is a new ticket. An
email already taken in (same Message-ID) is skipped, so checking twice is safe.

Sending: SMTP (Gmail, port 465) from the mailbox's address, with In-Reply-To and References,
so it threads in the customer's mail app too. Without a mailbox the email is only written
to the log (and `outbox()` in tests), and the person is told it didn't go.

Practice: a sample mailbox (the demo's) reads `practice_inbox()`, a few made-up emails, and
sends nothing.
"""
import email
import imaplib
import re
import smtplib
import socket
from dataclasses import dataclass, field
from datetime import UTC, timedelta
from email import policy
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

from flask import current_app
from sqlalchemy import select

from . import audit, crypto, tickets
from .formatting import plural
from .models import Desk, Mailbox, Ticket, TicketMessage

HOST, PORT = "imap.gmail.com", 993
SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465
TIMEOUT = 20
LIMIT = 50
MAX_SIZE = 1_000_000          # bigger ones are attachments; the text alone is never that big
SINCE = timedelta(days=7)
BODY_MAX = 20_000
SUBJECT_NUMBER = re.compile(r"\[#(\d+)\]")
ROBOTS = ("no-reply", "noreply", "do-not-reply", "donotreply", "mailer-daemon", "postmaster")
QUOTE_START = re.compile(r"^(On .{0,200} wrote:|-{2,} ?Original Message ?-{2,}|From: .+|Noong .{0,200} ay sumulat:?)$",
                         re.IGNORECASE)


class MailProblem(Exception):
    """Why the mailbox couldn't be read or the email couldn't go, in words for the person."""


# ---------- Reading ----------

def clean_app_password(text):
    """Google shows it as "abcd efgh ijkl mnop"; it works without the spaces."""
    return re.sub(r"\s+", "", text or "").lower()


def open_box(address, password, imap_class=None):
    # Looked up now, not when Python read this file, so tests can put a fake in its place.
    imap_class = imap_class or imaplib.IMAP4_SSL
    try:
        box = imap_class(HOST, PORT, timeout=TIMEOUT)
    except (OSError, socket.timeout):
        raise MailProblem("Gmail couldn't be reached. Please try again later.") from None
    try:
        box.login(address, password)
    except imaplib.IMAP4.error:
        try:
            box.logout()
        except (imaplib.IMAP4.error, OSError):
            pass
        raise MailProblem("Gmail didn't accept that address and app password. Check both, and that "
                          "2-Step Verification is on.") from None
    return box


def check_login(address, password, imap_class=None):
    open_box(address, password, imap_class).logout()


def fetch_recent(address, password, since, imap_class=None, limit=LIMIT):
    """The raw bytes of the inbox's emails since `since` (a date), oldest first."""
    box = open_box(address, password, imap_class)
    try:
        box.select("INBOX", readonly=True)
        status, data = box.uid("SEARCH", None, "SINCE", since.strftime("%d-%b-%Y"))
        if status != "OK":
            raise MailProblem("Gmail couldn't search the inbox.")
        uids = (data[0] or b"").split()[-limit:]
        if not uids:
            return []
        # Sizes first, so a 20 MB attachment is never downloaded.
        status, data = box.uid("FETCH", b",".join(uids).decode(), "(RFC822.SIZE)")
        small = []
        for line in data:
            text = line.decode() if isinstance(line, bytes) else ""
            uid, size = re.search(r"UID (\d+)", text), re.search(r"RFC822\.SIZE (\d+)", text)
            if uid and size and int(size.group(1)) <= MAX_SIZE:
                small.append(uid.group(1))
        raws = []
        for start in range(0, len(small), 20):
            status, data = box.uid("FETCH", ",".join(small[start:start + 20]), "(BODY.PEEK[])")
            raws += [part[1] for part in data if isinstance(part, tuple) and len(part) == 2]
        return raws
    except (imaplib.IMAP4.error, OSError):
        raise MailProblem("Gmail stopped answering while we read the inbox. Please try again.") from None
    finally:
        try:
            box.logout()
        except (imaplib.IMAP4.error, OSError):
            pass


@dataclass
class Incoming:
    message_id: str
    address: str
    name: str = ""
    subject: str = ""
    text: str = ""
    in_reply_to: str = ""
    references: list = field(default_factory=list)
    received_at: object = None
    robot: bool = False      # an auto-reply, a bounce or a mailing list: never a ticket


class _Text(HTMLParser):
    """An HTML email as plain text: the words, with line breaks where blocks end."""
    BLOCKS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "blockquote"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_text(html):
    parser = _Text()
    parser.feed(html)
    return "".join(parser.parts)


def newest_part(text):
    """Only what the customer just wrote: the quoted earlier emails under it are cut off."""
    kept = []
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if QUOTE_START.match(stripped) and kept:
            break
        if stripped.startswith(">"):
            continue
        kept.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def _ids(value):
    return re.findall(r"<[^<>\s]+>", str(value or ""))


def parse(raw):
    """Raw email bytes -> Incoming."""
    message = email.message_from_bytes(raw, policy=policy.default)
    name, address = parseaddr(str(message.get("From", "")))
    try:
        received = parsedate_to_datetime(str(message.get("Date"))).astimezone(UTC).replace(tzinfo=None)
    except (TypeError, ValueError, IndexError):
        received = None
    body = message.get_body(preferencelist=("plain", "html"))
    text = ""
    if body is not None:
        try:
            text = body.get_content()
        except (LookupError, UnicodeDecodeError):
            text = ""
        if body.get_content_type() == "text/html":
            text = html_text(text)
    address = address.lower()
    auto = str(message.get("Auto-Submitted", "no")).strip().lower()
    precedence = str(message.get("Precedence", "")).strip().lower()
    robot = (auto not in ("", "no") or precedence in ("bulk", "junk", "list") or bool(message.get("List-Id"))
             or address.split("@")[0] in ROBOTS)
    message_id = (_ids(message.get("Message-ID")) or [""])[0]
    return Incoming(message_id=message_id[:300], address=address, name=name.strip()[:80],
                    subject=" ".join(str(message.get("Subject", "")).split())[:200], text=newest_part(text),
                    in_reply_to=(_ids(message.get("In-Reply-To")) or [""])[0],
                    references=_ids(message.get("References"))[-20:], received_at=received, robot=robot)


# ---------- Taking emails in ----------

def mailbox_of(s, desk):
    return s.scalar(select(Mailbox).where(Mailbox.desk_id == desk.id))


def seen(s, desk, message_id):
    return bool(message_id) and s.scalar(
        select(TicketMessage.id).join(Ticket, TicketMessage.ticket_id == Ticket.id)
        .where(Ticket.desk_id == desk.id, TicketMessage.external_id == message_id).limit(1)) is not None


def thread_of(s, desk, incoming):
    """The ticket this email answers, or None (a new ticket)."""
    for wanted in [incoming.in_reply_to, *reversed(incoming.references)]:
        if not wanted:
            continue
        ticket = s.scalar(select(Ticket).join(TicketMessage, TicketMessage.ticket_id == Ticket.id)
                          .where(Ticket.desk_id == desk.id, Ticket.number > 0, TicketMessage.external_id == wanted)
                          .limit(1))
        ticket = ticket or s.scalar(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.number > 0,
                                                         Ticket.external_id == wanted).limit(1))
        if ticket is not None:
            return ticket
    # "[#1004]" in the subject counts only from the ticket's own address: anyone can type a number.
    found = SUBJECT_NUMBER.search(incoming.subject)
    if found:
        ticket = tickets.by_number(s, desk, int(found.group(1)))
        if ticket is not None and ticket.email == incoming.address:
            return ticket
    return None


def take_in(s, desk, mailbox, incoming, moment):
    """One email -> "new" (a ticket), "reply" (on a ticket) or "skipped". The caller commits."""
    if not incoming.message_id or not incoming.address or "@" not in incoming.address:
        return "skipped"
    if incoming.robot or incoming.address == mailbox.address.lower() or seen(s, desk, incoming.message_id):
        return "skipped"
    body = incoming.text[:BODY_MAX] or "(The email had no text.)"
    name = incoming.name or incoming.address.split("@")[0]
    when = min(incoming.received_at or moment, moment)
    ticket = thread_of(s, desk, incoming)
    if ticket is not None:
        message = tickets.add_message(s, ticket, "customer", None, name, body, when)
        message.external_id = incoming.message_id
        ticket.updated_at = moment
        return "reply"
    subject = SUBJECT_NUMBER.sub("", re.sub(r"^((re|fwd?|aw|sv):\s*)+", "", incoming.subject, flags=re.I)).strip()
    ticket = tickets.create(s, desk, name, incoming.address, subject or "(No subject)", body, when, channel="email",
                            external_id=incoming.message_id, sample=desk.is_demo)
    ticket.messages[0].external_id = incoming.message_id
    return "new"


def check(s, app, desk, mailbox, moment, imap_class=None):
    """Check mail now: new tickets and replies. Returns the counts; saves them (and any problem)
    on the mailbox. Raises MailProblem. The caller commits."""
    counts = {"new": 0, "replies": 0, "skipped": 0}
    try:
        if is_practice(mailbox, desk):
            raws = practice_inbox(s, desk, moment)
        else:
            password = crypto.decrypt(mailbox.password_encrypted)
            if password is None:
                raise MailProblem("The app password can't be read any more (the encryption key changed). "
                                  "Connect the mailbox again in Settings > Connections.")
            raws = fetch_recent(mailbox.address, password, (moment - SINCE).date(), imap_class)
    except MailProblem as problem:
        mailbox.last_error, mailbox.last_checked_at = str(problem)[:300], moment
        raise
    for raw in raws:
        result = take_in(s, desk, mailbox, parse(raw), moment)
        counts["replies" if result == "reply" else result] += 1
    mailbox.last_checked_at, mailbox.last_counts, mailbox.last_error = moment, counts, ""
    return counts


def is_practice(mailbox, desk):
    return mailbox.is_sample or desk.is_demo


def words(counts):
    """{"new": 2, "replies": 1} -> "2 new tickets and 1 reply"."""
    parts = []
    if counts.get("new"):
        parts.append(plural(counts["new"], "new ticket"))
    if counts.get("replies"):
        parts.append(plural(counts["replies"], "reply", "replies"))
    if counts.get("closed"):
        parts.append(plural(counts["closed"], "ticket closed", "tickets closed"))
    return " and ".join(parts) or "nothing new"


# ---------- Sending ----------

def outbox(app=None):
    """Emails that weren't really sent (tests read this)."""
    return (app or current_app).extensions.setdefault("penpal_outbox", [])


def build(desk, mailbox, ticket, message):
    """The reply as an email, threaded under the customer's emails."""
    address = mailbox.address if mailbox else "support@localhost"
    email_message = EmailMessage()
    email_message["From"] = formataddr((desk.name, address))
    email_message["To"] = formataddr((ticket.name, ticket.email))
    subject = ticket.subject if ticket.subject.lower().startswith("re:") else f"Re: {ticket.subject}"
    email_message["Subject"] = f"{subject} [#{ticket.number}]"
    email_message["Date"] = formatdate(localtime=False)
    email_message["Message-ID"] = make_msgid(domain=address.split("@")[-1] or "localhost")
    known = [m.external_id for m in ticket.messages if m.external_id.startswith("<") and m.id != message.id]
    if ticket.external_id.startswith("<") and ticket.external_id not in known:
        known.insert(0, ticket.external_id)
    if known:
        email_message["In-Reply-To"] = known[-1]
        email_message["References"] = " ".join(known[-20:])
    email_message.set_content(f"{message.body}\n\n--\n{desk.name}\nThe whole conversation: {tickets.link(ticket)}\n")
    return email_message


def send_reply(s, ticket, message):
    """The sender for email tickets (views/tickets.senders): returns a problem in words, or None."""
    app = current_app._get_current_object()
    desk = s.get(Desk, ticket.desk_id)
    mailbox = mailbox_of(s, desk)
    email_message = build(desk, mailbox, ticket, message)
    message.external_id = str(email_message["Message-ID"])
    if mailbox is None:
        outbox(app).append(email_message)
        app.logger.info("Email not sent (no mailbox). To %s: %s", ticket.email, email_message["Subject"])
        message.sent_via, message.sent_note = "logged", "No mailbox is connected, so the email was only logged."
        return "no mailbox is connected, so the email didn't go. Connect one in Settings > Connections."
    if is_practice(mailbox, desk):
        outbox(app).append(email_message)
        message.sent_via = "logged"
        message.sent_note = f"A sample mailbox: the email to {ticket.email} was only logged."
        return None
    password = crypto.decrypt(mailbox.password_encrypted)
    smtp_class = app.extensions.get("smtp_class")
    if smtp_class is None and app.testing:
        outbox(app).append(email_message)  # tests never send real email
        message.sent_via, message.sent_note = "email", f"Emailed to {ticket.email}."
        return None
    try:
        if password is None:
            raise MailProblem("the app password can't be read any more. Connect the mailbox again.")
        with (smtp_class or smtplib.SMTP_SSL)(SMTP_HOST, SMTP_PORT, timeout=TIMEOUT) as smtp:
            smtp.login(mailbox.address, password)
            smtp.send_message(email_message)
    except (MailProblem, smtplib.SMTPException, OSError) as problem:
        app.logger.warning("Email to %s failed: %s", ticket.email, problem)
        why = str(problem) if isinstance(problem, MailProblem) else "Gmail didn't take the email. Try again later."
        message.sent_via, message.sent_note = "failed", why[:300]
        return f"the email didn't go: {why}"
    message.sent_via, message.sent_note = "email", f"Emailed to {ticket.email}."
    return None


# ---------- Connecting ----------

def connect(s, desk, user, address, password, moment, imap_class=None):
    """Save (or change) the desk's mailbox after logging in once. Raises MailProblem. The caller commits."""
    address = address.strip().lower()
    password = clean_app_password(password)
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address):
        raise MailProblem("Type the mailbox's email address.")
    found = mailbox_of(s, desk)
    if not password and found is not None and found.address == address and not found.is_sample:
        password = crypto.decrypt(found.password_encrypted) or ""   # only the address is unchanged: keep it
    if not password:
        raise MailProblem("Type the app password (16 letters, from your Google account).")
    check_login(address, password, imap_class)
    if found is None:
        found = Mailbox(desk_id=desk.id, created_at=moment)
        s.add(found)
    found.address, found.password_encrypted, found.is_sample = address, crypto.encrypt(password), False
    found.created_by_id, found.last_error = user.id, ""
    audit.log(s, desk.id, user, audit.CONNECTION_SAVED, moment, field="mailbox", new=address)
    return found


def disconnect(s, desk, user, moment):
    found = mailbox_of(s, desk)
    if found is not None:
        audit.log(s, desk.id, user, audit.CONNECTION_REMOVED, moment, field="mailbox", old=found.address)
        s.delete(found)


# ---------- Practice ----------

def _practice_email(message_id, name, address, subject, text, sent, in_reply_to="", **headers):
    message = EmailMessage()
    message["From"] = formataddr((name, address))
    message["To"] = "support@habihome.example"
    message["Subject"] = subject
    message["Date"] = formatdate(sent.replace(tzinfo=UTC).timestamp())
    message["Message-ID"] = message_id
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
        message["References"] = in_reply_to
    for key, value in headers.items():
        message[key.replace("_", "-")] = value
    message.set_content(text)
    return message.as_bytes()


def practice_inbox(s, desk, moment):
    """The demo's mailbox: a new question, a customer answering an email ticket (with the earlier
    email quoted under it), and an out-of-office reply that is skipped. The ids are the same on
    every check, so the second "Check mail" finds nothing new."""
    from .shop_samples import CUSTOMERS
    raws = []
    nina, address = CUSTOMERS["nina"][0], CUSTOMERS["nina"][1]
    raws.append(_practice_email(f"<practice-iloilo-{desk.id}@mail.example.com>", nina, address,
                                "Delivery to Iloilo City?",
                                "Hi Habi Home!\n\nHow many days does delivery to Iloilo City take? I'd like to order "
                                "the abaca hamper before my sister's birthday on the 20th.\n\nThanks,\nNina",
                                moment - timedelta(minutes=40)))
    charged = s.scalar(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.channel == "email",
                                            Ticket.subject == "Charged twice on GCash"))
    if charged is not None:
        raws.append(_practice_email(f"<practice-gcash-{desk.id}@mail.example.com>", charged.name, charged.email,
                                    f"Re: {charged.subject} [#{charged.number}]",
                                    "Hi again,\n\nThe second charge is still on my GCash history today. Can you "
                                    "check, please?\n\nMiguel\n\nOn Mon, Habi Home <support@habihome.example> wrote:\n"
                                    "> Thanks for writing. We're checking with GCash.",
                                    moment - timedelta(minutes=25), in_reply_to=charged.external_id))
    raws.append(_practice_email(f"<practice-away-{desk.id}@mail.example.com>", "Courier updates",
                                "no-reply@courier.example", "Out of office",
                                "I'm away until Monday.", moment - timedelta(minutes=10),
                                Auto_Submitted="auto-replied"))
    return raws


def init_app(app):
    import click

    from . import db
    from .dates import utcnow
    from .desks import main_desk
    from .views import tickets as tickets_view
    tickets_view.senders["email"] = send_reply

    @app.cli.command("check-mail")
    def check_mail_command():
        """Check the real desk's mailbox once (new tickets and replies)."""
        s = db.new_session(app)
        try:
            desk = main_desk(s)
            mailbox = mailbox_of(s, desk) if desk else None
            if mailbox is None:
                raise click.ClickException("No mailbox is connected. Connect one in Settings > Connections.")
            try:
                counts = check(s, app, desk, mailbox, utcnow())
            except MailProblem as problem:
                s.commit()
                raise click.ClickException(str(problem)) from problem
            s.commit()
            click.echo(f"{mailbox.address}: {words(counts)}"
                       + (f" ({counts['skipped']} skipped)" if counts["skipped"] else "") + ".")
        finally:
            s.close()
