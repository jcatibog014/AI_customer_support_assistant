"""Talking to Claude: one request in, one Reply out, and every way it can go wrong.

The request (Claude.ask), for answers that must have a SHAPE (a rewritten
search query, a generated test question, a judge's verdict):

- `client.beta.messages.create(...)` with the official `anthropic` SDK. The
  beta endpoint is for the **refusal fallback**: if a safety check stops the
  chosen model (`stop_reason == "refusal"`), the API itself can hand the
  request to another model (`fallbacks="default"`, beta
  `server-side-fallback-2026-07-01`). Haiku has no fallback.
- `output_config.format` is the JSON schema of the answer's Pydantic class,
  made with `anthropic.transform_schema()`: **structured outputs**, so the
  answer is always JSON of that shape.
- `output_config.effort` is set out loud ("medium" is Opus 5.5's own default).
  Thinking is adaptive and always on with these models; it isn't set here.

The chat answer (Claude.stream_answer) is different: it has CITATIONS, which
can't be used with structured outputs (the API refuses the two together), so it
is plain text. The passages go in as `search_result` blocks, one text block per
sentence, and each part of the answer comes back with `search_result_location`
citations: which result, and which of its blocks (sentences). It is STREAMED,
so the page can show the words as they come, and the long prompt is marked for
the prompt cache (top-level `cache_control`), so a follow-up reads the earlier
turns back cheaply.

Every failure becomes an LLMError with a plain message for the page and a
`code` for the Lab. The SDK's errors are caught from the most specific to the
least (an auth error is also a status error, which is also an API error), so
each one gets the right words.

One step of the drafting tool loop (Claude.step, stage 5) is a third kind: no
structured output (citations need plain text), the tools in a fixed order, and
EVERY content block returned as a dict, in order: thinking, text with its
citations, tool_use. assistant.py sends them back unchanged in the next request,
as Opus 5.5 requires (it checks that earlier turns, thinking included, come back
exactly as they were). It isn't streamed: drafts run in the background.

FakeClaude has the same methods. It answers in tests (always), and in
**practice mode** when no ANTHROPIC_API_KEY is set, so the whole app can be
tried for free.
"""
import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import pricing

MAX_TOKENS = 16_000
EFFORT = "medium"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
TIMEOUT_SECONDS = 300


@dataclass
class Reply:
    text: str                    # the JSON answer
    content: list                # the answer's content blocks, to send back unchanged in a repair turn
    stop_reason: str
    model: str                   # the model that actually answered (a fallback may have stepped in)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    fallback_used: bool = False

    def cost_micros(self):
        return pricing.cost_micros(self.model, self.input_tokens, self.output_tokens, self.cache_read, self.cache_write)


@dataclass
class Answer:
    """A streamed answer with citations. Each block is {"text": ..., "citations": [{search_result_index,
    start_block_index, end_block_index (exclusive), cited_text}]}: the answer is the blocks' texts, joined."""
    blocks: list
    stop_reason: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    fallback_used: bool = False

    @property
    def text(self):
        return "".join(block["text"] for block in self.blocks)

    def cost_micros(self):
        return pricing.cost_micros(self.model, self.input_tokens, self.output_tokens, self.cache_read, self.cache_write)


@dataclass
class Step:
    """One request of the tool loop: every content block (dicts, in order, to send back
    unchanged), why it stopped, and what it cost."""
    content: list
    stop_reason: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    fallback_used: bool = False

    @property
    def tool_uses(self):
        return [block for block in self.content if block.get("type") == "tool_use"]

    @property
    def text(self):
        return text_of(self.content)

    def cost_micros(self):
        return pricing.cost_micros(self.model, self.input_tokens, self.output_tokens, self.cache_read, self.cache_write)


class LLMError(Exception):
    """Claude couldn't give an answer. `message` is for people; `code` for the Quality Lab."""

    def __init__(self, code, message, retry=False, reply=None):
        super().__init__(message)
        self.code, self.message, self.retry, self.reply = code, message, retry, reply


@lru_cache(maxsize=16)
def json_schema(shape):
    """The JSON schema the API enforces, from a Pydantic class (made once per class)."""
    import anthropic
    return anthropic.transform_schema(shape)


def output_config(shape, effort=EFFORT):
    return {"effort": effort, "format": {"type": "json_schema", "schema": json_schema(shape)}}


def text_of(content):
    """The answer's text: the text blocks, joined (thinking blocks have none to show)."""
    return "".join(block.get("text", "") for block in content if block.get("type") == "text")


class Claude:
    practice = False

    def __init__(self, api_key=None):
        import anthropic
        self._anthropic = anthropic
        # No key: the SDK uses the `ant auth login` sign-in on this computer.
        extra = {"api_key": api_key} if api_key else {}
        self.client = anthropic.Anthropic(timeout=TIMEOUT_SECONDS, max_retries=2, **extra)

    def count_tokens(self, model, system, messages, shape):
        """What the request would cost in input tokens, asked before sending it (free)."""
        try:
            return self.client.messages.count_tokens(model=model, system=system, messages=messages,
                                                     output_config=output_config(shape)).input_tokens
        except self._anthropic.APIError as error:
            raise self._translate(error) from error

    def ask(self, model, system, messages, shape, effort=EFFORT):
        extra = {}
        if pricing.model(model).fallback:
            extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        try:
            response = self.client.beta.messages.create(
                model=model, max_tokens=MAX_TOKENS, system=system, messages=messages,
                output_config=output_config(shape, effort), **extra)
        except self._anthropic.APIError as error:
            raise self._translate(error) from error
        content = [block.to_dict() for block in response.content
                   if block.type in ("text", "thinking", "redacted_thinking")]
        usage = response.usage
        reply = Reply(
            text=text_of(content), content=content, stop_reason=response.stop_reason or "", model=response.model or model,
            input_tokens=usage.input_tokens or 0, output_tokens=usage.output_tokens or 0,
            cache_read=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_write=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            fallback_used=any(getattr(entry, "type", "") == "fallback_message"
                              for entry in (getattr(usage, "iterations", None) or [])))
        return check_stop(reply, getattr(response, "stop_details", None))

    def stream_answer(self, model, system, messages, effort=EFFORT):
        """Yield ("text", words) as Claude writes, then ("answer", Answer). Raises LLMError."""
        extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"} if pricing.model(model).fallback else {}
        try:
            with self.client.beta.messages.stream(
                    model=model, max_tokens=MAX_TOKENS, system=system, messages=messages,
                    output_config={"effort": effort}, cache_control={"type": "ephemeral"}, **extra) as stream:
                for event in stream:
                    if event.type == "text" and event.text:
                        yield "text", event.text
                final = stream.get_final_message()
        except self._anthropic.APIError as error:
            raise self._translate(error) from error
        blocks = []
        for block in final.content:
            if block.type != "text":
                continue  # thinking: not shown
            citations = [{"search_result_index": c.search_result_index, "start_block_index": c.start_block_index,
                          "end_block_index": c.end_block_index, "cited_text": c.cited_text}
                         for c in (block.citations or []) if c.type == "search_result_location"]
            blocks.append({"text": block.text, "citations": citations})
        usage = final.usage
        answer = Answer(
            blocks=blocks, stop_reason=final.stop_reason or "", model=final.model or model,
            input_tokens=usage.input_tokens or 0, output_tokens=usage.output_tokens or 0,
            cache_read=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_write=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            fallback_used=any(getattr(entry, "type", "") == "fallback_message"
                              for entry in (getattr(usage, "iterations", None) or [])))
        yield "answer", check_stop(answer, getattr(final, "stop_details", None))

    def step(self, model, system, messages, tools, effort=EFFORT):
        """One request of the tool loop. tool_choice stays "auto": Opus 5.5 refuses a forced
        tool call (400), so the loop checks for set_triage itself. The whole prompt is marked
        for the prompt cache (top-level cache_control): each step re-sends the earlier ones,
        which are then read back for a small part of the price."""
        extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"} if pricing.model(model).fallback else {}
        try:
            response = self.client.beta.messages.create(
                model=model, max_tokens=MAX_TOKENS, system=system, messages=messages, tools=tools,
                output_config={"effort": effort}, cache_control={"type": "ephemeral"}, **extra)
        except self._anthropic.APIError as error:
            raise self._translate(error) from error
        usage = response.usage
        step = Step(
            content=[block.to_dict() for block in response.content], stop_reason=response.stop_reason or "",
            model=response.model or model, input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_read=getattr(usage, "cache_read_input_tokens", 0) or 0,
            cache_write=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            fallback_used=any(getattr(entry, "type", "") == "fallback_message"
                              for entry in (getattr(usage, "iterations", None) or [])))
        # Before anything is used: a refused or cut-off turn may hold a half-written tool call.
        return check_stop(step, getattr(response, "stop_details", None))

    def _translate(self, error):
        a = self._anthropic
        # Most specific first: AuthenticationError is an APIStatusError, which is an APIError.
        if isinstance(error, a.AuthenticationError):
            return LLMError("auth", "Claude refused the API key. Check ANTHROPIC_API_KEY.")
        if isinstance(error, a.PermissionDeniedError):
            return LLMError("permission", "This API key can't use that model. The admin can choose another one.")
        if isinstance(error, a.RateLimitError):
            return LLMError("rate_limit", "Claude is getting too many requests from this site. Try again in a minute.", retry=True)
        if isinstance(error, (a.RequestTooLargeError, a.ContentTooLargeError)):
            return LLMError("too_large", "This request is too big for Claude. Ask about fewer documents and try again.")
        if isinstance(error, a.BadRequestError):
            detail = str(getattr(error, "message", "") or error).rstrip(".")
            return LLMError("bad_request", f"Claude couldn't take this request ({detail}).")
        if isinstance(error, a.APIStatusError):
            if error.status_code in (500, 502, 503, 504, 529):
                return LLMError("overloaded", "Claude is very busy right now. Try again in a few minutes.", retry=True)
            return LLMError("api", f"Claude answered with an error ({error.status_code}).")
        if isinstance(error, a.APITimeoutError):
            return LLMError("timeout", "Claude took too long to answer. Try again.", retry=True)
        if isinstance(error, a.APIConnectionError):
            return LLMError("connection", "We couldn't reach Claude. Check the internet connection and try again.", retry=True)
        return LLMError("api", "Something went wrong talking to Claude.")


def check_stop(reply, stop_details=None):
    """Why the answer ended, read BEFORE its content is used."""
    if reply.stop_reason == "refusal":
        category = getattr(stop_details, "category", None) if stop_details is not None else None
        raise LLMError("refusal", "Claude declined to answer this"
                       + (f" (its safety check: {category})." if category else "."), reply=reply)
    if reply.stop_reason == "max_tokens":
        raise LLMError("max_tokens", "Claude's answer was cut off because it was too long.",
                       reply=reply)
    return reply


@dataclass
class FakeClaude:
    """Answers without the internet. `script` is a list of answers, used in order: a dict (sent as
    JSON), a str (sent as it is, broken JSON included), an LLMError (raised), a (stop_reason, text)
    tuple, or a function of (messages, shape). When the script runs out, the last answer repeats.
    No script: an empty answer (later stages add practice answers made from the documents' own words)."""
    script: list | None = None
    practice: bool = True
    calls: list = field(default_factory=list)
    tokens_per_char: float = 0.25
    # For stream_answer, used in order like `script`: None (the practice answer), a list of
    # (sentence, words to cite) pairs, a plain str (no citations), or an LLMError.
    answers: list | None = None
    # For step (the tool loop), used in order: a list of content blocks (a tool_use without an
    # "id" gets one), a str (a text reply), a (stop_reason, blocks) tuple, an LLMError, or a
    # function of (messages, tools) giving one of those. None, or when it runs out: the
    # practice agent (practice_agent.py) decides.
    steps: list | None = None

    def count_tokens(self, model, system, messages, shape):
        return int((len(json.dumps(system)) + len(json.dumps(messages))) * self.tokens_per_char)

    def ask(self, model, system, messages, shape, effort=EFFORT):
        self.calls.append({"model": model, "system": system, "messages": messages, "shape": shape, "effort": effort})
        if self.script is None:
            answer = {}
        else:
            answer = self.script[min(len(self.calls), len(self.script)) - 1]
        if isinstance(answer, LLMError):
            raise answer
        if callable(answer):
            answer = answer(messages, shape)
        stop_reason = "end_turn"
        if isinstance(answer, tuple):  # (stop_reason, text): a cut-off or refused answer
            stop_reason, answer = answer
        text = answer if isinstance(answer, str) else json.dumps(answer)
        reply = Reply(text=text, content=[{"type": "text", "text": text}], stop_reason=stop_reason, model=model,
                      input_tokens=self.count_tokens(model, system, messages, shape), output_tokens=len(text) // 4)
        return check_stop(reply)


    def step(self, model, system, messages, tools, effort=EFFORT):
        done = sum(1 for call in self.calls if call.get("kind") == "step")
        # A copy: the loop goes on adding to `messages`, and tests look at what each step saw.
        self.calls.append({"kind": "step", "model": model, "system": system, "messages": json.loads(json.dumps(messages)),
                           "tools": tools, "effort": effort})
        plan = self.steps[done] if self.steps and done < len(self.steps) else None
        if callable(plan):
            plan = plan(messages, tools)
        if isinstance(plan, LLMError):
            raise plan
        if plan is None:
            from .practice_agent import next_step
            plan = next_step(messages, system)
        stop_reason = None
        if isinstance(plan, tuple):
            stop_reason, plan = plan
        content = [{"type": "text", "text": plan}] if isinstance(plan, str) else [dict(block) for block in plan]
        for n, block in enumerate(content):
            if block.get("type") == "tool_use" and "id" not in block:
                block["id"] = f"toolu_practice_{done + 1}_{n + 1}"
        if stop_reason is None:
            stop_reason = "tool_use" if any(block.get("type") == "tool_use" for block in content) else "end_turn"
        step = Step(content, stop_reason, model,
                    input_tokens=int((len(json.dumps(system)) + len(json.dumps(messages))) * self.tokens_per_char),
                    output_tokens=len(json.dumps(content)) // 4)
        return check_stop(step)

    def stream_answer(self, model, system, messages, effort=EFFORT):
        asked = sum(1 for call in self.calls if call.get("kind") == "answer")
        self.calls.append({"kind": "answer", "model": model, "system": system, "messages": messages, "effort": effort})
        plan = self.answers[min(asked, len(self.answers) - 1)] if self.answers else None
        if isinstance(plan, LLMError):
            raise plan
        results, question = search_results_of(messages)
        if plan is None:
            blocks = practice_answer(results, question)
        elif isinstance(plan, str):
            blocks = [{"text": plan, "citations": []}]
        else:
            blocks = scripted_answer(results, plan)
        answer = Answer(blocks, "end_turn", model,
                        input_tokens=int(len(json.dumps(messages)) * self.tokens_per_char),
                        output_tokens=len("".join(block["text"] for block in blocks)) // 4)
        for word in answer.text.split(" "):  # a few words at a time, like a real stream
            yield "text", word + " "
        yield "answer", answer


# ---------- The practice answer ----------

ABSTAIN = "The documents don't say."


def search_results_of(messages):
    """The last question's search results (each a list of sentence texts) and its words."""
    content = messages[-1]["content"]
    results = [[part["text"] for part in block["content"]] for block in content if block.get("type") == "search_result"]
    question = " ".join(block["text"] for block in content if block.get("type") == "text")
    return results, question


def cite(results, i, j):
    return {"search_result_index": i, "start_block_index": j, "end_block_index": j + 1, "cited_text": results[i][j]}


def practice_answer(results, question, most=3):
    """What practice mode answers (no Claude): the sentences that share the most words with the
    question, quoted as they are, each citing itself. It shows the whole pipeline working; it
    doesn't understand anything."""
    from .retrieval import terms
    wanted = set(terms(question))
    scored = []
    for i, sentences in enumerate(results):
        for j, sentence in enumerate(sentences):
            if len(sentence.split()) < 4:
                continue  # a heading
            shared = len(wanted & set(terms(sentence)))
            if shared:
                scored.append((-shared, i, j))
    chosen = sorted(sorted(scored)[:most], key=lambda item: (item[1], item[2]))
    if not chosen:
        return [{"text": f"{ABSTAIN} The passages found don't mention what you asked about.", "citations": []}]
    blocks = [{"text": "The documents say: ", "citations": []}]
    for n, (_, i, j) in enumerate(chosen):
        # The space goes before a sentence, so its tag sits right after its full stop.
        blocks.append({"text": (" " if n else "") + results[i][j].strip(), "citations": [cite(results, i, j)]})
    return blocks


def scripted_answer(results, plan):
    """A written answer (the demo's, and tests'): each (sentence, words) pair cites the first
    sentence of the search results that contains those words (None: no citation)."""
    blocks = []
    for sentence, words in plan:
        found = None
        if words:
            found = next(((i, j) for i, sentences in enumerate(results) for j, text in enumerate(sentences)
                          if words.lower() in text.lower()), None)
        blocks.append({"text": sentence, "citations": [cite(results, *found)] if found else []})
    return blocks


def signed_in():
    """True when someone ran `ant auth login` on this computer. Only checks that its two
    files exist: they are never opened here (the SDK reads them itself)."""
    if os.environ.get("ANTHROPIC_CONFIG_DIR"):
        base = Path(os.environ["ANTHROPIC_CONFIG_DIR"])
    elif os.name == "nt" and os.environ.get("APPDATA"):
        base = Path(os.environ["APPDATA"]) / "Anthropic"
    else:
        base = Path.home() / ".config" / "anthropic"
    profile = f"{os.environ.get('ANTHROPIC_PROFILE', 'default')}.json"
    return (base / "configs" / profile).is_file() and (base / "credentials" / profile).is_file()


def client_for(app):
    """The real Claude with a key or a sign-in, else the practice stand-in. Made once per app.
    Tests put their own FakeClaude on app.extensions["claude"] first (and never use a sign-in)."""
    if "claude" not in app.extensions:
        key = app.config.get("ANTHROPIC_API_KEY")
        if key:
            app.extensions["claude"] = Claude(key)
        elif app.config.get("USE_SIGN_IN", True) and signed_in():
            app.extensions["claude"] = Claude()
        else:
            app.extensions["claude"] = FakeClaude()
    return app.extensions["claude"]


def is_practice(app):
    """True when answers are the free practice ones (no key, no sign-in): no money, no limits."""
    return client_for(app).practice


def current_model(s, desk):
    """The Claude model the desk's Admin chose (Settings), or the default."""
    from . import settings_store
    return pricing.model(settings_store.get(s, desk, "model", pricing.DEFAULT_MODEL)).id
