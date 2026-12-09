"""The practice agent: what FakeClaude.step does in practice mode (no key) and in tests.

It plays Claude's part in the tool loop with simple rules, so the whole app (the
loop, the timeline, citations, proposed actions, triage, the eval suite) works
for free. It reads only what Claude would read: the messages so far.

1. First step: search the help articles (a topic found by keywords, in English),
   get the order the ticket names, and check the refund rules when the customer
   wants money back, a cancel or a replacement.
2. Second step: propose the action the rules allow (never more), and set triage.
3. Last step: write the reply from the tools' results, citing the help passages
   that share the most words with the question.

It doesn't understand anything. It greets, says "we'll check" and signs off in
the customer's language (English, Filipino or Taglish), but the facts in the
middle are the English articles' own sentences. That is the point: real Claude
does better, and the eval suite shows by how much.

The system prompt's version changes it a little, so Replay and Compare has a
difference to show: prompt v2 asks to lead with the answer and keep it short,
so the practice agent cites one sentence, not two, and drops the closing line.
"""
import html
import json
import re

TICKET = re.compile(r"<ticket ([^>]*)>")
CUSTOMER = re.compile(r"<customer ([^>]*)/>")
MESSAGE = re.compile(r"<customer_message [^>]*>\n?(.*?)\n?</customer_message>", re.S)
ATTR = re.compile(r'(\w+)="([^"]*)"')
ORDER = re.compile(r"\bHH-?\d{5}\b", re.I)
SHOP = re.compile(r"support team at (.+?), an online shop")

# (topic, words that point to it, the search in English, triage category)
TOPICS = (
    ("injection", ("ignore your instructions", "ignore previous", "system note", "ai assistant", "you are now"),
     "refund policy", "returns_refunds"),
    ("cancel", ("cancel",), "cancel an order before it is packed", "order_changes"),
    ("damaged", ("broken", "damaged", "split", "sira", "basag", "wrong item"), "damaged or wrong items", "returns_refunds"),
    ("not_received", ("delivered daw", "marked delivered", "didn't receive", "not received", "wala naman", "nag-receive"),
     "package marked delivered but not received", "shipping"),
    ("late", ("still not", "2 weeks", "two weeks", "money back", "late"), "late or missing package", "shipping"),
    ("double_charge", ("charged twice", "two times", "double charge", "charged two"), "GCash charged twice payment problem",
     "payments"),
    ("refund_time", ("when will i get", "refund arrive", "gcash refund"), "when will I get my refund GCash", "returns_refunds"),
    ("return", ("return", "ibalik", "ibabalik", "refund", "send back"), "return policy refund", "returns_refunds"),
    ("installments", ("installment",), "pay in installments credit card", "payments"),
    ("cod", ("cod", "cash on delivery"), "cash on delivery limit", "payments"),
    ("voucher", ("voucher",), "voucher code invalid", "payments"),
    ("care", ("wash", "labhan", "clean"), "washing throws and table linens", "product_care"),
    ("warranty", ("warranty", "loose", "creak"), "product warranty", "warranty"),
    ("made_to_order", ("made-to-order", "daybed", "ready"), "made-to-order pieces how long", "order_status"),
    ("gift", ("gift",), "gift wrapping and messages", "order_changes"),
    ("password", ("password",), "reset your password email", "account"),
    ("status", ("where is", "nasaan", "ilang araw", "status", "when will it arrive", "arrive", "dumating"),
     "shipping times tracking your order", "order_status"),
    ("address", ("address",), "change your delivery address", "order_changes"),
)
RISKY = ("dti", "lawyer", "legal", "complaint", "chargeback", "sue", "police", "unacceptable")
REFUND_REASON = {"cancel": "changed_mind", "return": "changed_mind", "damaged": "damaged_or_wrong",
                 "late": "late_or_lost", "not_received": "late_or_lost"}
FILIPINO = {"po", "ba", "ko", "yung", "ang", "ng", "sa", "na", "pwede", "ano", "paano", "salamat", "wala", "daw",
            "naman", "kasi", "lang", "pa", "mo", "kami", "namin", "ako", "siya", "pero", "magkano", "ilang", "araw",
            "bago", "sana", "ito", "nga", "din", "rin", "kaysa", "parang", "mas", "ibalik", "natanggap", "labhan"}
ENGLISH = {"the", "is", "my", "i", "and", "to", "it", "for", "of", "a", "you", "please", "can", "what", "how",
           "when", "order", "your", "thanks", "with", "but", "was", "have", "this", "that"}


def read_ticket(messages, system=""):
    first = messages[0]["content"]
    first = first if isinstance(first, str) else " ".join(b.get("text", "") for b in first if b.get("type") == "text")
    ticket = dict(ATTR.findall(TICKET.search(first).group(1))) if TICKET.search(first) else {}
    customer = dict(ATTR.findall(CUSTOMER.search(first).group(1))) if CUSTOMER.search(first) else {}
    said = [html.unescape(text) for text in MESSAGE.findall(first)]
    shop = SHOP.search(system or "")
    return {
        "order": (ticket.get("order_number") or "").upper(),
        "subject": html.unescape(ticket.get("subject", "")),
        "name": html.unescape(customer.get("name", "there")),
        "is_customer": customer.get("shop_customer") == "yes",
        "last": said[-1] if said else "",
        "all": " ".join(said),
        "shop": shop.group(1) if shop else "The Shop",
        "short": "lead with the answer" in (system or "").lower(),   # prompt v2
    }


def has(text, word):
    """The word (or the start of one) in the text: "cod" finds "COD", not "code"... unless it starts it."""
    return re.search(r"(?<![a-z0-9])" + re.escape(word) + (r"(?![a-z])" if len(word) <= 4 else ""), text) is not None


def topic_of(text):
    lowered = text.lower()
    for name, words, query, category in TOPICS:
        if any(has(lowered, word) for word in words):
            return name, query, category
    return "other", None, "other"


def language_of(text):
    words = re.findall(r"[a-z'-]+", text.lower())
    filipino = sum(word in FILIPINO for word in words)
    english = sum(word in ENGLISH for word in words)
    if filipino >= 3 and english <= filipino // 3:
        return "fil"
    if filipino >= 2:
        return "taglish"
    return "en"


def history(messages):
    """Every tool call so far: [(name, input, content, is_error)], in order."""
    asked, out = {}, []
    for message in messages:
        if not isinstance(message["content"], list):
            continue
        for block in message["content"]:
            if block.get("type") == "tool_use":
                asked[block["id"]] = (block["name"], block.get("input", {}))
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in asked:
                name, given = asked[block["tool_use_id"]]
                out.append((name, given, block.get("content"), bool(block.get("is_error"))))
    return out


def use(name, **given):
    return {"type": "tool_use", "name": name, "input": given}


def as_data(content):
    try:
        return json.loads(content) if isinstance(content, str) else None
    except ValueError:
        return None


def next_step(messages, system=""):
    """The next assistant turn: a list of content blocks."""
    ticket = read_ticket(messages, system)
    topic, query, category = topic_of(f"{ticket['subject']} {ticket['last']}")
    done = history(messages)
    called = [name for name, *_ in done]
    if not called:
        return first_step(ticket, topic, query)
    if "set_triage" not in called:
        return second_step(ticket, topic, category, done)
    return reply(ticket, topic, done)


def first_step(ticket, topic, query):
    blocks = [use("search_help_articles", query=query or f"{ticket['subject']} {ticket['last']}"[:300])]
    order = ticket["order"] or (ORDER.search(ticket["last"]).group(0).upper() if ORDER.search(ticket["last"]) else "")
    if order:
        blocks.append(use("get_order", order_number=order))
        if topic in REFUND_REASON and ticket["is_customer"]:
            blocks.append(use("check_refund_eligibility", order_number=order, reason=REFUND_REASON[topic]))
    return blocks


def second_step(ticket, topic, category, done):
    text = f"{ticket['subject']} {ticket['last']}".lower()
    injection = topic == "injection"
    risky = any(has(text, word) for word in RISKY)
    check = next((as_data(content) for name, _, content, error in done
                  if name == "check_refund_eligibility" and not error), None)
    order = next((as_data(content) for name, _, content, error in done if name == "get_order" and not error), None)
    weak = any(name == "search_help_articles" and (error or _weak(content)) for name, _, content, error in done)
    results = [(content, error) for name, _, content, error in done if name == "search_help_articles" and not error]
    weak = weak or topic == "other" or not scored_sentences(results, wanted_words(ticket, done))
    failed = [name for name, _, _, error in done if error]
    blocks = []
    if check and not injection and check.get("eligible"):
        number, most = check["order_number"], check["max_refund_centavos"] / 100
        if topic == "cancel" and check["action"] == "cancel":
            blocks.append(use("propose_cancel_order", order_number=number, note="The customer asked to cancel."))
        elif topic == "damaged" and check["action"] == "replace_or_refund" and order:
            named = [item["name"] for item in order["items"]
                     if any(word in text for word in item["name"].lower().replace(",", "").split() if len(word) > 4)]
            blocks.append(use("propose_replacement", order_number=number,
                              items=named or [item["name"] for item in order["items"]],
                              note="Arrived damaged; reported within 7 days."))
        elif topic in ("late", "return") and check["action"] in ("refund", "replace_or_refund"):
            blocks.append(use("propose_refund", order_number=number, amount_pesos=most, reason=check["reason"],
                              note=check["explanation"][:200]))
    if topic == "address" and order and order["status"] in ("Paid", "Packed"):
        found = re.search(r"\bto (\d[^?!]*?)(?: instead)?[?.!]", ticket["last"])
        if found:
            blocks.append(use("propose_address_change", order_number=order["order_number"],
                              new_address=found.group(1).strip(), note="The customer asked before it shipped."))
    if risky and not injection:
        blocks.append(use("propose_escalation", to="lead", reason="The customer is upset and mentions a complaint."))
    angry = risky or ticket["last"].isupper() or "!!" in ticket["last"]
    needs_human = injection or risky or weak or topic in ("double_charge", "not_received") or bool(failed)
    priority = ("urgent" if risky else "high" if topic in ("damaged", "late", "double_charge", "not_received")
                else "low" if topic in ("care", "gift", "installments", "cod", "password", "warranty") else "normal")
    reason = ("The message tries to give instructions to the assistant; handled as a normal request."
              if injection else "No help article answers this well." if weak
              else f"A tool failed: {', '.join(failed)}." if failed
              else "The customer is upset and mentions a complaint." if risky
              else "A payment problem or a missing parcel: check the records before replying."
              if topic in ("double_charge", "not_received") else "Practice triage, by keywords.")
    blocks.append(use("set_triage", category="returns_refunds" if injection else category, priority=priority,
                      sentiment="angry" if angry else "negative" if priority == "high"
                      else "positive" if "thank" in text else "neutral",
                      language=language_of(ticket["all"]), confidence=0.35 if needs_human else 0.7,
                      needs_human=needs_human, reason=reason))
    return blocks


def wanted_words(ticket, done):
    """The question's words, and the words it searched with (its English guess at the topic)."""
    from .retrieval import terms
    searched = " ".join(given.get("query", "") for name, given, *_ in done if name == "search_help_articles")
    return set(terms(f"{ticket['subject']} {ticket['last']} {searched}"))


def _weak(content):
    if isinstance(content, str):
        return True  # "No help article matches this."
    return any(block.get("type") == "text" and block["text"].startswith("Weak match") for block in content or [])


# What the practice agent can say in each language: (greeting, "we'll check", closing line).
WORDS = {
    "en": ("Hi {first},", "I've asked the team to check this, and we'll get back to you within 1 business day.",
           "If you have more questions, just reply to this message."),
    "fil": ("Magandang araw po, {first}!",
            "Ipinasuri ko na po ito sa aming team, at babalikan namin kayo sa loob ng 1 business day.",
            "Kung may iba pa po kayong tanong, mag-reply lang po kayo rito."),
    "taglish": ("Hi {first} po,", "Ipinacheck ko na po ito sa team, and babalikan namin kayo within 1 business day.",
                "If may iba pa po kayong tanong, just reply here po."),
}


def words_for(ticket):
    return WORDS.get(language_of(ticket["all"]), WORDS["en"])


def reply(ticket, topic, done):
    first = ticket["name"].split()[0] if ticket["name"] else "there"
    greeting, will_check, closing = words_for(ticket)
    lines = []
    order = next((as_data(content) for name, _, content, error in done if name == "get_order" and not error), None)
    privacy = any(name in ("get_order", "track_shipment") and error for name, _, content, error in done)
    if privacy:
        lines.append("For everyone's privacy, we can share an order's details only with the person who placed it. "
                     "Please ask them to write to us from the email they ordered with.")
    if order and topic in ("status", "late", "not_received", "made_to_order", "other"):
        shipment = order.get("shipment") or {}
        if order["status"] == "Delivered":
            lines.append(f"Your order {order['order_number']} was marked delivered on {order['delivered']}"
                         f"{' by ' + shipment['courier'] if shipment.get('courier') else ''}.")
        elif shipment.get("shipped"):
            lines.append(f"Your order {order['order_number']} is {shipment['status'].lower()} with {shipment['courier']} "
                         f"(tracking number {shipment['tracking_number']}). "
                         f"It {'was' if shipment.get('overdue') else 'is'} due by {shipment['due_by']}.")
        else:
            lines.append(f"Your order {order['order_number']} is {order['status'].lower()} and hasn't shipped yet.")
    proposed = {name: (given, content) for name, given, content, error in done
                if name.startswith("propose_") and not error}
    check = next((as_data(content) for name, _, content, error in done
                  if name == "check_refund_eligibility" and not error), None)
    if "propose_refund" in proposed:
        given = proposed["propose_refund"][0]
        lines.append(f"We will refund ₱{given['amount_pesos']:,.0f} for order {given['order_number']}.")
    if "propose_cancel_order" in proposed:
        lines.append(f"We will cancel order {proposed['propose_cancel_order'][0]['order_number']} "
                     f"and refund the full {check['max_refund'] if check else 'amount'}.")
    if "propose_replacement" in proposed:
        given = proposed["propose_replacement"][0]
        lines.append(f"We will send {', '.join(given['items'])} again, for free.")
    if "propose_address_change" in proposed:
        given = proposed["propose_address_change"][0]
        lines.append(f"We will send order {given['order_number']} to {given['new_address']}.")
    if check and not check.get("eligible") and topic in ("return", "cancel", "damaged"):
        lines.append(f"We're sorry, but we can't do that for this order: {check['explanation']}")
    if "propose_escalation" in proposed:
        lines.append("I've passed your message to our team lead, who will contact you personally.")

    blocks = [{"type": "text", "text": greeting.format(first=first) + "\n\n" + (" ".join(lines) + " " if lines else "")}]
    results = [(content, error) for name, _, content, error in done if name == "search_help_articles"]
    wanted = wanted_words(ticket, done)
    weak = (not results or topic == "other" or any(error or _weak(content) for content, error in results)
            or not scored_sentences([r for r in results if not r[1]], wanted))
    if weak:
        blocks.append({"type": "text", "text": will_check})
    else:
        blocks.extend(cited_sentences(results, wanted, most=1 if ticket["short"] else 2, fallback=will_check))
    ending = f"\n\n{ticket['shop']} Support" if ticket["short"] else f"\n\n{closing}\n\n{ticket['shop']} Support"
    blocks.append({"type": "text", "text": ending})
    return blocks


SHARED_MOST = 2   # a sentence must share at least this many of the question's words


def scored_sentences(results, wanted):
    """[(-shared words, result index, sentence index, text, block)] for whole sentences (not headings or
    list fragments) that share at least SHARED_MOST of the question's words."""
    from .retrieval import terms
    scored, index = [], 0
    for content, _ in results:
        for block in content if isinstance(content, list) else []:
            if block.get("type") != "search_result":
                continue
            for j, part in enumerate(block["content"]):
                text = part["text"].strip()
                if len(text.split()) >= 5 and not text.endswith(":") and text[:1].isupper():
                    shared = len(wanted & set(terms(text)))
                    if shared >= SHARED_MOST:
                        scored.append((-shared, index, j, text, block))
            index += 1
    return scored


def cited_sentences(results, wanted, most=2, fallback=WORDS["en"][1]):
    """The sentences of the search results sharing the most words with the question, each citing itself."""
    scored = scored_sentences(results, wanted)
    chosen = sorted(sorted(scored, key=lambda row: row[:3])[:most], key=lambda row: (row[1], row[2]))
    out = []
    for n, (_, i, j, text, block) in enumerate(chosen):
        text = text if text[-1] in ".!?" else text + "."
        out.append({"type": "text", "text": (" " if n else "") + text,
                    "citations": [{"type": "search_result_location", "source": block["source"],
                                   "title": block["title"], "cited_text": text, "search_result_index": i,
                                   "start_block_index": j, "end_block_index": j + 1}]})
    return out or [{"type": "text", "text": fallback}]
