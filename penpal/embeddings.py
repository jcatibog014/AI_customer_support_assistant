"""Embeddings: a passage becomes a list of numbers (a VECTOR) that stands for its meaning.

Two texts that mean nearly the same thing get vectors that point in nearly the same
direction, even when they share no words ("money back" and "refund"). Search
then compares directions: the COSINE of the angle between two vectors, which is just
their dot product once both have length 1 (we keep every vector at length 1).

Two embedders, with the same methods:

- **VoyageEmbedder** asks Voyage AI (the `voyageai` package). Passages are embedded with
  `input_type="document"` and questions with `input_type="query"`: Voyage adds a
  different short instruction to each, which makes questions find answers better.
  Passages go in batches (at most 128 texts and about 100,000 tokens a request), and
  Voyage's own token count is what we pay for.
- **PracticeEmbedder** needs no key and no internet. It hashes words and three-letter
  pieces of words ("refund" -> "#re", "ref", "efu", ...) into 256 numbers. It finds
  passages that share words or word parts, but it doesn't know that "money back" means
  "refund": a fair baseline, and what tests and the demo use.

Each passage remembers which model made its vector; a question is always embedded with
the desk's model, and only passages of that model are compared, because vectors from
two models can't be compared. (Ported from Page Turner.)

Vectors are saved as float32 bytes (`to_blob`): 1024 numbers x 4 bytes = 4 KB a passage.
"""
import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from . import chunking, pricing

PRACTICE_MODEL = "practice-256"
PRACTICE_DIMS = 256
BATCH_TEXTS = 128
BATCH_TOKENS = 100_000
STOP_WORDS = set("""a an and are as at be been but by can do for from has have if in into is it its may must not of
on or our so such than that the their them then there these they this to was we were what when which who will with
you your""".split())
# Question words say how something is asked, not what about: "How long does a refund take?"
# is about refunds. Skipped too, so questions don't match passages for their wording.
STOP_WORDS |= set("""how many much do does did i me my get why where about tell please should would could any""".split())
# What is left of "isn't", "don't" and "it's" once the apostrophe splits them, and "here".
STOP_WORDS |= set("""isn aren wasn don doesn didn won t s here""".split())


class EmbedError(Exception):
    """Embedding failed. `message` is for the page; `retry` says if trying later may help."""

    def __init__(self, message, retry=False):
        super().__init__(message)
        self.message = message
        self.retry = retry


@dataclass
class Embedded:
    vectors: np.ndarray   # one row per text, each of length 1
    tokens: int           # what the service counted (and charges for)


def normalise(matrix):
    matrix = np.asarray(matrix, dtype=np.float32)
    if matrix.ndim == 1:
        matrix = matrix[None, :]
    lengths = np.linalg.norm(matrix, axis=1, keepdims=True)
    lengths[lengths == 0] = 1
    return matrix / lengths


def to_blob(vector):
    return np.asarray(vector, dtype="<f4").tobytes()


def from_blob(blob):
    return np.frombuffer(blob, dtype="<f4")


def cosine(a, b):
    """How alike two vectors are: 1 the same direction, 0 unrelated (for unit vectors, a dot product)."""
    a, b = np.asarray(a, dtype=np.float32), np.asarray(b, dtype=np.float32)
    length = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(a @ b) / length if length else 0.0


# ---------- The practice embedder ----------

def stem(word):
    """A rough root, so "leaves", "leave" and "leaving" meet ("leav"): a common English ending
    comes off, then a final "e"."""
    for ending in ("ies", "ing", "ed", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            word = word[: -len(ending)] + ("y" if ending == "ies" else "")
            break
    if word.endswith("e") and len(word) > 4:  # "leave" -> "leav", but "code" stays (not "cod", cash on delivery)
        word = word[:-1]
    return word


FEATURE_WEIGHTS = {"w": 1.0, "t": 0.3}  # a whole word counts more than a 3-letter piece of one


def features(text):
    """What the practice embedder sees, and how often: whole words ("w:leave") and their
    3-letter pieces ("t:lea")."""
    found = Counter()
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        if word in STOP_WORDS:
            continue
        root = stem(word)
        found[f"w:{root}"] += 1
        padded = f"#{root}#"
        for i in range(len(padded) - 2):
            found[f"t:{padded[i:i + 3]}"] += 1
    return found


@lru_cache(maxsize=200_000)  # the same words and pieces come back all the time
def bucket(feature, dims):
    """Where a feature lands, and with which sign (a "hashing trick": no vocabulary to keep)."""
    number = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=8).digest(), "little")
    return number % dims, 1.0 if number >> 63 else -1.0


class PracticeEmbedder:
    model = PRACTICE_MODEL
    dims = PRACTICE_DIMS
    practice = True

    def embed(self, texts, input_type="document"):
        matrix = np.zeros((len(texts), self.dims), dtype=np.float32)
        for row, text in enumerate(texts):
            for feature, times in features(text).items():
                at, sign = bucket(feature, self.dims)
                # A word said 4 times isn't 4 times as important: the log keeps repeats from taking over.
                matrix[row, at] += sign * FEATURE_WEIGHTS[feature[0]] * (1 + math.log(times))
        return Embedded(normalise(matrix), sum(chunking.approx_tokens(text) for text in texts))


# ---------- Voyage AI ----------

def voyage_client(api_key):
    """The real Voyage client. Tests replace this function with a fake."""
    import voyageai
    return voyageai.Client(api_key=api_key, max_retries=3, timeout=60)


class VoyageEmbedder:
    practice = False

    def __init__(self, api_key, model=pricing.DEFAULT_EMBED_MODEL, dims=None):
        found = pricing.EMBED_MODELS.get(model)
        if found is None:
            raise EmbedError(f"Pen Pal doesn't know the Voyage model {model}.")
        self.model, self.dims = model, dims or found.dims
        self.client = voyage_client(api_key)

    def embed(self, texts, input_type="document"):
        vectors, tokens = [], 0
        for batch in batches(texts):
            try:
                result = self.client.embed(batch, model=self.model, input_type=input_type,
                                           output_dimension=self.dims, truncation=True)
            except Exception as error:  # the voyageai package's errors, and the network's
                raise translate(error) from error
            if len(result.embeddings) != len(batch):
                raise EmbedError("Voyage sent back the wrong number of vectors. Please try again.", retry=True)
            vectors.extend(result.embeddings)
            tokens += result.total_tokens
        return Embedded(normalise(vectors) if vectors else np.zeros((0, self.dims), np.float32), tokens)


def batches(texts):
    """Groups small enough for one request each."""
    batch, size = [], 0
    for text in texts:
        tokens = chunking.approx_tokens(text)
        if batch and (len(batch) >= BATCH_TEXTS or size + tokens > BATCH_TOKENS):
            yield batch
            batch, size = [], 0
        batch.append(text)
        size += tokens
    if batch:
        yield batch


def translate(error):
    """Any failure as an EmbedError in plain words (the most specific errors first)."""
    try:
        from voyageai import error as voyage
    except ImportError:  # pragma: no cover
        return EmbedError("Voyage couldn't be reached. Please try again.", retry=True)
    if isinstance(error, voyage.AuthenticationError):
        return EmbedError("Voyage refused the API key. Check VOYAGE_API_KEY.")
    if isinstance(error, voyage.RateLimitError):
        return EmbedError("Voyage is busy right now (too many requests). Please try again in a minute.", retry=True)
    if isinstance(error, (voyage.APIConnectionError, voyage.Timeout, voyage.ServiceUnavailableError,
                          voyage.ServerError, voyage.TryAgain)):
        return EmbedError("Voyage couldn't be reached or didn't answer. Please try again in a minute.", retry=True)
    if isinstance(error, (voyage.InvalidRequestError, voyage.MalformedRequestError)):
        return EmbedError(f"Voyage couldn't take that request: {error}")
    if isinstance(error, voyage.VoyageError):
        return EmbedError(f"Voyage had a problem: {error}", retry=True)
    return EmbedError("Voyage couldn't be reached. Please try again in a minute.", retry=True)


# ---------- Which embedder ----------

def has_voyage(app):
    return bool(app.config.get("VOYAGE_API_KEY"))


def default_model(app, desk):
    """A desk searches with Voyage when the site has a key, else with the practice embedder.
    A demo desk always uses the practice one (free, and indexed at once)."""
    if has_voyage(app) and not desk.is_demo:
        model = app.config.get("VOYAGE_MODEL") or pricing.DEFAULT_EMBED_MODEL
        return model if model in pricing.EMBED_MODELS else pricing.DEFAULT_EMBED_MODEL
    return PRACTICE_MODEL


def choices(app, desk):
    """The models this desk may search with: (id, label, note)."""
    out = [(PRACTICE_MODEL, "Practice embedder", "Free. Matches words and parts of words, not meaning.")]
    if has_voyage(app) and not desk.is_demo:
        out += [(m.id, m.label, f"{m.note} ${m.price:.2f} per million tokens.") for m in pricing.EMBED_MODELS.values()]
    return out


def label(model):
    if model == PRACTICE_MODEL:
        return "Practice embedder"
    found = pricing.EMBED_MODELS.get(model)
    return found.label if found else model


def embedder_for(app, model):
    """The embedder that makes (and reads) vectors of this model. Tests may put their own on
    app.extensions["embedders"][model]."""
    made = app.extensions.setdefault("embedders", {})
    if model not in made:
        if model == PRACTICE_MODEL:
            made[model] = PracticeEmbedder()
        elif not has_voyage(app):
            raise EmbedError("This desk searches with Voyage, and the site has no VOYAGE_API_KEY now. "
                             "An Admin can switch to the practice embedder in Settings > Desk.")
        else:
            made[model] = VoyageEmbedder(app.config["VOYAGE_API_KEY"], model)
    return made[model]
