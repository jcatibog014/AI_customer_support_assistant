"""The data model: every table, as a Python class (SQLAlchemy 2.0, typed).

    desks ──< users             (the support team: Agents, Team Leads, Admins)
      ├──< invites              (one-time links that add a team member with a role)
      ├──< settings             (the desk's choices: Claude model, effort, refund limit...)
      ├──< usage_ledger         (what every paid Claude or Voyage call cost)
      ├──< audit_events         (the history: append-only, each line chained to the one before)
      ├──< article_categories ──< articles ──< article_versions
      │                          (help articles: a working copy, and every published text)
      ├──< chunks               (the passages of each published version, with vectors, for search)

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

from sqlalchemy import (Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, LargeBinary, String, Text,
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
