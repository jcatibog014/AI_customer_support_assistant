"""The Claude models Pen Pal can use, and what they cost.

Prices are US dollars per million tokens (Anthropic's price list, November
2026). We count money in MICRO-DOLLARS (an int: 1_000_000 = $1), so a
thousand small calls add up exactly.

- input: what we send (the instructions, the ticket, the tool results)
- output: what Claude writes, its thinking included (thinking is billed as output)
- cache_write / cache_read: each step of a draft is marked for the prompt cache, so the
  next step reads the earlier ones back for a small part of the price.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    note: str
    input: float        # $ per million tokens
    output: float
    cache_read: float
    cache_write: float
    # Server-side refusal fallback (llm.py): Opus and Sonnet have it, Haiku doesn't.
    fallback: bool


MODELS = {
    "claude-opus-5-5": Model("claude-opus-5-5", "Claude Opus 5.5", "The best drafts. About 5 to 10 cents a draft.",
                             4.00, 20.00, 0.20, 5.00, True),
    "claude-sonnet-5-5": Model("claude-sonnet-5-5", "Claude Sonnet 5.5", "Fast and good, about half the price of Opus.",
                               2.00, 10.00, 0.10, 2.50, True),
    "claude-haiku-5-5": Model("claude-haiku-5-5", "Claude Haiku 5.5", "The quickest and cheapest, with simpler drafts.",
                              0.10, 0.50, 0.01, 0.125, False),
}
DEFAULT_MODEL = "claude-opus-5-5"


def model(model_id):
    return MODELS.get(model_id) or MODELS[DEFAULT_MODEL]


def cost_micros(model_id, input_tokens=0, output_tokens=0, cache_read=0, cache_write=0):
    """What one call cost, in micro-dollars (rounded up, so we never count too little)."""
    m = model(model_id)
    # $ per million tokens x tokens = millionths of a dollar: exactly micro-dollars.
    micros = (input_tokens * m.input + output_tokens * m.output
              + cache_read * m.cache_read + cache_write * m.cache_write)
    return int(-(-micros // 1))


# ---------- Voyage AI (embeddings and reranking) ----------
# $ per million tokens, from docs.voyageai.com/docs/pricing (checked December 2026). Every
# Voyage account gets its first 200 million tokens free; we still count the list price, so
# the daily cap holds even when the free tokens run out.

@dataclass(frozen=True)
class VoyageModel:
    id: str
    label: str
    note: str
    price: float        # $ per million tokens
    dims: int = 1024    # the length of each vector (Voyage's default)


EMBED_MODELS = {
    "voyage-4": VoyageModel("voyage-4", "Voyage 4", "Good and cheap: the default.", 0.06),
    "voyage-4-lite": VoyageModel("voyage-4-lite", "Voyage 4 Lite", "The cheapest and quickest.", 0.02),
    "voyage-4-large": VoyageModel("voyage-4-large", "Voyage 4 Large", "The best search, at twice the price.", 0.12),
}
RERANK_MODELS = {
    "rerank-2.5": VoyageModel("rerank-2.5", "Rerank 2.5", "Reads each passage with the question.", 0.05, 0),
    "rerank-2.5-lite": VoyageModel("rerank-2.5-lite", "Rerank 2.5 Lite", "Quicker and cheaper.", 0.02, 0),
}
DEFAULT_EMBED_MODEL = "voyage-4"


def voyage_cost_micros(model_id, tokens):
    """What Voyage charges for `tokens` tokens, in micro-dollars (rounded up). The practice
    embedder is free."""
    found = EMBED_MODELS.get(model_id) or RERANK_MODELS.get(model_id)
    if found is None:
        return 0
    return int(-(-(tokens * found.price) // 1))


def dollars(micros):
    """125000 -> '$0.13'. Amounts under a cent keep 4 places, so they don't show as $0.00."""
    amount = (micros or 0) / 1_000_000
    if 0 < amount < 0.01:
        return f"${amount:.4f}"
    return f"${amount:,.2f}"


def cents(micros):
    """A short estimate for buttons: 'under 1 cent', 'about 3 cents', 'about $1.20'."""
    amount = (micros or 0) / 10_000
    if amount < 1:
        return "under 1 cent"
    if amount < 100:
        whole = round(amount)
        return f"about {whole} cent{'s' if whole != 1 else ''}"
    return f"about {dollars(micros)}"
