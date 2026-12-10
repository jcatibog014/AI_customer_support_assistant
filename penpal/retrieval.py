"""Retrieval: finding the passages of the help articles that answer a question.

Three ways to rank passages (ported from Page Turner):

1. **Meaning (vector search).** The question is embedded with the desk's model (as a
   "query"), and every passage gets the COSINE of its vector and the question's: 1 = the
   same direction, 0 = unrelated. All the vectors sit in one numpy matrix, so this is a
   single matrix-times-vector.

2. **Words (BM25).** The classic keyword score, written out by hand below. A passage
   scores for each question word it contains, more when:
   - the word is RARE among the passages (IDF: "inabel" tells more than "order"),
   - it is said more often in the passage, with diminishing returns (k1 = 1.2),
   - the passage is SHORT (b = 0.75: a word in 40 words means more than in 400).
   Words are lowercased and given a rough root ("refunds" -> "refund"); common words
   ("the", "how", "do") are skipped.

3. **Hybrid (Reciprocal Rank Fusion).** Cosines and BM25 scores aren't on the same
   scale, so RRF ignores the scores and adds up RANKS: each list gives a passage
   1 / (60 + its rank). A passage near the top of BOTH lists wins; one that only one
   list found can still make it.

Every hit keeps all its numbers, so Find Passages can show WHY a passage came up.

When even the best passage is far from the question (its cosine is under the FLOOR
for that model), the result is WEAK: the draft then says no article answers this, and
the ticket is flagged for a person.

What is searched is loaded once per desk and kept in memory (`IndexData`) until a
passage changes.
"""
import math
import re
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass, field

import numpy as np
from markupsafe import Markup, escape
from sqlalchemy import func, select

from . import budget, chunking, embeddings, indexing, pricing
from .models import Article, Chunk

MODES = {"hybrid": "Hybrid", "vector": "Meaning", "keyword": "Words"}
MODE_NOTES = {
    "hybrid": "Both lists, fused by rank",
    "vector": "Embeddings: close in meaning",
    "keyword": "BM25: the question's words",
}
TOP_KS = (3, 5, 10)
DEFAULT_K = 5
POOL = 50                 # how far down each list RRF looks
RRF_K = 60
K1, B = 1.2, 0.75
CACHE_SIZE = 8            # desks kept in memory
QUERY_MAX = 500
# The cosine under which even the best passage is a weak match. Practice vectors share
# fewer features, so their cosines run lower than Voyage's.
FLOORS = {embeddings.PRACTICE_MODEL: 0.18}
VOYAGE_FLOOR = 0.35
COVERAGE_FLOOR = 0.5       # words search: the best passage holds at least half the question's words
SKIP = embeddings.STOP_WORDS | {"po", "ba", "na", "ng", "sa", "ko", "ang", "yung", "ung", "lang", "naman", "pa"}
WORD = re.compile(r"[a-z0-9]+")


class SearchProblem(Exception):
    """The search couldn't run. The message is for the page."""


def terms(text):
    """The words BM25 and highlighting look at: lowercase roots, without the common words."""
    return [embeddings.stem(word) for word in WORD.findall(text.lower()) if word not in SKIP]


def floor_of(model):
    return FLOORS.get(model, VOYAGE_FLOOR)


# ---------- What is searched, in memory ----------

@dataclass
class IndexData:
    ids: np.ndarray          # chunk ids, one per row
    matrix: np.ndarray       # one vector per row (zeros where not embedded yet)
    embedded: np.ndarray     # True where the row has a vector of the desk's model
    postings: dict           # term -> [(row, times in the passage)]
    lengths: np.ndarray      # terms in each passage

    @property
    def size(self):
        return len(self.ids)

    @property
    def average_length(self):
        return float(self.lengths.mean()) if self.size else 0.0


def make_index(rows, model, dims):
    """IndexData from rows with id, title, heading, text, embed_model and embedding (bytes or None).
    Each passage's words for BM25 are its article's title, its heading and its text."""
    matrix = np.zeros((len(rows), dims), np.float32)
    embedded = np.zeros(len(rows), bool)
    postings, lengths = defaultdict(list), np.zeros(len(rows), np.float32)
    for at, row in enumerate(rows):
        if row.embedding is not None and row.embed_model == model:
            vector = embeddings.from_blob(row.embedding)
            if len(vector) == dims:
                matrix[at], embedded[at] = vector, True
        words = Counter(terms(chunking.embed_text(row.title, row.heading, row.text)))
        for term, times in words.items():
            postings[term].append((at, times))
        lengths[at] = sum(words.values())
    return IndexData(np.array([row.id for row in rows], np.int64), matrix, embedded, dict(postings), lengths)


def _dims(model):
    if model == embeddings.PRACTICE_MODEL:
        return embeddings.PRACTICE_DIMS
    found = pricing.EMBED_MODELS.get(model)
    return found.dims if found else embeddings.PRACTICE_DIMS


def index_data(s, app, desk, model):
    """The desk's passages in memory, loaded again only when one of them changed."""
    count, done, last, newest = s.execute(
        select(func.count(Chunk.id), func.count(Chunk.embedding), func.max(Chunk.id), func.max(Chunk.created_at))
        .where(Chunk.desk_id == desk.id)).one()
    key = (desk.id, count, done, last, newest, model)
    cache = app.extensions.setdefault("search_cache", {"lock": threading.Lock(), "items": OrderedDict()})
    with cache["lock"]:
        items = cache["items"]
        found = items.get(desk.id)
        if found is not None and found[0] == key:
            items.move_to_end(desk.id)
            return found[1]
    rows = s.execute(select(Chunk.id, Chunk.heading, Chunk.text, Chunk.embed_model, Chunk.embedding,
                            Article.title).join(Article, Article.id == Chunk.article_id)
                     .where(Chunk.desk_id == desk.id).order_by(Chunk.id)).all()
    data = make_index(rows, model, _dims(model))
    with cache["lock"]:
        items[desk.id] = (key, data)
        items.move_to_end(desk.id)
        while len(items) > CACHE_SIZE:
            items.popitem(last=False)
    return data


# ---------- The three rankings ----------

def ranked(scores, allowed, most):
    """Rows in order of score (best first), only allowed rows, at most `most`."""
    rows = np.flatnonzero(allowed)
    if not len(rows):
        return []
    top = rows[np.argsort(-scores[rows], kind="stable")][:most]
    return [int(row) for row in top]


def vector_scores(data, query_vector):
    """The cosine of every passage with the question (both have length 1: a dot product)."""
    return data.matrix @ np.asarray(query_vector, np.float32)


def bm25_scores(data, query_terms):
    """BM25 for every passage: the sum, over the question's words, of
    idf x times x (k1 + 1) / (times + k1 x (1 - b + b x length / average length))."""
    scores = np.zeros(data.size, np.float32)
    n, average = data.size, data.average_length or 1.0
    for term in set(query_terms):
        found = data.postings.get(term)
        if not found:
            continue
        idf = math.log(1 + (n - len(found) + 0.5) / (len(found) + 0.5))
        for row, times in found:
            scores[row] += idf * times * (K1 + 1) / (times + K1 * (1 - B + B * data.lengths[row] / average))
    return scores


def word_coverage(data, row, query_terms):
    """The share of the question's (different) words that this passage holds."""
    wanted = set(query_terms)
    if not wanted:
        return 0.0
    held = sum(1 for term in wanted if any(at == row for at, _ in data.postings.get(term, ())))
    return held / len(wanted)


def rrf(*lists, k=RRF_K):
    """Reciprocal Rank Fusion: {row: sum of 1 / (k + rank)} over the lists (ranks from 1)."""
    fused = defaultdict(float)
    for rows in lists:
        for rank, row in enumerate(rows, start=1):
            fused[row] += 1 / (k + rank)
    return dict(fused)


# ---------- A search ----------

@dataclass
class Hit:
    chunk_id: int
    rank: int
    vector: float | None = None       # cosine with the question
    vector_rank: int | None = None
    keyword: float | None = None      # BM25
    keyword_rank: int | None = None
    fused: float | None = None        # RRF
    chunk: Chunk | None = None

    @property
    def article(self):
        return self.chunk.article


@dataclass
class SearchResult:
    query: str
    mode: str
    k: int
    hits: list
    searched: int                 # passages searched
    waiting: int                  # passages without a vector (meaning search can't see them)
    weak: bool
    floor: float
    best: float | None            # the best cosine
    timings: dict                 # step -> milliseconds
    cost_micros: int = 0
    embed_model: str = ""
    query_terms: list = field(default_factory=list)


def search(s, app, desk, user, query, mode="hybrid", k=DEFAULT_K, moment=None):
    """Find the k passages of this desk's published articles that best answer `query`.
    The caller commits (a Voyage search writes its cost to the ledger)."""
    from .dates import utcnow
    moment = moment or utcnow()
    query = " ".join(query.split())[:QUERY_MAX]
    mode = mode if mode in MODES else "hybrid"
    k = k if k in TOP_KS else DEFAULT_K
    model = indexing.current_model(s, app, desk)
    timings, clock = {}, time.perf_counter()

    def lap(step):
        nonlocal clock
        now = time.perf_counter()
        timings[step] = round((now - clock) * 1000, 1)
        clock = now

    data = index_data(s, app, desk, model)
    everything = np.ones(data.size, bool)
    lap("load")

    query_terms = terms(query)
    cost = 0
    vector_rows, keyword_rows, cosines, bm25 = [], [], None, None
    if mode != "keyword":
        try:
            embedder = embeddings.embedder_for(app, model)
            if not embedder.practice:
                budget.check_cap(s, app, moment, pricing.voyage_cost_micros(model, 100))
            embedded = embedder.embed([query], "query")
        except embeddings.EmbedError as problem:
            raise SearchProblem(problem.message) from problem
        except budget.OverBudget as stop:
            raise SearchProblem(str(stop)) from stop
        if not embedder.practice:
            cost += pricing.voyage_cost_micros(model, embedded.tokens)
        lap("embed")
        cosines = vector_scores(data, embedded.vectors[0])
        vector_rows = ranked(cosines, everything & data.embedded, POOL)
        lap("vector")
    if mode != "vector":
        bm25 = bm25_scores(data, query_terms)
        keyword_rows = ranked(bm25, everything & (bm25 > 0), POOL)
        lap("keyword")

    if mode == "vector":
        order, fused = vector_rows, {}
    elif mode == "keyword":
        order, fused = keyword_rows, {}
    else:
        fused = rrf(vector_rows, keyword_rows)
        order = sorted(fused, key=lambda row: (-fused[row], row))
        lap("fuse")

    vector_place = {row: rank for rank, row in enumerate(vector_rows, start=1)}
    keyword_place = {row: rank for rank, row in enumerate(keyword_rows, start=1)}
    hits = [Hit(int(data.ids[row]), rank,
                vector=None if cosines is None or not data.embedded[row] else round(float(cosines[row]), 4),
                vector_rank=vector_place.get(row),
                keyword=None if bm25 is None or row not in keyword_place else round(float(bm25[row]), 3),
                keyword_rank=keyword_place.get(row),
                fused=round(fused[row], 5) if row in fused else None)
            for rank, row in enumerate(order[:k], start=1)]

    chunks = {chunk.id: chunk for chunk in s.scalars(select(Chunk).where(Chunk.id.in_([h.chunk_id for h in hits])))}
    for found in hits:
        found.chunk = chunks.get(found.chunk_id)
    hits = [found for found in hits if found.chunk is not None]

    best = float(cosines[vector_rows[0]]) if vector_rows else None
    floor = floor_of(model)
    coverage = word_coverage(data, keyword_rows[0], query_terms) if keyword_rows else 0.0
    # Weak: nothing found, or the closest passage in meaning is still far. Words search has
    # no cosine to judge by, so there the best passage must hold at least half the question's
    # words (with no vectors yet, hybrid goes by its words too).
    if not hits:
        weak = True
    elif best is not None:
        weak = best < floor
    else:
        weak = mode == "vector" or coverage < COVERAGE_FLOOR
    if cost:
        budget.record(s, desk.id, user, "voyage", "search", cost, moment)
    timings["total"] = round(sum(timings.values()), 1)
    return SearchResult(query, mode, k, hits, searched=data.size, waiting=int((~data.embedded).sum()),
                        weak=weak, floor=floor, best=round(best, 4) if best is not None else None, timings=timings,
                        cost_micros=cost, embed_model=model, query_terms=query_terms)


def best_articles(result, most=10):
    """One hit per article (its best passage), in order: for the Help Center."""
    seen, out = set(), []
    for found in result.hits:
        if found.chunk.article_id not in seen:
            seen.add(found.chunk.article_id)
            out.append(found)
    return out[:most]


# ---------- Showing it ----------

def highlight(text, query_terms):
    """The text, safe for HTML, with the question's words in <mark>."""
    wanted = set(query_terms)
    if not wanted:
        return escape(text)
    out, at = [], 0
    for found in re.finditer(r"[A-Za-z0-9]+", text):
        word = found.group().lower()
        if word in SKIP or embeddings.stem(word) not in wanted:
            continue
        out.append(escape(text[at:found.start()]))
        out.append(Markup("<mark>") + escape(found.group()) + Markup("</mark>"))
        at = found.end()
    out.append(escape(text[at:]))
    return Markup("").join(out)
