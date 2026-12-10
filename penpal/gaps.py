"""The Article Gap Finder (stage 9): questions the help articles don't answer yet.

A ticket is a gap when its newest draft found no article good enough (the "weak_search"
or "no_sources" flag), or a person rejected the draft for "Missing information". Gaps are
grouped by what they ask: a ticket joins the group of its category it is most alike, if
at least SIMILAR (the practice embedder's word vectors: free, the same on every desk, and
instant on every page view). It matches words, not meaning: "wholesale" and "bulk" meet
only when the messages share other words, so a person may still see two groups as one.

For a group, "Draft an article" asks Claude (low effort, structured output) to write a
help article from the customers' questions and what the team said about them. Claude
doesn't know the shop's facts, so anything it can't take from the team's words is left
as "[Check: ...]" for a person to fill in. The article is saved as a draft: customers and
Pen Pal see nothing until an editor publishes it. Practice mode writes the outline
itself. The group's tickets are then marked done (`GapTicket`), as they are with
"Not a gap".
"""
import re
from dataclasses import dataclass, field
from html import escape

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from . import articles, budget, llm
from .embeddings import PracticeEmbedder, cosine
from .models import ArticleCategory, Draft, GapTicket, Ticket

WHY = {"weak_search": "No article answered", "no_sources": "Cited no article",
       "missing_info": "Rejected: missing information"}
SIMILAR = 0.18         # how alike (the practice embedder's cosine) a question must be to join a group
EFFORT = "low"
MOST = 8               # tickets sent to Claude for one article
# The help article category for a draft's triage category (the sample shop's categories).
CATEGORY_FOR = {"order_status": "Orders and Shipping", "shipping": "Orders and Shipping",
                "order_changes": "Orders and Shipping", "payments": "Payments", "returns_refunds": "Returns and Refunds",
                "product_care": "Products and Care", "warranty": "Products and Care", "account": "Your Account"}
GREETING = re.compile(r"^(hi|hello|hey|dear|good (morning|afternoon|evening|day)|magandang (araw|umaga|hapon|gabi))\b"
                      r"[^\n]{0,40}[,!]?$", re.IGNORECASE)
SMALL_WORDS = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "with"}


class ArticleDraft(BaseModel):
    """What Claude gives back for a gap."""
    title: str = Field(description="A short Title Case title, as a customer would search for it.")
    body: str = Field(description="The article in simple Markdown: short paragraphs, '## ' headings, '- ' lists, "
                                  "**bold**. Facts the team's notes don't give are written as [Check: what to fill in].")
    to_check: list[str] = Field(description="Each fact a person must check or fill in before publishing.")


@dataclass
class Found:
    ticket: Ticket
    draft: Draft
    why: list
    category: str

    @property
    def question(self):
        return self.ticket.messages[0].body if self.ticket.messages else ""


@dataclass
class Gap:
    items: list = field(default_factory=list)
    vectors: list = field(default_factory=list)

    @property
    def category(self):
        return self.items[0].category

    @property
    def ticket_ids(self):
        return [item.ticket.id for item in self.items]

    @property
    def title(self):
        """The group's first question: the others are alike."""
        return self.items[0].ticket.subject


def candidates(s, desk):
    """Tickets whose newest draft shows a gap and that nobody has dealt with, oldest first."""
    done = select(GapTicket.ticket_id).where(GapTicket.desk_id == desk.id)
    drafts = s.scalars(select(Draft).join(Ticket, Draft.ticket_id == Ticket.id)
                       .where(Draft.desk_id == desk.id, Ticket.number > 0, Ticket.id.not_in(done),
                              Draft.status.in_(("ready", "sent", "rejected")))
                       .options(selectinload(Draft.review), selectinload(Draft.ticket).selectinload(Ticket.messages))
                       .order_by(Draft.id)).all()
    newest = {}
    for draft in drafts:
        newest[draft.ticket_id] = draft
    found = []
    for draft in newest.values():
        why = [kind for kind in ("weak_search", "no_sources") if any(f.get("kind") == kind for f in draft.flags or [])]
        if draft.review is not None and draft.review.decision == "rejected" and draft.review.reason == "missing_info":
            why.append("missing_info")
        if why:
            found.append(Found(draft.ticket, draft, why, (draft.triage or {}).get("category") or "other"))
    found.sort(key=lambda item: item.ticket.created_at)
    return found


def group(found):
    """Alike questions together: oldest first, a ticket joins the group of its category it is
    most alike (its closest ticket there), if at least SIMILAR. Bigger groups first."""
    if not found:
        return []
    vectors = PracticeEmbedder().embed([f"{item.ticket.subject}\n{item.question}" for item in found]).vectors
    groups = []
    for item, vector in zip(found, vectors):
        best, home = SIMILAR, None
        for gap in groups:
            if gap.category != item.category:
                continue
            alike = max(cosine(vector, other) for other in gap.vectors)
            if alike >= best:
                best, home = alike, gap
        if home is None:
            home = Gap()
            groups.append(home)
        home.items.append(item)
        home.vectors.append(vector)
    return sorted(groups, key=lambda gap: (-len(gap.items), -max(i.ticket.created_at.timestamp() for i in gap.items)))


def open_gaps(s, desk):
    return group(candidates(s, desk))


def drafted(s, desk):
    """Articles drafted from gaps, newest first: [(article, tickets, who, when)]."""
    rows = s.scalars(select(GapTicket).where(GapTicket.desk_id == desk.id, GapTicket.status == "drafted",
                                             GapTicket.article_id.is_not(None))
                     .options(selectinload(GapTicket.article), selectinload(GapTicket.ticket),
                              selectinload(GapTicket.decided_by))
                     .order_by(GapTicket.created_at.desc())).all()
    out = {}
    for row in rows:
        out.setdefault(row.article_id, (row.article, [], row.decided_by, row.created_at))[1].append(row.ticket)
    return list(out.values())


def pick(s, desk, ticket_ids):
    """The open gap tickets among these ids (anything else is ignored)."""
    wanted = {int(n) for n in ticket_ids if str(n).isdigit()}
    return [item for item in candidates(s, desk) if item.ticket.id in wanted]


def dismiss(s, desk, user, items, moment):
    for item in items:
        s.add(GapTicket(desk_id=desk.id, ticket_id=item.ticket.id, status="dismissed", decided_by_id=user.id,
                        created_at=moment))


# ---------- Drafting an article ----------

def title_case(text):
    words = text.strip().rstrip("?!.").split()
    return " ".join(word if i and word.lower() in SMALL_WORDS else word[:1].upper() + word[1:]
                    for i, word in enumerate(words))


def team_words(item):
    """What the team already said about this question: the note on a rejected draft, and
    every reply a person sent."""
    said = []
    if item.draft.review is not None and item.draft.review.note:
        said.append(item.draft.review.note)
    said += [core(m.body) for m in item.ticket.messages if m.kind == "reply"]
    return [text for text in said if text]


def core(reply):
    """A reply without its greeting ("Hi Grace,") and its sign-off (the last short line)."""
    paragraphs = [p.strip() for p in reply.replace("\r\n", "\n").split("\n\n") if p.strip()]
    if paragraphs and GREETING.match(paragraphs[0]):
        paragraphs = paragraphs[1:]
    if len(paragraphs) > 1 and len(paragraphs[-1].split()) <= 4:
        paragraphs = paragraphs[:-1]
    return " ".join(" ".join(p.split()) for p in paragraphs)


def request_text(s, desk, items):
    titles = [a.title for a in articles.all_articles(s, desk)]
    parts = ["<existing_articles>\n" + "\n".join(f"- {escape(t)}" for t in titles) + "\n</existing_articles>"]
    for item in items[:MOST]:
        said = "\n".join(f"<team_said>{escape(text)}</team_said>" for text in team_words(item))
        parts.append(f"<ticket subject=\"{escape(item.ticket.subject)}\">\n<customer_message>{escape(item.question)}"
                     f"</customer_message>\n{said}\n</ticket>")
    return "\n\n".join(parts)


def practice_article(items):
    """Without Claude: the outline a person fills in, with the questions and the team's words."""
    questions = "\n".join(f"- “{item.ticket.subject}”" for item in items[:MOST])
    notes = [text for item in items for text in team_words(item)][:3]
    said = "\n".join(f"- {text[:240]}" for text in notes)
    body = (f"Customers have asked:\n\n{questions}\n\n## The Answer\n\n"
            "[Check: write the answer in two or three short sentences.]\n\n"
            + (f"What the team told customers so far:\n\n{said}\n\n" if said else "")
            + "## Still Need Help?\n\nWrite to us through **Contact Us** and we'll answer within one working day.")
    return ArticleDraft(title=title_case(items[0].ticket.subject), body=body,
                        to_check=["The answer, under The Answer", "The team's words, then delete that list"])


def draft_article(s, app, desk, user, items, moment, client=None):
    """Write an article for these gap tickets and save it as a draft. Returns (article, to_check).
    Raises budget.OverBudget or llm.LLMError. The caller commits."""
    client = client or llm.client_for(app)
    if client.practice:
        result = practice_article(items)
    else:
        budget.check_draft(s, app, user, moment)
        answer = client.ask(llm.current_model(s, desk), prompt(), [{"role": "user", "content": request_text(s, desk, items)}],
                            ArticleDraft, effort=EFFORT)
        budget.record(s, desk.id, user, "claude", "article", answer.cost_micros(), moment)
        try:
            result = ArticleDraft.model_validate_json(answer.text)
        except ValueError:
            raise llm.LLMError("unreadable", "Claude's article couldn't be read. Please try again.") from None
    wanted = CATEGORY_FOR.get(items[0].category)
    category = s.scalar(select(ArticleCategory).where(ArticleCategory.desk_id == desk.id,
                                                      ArticleCategory.name == wanted)) if wanted else None
    problems = articles.form_problems(result.title[:200], result.body)
    title = result.title[:200] if "title" not in problems else title_case(items[0].ticket.subject)[:200]
    article = articles.create(s, desk, user, title, result.body, category, moment, sample=desk.is_demo)
    for item in items:
        s.add(GapTicket(desk_id=desk.id, ticket_id=item.ticket.id, status="drafted", article_id=article.id,
                        decided_by_id=user.id, created_at=moment))
    return article, [text for text in result.to_check if text.strip()][:8]


def prompt():
    from pathlib import Path
    return (Path(__file__).parent / "prompts" / "gap_article.md").read_text(encoding="utf-8")
