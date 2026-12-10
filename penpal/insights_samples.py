"""The demo's last four weeks (stage 9), so Insights and the Article Gap Finder have
something to show: 24 closed tickets, each with Pen Pal's draft and what a person did
with it (sent as written, edited, or rejected and answered by hand), a few proposed
refunds, and one article already drafted from a gap.

They are closed tickets numbered before the open ones (#977 to #1000), every row is a
sample, and the drafts are real-looking: Claude's model, a cost and a time. The story in
the numbers: fewer rejections each week; Filipino and Taglish drafts are edited more; the
help articles have nothing on a store, wholesale prices or shipping abroad.
"""
from datetime import timedelta

from sqlalchemy import select

from . import tickets
from .models import ADMIN, AGENT, LEAD, Article, ArticleCategory, Draft, DraftCitation, GapTicket, ProposedAction, Review

FIRST_NUMBER = 977
# (days ago, customer, channel, subject, message, category, language, article slug or "",
#  flags, decision, reason, note, draft text, sent text (or the person's own reply), who,
#  cost in cents, seconds, a proposed refund (pesos, approved?) or None)
HISTORY = (
    (27, "maria", "web", "Is the abaca hamper lined?",
     "Hi! Is the large abaca hamper lined inside? I want to use it for clothes.", "product_care", "en",
     "caring-for-woven-baskets", [], "rejected", "wrong_facts",
     "The hamper has a cotton lining you can take out and wash. The draft said there is none.",
     "Hi Maria,\n\nOur abaca hampers aren't lined, so we suggest a cloth bag inside for clothes.\n\nHabi Home Support",
     "Hi Maria,\n\nYes: the large abaca hamper has a cotton lining that you can take out and wash. It's made for "
     "clothes.\n\nHabi Home Support", LEAD, 3.1, 14, None),
    (26, "jose", "web", "Refund for the chair I returned",
     "I sent back the rattan chair last week. When do I get my money?", "returns_refunds", "en",
     "when-will-i-get-my-refund", [], "approved", "", "",
     "Hi Jose,\n\nWe received your chair and your refund is on its way. Bank refunds take 5 to 7 working days to "
     "show.\n\nHabi Home Support", "", AGENT, 4.2, 19, (2650, True)),
    (26, "grace", "web", "Do you have a showroom or store in Manila?",
     "Do you have a showroom or store in Manila I can visit? I'd like to see the colors before I buy.", "other", "en",
     "", ["no_sources", "weak_search"], "rejected", "missing_info",
     "We have no showroom: we sell online only. Say so, and point to the close-up photos on each product page.",
     "Hi Grace,\n\nI couldn't find this in our help articles. Someone from our team will get back to you.\n\n"
     "Habi Home Support",
     "Hi Grace,\n\nWe don't have a showroom or store: Habi Home sells online only. Each product page has close-up "
     "photos of every color, and you can return an item within 30 days if it isn't what you expected.\n\n"
     "Habi Home Support", AGENT, 2.6, 11, None),
    (25, "bea", "web", "Wholesale price for 40 baskets?",
     "Hello, we're opening a cafe and need 40 small baskets for bread. Do you have a wholesale or bulk price?", "other", "en",
     "", ["weak_search"], "rejected", "missing_info",
     "Orders of 20 or more get 10% off, and Liza handles them. Ask for the quantity and the date they need them.",
     "Hi Bea,\n\nThank you for thinking of us! You can order the small baskets on our website.\n\nHabi Home Support",
     "Hi Bea,\n\nCongratulations on the cafe! Orders of 20 or more get 10% off. How many baskets do you need, and "
     "by when? Liza from our team will send you a quote.\n\nHabi Home Support", LEAD, 2.9, 12, None),
    (24, "kristine", "web", "Ang tagal ng refund ko",
     "Isang linggo na po pero wala pa rin yung refund sa GCash ko. Order HH-10431 po.", "returns_refunds", "fil",
     "when-will-i-get-my-refund", [], "edited", "", "",
     "Hi Kristine,\n\nYour GCash refund takes up to 3 working days after we receive the item.\n\nHabi Home Support",
     "Hi Kristine,\n\nPasensya na po sa paghihintay. Ang refund sa GCash ay dumarating sa loob ng 3 working days "
     "matapos naming matanggap ang item. Titingnan po namin ngayon.\n\nHabi Home Support", AGENT, 3.8, 17, None),
    (23, "rico", "email", "Do you ship to Singapore?",
     "Hi, I live in Singapore. Can you ship a rattan pendant lamp here? How much is shipping?", "shipping", "en",
     "", ["weak_search"], "rejected", "missing_info",
     "We ship to Singapore by LBC, about 7 to 10 days. The fee depends on the box: Liza quotes it.",
     "Hi Rico,\n\nWe deliver anywhere in the Philippines in 2 to 7 working days.\n\nHabi Home Support",
     "Hi Rico,\n\nYes, we can ship to Singapore by LBC. It takes about 7 to 10 days, and the fee depends on the box "
     "size. Liza will send you a quote for the lamp today.\n\nHabi Home Support", AGENT, 3.3, 15, None),
    (22, "ana", "web", "Wrong color on my table runner",
     "I ordered the blue cotton table runner but got a green one. Can you send the right one?", "returns_refunds",
     "en", "damaged-or-wrong-items", [], "approved", "", "",
     "Hi Ana,\n\nSorry about the mix-up! We'll send the blue runner and a free return label for the green one. "
     "You don't pay anything.\n\nHabi Home Support", "", AGENT, 4.6, 21, None),
    (21, "joy", "tickettock", "Pwede po bang i-reschedule ang delivery?",
     "Hi po, wala po kami sa bahay sa Sabado. Pwede po bang sa Lunes na lang i-deliver?", "order_changes", "fil",
     "change-your-delivery-address", [], "edited", "", "",
     "Hi Joy,\n\nYou can change your delivery day before your order ships.\n\nHabi Home Support",
     "Hi Joy,\n\nOpo, pwede po! Sasabihan namin ang courier na sa Lunes na lang ihatid. Magte-text po sila bago "
     "dumating.\n\nHabi Home Support", AGENT, 3.5, 16, None),
    (20, "mark", "web", "Charged for shipping twice",
     "My receipt shows shipping two times. Please check.", "payments", "en", "payment-methods", [], "rejected",
     "wrong_facts", "Only one shipping fee: the second line is the item's insurance. The draft promised a refund.",
     "Hi Mark,\n\nSorry about that! We'll refund the extra shipping fee today.\n\nHabi Home Support",
     "Hi Mark,\n\nThanks for checking. You paid shipping once: the second line is the insurance for your chair, "
     "which you chose at checkout. Nothing was charged twice.\n\nHabi Home Support", LEAD, 4.1, 18, (150, False)),
    (19, "nina", "email", "Gift wrap for a wedding",
     "Can you gift wrap the bamboo tray and add a card for a wedding?", "order_changes", "en",
     "gift-wrapping-and-messages", [], "approved", "", "",
     "Hi Nina,\n\nYes! Gift wrapping is ₱80 and the card is free. Tell us your message and we'll write it by "
     "hand.\n\nHabi Home Support", "", AGENT, 3.0, 13, None),
    (18, "tess", "web", "Forgot my password",
     "I can't log in and the reset email doesn't come.", "account", "en", "reset-your-password", [], "approved", "",
     "", "Hi Tess,\n\nThe reset email can take a few minutes, and sometimes lands in Spam or Promotions. If it "
     "still isn't there in an hour, reply and we'll reset it for you.\n\nHabi Home Support", "", AGENT, 2.7, 12,
     None),
    (17, "carlo", "tickettock", "May physical store ba kayo sa Makati?",
     "Hi! May physical store ba kayo sa Makati? Gusto ko sana makita muna yung daybed bago bumili.", "other",
     "taglish", "", ["weak_search"], "edited", "", "",
     "Hi Carlo,\n\nYou can see our products on our website.\n\nHabi Home Support",
     "Hi Carlo,\n\nWala po kaming physical store, online lang po kami. Pero may close-up photos po sa bawat "
     "product page, at pwede ninyong ibalik within 30 days kung hindi bagay.\n\nHabi Home Support", AGENT, 2.8, 12,
     None),
    (16, "miguel", "email", "Broken handle on my tote",
     "The handle of my woven tote came off after two weeks. Is this covered?", "warranty", "en", "product-warranty",
     [], "approved", "", "",
     "Hi Miguel,\n\nSorry to hear that! Our bags have a 6-month warranty, so we'll send you a new tote. Could you "
     "send a photo of the handle?\n\nHabi Home Support", "", AGENT, 3.9, 17, (950, True)),
    (15, "ramon", "web", "Late package to Davao",
     "My order was due 3 days ago and it is still in transit. This is the second time!", "shipping", "en",
     "late-or-missing-packages", ["needs_human"], "rejected", "wrong_tone",
     "Too cheerful for an upset customer: say sorry first, then what we'll do.",
     "Hi Ramon!\n\nGreat news: your order is on its way!\n\nHabi Home Support",
     "Hi Ramon,\n\nI'm sorry: a late package twice is not okay. Your order is at the Davao hub and goes out "
     "tomorrow. As it's more than 2 days late, you can have a full refund or keep it with ₱150 back.\n\n"
     "Habi Home Support", LEAD, 4.4, 20, None),
    (14, "maria", "web", "Can I cancel my order?",
     "I ordered placemats an hour ago by mistake. Can I cancel?", "order_changes", "en",
     "change-or-cancel-an-order", [], "approved", "", "",
     "Hi Maria,\n\nYes: your order hasn't been packed yet, so we've cancelled it. Your refund goes back to your "
     "card in 5 to 7 working days.\n\nHabi Home Support", "", AGENT, 3.6, 15, (780, True)),
    (13, "jose", "web", "Bulk order discount for our office",
     "Hi, we need 25 pandan coaster sets for office gifts. Is there a bulk or wholesale discount?", "other", "en", "",
     ["weak_search"], "edited", "", "",
     "Hi Jose,\n\nThank you for your order! Pandan coasters are ₱390 per set.\n\nHabi Home Support",
     "Hi Jose,\n\nThank you! Orders of 20 or more get 10% off, so 25 sets come to ₱8,775. When do you need them? "
     "Liza will send the quote.\n\nHabi Home Support", LEAD, 2.9, 13, None),
    (12, "bea", "tickettock", "Paano maglinis ng rattan?",
     "Paano po ba linisin yung rattan chair? May alikabok na po sa mga sulok.", "product_care", "fil",
     "caring-for-woven-baskets", [], "edited", "", "",
     "Hi Bea,\n\nDust rattan with a soft brush, and wipe it with a damp cloth.\n\nHabi Home Support",
     "Hi Bea,\n\nGumamit po ng malambot na brush para sa alikabok sa mga sulok, tapos punasan ng basang tela. "
     "Iwasan po ang sobrang tubig.\n\nHabi Home Support", AGENT, 3.2, 14, None),
    (10, "grace", "email", "Voucher not working",
     "The code WELCOME100 says invalid at checkout.", "payments", "en", "vouchers-and-discount-codes", [], "approved",
     "", "", "Hi Grace,\n\nWELCOME100 works on orders of ₱1,000 or more, once per account. Your cart is ₱850, so "
     "add one more item and it will work.\n\nHabi Home Support", "", AGENT, 3.4, 15, None),
    (9, "kristine", "web", "Shipping to Dubai po?",
     "Hi! Nasa Dubai po ako. Nagshi-ship po ba kayo dito? Gusto ko po sana ng throw.", "shipping", "taglish", "",
     ["weak_search"], "edited", "", "",
     "Hi Kristine,\n\nWe deliver anywhere in the Philippines.\n\nHabi Home Support",
     "Hi Kristine,\n\nOpo, nagshi-ship po kami sa Dubai by LBC, mga 10 to 14 days. Ipapadala po ni Liza ang "
     "quote.\n\nHabi Home Support", AGENT, 3.0, 13, None),
    (8, "nina", "web", "Exchange the throw for a bigger size",
     "The throw is smaller than I thought. Can I exchange it for the big one?", "returns_refunds", "en",
     "our-return-policy", [], "edited", "", "",
     "Hi Nina,\n\nOf course! You have 30 days to exchange it. Send it back with the free label and we'll ship "
     "the large throw; you pay only the ₱300 difference.\n\nHabi Home Support",
     "Hi Nina,\n\nOf course! You have 30 days to exchange it. Send it back with the free label in your email and "
     "we'll ship the large throw; you pay only the ₱300 difference.\n\nHabi Home Support", AGENT, 4.0, 18, None),
    (6, "rico", "web", "Track my order HH-10470",
     "Where is my order? It says shipped but no update.", "order_status", "en", "tracking-your-order", [],
     "edited", "", "",
     "Hi Rico,\n\nYour order is with J&T and is due in 2 days. You can follow it with the tracking number in your "
     "email.\n\nHabi Home Support",
     "Hi Rico,\n\nSorry for the worry! Your order is with J&T and should arrive in 2 days. J&T updates the "
     "tracking only at each hub, so a quiet day is normal. The tracking number is in your email.\n\n"
     "Habi Home Support", AGENT, 3.7, 16, None),
    (4, "ana", "tickettock", "Sira yung placemat",
     "Yung isa sa mga placemat ay punit na nung dumating.", "returns_refunds", "fil", "damaged-or-wrong-items", [],
     "edited", "", "",
     "Hi Ana,\n\nSorry! We'll send a new placemat.\n\nHabi Home Support",
     "Hi Ana,\n\nPasensya na po! Padadalhan po namin kayo ng bagong placemat, libre po. Pakisend lang po ng "
     "litrato.\n\nHabi Home Support", AGENT, 3.3, 15, (390, True)),
    (3, "mark", "web", "Pay with GCash?",
     "Can I pay for the daybed with GCash?", "payments", "en", "payment-methods", [], "edited", "", "",
     "Hi Mark,\n\nYes, GCash works for every order, made-to-order pieces too. Choose GCash at checkout.\n\n"
     "Habi Home Support",
     "Hi Mark,\n\nYes! GCash works for every order, made-to-order pieces like the daybed too. Choose GCash at "
     "checkout.\n\nHabi Home Support", AGENT, 3.1, 14, None),
    (2, "carlo", "web", "Care for the inabel throw",
     "How do I wash the inabel throw without ruining it?", "product_care", "en", "washing-throws-and-table-linens",
     [], "approved", "", "",
     "Hi Carlo,\n\nHand wash it in cold water with mild soap, and dry it in the shade. Don't wring it.\n\n"
     "Habi Home Support", "", AGENT, 2.9, 13, None),
)

# The gap already turned into an article: shipping abroad.
ABROAD = ("Do you ship to Singapore?", "Shipping to Dubai po?")
ABROAD_ARTICLE = ("Shipping Outside the Philippines", """We ship to many countries outside the Philippines by LBC. The fee depends on the size of the box, so we send you a quote first.

## How Long It Takes

- Singapore: about 7 to 10 days
- The Middle East: about 10 to 14 days
- Other countries: [Check: which countries we ship to, and how long it takes]

## How to Order

Write to us through **Contact Us** with what you'd like and your full address. Liza sends you a quote, and you pay by [Check: which payment methods work for orders abroad].

## Returns

[Check: can customers abroad return an item, and who pays for shipping it back?]""")


def fill_demo(s, desk, people, moment):
    from flask import current_app

    from .shop_samples import CUSTOMERS
    if not current_app.config.get("DEMO_HISTORY", True):
        return  # tests that count tickets and drafts leave it out; the Insights tests turn it on
    slugs = {a.slug: a for a in s.scalars(select(Article).where(Article.desk_id == desk.id))}
    made = {}
    for number, row in enumerate(HISTORY, start=FIRST_NUMBER):
        (days, who, channel, subject, message, category, language, slug, flag_kinds, decision, reason, note,
         draft_text, sent_text, by, cents, seconds, refund) = row
        name, email = CUSTOMERS[who][0], CUSTOMERS[who][1]
        asked = moment - timedelta(days=days, hours=3)
        ticket = tickets.create(s, desk, name, email, subject, message, asked, channel=channel,
                                external_id={"email": f"<history-{number}@mail.example.com>",
                                             "tickettock": str(2100 + number % 100)}.get(channel, ""), sample=True)
        ticket.number = number
        if channel == "email":
            ticket.messages[0].external_id = ticket.external_id
        elif channel == "tickettock":
            ticket.messages[0].external_id = f"tickettock:{ticket.external_id}:0"
        drafted = asked + timedelta(minutes=20)
        person = people[by]
        flag_list = [{"kind": kind, "text": {"no_sources": "The reply cites no help article.",
                                             "weak_search": "No help article answers this well.",
                                             "needs_human": "The customer is upset."}[kind]} for kind in flag_kinds]
        draft = Draft(desk_id=desk.id, ticket_id=ticket.id, status="sent" if decision != "rejected" else "rejected",
                      prompt_version="v1", model="claude-opus-5-5", effort="medium", practice=False, text=draft_text,
                      blocks=[{"text": draft_text, "cites": [1] if slug else []}],
                      triage={"category": category, "priority": "high" if flag_kinds == ["needs_human"] else "normal",
                              "sentiment": "negative" if decision == "rejected" and reason == "wrong_tone" else "neutral",
                              "language": language, "confidence": 0.85 if slug else 0.4,
                              "needs_human": bool(flag_kinds), "reason": "Sample triage."},
                      flags=flag_list, steps=3, input_tokens=9000, output_tokens=700,
                      cost_micros=int(cents * 10_000), is_sample=True, created_at=drafted,
                      started_at=drafted, finished_at=drafted + timedelta(seconds=seconds))
        s.add(draft)
        s.flush()
        article = slugs.get(slug)
        if article is not None:
            s.add(DraftCitation(draft_id=draft.id, number=1, source=f"{slug}#p1", article_id=article.id,
                                title=article.title, cited_text=article.body.split("\n")[0][:200]))
        decided = drafted + timedelta(hours=1)
        if refund is not None:
            pesos, approved = refund
            s.add(ProposedAction(desk_id=desk.id, draft_id=draft.id, ticket_id=ticket.id, kind="refund",
                                 amount_centavos=pesos * 100, input={"reason": "Sample."}, check={},
                                 status="approved" if approved else "declined", decided_by_id=person.id,
                                 decided_at=decided, note="" if approved else "Nothing was charged twice.",
                                 created_at=drafted))
        if decision == "rejected":
            result = Review(desk_id=desk.id, draft_id=draft.id, ticket_id=ticket.id, user_id=person.id,
                            decision="rejected", reason=reason, note=note, created_at=decided)
            reply = tickets.add_message(s, ticket, "reply", person, person.name, sent_text, decided + timedelta(minutes=5))
        else:
            from .review import changed_percent
            final = sent_text or draft_text
            reply = tickets.add_message(s, ticket, "reply", person, person.name, final, decided)
            changed = changed_percent(draft_text, final)
            result = Review(desk_id=desk.id, draft_id=draft.id, ticket_id=ticket.id, user_id=person.id,
                            decision="edited" if decision == "edited" else "approved", final_text=final,
                            changed=changed if decision == "edited" else 0, message_id=None, created_at=decided)
        s.add(result)
        s.flush()
        if decision != "rejected":
            result.message_id = reply.id
        if channel == "email":
            reply.sent_via, reply.sent_note = "email", f"Emailed to {email}."
        elif channel == "tickettock":
            reply.sent_via, reply.sent_note = "tickettock", f"Posted to Ticket Tock as TT-{ticket.external_id}."
        ticket.status, ticket.updated_at = "closed", decided + timedelta(days=1)
        made[subject] = ticket

    # One gap was already turned into an article, still a draft for an editor to finish.
    category = s.scalar(select(ArticleCategory).where(ArticleCategory.desk_id == desk.id,
                                                      ArticleCategory.name == "Orders and Shipping"))
    from . import articles
    title, body = ABROAD_ARTICLE
    liza = people[ADMIN]
    when = moment - timedelta(days=3)
    article = articles.create(s, desk, liza, title, body, category, when, sample=True)
    for subject in ABROAD:
        s.add(GapTicket(desk_id=desk.id, ticket_id=made[subject].id, status="drafted", article_id=article.id,
                        decided_by_id=liza.id, created_at=when))
    s.flush()
