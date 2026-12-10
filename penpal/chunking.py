"""Cutting an article into passages ("chunks"): the first step of retrieval.

Search can't hand Claude every article, so each published version is cut into
passages of up to SIZE tokens, and each passage is embedded and searched on its
own. Help articles are short and well shaped, so Pen Pal uses one way to cut:

- a HEADING always starts a new passage (a passage stays about one thing);
- whole paragraphs and lists are packed together up to SIZE tokens;
- a paragraph bigger than that is split between its sentences.

Each passage keeps its heading ("Refund Times by Payment Method"). The heading and
the article's title go in front of the text when it is embedded, so a passage that
only says "1 to 3 business days" still says what it is about.

A passage's text is plain: no ** marks, a link keeps only its words, list items
keep their "- " so each stays on its own line (and is its own sentence).

Tokens here are an ESTIMATE (words and punctuation marks; long words count twice),
close to what embedding models count. (Ported from Page Turner, the paragraph way only.)
"""
import re
from dataclasses import dataclass

from . import articles, sentences

SIZE = 300
TOKEN = re.compile(r"\w+|[^\w\s]")


def approx_tokens(text):
    """About how many tokens a model would count: each word or mark is one, a long word two."""
    return sum(1 + len(piece) // 9 for piece in TOKEN.findall(text))


@dataclass
class Piece:
    """One passage, before it is saved as a models.Chunk."""
    position: int
    heading: str
    text: str
    tokens: int


def _plain(text):
    return articles.BOLD.sub(r"\1", articles.LINK.sub(r"\1", text))


def _units(body):
    """(heading, text) units in reading order: each paragraph or whole list is one unit,
    and a paragraph over SIZE tokens becomes one unit per sentence."""
    heading, units = "", []
    for kind, lines in articles.blocks(body):
        if kind in ("h2", "h3"):
            heading = _plain(lines[0])
            units.append((heading, None))   # a heading closes the passage before it
        elif kind == "ul":
            units.append((heading, "\n".join(f"- {_plain(line)}" for line in lines)))
        elif kind == "ol":
            units.append((heading, "\n".join(f"{n}. {_plain(line)}" for n, line in enumerate(lines, start=1))))
        else:
            text = _plain(lines[0])
            if approx_tokens(text) <= SIZE:
                units.append((heading, text))
            else:
                units.extend((heading, sentence) for sentence in sentences.split(text))
    return units


def chunk(body, size=SIZE):
    """The passages of one article body: [Piece], in reading order."""
    pieces, current, current_heading = [], [], ""

    def close():
        if current:
            text = "\n\n".join(current)
            pieces.append(Piece(len(pieces) + 1, current_heading, text, approx_tokens(text)))

    for heading, text in _units(body):
        if text is None:
            close()
            current, current_heading = [], heading
            continue
        if current and approx_tokens("\n\n".join(current + [text])) > size:
            close()
            current = []
        if not current:
            current_heading = heading
        current.append(text)
    close()
    return pieces


def embed_text(title, heading, text):
    """What is embedded (and what BM25 counts) for a passage: where it is, then what it says."""
    where = f"{title} > {heading}" if heading else title
    return f"{where}\n\n{text}"
