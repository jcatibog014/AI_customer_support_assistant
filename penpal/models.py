"""The data model: every table, as a Python class (SQLAlchemy 2.0, typed).

    desks ──< users             (the support team: Agents, Team Leads, Admins)
      ├──< invites              (one-time links that add a team member with a role)
      ├──< settings             (the desk's choices: Claude model, effort, refund limit...)
      ├──< usage_ledger         (what every paid Claude or Voyage call cost)
      ├──< audit_events         (the history: append-only, each line chained to the one before)
      ├──< article_categories ──< articles ──< article_versions
      │                          (help articles: a working copy, and every published text)
      ├──< chunks               (the passages of each published version, with vectors, for search)
      ├──< customers ──< orders ──< order_items, shipments, refunds   (the shop, read by the tools)
      ├──< test_sets ──< test_cases       (the eval suite: tickets with known right answers)
      ├──< eval_runs ──< eval_results     (one run of a set, or of the judge, with every check)
      ├──  mailboxes, connections         (the email inbox and Ticket Tock, with encrypted secrets)
      ├──< gap_tickets                    (tickets the Article Gap Finder drafted an article from, or set aside)
      └──< tickets ──< ticket_messages   (questions from Contact Us, email and Ticket Tock)
                 ├──< drafts ──< tool_calls, draft_citations, proposed_actions, reviews
                 │               (Pen Pal's drafts: what it looked up, what it cited, what it proposes,
                 │                and what a person decided)
                 ├──< translations       (a message or a draft in English, made once and kept)
                 └──< replays            (the ticket drafted again with other settings, on a hidden copy)

Later stages add the help articles, the shop's customers and orders, tickets,
drafts with their tool calls, and the evaluation suite. Customers never have
an account: they write in, and follow their ticket through a signed link.

There is one real desk (made by `flask --app penpal create-owner`). Every Try
Demo makes its own desk, so a visitor's changes never reach the real one.
Every row belongs to a desk, every query starts from one, and a row from
another desk is "not found".

Times are naive UTC. Money is in MICRO-DOLLARS (1 = $0.000001), an int, so
adding up many small Claude calls never collects float rounding errors.
"""
from datetime import date, datetime

from sqlalchemy import (JSON, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, LargeBinary, String, Text,
                        UniqueConstraint, false, true)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .dates import utcnow
from .db import Base

# Roles, lowest first. What each may do is in permissions.py, and only there.
AGENT, LEAD, ADMIN = "agent", "lead", "admin"
ROLES = (AGENT, LEAD, ADMIN)
RANK = {role: number for number, role in enumerate(ROLES)}
ROLE_NAMES = {AGENT: "Agent", LEAD: "Team Lead", ADMIN: "Admin"}
A_ROLE = {AGENT: "an Agent", LEAD: "a Team Lead", ADMIN: "an Admin"}
ROLE_RULE = "role IN ('agent', 'lead', 'admin')"


class Desk(Base):
    """A support desk: its team, its settings, and (later) its articles, shop and tickets."""
    __tablename__ = "desks"
    # AUTOINCREMENT: SQLite would otherwise give a deleted demo desk's id to the next
    # one, and an old cookie could then open someone else's demo (ShiroMoto's lesson).
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    demo_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    # The seq of the newest history line (audit.py). Raising it with an UPDATE
    # locks this row, so history lines are written one at a time per desk.
    audit_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # The newest ticket number (tickets.create raises it the same way: one at a time).
    ticket_seq: Mapped[int] = mapped_column(Integer, default=1000, server_default="1000")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class User(Base):
    """A member of the support team. Customers are not users (they have no login)."""
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("desk_id", "email"),
        CheckConstraint(ROLE_RULE, name="role"),
        {"sqlite_autoincrement": True},  # see Desk: ids are never handed out twice
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(254))
    name: Mapped[str] = mapped_column(String(80))
    role: Mapped[str] = mapped_column(String(10), default=AGENT)
    password_hash: Mapped[str] = mapped_column(String(255))
    # No email service is needed to run Pen Pal, so a forgotten password is
    # reset with this code. It is shown once and stored only as a hash.
    recovery_hash: Mapped[str | None] = mapped_column(String(255))
    # Adding 1 logs this person out everywhere (auth.load_user compares it).
    session_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)
    # Someone who left is switched off, never deleted: their name stays on the history.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    time_zone: Mapped[str] = mapped_column(String(64), default="Asia/Manila", server_default="Asia/Manila")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    desk: Mapped[Desk] = relationship()

    @property
    def is_demo(self):
        return self.desk.is_demo

    @property
    def role_name(self):
        return ROLE_NAMES[self.role]

    @property
    def display_name(self):
        return self.name

    @property
    def initial(self):
        return self.name[:1].upper()

    @property
    def first_name(self):
        return self.name.split()[0] if self.name.split() else self.name

    def __repr__(self):
        return f"<User {self.email} {self.role}>"


class Invite(Base):
    """A one-time link that makes a team account with this role (invites.py)."""
    __tablename__ = "invites"
    __table_args__ = (CheckConstraint(ROLE_RULE, name="role"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(10))
    # Only a hash: someone who reads the database still can't use the link.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)
    used_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)

    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_id])
    used_by: Mapped[User | None] = relationship(foreign_keys=[used_by_id])

    @property
    def role_name(self):
        return ROLE_NAMES[self.role]


class RateLimit(Base):
    """A counter per key ("login-ip:1.2.3.4") and when its window started (limits.py)."""
    __tablename__ = "rate_limits"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
    window_start: Mapped[datetime] = mapped_column(DateTime)


class Setting(Base):
    """One choice the desk's Admin makes ("model", "draft_effort", "agent_refund_limit")."""
    __tablename__ = "settings"

    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class UsageEntry(Base):
    """What one paid call cost, for the daily spending cap (budget.py).

    `service` says who was paid: "claude" (drafts, judging) or "voyage" (embeddings).
    Kept when a person is switched off; goes with a deleted demo desk.
    """
    __tablename__ = "usage_ledger"

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    service: Mapped[str] = mapped_column(String(10), default="claude", server_default="claude")
    what: Mapped[str] = mapped_column(String(20), default="", server_default="")  # draft, embed, judge...
    day: Mapped[date] = mapped_column(Date, index=True)  # the UTC day
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    cost_micros: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditEvent(Base):
    """One line of history. Written by audit.log() and NEVER changed or deleted
    (only a whole demo desk goes, with everything in it).

    Each row stores a hash of its own contents plus the hash of the row before
    it (seq - 1, same desk). Changing or removing an old row breaks every hash
    after it, and audit.verify() finds the first broken one.
    """
    __tablename__ = "audit_events"
    __table_args__ = (UniqueConstraint("desk_id", "seq"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    # Who did it. The name and role are copied, so the line still reads right if
    # the person is renamed or changes role later. None = Pen Pal itself.
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    actor_name: Mapped[str] = mapped_column(String(80))
    actor_role: Mapped[str] = mapped_column(String(10), default="")
    verb: Mapped[str] = mapped_column(String(30))
    # For a change: which field, and its value before and after.
    field: Mapped[str] = mapped_column(String(30), default="")
    old_value: Mapped[str] = mapped_column(String(200), default="")
    new_value: Mapped[str] = mapped_column(String(200), default="")
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))

    actor: Mapped[User | None] = relationship()


# ---------- Help articles (stage 2) ----------

class ArticleCategory(Base):
    """A shelf of the Help Center: "Returns and Refunds", "Payments"..."""
    __tablename__ = "article_categories"
    __table_args__ = (UniqueConstraint("desk_id", "slug"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(200), default="")
    position: Mapped[int] = mapped_column(Integer, default=0)

    articles: Mapped[list["Article"]] = relationship(back_populates="category", order_by="Article.title")


class Article(Base):
    """A help article. `title` and `body` are the WORKING COPY that the team edits.

    Customers (the Help Center) and Pen Pal's search see only what was PUBLISHED:
    the newest ArticleVersion, and only while `is_live`. So an edit is safe until
    someone presses Publish, and every published text is kept.

    The body is simple Markdown: "## Heading" lines, "- " or "1. " lists, **bold**
    and [links](https://...), blocks separated by one blank line (articles.render).
    The slug never changes after the article is made: links and citations keep working.
    """
    __tablename__ = "articles"
    __table_args__ = (UniqueConstraint("desk_id", "slug"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("article_categories.id", ondelete="SET NULL"),
                                                    index=True)
    slug: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(150))
    body: Mapped[str] = mapped_column(Text, default="")
    is_live: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)

    category: Mapped[ArticleCategory | None] = relationship(back_populates="articles")
    updated_by: Mapped[User | None] = relationship()
    versions: Mapped[list["ArticleVersion"]] = relationship(
        back_populates="article", order_by="ArticleVersion.number.desc()",
        cascade="all, delete-orphan", passive_deletes=True)

    @property
    def latest(self):
        """The newest published version, or None for a draft that was never published."""
        return self.versions[0] if self.versions else None

    @property
    def has_changes(self):
        """The working copy differs from what is published."""
        latest = self.latest
        return latest is None or latest.title != self.title or latest.body != self.body

    @property
    def status(self):
        """draft (never published), live, changed (live, with edits not published yet), or off."""
        if self.latest is None:
            return "draft"
        if not self.is_live:
            return "off"
        return "changed" if self.has_changes else "live"


class ArticleVersion(Base):
    """One published text of an article: kept forever, numbered 1, 2, 3..."""
    __tablename__ = "article_versions"
    __table_args__ = (UniqueConstraint("article_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(150))
    body: Mapped[str] = mapped_column(Text)
    note: Mapped[str] = mapped_column(String(200), default="")
    published_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    published_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    article: Mapped[Article] = relationship(back_populates="versions")
    published_by: Mapped[User | None] = relationship()


# ---------- Passages, for search (stage 3) ----------

class Chunk(Base):
    """One passage of a PUBLISHED article version, with its vector.

    Publishing an article cuts its new version into passages (chunking.py) and
    embeds them (embeddings.py); the old passages go. So search only ever finds
    what customers can read. `embedding` is None until the vector is made (a
    passage without one is still found by its words).

    Pen Pal tells Claude where a passage comes from with its `source` key,
    "<article slug>#p<position>", so a citation maps back to the article and passage.
    """
    __tablename__ = "chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), index=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("article_versions.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)          # 1, 2, 3... in reading order
    heading: Mapped[str] = mapped_column(String(300), default="")   # "Refund Times by Payment Method"
    text: Mapped[str] = mapped_column(Text)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    embed_model: Mapped[str] = mapped_column(String(40), default="")
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    article: Mapped[Article] = relationship()
    version: Mapped[ArticleVersion] = relationship()

    @property
    def source(self):
        return f"{self.article.slug}#p{self.position}"


# ---------- The shop (stage 4): read by the tools, never changed by Claude ----------

class Customer(Base):
    """Someone who buys from the shop. Customers have no login: they write in, and
    tickets are matched to them by email."""
    __tablename__ = "customers"
    __table_args__ = (UniqueConstraint("desk_id", "email"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(254))
    phone: Mapped[str] = mapped_column(String(30), default="")
    city: Mapped[str] = mapped_column(String(80), default="")
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    orders: Mapped[list["Order"]] = relationship(back_populates="customer", order_by="Order.placed_at.desc()",
                                                 cascade="all, delete-orphan", passive_deletes=True)


class Order(Base):
    """An order. Money is in CENTAVOS (₱1 = 100), an int.

    status: paid (not packed yet), packed, shipped, delivered, cancelled.
    payment: gcash, maya, card, bank, cod.
    """
    __tablename__ = "orders"
    __table_args__ = (UniqueConstraint("desk_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    number: Mapped[str] = mapped_column(String(20))       # "HH-10482"
    status: Mapped[str] = mapped_column(String(12), default="paid")
    payment: Mapped[str] = mapped_column(String(10), default="gcash")
    placed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime)
    shipping_centavos: Mapped[int] = mapped_column(Integer, default=0)
    address: Mapped[str] = mapped_column(String(200), default="")

    customer: Mapped[Customer] = relationship(back_populates="orders")
    items: Mapped[list["OrderItem"]] = relationship(back_populates="order", order_by="OrderItem.id",
                                                    cascade="all, delete-orphan", passive_deletes=True)
    shipment: Mapped["Shipment | None"] = relationship(back_populates="order", uselist=False,
                                                       cascade="all, delete-orphan", passive_deletes=True)
    refunds: Mapped[list["Refund"]] = relationship(back_populates="order", order_by="Refund.created_at",
                                                   cascade="all, delete-orphan", passive_deletes=True)


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    price_centavos: Mapped[int] = mapped_column(Integer)     # for one
    final_sale: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    made_to_order: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    order: Mapped[Order] = relationship(back_populates="items")


class Shipment(Base):
    """Where an order is. status: packed, in_transit, out_for_delivery, delivered, returned."""
    __tablename__ = "shipments"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), unique=True)
    courier: Mapped[str] = mapped_column(String(30), default="LBC")
    tracking_number: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(20), default="packed")
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime)
    expected_by: Mapped[date | None] = mapped_column(Date)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_update: Mapped[str] = mapped_column(String(200), default="")

    order: Mapped[Order] = relationship(back_populates="shipment")


class Refund(Base):
    """Money sent back. Made by a person approving a refund (stage 6), or sample history."""
    __tablename__ = "refunds"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    amount_centavos: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)

    order: Mapped[Order] = relationship(back_populates="refunds")
    created_by: Mapped[User | None] = relationship()


# ---------- Tickets (stage 4) ----------

class Ticket(Base):
    """A customer's question and everything said about it.

    channel: web (Contact Us), email, tickettock. status: open (needs a reply),
    waiting (we replied; waiting for the customer), closed.
    The customer follows it through a signed link (tokens.make("ticket", id, link_nonce));
    a new nonce makes the old link stop working.
    """
    __tablename__ = "tickets"
    __table_args__ = (UniqueConstraint("desk_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)
    channel: Mapped[str] = mapped_column(String(12), default="web")
    external_id: Mapped[str] = mapped_column(String(200), default="")   # the email's Message-ID, Ticket Tock's number
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id", ondelete="SET NULL"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(254))
    subject: Mapped[str] = mapped_column(String(200))
    order_number: Mapped[str] = mapped_column(String(20), default="")   # as the customer typed it
    status: Mapped[str] = mapped_column(String(10), default="open")
    link_nonce: Mapped[str] = mapped_column(String(16))
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    customer: Mapped[Customer | None] = relationship()
    messages: Mapped[list["TicketMessage"]] = relationship(back_populates="ticket", order_by="TicketMessage.id",
                                                           cascade="all, delete-orphan", passive_deletes=True)


class TicketMessage(Base):
    """One message. kind: customer (from the customer), reply (to the customer, sent by a
    person), note (inside the team only, never shown to the customer)."""
    __tablename__ = "ticket_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="customer")
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    author_name: Mapped[str] = mapped_column(String(80))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Stage 8. Where it came from or went: an email's Message-ID (threads replies, and a message
    # is never taken in twice), or "tickettock:msg:<id>".
    external_id: Mapped[str] = mapped_column(String(300), default="", server_default="", index=True)
    # How a reply went out: email, logged (no mailbox: only written to the log), tickettock,
    # failed (sent_note says why), or "" (Contact Us: it waits on the customer's private link).
    sent_via: Mapped[str] = mapped_column(String(12), default="", server_default="")
    sent_note: Mapped[str] = mapped_column(String(300), default="", server_default="")

    ticket: Mapped[Ticket] = relationship(back_populates="messages")
    user: Mapped[User | None] = relationship()


# ---------- Drafts (stage 5) ----------

class Draft(Base):
    """One run of Pen Pal on a ticket: the reply it wrote, and how it got there.

    status: queued, running, ready (a draft to review), failed (`error` says why),
    sent (a person approved it, maybe edited), rejected, replaced (someone asked
    for a new draft before deciding).
    `content` is the final turn's content blocks as Claude sent them (text with
    citations); `text` is the reply's words; `blocks` is the text cut where the
    citations go: [{"text": ..., "cites": [1, 2]}], numbers of DraftCitation rows.
    `triage` is what set_triage said. `flags` are what code noticed (flags.py):
    [{"kind": "no_sources", "text": "..."}].
    """
    __tablename__ = "drafts"

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(10), default="queued")
    prompt_version: Mapped[str] = mapped_column(String(20), default="v1")
    model: Mapped[str] = mapped_column(String(60), default="")
    effort: Mapped[str] = mapped_column(String(10), default="medium")
    top_k: Mapped[int] = mapped_column(Integer, default=5, server_default="5")   # passages per search (a replay may change it)
    practice: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    instruction: Mapped[str] = mapped_column(Text, default="")      # "Regenerate" asks with one (stage 6)
    text: Mapped[str] = mapped_column(Text, default="")
    blocks: Mapped[list] = mapped_column(JSON, default=list)
    content: Mapped[list] = mapped_column(JSON, default=list)
    triage: Mapped[dict] = mapped_column(JSON, default=dict)
    flags: Mapped[list] = mapped_column(JSON, default=list)
    steps: Mapped[int] = mapped_column(Integer, default=0)
    progress: Mapped[str] = mapped_column(String(200), default="")
    error: Mapped[str] = mapped_column(String(500), default="")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read: Mapped[int] = mapped_column(Integer, default=0)
    cost_micros: Mapped[int] = mapped_column(Integer, default=0)
    fallback_used: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)

    ticket: Mapped[Ticket] = relationship()
    created_by: Mapped[User | None] = relationship()
    tool_calls: Mapped[list["ToolCall"]] = relationship(back_populates="draft", order_by="ToolCall.id",
                                                        cascade="all, delete-orphan", passive_deletes=True)
    citations: Mapped[list["DraftCitation"]] = relationship(back_populates="draft", order_by="DraftCitation.number",
                                                            cascade="all, delete-orphan", passive_deletes=True)
    actions: Mapped[list["ProposedAction"]] = relationship(back_populates="draft", order_by="ProposedAction.id",
                                                           cascade="all, delete-orphan", passive_deletes=True)
    review: Mapped["Review | None"] = relationship(back_populates="draft", uselist=False,
                                                   cascade="all, delete-orphan", passive_deletes=True)

    @property
    def seconds(self):
        if self.started_at and self.finished_at:
            return round((self.finished_at - self.started_at).total_seconds(), 1)
        return None


class ToolCall(Base):
    """One tool Pen Pal called while drafting: the "What Pen Pal did" timeline."""
    __tablename__ = "tool_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    draft_id: Mapped[int] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), index=True)
    step: Mapped[int] = mapped_column(Integer)                  # which request to Claude asked for it
    name: Mapped[str] = mapped_column(String(60))
    input: Mapped[dict] = mapped_column(JSON, default=dict)
    output: Mapped[str] = mapped_column(Text, default="")       # what it answered, in short
    is_error: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    draft: Mapped[Draft] = relationship(back_populates="tool_calls")


class DraftCitation(Base):
    """One source a draft cites: [1] Returns policy. Mapped back by the passage's `source` key."""
    __tablename__ = "draft_citations"

    id: Mapped[int] = mapped_column(primary_key=True)
    draft_id: Mapped[int] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)                # 1, 2, 3... in the order they first appear
    source: Mapped[str] = mapped_column(String(300))            # "our-return-policy#p2"
    article_id: Mapped[int | None] = mapped_column(ForeignKey("articles.id", ondelete="SET NULL"), index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    cited_text: Mapped[str] = mapped_column(Text, default="")

    draft: Mapped[Draft] = relationship(back_populates="citations")
    article: Mapped[Article | None] = relationship()


class ProposedAction(Base):
    """Something Pen Pal proposes doing (a refund, a cancel...). It never runs by itself:
    a person approves or declines it (stage 6), and code checks it again then.

    kind: refund, cancel_order, replacement, address_change, escalation.
    status: pending, approved, declined. `check` is what the rules said when it was proposed.
    """
    __tablename__ = "proposed_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    draft_id: Mapped[int] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), index=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    order_number: Mapped[str] = mapped_column(String(20), default="")
    amount_centavos: Mapped[int] = mapped_column(Integer, default=0)
    input: Mapped[dict] = mapped_column(JSON, default=dict)
    check: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(10), default="pending")
    note: Mapped[str] = mapped_column(String(500), default="")
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    draft: Mapped[Draft] = relationship(back_populates="actions")
    ticket: Mapped[Ticket] = relationship()
    decided_by: Mapped[User | None] = relationship()


class Review(Base):
    """What a person decided about a draft. One per draft.

    decision: approved (sent as Pen Pal wrote it), edited (changed, then sent), rejected.
    `final_text` is what the customer got (empty when rejected); `changed` is how much
    of the draft's words the person changed, 0 to 100. `reason` (rejected only):
    wrong_facts, missing_info, wrong_tone, against_policy, wrong_action, other.
    """
    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    draft_id: Mapped[int] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), unique=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    message_id: Mapped[int | None] = mapped_column(ForeignKey("ticket_messages.id", ondelete="SET NULL"), index=True)
    decision: Mapped[str] = mapped_column(String(10))
    reason: Mapped[str] = mapped_column(String(20), default="")
    note: Mapped[str] = mapped_column(String(500), default="")
    final_text: Mapped[str] = mapped_column(Text, default="")
    changed: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    draft: Mapped[Draft] = relationship(back_populates="review")
    user: Mapped[User | None] = relationship()


# ---------- Evaluation (stage 7) ----------

class TestSet(Base):
    """A named list of test cases ("Core", "From reviews")."""
    __tablename__ = "test_sets"
    __test__ = False  # not a pytest class

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(String(300), default="")
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    cases: Mapped[list["TestCase"]] = relationship(back_populates="test_set", order_by="TestCase.id",
                                                   cascade="all, delete-orphan", passive_deletes=True)


class TestCase(Base):
    """A customer message with what a right draft must do. Every expectation is optional:
    empty means "not checked". expected_action: none, refund, cancel_order, replacement,
    address_change, escalation ("" = not checked); expected_amount_centavos 0 = any amount.
    expect_human: True / False / None (not checked)."""
    __tablename__ = "test_cases"
    __test__ = False

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    set_id: Mapped[int] = mapped_column(ForeignKey("test_sets.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(120))
    name: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(254))
    subject: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text)
    order_number: Mapped[str] = mapped_column(String(20), default="")
    expected_articles: Mapped[list] = mapped_column(JSON, default=list)   # article slugs
    must_call: Mapped[list] = mapped_column(JSON, default=list)
    must_not_call: Mapped[list] = mapped_column(JSON, default=list)
    expected_action: Mapped[str] = mapped_column(String(20), default="")
    expected_amount_centavos: Mapped[int] = mapped_column(Integer, default=0)
    must_say: Mapped[list] = mapped_column(JSON, default=list)
    must_not_say: Mapped[list] = mapped_column(JSON, default=list)
    language: Mapped[str] = mapped_column(String(10), default="")
    expect_human: Mapped[bool | None] = mapped_column(Boolean)
    reference_text: Mapped[str] = mapped_column(Text, default="")        # what a person actually sent
    notes: Mapped[str] = mapped_column(String(500), default="")
    from_draft_id: Mapped[int | None] = mapped_column(ForeignKey("drafts.id", ondelete="SET NULL"), index=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    test_set: Mapped[TestSet] = relationship(back_populates="cases")


class EvalRun(Base):
    """One run. kind: cases (a test set through the whole drafting loop) or judge (the judge
    against people's real decisions). status: queued, running, done, failed.
    `summary` holds the run's scores (evals.summary)."""
    __tablename__ = "eval_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    set_id: Mapped[int | None] = mapped_column(ForeignKey("test_sets.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="cases")
    status: Mapped[str] = mapped_column(String(10), default="queued")
    set_name: Mapped[str] = mapped_column(String(80), default="")
    prompt_version: Mapped[str] = mapped_column(String(20), default="v1")
    model: Mapped[str] = mapped_column(String(60), default="")
    effort: Mapped[str] = mapped_column(String(10), default="medium")
    practice: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    judge: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    total: Mapped[int] = mapped_column(Integer, default=0)
    done: Mapped[int] = mapped_column(Integer, default=0)
    passed: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    cost_micros: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(String(500), default="")
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    created_by: Mapped[User | None] = relationship()
    results: Mapped[list["EvalResult"]] = relationship(back_populates="run", order_by="EvalResult.n",
                                                       cascade="all, delete-orphan", passive_deletes=True)


class EvalResult(Base):
    """One case in one run (or one reviewed draft in a judge run). `checks` is
    {"articles": {"ok": true, "detail": "..."}, ...} for the checks that apply; `scores` the
    numbers (recall, rr, tool_recall); `output` what Pen Pal did (the draft is not kept:
    evaluation tickets are deleted after each case); `verdict` the judge's answer."""
    __tablename__ = "eval_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("eval_runs.id", ondelete="CASCADE"), index=True)
    case_id: Mapped[int | None] = mapped_column(ForeignKey("test_cases.id", ondelete="SET NULL"), index=True)
    n: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(200), default="")
    passed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    checks: Mapped[dict] = mapped_column(JSON, default=dict)
    scores: Mapped[dict] = mapped_column(JSON, default=dict)
    output: Mapped[dict] = mapped_column(JSON, default=dict)
    verdict: Mapped[dict] = mapped_column(JSON, default=dict)
    cost_micros: Mapped[int] = mapped_column(Integer, default=0)
    ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(String(500), default="")

    run: Mapped[EvalRun] = relationship(back_populates="results")


# ---------- Connections (stage 8) ----------

class Mailbox(Base):
    """The desk's email inbox: customers write to it, and approved replies go out from it
    (mail.py). Gmail with an app password: IMAP reads, SMTP sends. The password is stored
    encrypted (crypto.py). A sample mailbox (the demo's) reads a practice inbox and sends nothing."""
    __tablename__ = "mailboxes"

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), unique=True)
    address: Mapped[str] = mapped_column(String(254))
    password_encrypted: Mapped[str] = mapped_column(Text, default="")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_counts: Mapped[dict] = mapped_column(JSON, default=dict)   # {"new": 1, "replies": 2, "skipped": 0}
    last_error: Mapped[str] = mapped_column(String(300), default="")
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    created_by: Mapped[User | None] = relationship()


class Connection(Base):
    """A link to another system's tickets: Ticket Tock (ticket_tock.py). Its API key is stored
    encrypted; `synced_until` is Ticket Tock's own clock at the last sync, so the next one asks
    only for what changed since. A sample connection (the demo's) talks to a practice Ticket Tock."""
    __tablename__ = "connections"

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), unique=True)
    kind: Mapped[str] = mapped_column(String(20), default="tickettock")
    base_url: Mapped[str] = mapped_column(String(300))
    key_encrypted: Mapped[str] = mapped_column(Text, default="")
    key_hint: Mapped[str] = mapped_column(String(12), default="")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    synced_until: Mapped[datetime | None] = mapped_column(DateTime)
    last_counts: Mapped[dict] = mapped_column(JSON, default=dict)   # {"new": 1, "replies": 2, "closed": 0}
    last_error: Mapped[str] = mapped_column(String(300), default="")
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    created_by: Mapped[User | None] = relationship()


# ---------- The Article Gap Finder (stage 9) ----------

class GapTicket(Base):
    """A ticket the Article Gap Finder is done with. status: drafted (an article was drafted
    from it and its group; `article_id`) or dismissed (a person said no article is needed)."""
    __tablename__ = "gap_tickets"

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), unique=True)
    status: Mapped[str] = mapped_column(String(10))
    article_id: Mapped[int | None] = mapped_column(ForeignKey("articles.id", ondelete="SET NULL"), index=True)
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ticket: Mapped[Ticket] = relationship()
    article: Mapped[Article | None] = relationship()
    decided_by: Mapped[User | None] = relationship()


class Translation(Base):
    """A message or a draft in English, for a team member who doesn't read the customer's language.
    kind: message (a TicketMessage) or draft (a Draft's reply); `ref_id` is that row's id. Made once
    (a low-effort Claude call, or the practice word list) and kept."""
    __tablename__ = "translations"
    __table_args__ = (UniqueConstraint("kind", "ref_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10))
    ref_id: Mapped[int] = mapped_column(Integer)
    language: Mapped[str] = mapped_column(String(10), default="")
    english: Mapped[str] = mapped_column(Text, default="")
    practice: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    cost_micros: Mapped[int] = mapped_column(Integer, default=0)
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    created_by: Mapped[User | None] = relationship()


class Replay(Base):
    """A ticket drafted again with other settings (prompt version, model, effort, top-k), to compare
    with the draft it had. The replay runs on a hidden copy of the ticket (`copy_id`, a closed ticket
    with a number below 0), so its draft can never be sent and its proposals never reach a person.
    `base_draft_id` is the draft it is compared with; `draft_id` the replay's own."""
    __tablename__ = "replays"

    id: Mapped[int] = mapped_column(primary_key=True)
    desk_id: Mapped[int] = mapped_column(ForeignKey("desks.id", ondelete="CASCADE"), index=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    copy_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id", ondelete="SET NULL"), index=True)
    base_draft_id: Mapped[int | None] = mapped_column(ForeignKey("drafts.id", ondelete="SET NULL"), index=True)
    draft_id: Mapped[int | None] = mapped_column(ForeignKey("drafts.id", ondelete="SET NULL"), index=True)
    prompt_version: Mapped[str] = mapped_column(String(20), default="v1")
    model: Mapped[str] = mapped_column(String(60), default="")
    effort: Mapped[str] = mapped_column(String(10), default="medium")
    top_k: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    note: Mapped[str] = mapped_column(String(300), default="")
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ticket: Mapped[Ticket] = relationship(foreign_keys=[ticket_id])
    copy: Mapped[Ticket | None] = relationship(foreign_keys=[copy_id])
    base_draft: Mapped[Draft | None] = relationship(foreign_keys=[base_draft_id])
    draft: Mapped[Draft | None] = relationship(foreign_keys=[draft_id])
    created_by: Mapped[User | None] = relationship()
