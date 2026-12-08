"""Help articles: saving, publishing, showing, and the sample shelf.

An article has a WORKING COPY (models.Article.title/body) and PUBLISHED
VERSIONS (models.ArticleVersion). Only the newest published version of a live
article reaches customers and Pen Pal's search. See models.Article.

The body is a small, safe kind of Markdown, the same blocks the retrieval
stage cuts into passages:

    ## A heading            ### A smaller heading
    - a list item           1. a numbered step
    A paragraph. **Bold** and [a link](https://example.com) work inside text.

Blocks are separated by one blank line. Everything else is plain text: the
renderer escapes all HTML first, so an article can never carry a <script>.
"""
import re
from dataclasses import dataclass
from pathlib import Path

from markupsafe import Markup, escape
from sqlalchemy import func, select

from .models import Article, ArticleCategory, ArticleVersion

SAMPLES = Path(__file__).parent / "samples" / "articles"
TITLE_MAX = 150
BODY_MAX = 20_000
NOTE_MAX = 200
CATEGORY_MAX = 80

# The sample shelf of Habi Home (Try Demo, or "Add the sample articles" on an empty desk).
SAMPLE_CATEGORIES = (
    ("Orders and Shipping", "Delivery times, fees, tracking, and changing an order."),
    ("Returns and Refunds", "What you can return, how, and when your money comes back."),
    ("Payments", "GCash, Maya, cards, cash on delivery, vouchers and installments."),
    ("Products and Care", "Caring for woven goods, warranties and made-to-order pieces."),
    ("Your Account", "Signing in, passwords, guest checkout and how to reach us."),
)


# ---------- Words and slugs ----------

def slugify(text, most=80):
    """'Returns & Refunds!' -> 'returns-refunds'."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:most].rstrip("-") or "article"


def unique_slug(s, model, desk, text):
    """A slug no other row of this desk has: add -2, -3... if needed."""
    base = slugify(text)
    taken = set(s.scalars(select(model.slug).where(model.desk_id == desk.id, model.slug.startswith(base))))
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def clean_body(text):
    """Windows line ends become \\n; no spaces at line ends; at most one blank line between blocks."""
    lines = [line.rstrip() for line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def form_problems(title, body):
    errors = {}
    if not title:
        errors["title"] = "Give the article a title."
    elif len(title) > TITLE_MAX:
        errors["title"] = f"Use at most {TITLE_MAX} characters."
    if not body:
        errors["body"] = "Write the article."
    elif len(body) > BODY_MAX:
        errors["body"] = f"Use at most {BODY_MAX:,} characters. Split a long article into two."
    return errors


# ---------- Showing the Markdown ----------

# Only web links and links inside this site (never javascript: or //another-site).
LINK = re.compile(r"\[([^\]\n]+)\]\(((?:https?://|/(?!/))[^\s()<>\"]*)\)")
BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
NUMBERED = re.compile(r"^\d{1,2}\.\s+")


def _inline(text):
    """Escape the text, then turn **bold** and [links](https://...) into tags."""
    html = str(escape(text))
    html = BOLD.sub(r"<strong>\1</strong>", html)

    def link(match):
        url = match.group(2)
        outside = url.startswith("http")
        extra = ' rel="noopener noreferrer" target="_blank"' if outside else ""
        return f'<a href="{url}"{extra}>{match.group(1)}</a>'
    return LINK.sub(link, html)


def blocks(body):
    """The body as (kind, lines) blocks: kind is h2, h3, ul, ol or p."""
    found = []
    for block in clean_body(body).split("\n\n"):
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        if len(lines) == 1 and lines[0].startswith("### "):
            found.append(("h3", [lines[0][4:].strip()]))
        elif len(lines) == 1 and lines[0].startswith("## "):
            found.append(("h2", [lines[0][3:].strip()]))
        elif all(line.startswith(("- ", "* ")) for line in lines):
            found.append(("ul", [line[2:].strip() for line in lines]))
        elif all(NUMBERED.match(line) for line in lines):
            found.append(("ol", [NUMBERED.sub("", line) for line in lines]))
        else:
            found.append(("p", [" ".join(lines)]))
    return found


def render(body):
    """Safe HTML for an article body. Headings get an id, so a link can point at them."""
    parts = []
    for kind, lines in blocks(body):
        if kind in ("h2", "h3"):
            parts.append(f'<{kind} id="{slugify(lines[0], 60)}">{_inline(lines[0])}</{kind}>')
        elif kind in ("ul", "ol"):
            items = "".join(f"<li>{_inline(line)}</li>" for line in lines)
            parts.append(f"<{kind}>{items}</{kind}>")
        else:
            parts.append(f"<p>{_inline(lines[0])}</p>")
    return Markup("\n".join(parts))


def plain(body):
    """The body as plain words (for snippets): no Markdown marks."""
    text = " ".join(" ".join(lines) for _, lines in blocks(body))
    text = LINK.sub(r"\1", text)
    return BOLD.sub(r"\1", text)


def summary(body, most=160):
    """The first words of the first paragraph."""
    for kind, lines in blocks(body):
        if kind == "p":
            text = plain(lines[0])
            return text if len(text) <= most else text[:most].rsplit(" ", 1)[0] + "…"
    return ""


# ---------- Finding ----------

def categories(s, desk):
    return s.scalars(select(ArticleCategory).where(ArticleCategory.desk_id == desk.id)
                     .order_by(ArticleCategory.position, ArticleCategory.name)).all()


def all_articles(s, desk):
    return s.scalars(select(Article).where(Article.desk_id == desk.id).order_by(Article.title)).all()


def live_articles(s, desk, category=None):
    """What customers may read: live articles that have a published version."""
    query = (select(Article).where(Article.desk_id == desk.id, Article.is_live.is_(True))
             .where(Article.versions.any()).order_by(Article.title))
    if category is not None:
        query = query.where(Article.category_id == category.id)
    return s.scalars(query).all()


def live_by_slug(s, desk, slug):
    article = s.scalar(select(Article).where(Article.desk_id == desk.id, Article.slug == slug))
    if article is None or not article.is_live or article.latest is None:
        return None
    return article


def count_live(s, desk):
    return s.scalar(select(func.count()).select_from(Article)
                    .where(Article.desk_id == desk.id, Article.is_live.is_(True), Article.versions.any()))


STOP_WORDS = set("""a an and are as at be but by can do does for from how i if in is it its my me of on or
our so that the their them then there this to was we what when where which who why will with you your
ako ang ba na ng po sa ko mo ung yung lang naman pa""".split())


def terms(text):
    """The words worth matching: lower case, no tiny or common words."""
    return [word for word in re.findall(r"[a-z0-9₱]+", text.lower()) if len(word) > 2 and word not in STOP_WORDS]


@dataclass
class Found:
    article: Article
    score: float
    snippet: str


def word_search(s, desk, query, most=10):
    """Live articles that share words with the query, best first: a title word counts 3,
    a body word 1. (Stage 3 replaces this with the real hybrid retrieval.)"""
    wanted = set(terms(query))
    if not wanted:
        return []
    found = []
    for article in live_articles(s, desk):
        version = article.latest
        title_words, body_words = terms(version.title), terms(plain(version.body))
        score = 3 * sum(word in wanted for word in title_words) + sum(word in wanted for word in body_words)
        if score:
            found.append(Found(article, score, _snippet(plain(version.body), wanted)))
    found.sort(key=lambda hit: (-hit.score, hit.article.title))
    return found[:most]


def _snippet(text, wanted, most=200):
    """The first sentence that holds a wanted word."""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if wanted & set(terms(sentence)):
            return sentence if len(sentence) <= most else sentence[:most].rsplit(" ", 1)[0] + "…"
    return summary(text, most)


# ---------- Changing ----------

def create(s, desk, user, title, body, category, moment, sample=False):
    article = Article(desk_id=desk.id, slug=unique_slug(s, Article, desk, title), title=title,
                      body=clean_body(body), category_id=category.id if category else None,
                      is_sample=sample, created_at=moment, updated_at=moment,
                      updated_by_id=user.id if user else None)
    s.add(article)
    s.flush()
    return article


def save(article, user, title, body, category, moment):
    """Change the working copy. Customers see nothing until it is published."""
    article.title, article.body = title, clean_body(body)
    article.category_id = category.id if category else None
    article.updated_at, article.updated_by_id = moment, user.id if user else None


def publish(s, article, user, moment, note=""):
    """Make the working copy the text customers and Pen Pal see. Returns the new version
    (or the newest one if nothing changed)."""
    article.is_live = True
    if not article.has_changes:
        return article.latest
    number = (article.latest.number if article.latest else 0) + 1
    version = ArticleVersion(article_id=article.id, number=number, title=article.title, body=article.body,
                             note=note[:NOTE_MAX], published_by_id=user.id if user else None,
                             published_at=moment)
    s.add(version)
    s.flush()
    s.expire(article, ["versions"])
    return version


def unpublish(article):
    """Hide it from customers and from Pen Pal's search. Its versions stay."""
    article.is_live = False


def restore(article, version, user, moment):
    """Copy an old version into the working copy (publish it to make it live again)."""
    article.title, article.body = version.title, version.body
    article.updated_at, article.updated_by_id = moment, user.id if user else None


def version_of(article, number):
    for version in article.versions:
        if version.number == number:
            return version
    return None


def add_category(s, desk, name, description="", position=None):
    if position is None:
        position = (s.scalar(select(func.max(ArticleCategory.position))
                             .where(ArticleCategory.desk_id == desk.id)) or 0) + 1
    category = ArticleCategory(desk_id=desk.id, slug=unique_slug(s, ArticleCategory, desk, name), name=name,
                               description=description, position=position)
    s.add(category)
    s.flush()
    return category


# ---------- The sample shelf ----------

@dataclass
class Sample:
    slug: str
    title: str
    category: str
    body: str


def read_samples():
    """penpal/samples/articles/*.md: "Title:" and "Category:" lines, a blank line, then the body."""
    samples = []
    for path in sorted(SAMPLES.glob("*.md")):
        head, _, body = path.read_text(encoding="utf-8").partition("\n\n")
        fields = dict(line.split(": ", 1) for line in head.splitlines())
        samples.append(Sample(path.stem.split("-", 1)[1], fields["Title"], fields["Category"], body.strip()))
    return samples


def add_samples(s, desk, user, moment):
    """The Habi Home shelf: its categories and every sample article, published. Returns the articles by slug."""
    shelf = {category.name: category for category in categories(s, desk)}
    for name, description in SAMPLE_CATEGORIES:
        if name not in shelf:
            shelf[name] = add_category(s, desk, name, description)
    made = {}
    for sample in read_samples():
        article = create(s, desk, user, sample.title, sample.body, shelf[sample.category], moment, sample=True)
        publish(s, article, user, moment, note="The first version.")
        made[sample.slug] = article
    return made


# ---------- Try Demo ----------

OLD_SHIPPING = ("- Visayas and Mindanao: 5 to 10 business days", "- Visayas and Mindanao: 7 to 12 business days")
HOLIDAY_DRAFT = """Christmas is our busiest season. Order early so your gifts arrive in time.

## Last Days to Order for Christmas

- Metro Manila: December 18
- Rest of Luzon: December 16
- Visayas and Mindanao: December 12

Made-to-order pieces must be ordered by November 20.

## Holiday Hours

Our team takes a break from December 24 to 26 and on January 1. Questions sent then are answered on the next working day."""


def fill_demo(s, desk, people, moment):
    """The demo's shelf: every sample article, published two months ago, plus a little history:
    a second version of Shipping Times (faster to Visayas and Mindanao), an edit to Gift Wrapping
    that isn't published yet, and a holiday draft."""
    from datetime import timedelta

    from . import audit
    from .models import ADMIN, LEAD
    admin, lead = people[ADMIN], people[LEAD]
    made = add_samples(s, desk, admin, moment - timedelta(days=60))

    shipping = made["shipping-times-and-fees"]
    shipping.latest.body = shipping.body.replace(*OLD_SHIPPING)
    shipping.updated_at, shipping.updated_by_id = moment - timedelta(days=12), admin.id
    publish(s, shipping, admin, moment - timedelta(days=12), note="Faster delivery to Visayas and Mindanao.")
    audit.log(s, desk.id, admin, audit.ARTICLE_PUBLISHED, moment - timedelta(days=12), field="version", new=2,
              note=shipping.title)

    gifts = made["gift-wrapping-and-messages"]
    gifts.body = gifts.body.replace("Gift wrapping costs ₱99 per order.",
                                    "Gift wrapping costs ₱120 per order (from January 1; ₱99 until then).")
    gifts.updated_at, gifts.updated_by_id = moment - timedelta(days=1), lead.id

    shelf = {category.name: category for category in categories(s, desk)}
    create(s, desk, lead, "Holiday Shipping Cut-Off Dates", HOLIDAY_DRAFT, shelf["Orders and Shipping"],
           moment - timedelta(hours=5), sample=True)


def _register_demo():
    from . import seed
    if fill_demo not in seed.fillers:
        seed.fillers.append(fill_demo)


_register_demo()
