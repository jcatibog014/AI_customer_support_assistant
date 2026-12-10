"""Human oversight: what a person decides about a draft, and the rules around it
(review.py, views/review.py), and what code flags on a draft (flags.py)."""
from sqlalchemy import select

from penpal import audit, db, desks, flags, review
from penpal.models import AuditEvent, Draft, Order, ProposedAction, Refund, Review, Ticket, TicketMessage, User

from .conftest import browser, make_app, post, text, words
from .test_assistant import TRIAGE, draft_for, load, shop_app, use  # noqa: F401 (shop_app is a fixture)
from .test_tickets import link_of, ticket_where

AGENT, LEAD = "Ana Reyes", "Ben Torres"


def as_person(app, name):
    with app.app_context():
        return browser(app, db.session().scalar(select(User.id).where(User.name == name)))


def scripted(app, subject, *proposals, reply="Hi Mark,\n\nWe will refund ₱1,000 for order HH-10496."):
    """A draft whose turns the test writes: the proposals (and the triage), then the reply."""
    return draft_for(app, subject, steps=[[*proposals, TRIAGE], [{"type": "text", "text": reply}]])[0]


SMALL_REFUND = use("propose_refund", order_number="HH-10496", amount_pesos=1000, reason="changed_mind",
                   note="A partial refund, as asked.")


def rows(app, model, **where):
    with app.app_context():
        found = db.session().scalars(select(model).filter_by(**where)).all()
        db.session().expunge_all()
        return found


def action_of(app, draft_id, kind):
    return next(action for action in rows(app, ProposedAction, draft_id=draft_id) if action.kind == kind)


# ---------- Flags ----------

def test_numbers_nothing_supports_are_found():
    known = 'max_refund_centavos: 875000, order HH-10496, "Wait 3 business days", due Friday, 4 December 2026'
    assert flags.unsupported("We refund ₱8,750 for HH-10496 within 3 business days, by December 4.", known) == []
    assert flags.unsupported("We refund ₱10,000 for HH-10999 within 5 days, by 9 December.", known) == \
        ["₱10,000", "HH-10999", "5 days", "9 December"]


def test_practice_drafts_are_flagged_by_code(shop_app):
    kinds = {subject: [flag["kind"] for flag in load(shop_app, draft_for(shop_app, subject)[0]).flags]
             for subject in ("Where is my order?", "Status of HH-10482?", "Refund request",
                             "WHERE IS MY ORDER?? 2 weeks na", "Do you have a store in Cebu?")}
    assert kinds["Where is my order?"] == []
    assert "tool_error" in kinds["Status of HH-10482?"]
    assert kinds["Refund request"][0] == "injection"
    assert kinds["WHERE IS MY ORDER?? 2 weeks na"][0] == "risky"
    assert "no_sources" in kinds["Do you have a store in Cebu?"]


def test_a_made_up_amount_is_flagged(shop_app):
    draft = load(shop_app, scripted(shop_app, "Returning the rattan chair", reply="Hi Mark, we will refund ₱10,000."))
    assert [flag["kind"] for flag in draft.flags] == ["unsupported", "no_sources"]
    assert "₱10,000" in draft.flags[0]["text"]
    page = words(as_person(shop_app, AGENT).get("/tickets/1005"))
    assert "Unchecked numbers. Not in anything Pen Pal looked up: ₱10,000" in page


# ---------- The queue ----------

def test_the_queue_puts_flagged_drafts_first(shop_app):
    calm = draft_for(shop_app, "Where is my order?")[0]
    angry = draft_for(shop_app, "WHERE IS MY ORDER?? 2 weeks na")[0]
    with shop_app.app_context():
        s = db.session()
        assert [draft.id for draft in review.queue(s, desks.main_desk(s))] == [angry, calm]
    page = words(as_person(shop_app, AGENT).get("/review"))
    assert page.index("WHERE IS MY ORDER?? 2 weeks na") < page.index("Where is my order?")
    assert "Risky topic" in page and "Refund ₱2,570" in page and "2 drafts waiting" in page
    post(as_person(shop_app, AGENT), "/tickets/1003/status", {"status": "closed"})
    with shop_app.app_context():
        s = db.session()
        assert [draft.id for draft in review.queue(s, desks.main_desk(s))] == [calm]


def test_an_empty_queue_says_what_comes_here(shop_app):
    assert "Nothing to Review" in words(as_person(shop_app, AGENT).get("/review"))


# ---------- Sending ----------

def test_approve_and_send(shop_app):
    draft_id = draft_for(shop_app, "Where is my order?")[0]
    draft = load(shop_app, draft_id)
    client = as_person(shop_app, AGENT)
    response = post(client, f"/drafts/{draft_id}/send", follow_redirects=True)
    assert "Sent, as Pen Pal wrote it." in words(response)
    ticket = ticket_where(shop_app, number=1023)
    assert ticket.status == "waiting"
    sent = rows(shop_app, TicketMessage, ticket_id=ticket.id, kind="reply")
    assert [(message.body, message.author_name) for message in sent] == [(draft.text, AGENT)]
    [result] = rows(shop_app, Review)
    assert (result.decision, result.changed, result.message_id) == ("approved", 0, sent[0].id)
    assert load(shop_app, draft_id).status == "sent"
    page = words(client.get("/tickets/1023"))
    assert "Ana Reyes sent this reply · Sent as written" in page and "Pen Pal draft" in page
    assert "Approve and send" not in page
    assert "JT 6610 6631 482" in text(browser(shop_app).get(link_of(shop_app, ticket)))
    again = post(client, f"/drafts/{draft_id}/send", follow_redirects=True)
    assert "This draft was already decided." in words(again)
    assert len(rows(shop_app, TicketMessage, ticket_id=ticket.id, kind="reply")) == 1
    [line] = rows(shop_app, AuditEvent, verb=audit.REPLY_SENT)
    assert line.note == "Pen Pal's draft, as written" and line.actor_name == AGENT


def test_edit_then_send_keeps_pen_pals_words_too(shop_app):
    draft_id = draft_for(shop_app, "Where is my order?")[0]
    original = load(shop_app, draft_id).text
    edited = original.replace("Hi Maria,", "Hello Maria,") + "\n\nSalamat po!"
    client = as_person(shop_app, AGENT)
    response = post(client, f"/drafts/{draft_id}/send", {"body": edited}, follow_redirects=True)
    assert "Sent, with your changes" in words(response)
    [result] = rows(shop_app, Review)
    assert result.decision == "edited" and 0 < result.changed < 30 and result.final_text == edited
    assert load(shop_app, draft_id).text == original
    page = text(client.get("/tickets/1023"))
    assert "<del>Hi</del><ins>Hello</ins>" in page and "<ins>" in page and "Salamat po!" in page
    assert "Pen Pal draft, edited" in page


def test_the_diff_and_the_size_of_a_change():
    assert review.changed_percent("a b c d", "a b c d") == 0
    assert review.changed_percent("a b c d", "a b x d") == 25
    assert review.diff("Hi Maria, thanks", "Hello Maria, thanks") == [
        ("removed", "Hi"), ("added", "Hello"), ("same", " Maria, thanks")]


def test_a_closed_ticket_or_an_empty_reply_is_not_sent(shop_app):
    draft_id = draft_for(shop_app, "Where is my order?")[0]
    client = as_person(shop_app, AGENT)
    assert "The reply is empty." in words(post(client, f"/drafts/{draft_id}/send", {"body": "  "},
                                               follow_redirects=True))
    post(client, "/tickets/1023/status", {"status": "closed"})
    assert "The ticket is closed. Reopen it first." in words(post(client, f"/drafts/{draft_id}/send",
                                                                    follow_redirects=True))
    assert rows(shop_app, Review) == []


def test_only_the_newest_draft_can_be_sent(shop_app):
    first = draft_for(shop_app, "Where is my order?")[0]
    client = as_person(shop_app, AGENT)
    post(client, "/tickets/1023/draft", {"instruction": "Shorter, please."})
    assert load(shop_app, first).status == "replaced"
    newest = rows(shop_app, Draft, status="ready")[0]
    assert newest.instruction == "Shorter, please."
    response = post(client, f"/drafts/{first}/send", follow_redirects=True)
    assert "This draft is no longer the one to review." in words(response)
    assert "Drafted with the instruction: “Shorter, please.”" in words(client.get("/tickets/1023"))


# ---------- Proposals ----------

def test_proposals_are_decided_before_the_reply_goes(shop_app):
    draft_id = scripted(shop_app, "Returning the rattan chair", SMALL_REFUND)
    client = as_person(shop_app, AGENT)
    page = words(client.get("/tickets/1005"))
    assert "Approve or decline Pen Pal's proposal first" in page
    response = post(client, f"/drafts/{draft_id}/send", follow_redirects=True)
    assert "Decide Pen Pal's proposals first" in words(response)
    action = action_of(shop_app, draft_id, "refund")
    response = post(client, f"/actions/{action.id}/decide", {"decision": "approve", "note": "OK"}, follow_redirects=True)
    assert "Approved: refund ₱1,000 for HH-10496." in words(response)
    [refund] = rows(shop_app, Refund, amount_centavos=100000)
    assert refund.created_by_id is not None and "approved in Pen Pal" in refund.reason
    action = action_of(shop_app, draft_id, "refund")
    assert (action.status, action.note) == ("approved", "OK")
    assert "Sent, as Pen Pal wrote it." in words(post(client, f"/drafts/{draft_id}/send", follow_redirects=True))
    assert "Approved by Ana Reyes" in words(client.get("/tickets/1005"))


def test_a_declined_proposal_cant_stay_promised(shop_app):
    draft_id = scripted(shop_app, "Returning the rattan chair", SMALL_REFUND)
    client = as_person(shop_app, AGENT)
    action = action_of(shop_app, draft_id, "refund")
    post(client, f"/actions/{action.id}/decide", {"decision": "decline", "note": "Ask for photos first."})
    assert rows(shop_app, Refund, amount_centavos=100000) == []
    response = post(client, f"/drafts/{draft_id}/send", follow_redirects=True)
    assert "You declined a proposal, but the reply is unchanged" in words(response)
    response = post(client, f"/drafts/{draft_id}/send", {"body": "Hi Mark,\n\nCould you send us photos?"},
                    follow_redirects=True)
    assert "Sent, with your changes" in words(response)


def test_a_big_refund_needs_a_team_lead(shop_app):
    draft_id = draft_for(shop_app, "Returning the rattan chair")[0]   # the practice draft: ₱8,750
    action = action_of(shop_app, draft_id, "refund")
    agent = as_person(shop_app, AGENT)
    page = words(agent.get("/tickets/1005"))
    assert "Above ₱2,000: a Team Lead approves." in page
    response = post(agent, f"/actions/{action.id}/decide", {"decision": "approve"}, follow_redirects=True)
    assert "Refunds above ₱2,000 need a Team Lead." in words(response)
    assert action_of(shop_app, draft_id, "refund").status == "pending"
    post(as_person(shop_app, LEAD), f"/actions/{action.id}/decide", {"decision": "approve"})
    assert action_of(shop_app, draft_id, "refund").status == "approved"
    assert len(rows(shop_app, Refund, amount_centavos=875000)) == 1


def test_approving_checks_the_rules_again(shop_app):
    draft_id = scripted(shop_app, "Returning the rattan chair", SMALL_REFUND)
    with shop_app.app_context():
        s = db.session()
        order = s.scalar(select(Order).where(Order.number == "HH-10496"))
        s.add(Refund(order_id=order.id, amount_centavos=890000, reason="Refunded by phone"))  # the whole order
        s.commit()
    action = action_of(shop_app, draft_id, "refund")
    response = post(as_person(shop_app, AGENT), f"/actions/{action.id}/decide", {"decision": "approve"},
                    follow_redirects=True)
    assert "The rules no longer allow this refund" in words(response)
    assert action_of(shop_app, draft_id, "refund").status == "pending"
    assert rows(shop_app, Refund, amount_centavos=100000) == []


def test_a_cancel_and_an_address_change_happen_only_when_approved(shop_app):
    cancel = scripted(shop_app, "Cancel ko sana order ko",
                      use("propose_cancel_order", order_number="HH-10501", note="Asked within a day."),
                      reply="Hi Carlo, we will cancel HH-10501.")
    move = scripted(shop_app, "Change my delivery address",
                    use("propose_address_change", order_number="HH-10502",
                        new_address="27 Kalayaan Ave, Diliman, Quezon City", note="Before it ships."),
                    reply="Hi Kristine, we will send HH-10502 to 27 Kalayaan Ave.")
    with shop_app.app_context():
        order = db.session().scalar(select(Order).where(Order.number == "HH-10501"))
        assert order.status == "paid"
    lead = as_person(shop_app, LEAD)
    post(lead, f"/actions/{action_of(shop_app, cancel, 'cancel_order').id}/decide", {"decision": "approve"})
    post(lead, f"/actions/{action_of(shop_app, move, 'address_change').id}/decide", {"decision": "approve"})
    with shop_app.app_context():
        s = db.session()
        cancelled = s.scalar(select(Order).where(Order.number == "HH-10501"))
        assert cancelled.status == "cancelled"
        assert [refund.amount_centavos for refund in cancelled.refunds] == [action_of(shop_app, cancel,
                                                                                      "cancel_order").amount_centavos]
        assert s.scalar(select(Order.address).where(Order.number == "HH-10502")) == \
            "27 Kalayaan Ave, Diliman, Quezon City"


def test_an_address_cant_change_once_shipped(shop_app):
    move = scripted(shop_app, "Change my delivery address",
                    use("propose_address_change", order_number="HH-10502",
                        new_address="27 Kalayaan Ave, Diliman, Quezon City", note="Before it ships."),
                    reply="Hi Kristine, we will send HH-10502 to 27 Kalayaan Ave.")
    with shop_app.app_context():
        s = db.session()
        s.scalar(select(Order).where(Order.number == "HH-10502")).status = "shipped"
        s.commit()
    response = post(as_person(shop_app, AGENT), f"/actions/{action_of(shop_app, move, 'address_change').id}/decide",
                    {"decision": "approve"}, follow_redirects=True)
    assert "too late to change the address" in words(response)


def test_an_approved_escalation_leaves_a_note(shop_app):
    draft_id = draft_for(shop_app, "WHERE IS MY ORDER?? 2 weeks na")[0]
    action = action_of(shop_app, draft_id, "escalation")
    post(as_person(shop_app, AGENT), f"/actions/{action.id}/decide", {"decision": "approve"})
    notes = rows(shop_app, TicketMessage, ticket_id=action.ticket_id, kind="note")
    assert notes[-1].body.startswith("Escalated to a Team Lead.") and notes[-1].author_name == AGENT


# ---------- Rejecting ----------

def test_reject_with_a_reason(shop_app):
    draft_id = draft_for(shop_app, "WHERE IS MY ORDER?? 2 weeks na")[0]
    client = as_person(shop_app, AGENT)
    response = post(client, f"/drafts/{draft_id}/reject", {"reason": ""}, follow_redirects=True)
    assert "Choose why the draft is wrong." in words(response)
    post(client, f"/drafts/{draft_id}/reject", {"reason": "wrong_tone", "note": "Too cold for an angry customer."})
    [result] = rows(shop_app, Review)
    assert (result.decision, result.reason, result.note, result.final_text) == \
        ("rejected", "wrong_tone", "Too cold for an angry customer.", "")
    assert load(shop_app, draft_id).status == "rejected"
    assert {action.status for action in rows(shop_app, ProposedAction, draft_id=draft_id)} == {"declined"}
    sent = [message.body for message in rows(shop_app, TicketMessage, ticket_id=result.ticket_id, kind="reply")]
    assert load(shop_app, draft_id).text not in sent
    page = words(client.get("/tickets/1003"))
    assert "Ana Reyes rejected this draft (Wrong tone): “Too cold for an angry customer.”" in page
    assert "Draft a new reply" in page
    [line] = rows(shop_app, AuditEvent, verb=audit.DRAFT_REJECTED)
    assert line.note == "Wrong tone: Too cold for an angry customer."


# ---------- Who may ----------

def test_another_desks_drafts_and_proposals_are_not_found(shop_app, demo):
    draft_id = draft_for(shop_app, "Returning the rattan chair")[0]
    action = action_of(shop_app, draft_id, "refund")
    demo_client, _ = demo
    assert post(demo_client, f"/drafts/{draft_id}/send").status_code == 404
    assert post(demo_client, f"/drafts/{draft_id}/reject", {"reason": "other"}).status_code == 404
    assert post(demo_client, f"/actions/{action.id}/decide", {"decision": "approve"}).status_code == 404
    assert load(shop_app, draft_id).status == "ready"


def test_the_history_records_every_decision_and_still_verifies(shop_app):
    draft_id = scripted(shop_app, "Returning the rattan chair", SMALL_REFUND)
    agent = as_person(shop_app, AGENT)
    post(agent, f"/actions/{action_of(shop_app, draft_id, 'refund').id}/decide", {"decision": "approve"})
    post(agent, f"/drafts/{draft_id}/send")
    post(agent, f"/drafts/{draft_for(shop_app, 'Where is my order?')[0]}/reject", {"reason": "missing_info"})
    with shop_app.app_context():
        s = db.session()
        assert audit.verify(s, desks.main_desk(s))[0]
    page = words(as_person(shop_app, LEAD).get("/settings/history"))
    assert "approved Pen Pal's proposal to refund ₱1,000 for HH-10496 (#1005)" in page
    assert "sent a reply on ticket #1005 (Pen Pal's draft, as written)" in page
    assert "rejected Pen Pal's draft on ticket #1023 (Missing information)" in page


# ---------- The demo ----------

def test_the_demo_shows_drafts_already_decided(tmp_path):
    app = make_app(tmp_path, DEMO_DRAFTS=True)
    client = browser(app)
    post(client, "/demo")
    decided = {(result.decision, result.draft.ticket.subject) for result in rows_with_drafts(app)}
    assert decided == {("edited", "Can I pay in installments?"), ("approved", "Placemats arrived broken"),
                       ("rejected", "Do you have a store in Cebu?")}
    review_page = words(client.get("/review"))
    assert "Returning the rattan chair" in review_page and "Can I pay in installments?" not in review_page
    with app.app_context():
        number = db.session().scalar(select(Ticket.number).where(Ticket.subject == "Can I pay in installments?"))
    assert "<ins>" in text(client.get(f"/tickets/{number}"))


def rows_with_drafts(app):
    with app.app_context():
        s = db.session()
        found = s.scalars(select(Review)).all()
        for result in found:
            result.draft.ticket  # load before the session closes
        s.expunge_all()
        return found
