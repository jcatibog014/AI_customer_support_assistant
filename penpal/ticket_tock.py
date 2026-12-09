"""Ticket Tock (stage 8): Pen Pal works on the tickets of the owner's support ticket system.

Ticket Tock's Admin makes an API key (Admin > Connections there); Pen Pal's Admin pastes
the address and the key into Settings > Connections here. The key is stored encrypted.

    GET  /api/v1/tickets?status=open|all&since=...    what changed
    GET  /api/v1/tickets/<number>                     one ticket, as its customer sees it
    POST /api/v1/tickets/<number>/replies             {"body", "approved_by"}

"Sync now" (the Inbox, or `flask sync-ticket-tock`) asks for the tickets changed since the
last sync (Ticket Tock's own clock, so the two computers' clocks never matter; the first
sync takes the open ones). A Ticket Tock ticket is a Pen Pal ticket with channel
"tickettock" and its number as `external_id`; each of its messages keeps
"tickettock:msg:<id>" (the opening text "tickettock:<number>:0"), so syncing twice adds
nothing twice. Replies the Ticket Tock team typed there come in as replies "in Ticket Tock".
A ticket solved or closed there is closed here (and one solved before Pen Pal saw it
is left out).

When a person approves a reply in Pen Pal, the sender posts it, and Ticket Tock's history
says "Pen Pal replied (approved by <name> in Pen Pal)".

Practice: a sample connection (the demo's) talks to `practice_transport`, a made-up
Ticket Tock with one new ticket and one new customer message.
"""
import json
import re
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from flask import current_app
from sqlalchemy import select

from . import audit, crypto, tickets
from .models import Connection, Desk, Ticket, TicketMessage

TIMEOUT = 15
API = "/api/v1"
OVERLAP = timedelta(minutes=1)
CLOSED = ("resolved", "closed", "cancelled")


class TicketTockProblem(Exception):
    """Why Ticket Tock couldn't be reached or refused, in words for the person."""


def clean_url(text):
    """What the person pasted -> the site's address, without /api/v1 or a slash at the end."""
    url = (text or "").strip().rstrip("/")
    url = re.sub(r"/api/v1$", "", url)
    if not re.fullmatch(r"https?://[^\s/]+(/[^\s]*)?", url):
        raise TicketTockProblem("Type Ticket Tock's address, such as https://ticket-tock.onrender.com.")
    return url


def http(method, url, key, payload=None):
    """One request with urllib (no extra library). Returns (status, JSON body or {})."""
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": "PenPal/1",
        **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            body = json.loads(error.read() or b"{}")
        except ValueError:
            body = {}
        return error.code, body if isinstance(body, dict) else {}
    except (urllib.error.URLError, OSError, ValueError):
        raise TicketTockProblem(f"Ticket Tock couldn't be reached at {url.split(API)[0]}.") from None


class Client:
    def __init__(self, base_url, key, transport=None):
        self.base_url, self.key, self.transport = base_url, key, transport or http

    def call(self, method, path, payload=None):
        status, data = self.transport(method, self.base_url + API + path, self.key, payload)
        if status == 401:
            raise TicketTockProblem("Ticket Tock didn't accept the API key. Make a new one in Ticket Tock's "
                                    "Admin > Connections, and paste it here.")
        if status >= 400:
            raise TicketTockProblem(f"Ticket Tock said: {data.get('error') or f'error {status}'}")
        return data

    def tickets(self, since=None):
        query = "?status=all&since=" + stamp(since) if since else "?status=open"
        return self.call("GET", "/tickets" + query)

    def ticket(self, number):
        return self.call("GET", f"/tickets/{number}")["ticket"]

    def reply(self, number, body, approved_by):
        return self.call("POST", f"/tickets/{number}/replies", {"body": body, "approved_by": approved_by})


def stamp(moment):
    return moment.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")


def parse_time(text):
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.astimezone(UTC).replace(tzinfo=None) if moment.tzinfo else moment


def connection_of(s, desk):
    return s.scalar(select(Connection).where(Connection.desk_id == desk.id, Connection.kind == "tickettock"))


def is_practice(connection, desk):
    return connection.is_sample or desk.is_demo


def client_for(s, app, desk, connection):
    if is_practice(connection, desk):
        return Client(connection.base_url, "practice", practice_transport(s, desk))
    key = crypto.decrypt(connection.key_encrypted)
    if key is None:
        raise TicketTockProblem("The API key can't be read any more (the encryption key changed). "
                                "Connect Ticket Tock again in Settings > Connections.")
    return Client(connection.base_url, key, app.extensions.get("ticket_tock_transport"))


# ---------- Syncing ----------

def find(s, desk, number):
    return s.scalar(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.channel == "tickettock",
                                         Ticket.external_id == str(number)))


def take(s, desk, data, moment):
    """One Ticket Tock ticket (as GET /tickets/<number> gives it) into Pen Pal.
    Returns (is_new, customer messages added, closed now). The caller commits."""
    number = str(data["number"])
    customer = data.get("customer") or {}
    name, email = (customer.get("name") or "Customer")[:80], (customer.get("email") or "")[:254]
    ticket = find(s, desk, number)
    is_new = ticket is None
    if is_new and data.get("status") in CLOSED:
        return False, 0, False   # solved there before Pen Pal ever saw it: nothing to do
    if is_new:
        ticket = tickets.create(s, desk, name, email, data.get("subject") or "(No subject)",
                                data.get("description") or "(No text.)", parse_time(data.get("created_at")) or moment,
                                channel="tickettock", external_id=number, sample=desk.is_demo)
        ticket.messages[0].external_id = f"tickettock:{number}:0"
    known = {message.external_id for message in ticket.messages}
    added = 0
    for item in data.get("messages") or []:
        key = f"tickettock:msg:{item['id']}"
        if key in known:
            continue
        when = min(parse_time(item.get("created_at")) or moment, moment)
        if item.get("from") == "customer":
            message = tickets.add_message(s, ticket, "customer", None, item.get("author") or name, item["body"], when)
            added += 1
        else:
            message = tickets.add_message(s, ticket, "reply", None, f"{item.get('author') or 'The team'}"[:66]
                                          + " (Ticket Tock)", item["body"], when)
            message.sent_via, message.sent_note = "tickettock", "Written in Ticket Tock."
        message.external_id = key
    closed_now = False
    if data.get("status") in CLOSED and ticket.status != "closed":
        ticket.status, closed_now = "closed", True
    elif data.get("status") == "waiting" and ticket.status == "open" and not added:
        ticket.status = "waiting"
    ticket.updated_at = moment
    return is_new, added, closed_now


def sync(s, app, desk, connection, moment):
    """Sync now. Returns the counts; saves them (and any problem) on the connection.
    Raises TicketTockProblem. The caller commits."""
    counts = {"new": 0, "replies": 0, "closed": 0}
    try:
        client = client_for(s, app, desk, connection)
        since = connection.synced_until - OVERLAP if connection.synced_until else None
        listing = client.tickets(since)
        for summary in listing.get("tickets") or []:
            is_new, added, closed_now = take(s, desk, client.ticket(summary["number"]), moment)
            counts["new"] += is_new
            counts["replies"] += 0 if is_new else added
            counts["closed"] += closed_now
    except TicketTockProblem as problem:
        connection.last_error, connection.last_synced_at = str(problem)[:300], moment
        raise
    connection.synced_until = parse_time(listing.get("now")) or moment
    connection.last_synced_at, connection.last_counts, connection.last_error = moment, counts, ""
    return counts


# ---------- Sending ----------

def send_reply(s, ticket, message):
    """The sender for Ticket Tock tickets (views/tickets.senders): returns a problem in words, or None."""
    app = current_app._get_current_object()
    desk = s.get(Desk, ticket.desk_id)
    connection = connection_of(s, desk)
    if connection is None:
        message.sent_via, message.sent_note = "failed", "Ticket Tock isn't connected."
        return "Ticket Tock isn't connected, so the reply wasn't posted there. Connect it in Settings > Connections."
    try:
        posted = client_for(s, app, desk, connection).reply(int(ticket.external_id), message.body,
                                                             message.author_name)
    except (TicketTockProblem, ValueError) as problem:
        why = str(problem) if isinstance(problem, TicketTockProblem) else "This ticket has no Ticket Tock number."
        message.sent_via, message.sent_note = "failed", why[:300]
        return f"the reply wasn't posted to Ticket Tock: {why}"
    message.external_id = f"tickettock:msg:{posted.get('id')}"
    message.sent_via, message.sent_note = "tickettock", f"Posted to Ticket Tock as TT-{ticket.external_id}."
    return None


# ---------- Connecting ----------

def connect(s, app, desk, user, url, key, moment):
    """Save (or change) the link after one test call. Raises TicketTockProblem. The caller commits."""
    url = clean_url(url)
    key = (key or "").strip()
    found = connection_of(s, desk)
    if not key and found is not None and found.base_url == url and not found.is_sample:
        key = crypto.decrypt(found.key_encrypted) or ""
    if not key.startswith("tt_"):
        raise TicketTockProblem("Paste the API key from Ticket Tock's Admin > Connections. It starts with tt_.")
    Client(url, key, app.extensions.get("ticket_tock_transport")).call("GET", "/tickets?status=open&limit=1")
    if found is None:
        found = Connection(desk_id=desk.id, kind="tickettock", created_at=moment)
        s.add(found)
    if found.base_url != url:
        found.synced_until = None   # another Ticket Tock: start again from its open tickets
    found.base_url, found.key_encrypted, found.key_hint = url, crypto.encrypt(key), key[:8]
    found.is_sample, found.created_by_id, found.last_error = False, user.id, ""
    audit.log(s, desk.id, user, audit.CONNECTION_SAVED, moment, field="tickettock", new=url)
    return found


def disconnect(s, desk, user, moment):
    found = connection_of(s, desk)
    if found is not None:
        audit.log(s, desk.id, user, audit.CONNECTION_REMOVED, moment, field="tickettock", old=found.base_url)
        s.delete(found)


# ---------- Practice ----------

def practice_transport(s, desk):
    """A made-up Ticket Tock for the demo, built from the demo's own Ticket Tock tickets: one of
    them has a new message from its customer, and there is one new ticket. Posting a reply works."""
    from .shop_samples import CUSTOMERS
    now = datetime.now(UTC).replace(tzinfo=None)

    def ticket_data(ticket):
        messages = [{"id": m.external_id.rsplit(":", 1)[1], "from": "customer" if m.kind == "customer" else "team",
                     "author": m.author_name, "body": m.body, "created_at": stamp(m.created_at)}
                    for m in ticket.messages if m.external_id.startswith("tickettock:msg:")]
        return {"number": int(ticket.external_id), "subject": ticket.subject, "status": "open",
                "customer": {"name": ticket.name, "email": ticket.email},
                "description": ticket.messages[0].body, "created_at": stamp(ticket.created_at),
                "updated_at": stamp(now), "messages": messages}

    def board():
        found = {}
        cancel = s.scalar(select(Ticket).where(Ticket.desk_id == desk.id, Ticket.channel == "tickettock",
                                               Ticket.subject == "Cancel ko sana order ko"))
        if cancel is not None:
            data = ticket_data(cancel)
            data["messages"].append({"id": f"9{desk.id}01", "from": "customer", "author": cancel.name,
                                     "body": "Pakibilisan po sana, baka ma-ship na. Salamat po!",
                                     "created_at": stamp(now - timedelta(minutes=30))})
            found[data["number"]] = data
        joy = CUSTOMERS["joy"]
        found[2299] = {"number": 2299, "subject": "Pwede po bang palitan ang kulay?", "status": "new",
                       "customer": {"name": joy[0], "email": joy[1]},
                       "description": "Hi po! Pwede pa po bang palitan yung kulay ng throw na inorder ko? "
                                      "Gusto ko po sana yung blue imbes na red. Salamat!",
                       "created_at": stamp(now - timedelta(minutes=50)), "updated_at": stamp(now), "messages": []}
        return found

    def transport(method, url, key, payload=None):
        path = url.split(API, 1)[1]
        tickets_now = board()
        if method == "GET" and path.startswith("/tickets?"):
            return 200, {"tickets": [{k: v for k, v in t.items() if k not in ("messages", "description")}
                                     for t in tickets_now.values()], "now": stamp(now)}
        match = re.fullmatch(r"/tickets/(\d+)(/replies)?", path)
        if match and method == "GET" and not match.group(2):
            number = int(match.group(1))
            ticket = tickets_now.get(number)
            if ticket is None:
                known = find(s, desk, number)
                ticket = ticket_data(known) if known else None
            return (200, {"ticket": ticket}) if ticket else (404, {"error": f"No ticket {number} on this desk."})
        if match and method == "POST" and match.group(2):
            return 201, {"id": int(now.timestamp() * 1000) % 10 ** 9, "created_at": stamp(now), "status": "open"}
        return 404, {"error": "Not found."}

    return transport


def init_app(app):
    import click

    from . import db
    from .dates import utcnow
    from .desks import main_desk
    from .mail import words
    from .views import tickets as tickets_view
    tickets_view.senders["tickettock"] = send_reply

    @app.cli.command("sync-ticket-tock")
    def sync_command():
        """Sync the real desk with Ticket Tock once."""
        s = db.new_session(app)
        try:
            desk = main_desk(s)
            connection = connection_of(s, desk) if desk else None
            if connection is None:
                raise click.ClickException("Ticket Tock isn't connected. Connect it in Settings > Connections.")
            try:
                counts = sync(s, app, desk, connection, utcnow())
            except TicketTockProblem as problem:
                s.commit()
                raise click.ClickException(str(problem)) from problem
            s.commit()
            click.echo(f"{connection.base_url}: {words(counts)}.")
        finally:
            s.close()
