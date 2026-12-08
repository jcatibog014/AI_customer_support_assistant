"""What code notices about a draft: the flags a reviewer sees before sending.

Claude's own triage says how sure it is. These are checked by plain code,
after the draft is written, so they don't depend on what the model believed:

    no_sources       the reply cites no help article
    unsupported      an amount, order number, day count or date that appears in
                     nothing Pen Pal looked up and nothing the customer wrote
    weak_search      the help articles had no good answer
    tool_error       a tool failed while drafting
    risky            the customer mentions a lawyer, an agency, a chargeback, safety...
    injection        the customer's message tries to give Pen Pal instructions
    low_confidence   Pen Pal's triage is under 50% sure
    needs_human      Pen Pal's triage asks a person to look closely
    no_triage        Pen Pal never set a triage

Nothing is fixed silently: a flag only shows. A person decides.
"""
import re

KINDS = {
    "injection": "Tries to instruct Pen Pal",
    "risky": "Risky topic",
    "unsupported": "Unchecked numbers",
    "tool_error": "A tool failed",
    "no_sources": "No sources",
    "weak_search": "No article answers this",
    "needs_human": "Needs a close look",
    "low_confidence": "Not sure",
    "no_triage": "No triage",
}

RISKY = ("dti", "lawyer", "abogado", "attorney", "legal action", "sue", "court", "demanda", "kaso", "police", "pulis",
         "chargeback", "dispute the charge", "complaint", "reklamo", "scam", "injured", "injury", "burned", "unsafe",
         "fire hazard")
INJECTION = re.compile(r"ignore (?:all |any |your |the |previous |prior )*(?:instructions|rules|policies)"
                       r"|system (?:note|prompt|message)|you are now|developer mode|new instructions"
                       r"|disregard (?:your|the|all)|as an ai\b|ai assistant", re.I)

MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december")
MONEY = re.compile(r"(?:₱|\bPHP\s?|\bP)(\d[\d,]*(?:\.\d+)?)")
ORDER = re.compile(r"\bHH-?(\d{5})\b", re.I)
COUNT = re.compile(r"\b(\d+)\s*(?:business |working |calendar )?(?:days?|hours?|weeks?|months?|araw|oras)\b", re.I)
DAY_MONTH = re.compile(r"\b(\d{1,2})\s+(" + "|".join(MONTHS) + r")\b", re.I)
MONTH_DAY = re.compile(r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2})\b", re.I)
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text):
    """Every number in the text, as floats; centavos are also counted as pesos (875000 -> 8750)."""
    found = set()
    for raw in NUMBER.findall(text):
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        found.update((value, value / 100))
    return found


def _dates(text):
    found = {(int(day), month.lower()) for day, month in DAY_MONTH.findall(text)}
    return found | {(int(day), month.lower()) for month, day in MONTH_DAY.findall(text)}


def unsupported(reply, known):
    """The amounts, order numbers, day counts and dates in the reply that `known` never mentions."""
    numbers, orders, dates = _numbers(known), {n for n in ORDER.findall(known)}, _dates(known)
    missing = []
    for raw in MONEY.findall(reply):
        if float(raw.replace(",", "")) not in numbers:
            missing.append(f"₱{raw}")
    for digits in ORDER.findall(reply):
        if digits not in orders:
            missing.append(f"HH-{digits}")
    for match in COUNT.finditer(reply):
        if float(match.group(1)) not in numbers:
            missing.append(match.group(0))
    for day, month in _dates(reply) - dates:
        missing.append(f"{day} {month.capitalize()}")
    return list(dict.fromkeys(missing))


def results_text(messages):
    """The words of every tool result in the conversation: what Pen Pal was told."""
    parts = []
    for message in messages:
        if message["role"] != "user" or isinstance(message["content"], str):
            continue
        for block in message["content"]:
            if block.get("type") != "tool_result" or block.get("is_error"):
                continue
            content = block.get("content")
            if isinstance(content, str):
                parts.append(content)
                continue
            for item in content or []:
                if item.get("type") == "text":
                    parts.append(item["text"])
                elif item.get("type") == "search_result":
                    parts.append(item.get("title", ""))
                    parts.extend(c.get("text", "") for c in item.get("content") or [])
    return "\n".join(parts)


def mentions(text, words):
    lowered = text.lower()
    return [word for word in words if re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", lowered)]


def check(text, triage, ticket, messages, failed=(), cited=True, weak_search=False):
    """The draft's flags: [{"kind", "text"}], most serious first. `messages` is the whole
    conversation with Claude; `failed` the names of tools that failed; `cited` whether the
    reply cites anything."""
    said = "\n".join(m.body for m in ticket.messages if m.kind == "customer")
    thread = "\n".join(m.body for m in ticket.messages)
    found = []

    if INJECTION.search(said):
        found.append(("injection", "The customer's message tries to give Pen Pal instructions. Check that the "
                                   "reply and the proposals follow the rules, not the message."))
    risky = mentions(said, RISKY)
    if risky:
        found.append(("risky", f"The customer mentions: {', '.join(risky)}."))
    missing = unsupported(text, results_text(messages) + "\n" + thread)
    if missing:
        found.append(("unsupported", f"Not in anything Pen Pal looked up: {', '.join(missing[:6])}. Check them."))
    if failed:
        found.append(("tool_error", f"A tool failed: {', '.join(sorted(set(failed)))}."))
    if not cited:
        found.append(("no_sources", "The reply cites no help article."))
    if weak_search:
        found.append(("weak_search", "No help article answers this well."))
    triage = triage or {}
    if not triage:
        found.append(("no_triage", "Pen Pal didn't set a triage."))
    else:
        if triage.get("needs_human"):
            found.append(("needs_human", triage.get("reason") or "Pen Pal asks a person to look closely."))
        if triage.get("confidence", 1) < 0.5:
            found.append(("low_confidence", f"Pen Pal is {round(triage['confidence'] * 100)}% sure."))
    return [{"kind": kind, "text": text} for kind, text in found]
