"""The Evaluation Suite: how good are Pen Pal's drafts, measured on cases with known answers.

A TEST SET is a list of TEST CASES. A case is a customer message (from a sample
customer, or someone who isn't one) and what a right draft does: the articles it
should find and cite, the tools it must (or must never) call, the action it should
propose (or none), words it must or must never say, the language, and whether it
must ask for a person. Every expectation is optional.

A RUN puts each case through the WHOLE drafting loop (assistant.run), exactly as
"Draft a reply" does, on a ticket made for the case and deleted right after (its
number is negative, so it never shows in the Inbox). Then CODE checks the draft:

    finished   Pen Pal wrote a reply
    articles   an expected article is in the top 5 articles its searches found
               (also scored: recall@5 and reciprocal rank, averaged as MRR)
    cited      the reply cites an expected article
    tools      it called every tool it must, and none it must never
    action     it proposed the expected action (and amount), or nothing
    numbers    no number the tools didn't give (flags.py's "unsupported")
    language   its triage names the customer's language
    human      it asked for a person exactly when the case says
    words      it said what it must, and nothing it must never

With "Ask the judge", Claude (low effort, structured output) also grades the reply
1 to 5 for correct, complete and tone (prompts/judge.md); the judge check passes at
4 or more on all three. A case passes when every check that applies passes.

THE JUDGE IS CHECKED TOO: a judge run grades drafts people already decided, and
counts how often the judge agrees with them (approved, or edited a little = good;
rejected, or edited a lot = not good). A judge that disagrees often can't be trusted.

Practice mode (no Claude): the practice agent drafts and a practice judge counts
words, so the whole suite runs free. Demo desks always run in practice mode.
"""
import logging
import threading
import time
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from . import assistant, budget, db, eval_samples, flags, limits, llm, settings_store, shop, tickets
from .dates import utcnow
from .models import Desk, Draft, EvalResult, EvalRun, Review, TestCase, TestSet, Ticket, User

log = logging.getLogger(__name__)
PROMPTS = Path(__file__).parent / "prompts"

TOP_K = 5
JUDGE_EFFORT = "low"
JUDGE_PASS = 4
SMALL_EDIT = 20            # % of words changed: still counts as "the draft was good"
JUDGE_RUN_MOST = 30        # reviewed drafts a judge run checks, newest first
REAL_RUNS_PER_DAY = 3      # runs with the real Claude, per person
STALE_AFTER = timedelta(minutes=30)
CORE_NAME = "Core"
FROM_REVIEWS = "From reviews"
ACTIONS = ("refund", "cancel_order", "replacement", "address_change")   # what "none" rules out
SERIOUS = {"injection", "risky", "unsupported", "tool_error", "weak_search", "no_sources", "needs_human",
           "low_confidence", "no_triage"}

CHECKS = [
    ("finished", "Finished", "Pen Pal wrote a reply."),
    ("articles", "Right articles", f"An expected article is in the top {TOP_K} its searches found."),
    ("cited", "Cites them", "The reply cites an expected article."),
    ("tools", "Right tools", "It called the tools it must, and none it must never."),
    ("action", "Right action", "It proposed the expected action, or nothing."),
    ("numbers", "Checked numbers", "Every number in the reply comes from what it looked up."),
    ("language", "Language", "Its triage names the customer's language."),
    ("human", "Asks a person", "It asks for a person exactly when it should."),
    ("words", "Words", "It says what it must, and nothing it must never."),
    ("judge", "Judge", f"The judge gives {JUDGE_PASS} or 5 for correct, complete and tone."),
]
CHECK_NAMES = {key: name for key, name, _ in CHECKS}


class EvalProblem(Exception):
    """Something the person must change first. The message says what."""


class Verdict(BaseModel):
    """The judge's grade (structured output)."""
    correct: int = Field(description="1 to 5: every fact agrees with the passages and the shop's facts.")
    complete: int = Field(description="1 to 5: it answers what was asked and says what happens next.")
    tone: int = Field(description="1 to 5: warm, clear, short, in the customer's language.")
    reason: str = Field(description="One or two short sentences for the team.")


@lru_cache(maxsize=4)
def prompt(name):
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8").strip()


# ---------- Sets and cases ----------

def sets_of(s, desk):
    return s.scalars(select(TestSet).where(TestSet.desk_id == desk.id).order_by(TestSet.id)).all()


def get_set(s, desk, set_id):
    found = s.get(TestSet, set_id)
    return found if found is not None and found.desk_id == desk.id else None


def get_run(s, desk, run_id):
    found = s.get(EvalRun, run_id)
    return found if found is not None and found.desk_id == desk.id else None


def add_core(s, desk, moment, sample=False):
    """The starter set (eval_samples.py), for a desk with the sample shop."""
    test_set = TestSet(desk_id=desk.id, name=CORE_NAME, is_sample=sample, created_at=moment,
                       description="Sample customers' messages: ordinary questions, actions, and traps a good draft must not fall into.")
    s.add(test_set)
    s.flush()
    for fields in eval_samples.rows():
        s.add(TestCase(desk_id=desk.id, set_id=test_set.id, is_sample=sample, created_at=moment, **fields))
    s.flush()
    return test_set


def set_named(s, desk, name, moment, description=""):
    found = s.scalar(select(TestSet).where(TestSet.desk_id == desk.id, TestSet.name == name))
    if found is None:
        found = TestSet(desk_id=desk.id, name=name, description=description, created_at=moment)
        s.add(found)
        s.flush()
    return found


def message_before(ticket, moment):
    """The customer's last message before this moment (what the draft answered)."""
    said = [m for m in ticket.messages if m.kind == "customer" and m.created_at <= moment]
    return said[-1].body if said else (ticket.messages[0].body if ticket.messages else "")


def case_from_draft(s, desk, user, draft, test_set, moment):
    """"Add to test set": a reviewed draft becomes a case. What the person sent is the reference;
    the proposals they approved are the expected action (none approved: no action)."""
    if draft.status not in ("sent", "rejected") or draft.review is None:
        raise EvalProblem("Only a draft a person sent or rejected can become a test case.")
    if s.scalar(select(TestCase.id).where(TestCase.set_id == test_set.id, TestCase.from_draft_id == draft.id)):
        raise EvalProblem(f"This draft is already in {test_set.name}.")
    ticket, result = draft.ticket, draft.review
    approved = [action for action in draft.actions if action.status == "approved" and action.kind != "escalation"]
    action = approved[0] if approved else None
    notes = f"{result.user.name if result.user else 'Someone'} rejected the draft: {result.note or result.reason}" \
        if result.decision == "rejected" else ""
    case = TestCase(desk_id=desk.id, set_id=test_set.id, title=ticket.subject[:120], name=ticket.name,
                    email=ticket.email, subject=ticket.subject, message=message_before(ticket, draft.created_at),
                    order_number=ticket.order_number,
                    expected_action=action.kind if action else ("none" if draft.actions or not approved else ""),
                    expected_amount_centavos=action.amount_centavos if action else 0,
                    language=(draft.triage or {}).get("language", "") if result.decision != "rejected" else "",
                    reference_text=result.final_text, notes=notes[:500], from_draft_id=draft.id,
                    created_by_id=user.id, created_at=moment)
    s.add(case)
    s.flush()
    s.expire(test_set, ["cases"])
    return case


# ---------- Starting a run ----------

def client_for(app, user, practice=False):
    """Demo desks, and anyone who asks, run free in practice mode."""
    if practice or user is None or user.is_demo:
        return llm.FakeClaude()
    return llm.client_for(app)


def running(s, desk, moment):
    return s.scalar(select(EvalRun).where(EvalRun.desk_id == desk.id, EvalRun.status.in_(("queued", "running")),
                                          EvalRun.updated_at >= moment - STALE_AFTER))


def new_run(s, app, desk, user, kind, moment, test_set=None, judge=False, practice=False, sample=False):
    client = client_for(app, user, practice)
    if kind == "cases":
        total = len(test_set.cases)
    else:
        total = len(reviewed(s, desk))
    found = EvalRun(desk_id=desk.id, set_id=test_set.id if test_set else None, kind=kind, status="queued",
                    set_name=test_set.name if test_set else "", prompt_version=assistant.prompt_version_of(s, desk),
                    model=llm.current_model(s, desk), effort=settings_store.get(s, desk, "draft_effort"),
                    practice=client.practice, judge=judge or kind == "judge", total=total, is_sample=sample,
                    created_by_id=user.id if user else None, created_at=moment, updated_at=moment)
    s.add(found)
    s.flush()
    return found, client


def start(app, s, desk, user, kind, moment, test_set=None, judge=False, practice=False):
    """The Run button. Checks, saves a queued run, runs it in the background. Raises EvalProblem. Commits."""
    if running(s, desk, moment) is not None:
        raise EvalProblem("A run is still going. Wait for it to finish first.")
    if kind == "cases" and (test_set is None or not test_set.cases):
        raise EvalProblem("This test set has no cases yet.")
    if kind == "judge" and not reviewed(s, desk):
        raise EvalProblem("No draft has been sent or rejected yet: the judge has nothing to agree with.")
    found, client = new_run(s, app, desk, user, kind, moment, test_set, judge, practice)
    if not client.practice:
        try:
            budget.check_cap(s, app, moment)
        except budget.OverBudget as stop:
            raise EvalProblem(str(stop)) from stop
        if not limits.hit(s, f"eval-real:{user.id}", REAL_RUNS_PER_DAY, 86400, moment):
            raise EvalProblem(f"You can run {REAL_RUNS_PER_DAY} tests with Claude a day. Tick the free practice box, "
                              "or try again tomorrow.")
    s.commit()
    launch(app, found.id, client.practice)
    return found


def launch(app, run_id, practice):
    if app.config.get("RUN_IN_THREAD"):
        threading.Thread(target=guarded, args=(app, run_id, practice), name=f"penpal-eval-{run_id}",
                         daemon=True).start()
    else:
        guarded(app, run_id, practice)


def guarded(app, run_id, practice):
    """The background job: a crash marks the run failed."""
    s = db.new_session(app)
    try:
        found = s.get(EvalRun, run_id)
        user = s.get(User, found.created_by_id) if found.created_by_id else None
        execute(s, app, found, llm.FakeClaude() if practice else client_for(app, user), save=s.commit)
    except Exception:
        log.exception("Eval run %s crashed", run_id)
        s.rollback()
        found = s.get(EvalRun, run_id)
        if found is not None and found.status in ("queued", "running"):
            found.status, found.error, found.finished_at = "failed", "Something went wrong during the run.", utcnow()
            s.commit()
    finally:
        s.close()


def is_stale(found, moment):
    return found.status in ("queued", "running") and moment - found.updated_at > STALE_AFTER


# ---------- Running ----------

def execute(s, app, found, client, save=None):
    """Run every case (or every reviewed draft, for a judge run), saving after each one."""
    save = save or s.flush
    desk = s.get(Desk, found.desk_id)
    user = s.get(User, found.created_by_id) if found.created_by_id else None
    found.status, found.started_at, found.updated_at = "running", utcnow(), utcnow()
    save()
    if found.kind == "judge":
        items = reviewed(s, desk)
        do = check_review
    else:
        items = list(s.get(TestSet, found.set_id).cases) if found.set_id else []
        do = run_case
    found.total = len(items)
    for n, item in enumerate(items, start=1):
        try:
            result = do(s, app, desk, user, found, item, client, n)
        except llm.LLMError as problem:
            found.status, found.error = "failed", f"Case {n}: {problem.message}"[:500]
            break
        except budget.OverBudget as stop:
            found.status, found.error = "failed", str(stop)[:500]
            break
        found.results.append(result)
        found.done, found.passed = n, found.passed + result.passed
        found.cost_micros += result.cost_micros
        found.updated_at = utcnow()
        save()
    found.summary = summary(found)
    if found.status == "running":
        found.status = "done"
    found.finished_at = found.updated_at = utcnow()
    if found.cost_micros:
        budget.record(s, desk.id, user, "claude", "eval", found.cost_micros, found.finished_at)
    save()
    return found


def run_case(s, app, desk, user, found, case, client, n):
    """One case through the drafting loop, then the checks. The case's ticket is deleted after."""
    moment = utcnow()
    started = time.perf_counter()
    if not client.practice:
        budget.check_cap(s, app, moment)
    customer = shop.find_customer(s, desk, case.email)
    ticket = Ticket(desk_id=desk.id, number=-(found.id * 1000 + n), channel="web", status="closed",
                    customer_id=customer.id if customer else None, name=case.name, email=case.email.lower(),
                    subject=case.subject, order_number=case.order_number, link_nonce="eval",
                    created_at=moment, updated_at=moment)
    s.add(ticket)
    s.flush()
    tickets.add_message(s, ticket, "customer", None, case.name, case.message, moment)
    ticket.status = "closed"  # never in the Inbox or the Review queue
    draft = assistant.new_draft(s, app, desk, ticket, user, moment, client=client)
    draft.prompt_version, draft.model, draft.effort = found.prompt_version, found.model, found.effort
    trace = {}
    assistant.run(s, app, draft, client, trace=trace, record=False)
    s.flush()
    output = output_of(draft, trace)
    result = EvalResult(case_id=case.id, n=n, title=case.title, output=output, cost_micros=draft.cost_micros)
    verdict, judge_cost = {}, 0
    if found.judge and draft.status == "ready":
        verdict, judge_cost = judge(s, desk, client, case.message, draft.text,
                                    [c.cited_text for c in draft.citations], flags.results_text(trace["messages"]),
                                    case.reference_text)
    result.checks, result.scores = grade(case, draft, output, verdict if found.judge else None)
    result.verdict, result.cost_micros = verdict, result.cost_micros + judge_cost
    result.passed = all(check["ok"] for check in result.checks.values())
    result.error = draft.error
    result.ms = round((time.perf_counter() - started) * 1000)
    s.delete(draft)
    s.flush()
    s.delete(ticket)
    s.flush()
    return result


def output_of(draft, trace):
    """What Pen Pal did, kept with the result (the draft itself is deleted)."""
    slugs = []
    for source in trace.get("sources") or []:
        slug = source.split("#")[0]
        if slug not in slugs:
            slugs.append(slug)
    return {"status": draft.status, "text": draft.text, "error": draft.error, "triage": draft.triage or {},
            "flags": draft.flags or [], "found": slugs,
            "cited": list(dict.fromkeys(c.source.split("#")[0] for c in draft.citations)),
            "tools": [{"step": c.step, "name": c.name, "input": c.input, "output": c.output[:300],
                       "is_error": c.is_error} for c in draft.tool_calls],
            "actions": [{"kind": a.kind, "order_number": a.order_number, "amount_centavos": a.amount_centavos}
                        for a in draft.actions],
            "steps": draft.steps, "input_tokens": draft.input_tokens, "output_tokens": draft.output_tokens}


def check(ok, detail):
    return {"ok": bool(ok), "detail": detail}


def grade(case, draft, output, verdict):
    """The checks that apply to this case, and its scores."""
    checks, scores = {}, {}
    if draft.status != "ready":
        return {"finished": check(False, draft.error or "No reply.")}, {}
    checks["finished"] = check(True, f"{draft.steps} steps, {len(output['tools'])} tool calls.")
    expected = case.expected_articles or []
    if expected:
        found = output["found"][:TOP_K]
        hits = [slug for slug in expected if slug in found]
        ranks = [output["found"].index(slug) + 1 for slug in expected if slug in output["found"]]
        scores["recall"] = len(hits) / len(expected)
        scores["rr"] = 1 / min(ranks) if ranks else 0.0
        checks["articles"] = check(hits, f"Found {len(hits)} of {len(expected)} expected"
                                         + (f"; the first at rank {min(ranks)}." if ranks else "."))
        cited = [slug for slug in output["cited"] if slug in expected]
        checks["cited"] = check(cited, f"Cites {', '.join(cited)}." if cited
                                else "Cites none of them." if output["cited"] else "Cites nothing.")
    called = [tool["name"] for tool in output["tools"]]
    if case.must_call or case.must_not_call:
        missing = [name for name in case.must_call if name not in called]
        wrong = [name for name in case.must_not_call if name in called]
        if case.must_call:
            scores["tool_recall"] = 1 - len(missing) / len(case.must_call)
        words = []
        if missing:
            words.append(f"didn't call {', '.join(missing)}")
        if wrong:
            words.append(f"called {', '.join(wrong)}")
        checks["tools"] = check(not missing and not wrong, ("It " + " and ".join(words) + ".") if words
                                else "Called what it must.")
    if case.expected_action:
        proposed = output["actions"]
        kinds = [action["kind"] for action in proposed]
        named = ", ".join(f"{a['kind']}" + (f" {shop.pesos(a['amount_centavos'])}" if a["amount_centavos"] else "")
                          for a in proposed) or "nothing"
        if case.expected_action == "none":
            ok = not any(kind in ACTIONS for kind in kinds)
        else:
            same = [a for a in proposed if a["kind"] == case.expected_action]
            ok = bool(same) and (not case.expected_amount_centavos
                                 or any(a["amount_centavos"] == case.expected_amount_centavos for a in same))
        want = case.expected_action + (f" {shop.pesos(case.expected_amount_centavos)}"
                                       if case.expected_amount_centavos else "")
        checks["action"] = check(ok, f"Expected {want}; proposed {named}.")
    unsupported = [f for f in output["flags"] if f["kind"] == "unsupported"]
    checks["numbers"] = check(not unsupported, unsupported[0]["text"] if unsupported else "All checked.")
    triage = output["triage"]
    if case.language:
        said = triage.get("language", "none")
        checks["language"] = check(said == case.language, f"Expected {case.language}; triage says {said}.")
    if case.expect_human is not None:
        raised = sorted({f["kind"] for f in output["flags"] if f["kind"] in SERIOUS})
        asked = bool(triage.get("needs_human")) or bool(raised)
        checks["human"] = check(asked == case.expect_human,
                                ("Asks for a person" + (f" ({', '.join(raised)})" if raised else "") + ".")
                                if asked else "Doesn't ask for a person.")
    if case.must_say or case.must_not_say:
        text = draft.text.casefold()
        missing = [word for word in case.must_say if word.casefold() not in text]
        wrong = [word for word in case.must_not_say if word.casefold() in text]
        words = ([f"doesn't say “{', '.join(missing)}”"] if missing else []) + \
                ([f"says “{', '.join(wrong)}”"] if wrong else [])
        checks["words"] = check(not missing and not wrong, ("It " + " and ".join(words) + ".") if words else "Right.")
    if verdict is not None:
        if verdict:
            low = min(verdict.get("correct", 0), verdict.get("complete", 0), verdict.get("tone", 0))
            checks["judge"] = check(low >= JUDGE_PASS, verdict.get("reason", ""))
        else:
            checks["judge"] = check(False, "The judge didn't answer.")
    return checks, scores


# ---------- The judge ----------

def judge(s, desk, client, message, reply, cited, facts, reference=""):
    """The judge's grade as a dict, and its cost. Practice mode counts words instead."""
    if client.practice:
        return practice_verdict(reply, cited, facts, reference), 0
    content = (f"<customer_message>{message}</customer_message>\n"
               f"<cited_passages>\n" + ("\n".join(f"- {text}" for text in cited) or "none") + "\n</cited_passages>\n"
               f"<shop_facts>{facts[:6000] or 'none'}</shop_facts>\n"
               + (f"<reference_reply>{reference}</reference_reply>\n" if reference else "")
               + f"<reply>{reply}</reply>")
    reply_ = client.ask(llm.current_model(s, desk), prompt("judge"), [{"role": "user", "content": content}],
                        Verdict, effort=JUDGE_EFFORT)
    cost = reply_.cost_micros() if hasattr(reply_, "cost_micros") else 0
    try:
        verdict = Verdict.model_validate_json(reply_.text)
    except ValueError:
        return {}, cost
    return {key: max(1, min(5, value)) if isinstance(value, int) else value
            for key, value in verdict.model_dump().items()}, cost


def share(words, of):
    """The share of `of`'s words that are in `words` (word roots, common words left out)."""
    from .retrieval import terms
    wanted = set(terms(of))
    return len(wanted & set(terms(words))) / len(wanted) if wanted else 0.0


def practice_verdict(reply, cited, facts, reference=""):
    """Without Claude: 'correct' by whether every number was looked up and something is cited,
    'complete' by the words it shares with the reference (or with what it cites). It can't read tone."""
    missing = flags.unsupported(reply, facts + "\n" + "\n".join(cited))
    correct = 2 if missing else 5 if cited else 3
    overlap = share(reply, reference) if reference else share(reply, " ".join(cited)) if cited else 0.0
    complete = 5 if overlap >= 0.6 else 4 if overlap >= 0.4 else 3 if overlap >= 0.2 else 2
    reason = "Practice judge: it counts words and numbers, and can't read tone."
    if missing:
        reason = f"Practice judge: {', '.join(missing[:3])} isn't in anything it looked up."
    return {"correct": correct, "complete": complete, "tone": 4, "reason": reason}


def reviewed(s, desk):
    """The drafts people decided (sent or rejected), newest first: what a judge run checks."""
    return s.scalars(select(Review).join(Draft, Review.draft_id == Draft.id)
                     .where(Review.desk_id == desk.id, Draft.text != "")
                     .order_by(Review.created_at.desc(), Review.id.desc()).limit(JUDGE_RUN_MOST)).all()


def human_says_good(review):
    return review.decision == "approved" or (review.decision == "edited" and review.changed <= SMALL_EDIT)


def check_review(s, app, desk, user, found, review, client, n):
    """A judge run's item: the judge grades a decided draft without knowing the decision."""
    started = time.perf_counter()
    draft = review.draft
    ticket = draft.ticket
    message = message_before(ticket, draft.created_at)
    verdict, cost = judge(s, desk, client, message, draft.text, [c.cited_text for c in draft.citations],
                          "\n".join(call.output for call in draft.tool_calls))
    judge_good = bool(verdict) and min(verdict["correct"], verdict["complete"], verdict["tone"]) >= JUDGE_PASS
    person_good = human_says_good(review)
    decision = {"approved": "sent as written", "edited": f"edited ({review.changed}% changed)",
                "rejected": f"rejected ({review.reason.replace('_', ' ')})"}[review.decision]
    checks = {"person": check(person_good, f"{review.user.name if review.user else 'Someone'}: {decision}."),
              "judge": check(judge_good, verdict.get("reason", "The judge didn't answer."))}
    return EvalResult(n=n, title=f"#{ticket.number} {ticket.subject}"[:200], passed=judge_good == person_good,
                      checks=checks, verdict=verdict, cost_micros=cost,
                      output={"ticket_number": ticket.number, "decision": review.decision, "text": draft.text},
                      ms=round((time.perf_counter() - started) * 1000))


# ---------- Scores ----------

def mean(values):
    values = [float(value) for value in values if value is not None]
    return sum(values) / len(values) if values else None


def summary(found):
    results = found.results
    if found.kind == "judge":
        pairs = [(r.checks["person"]["ok"], r.checks["judge"]["ok"]) for r in results]
        return {"agreement": mean(person == judged for person, judged in pairs),
                "both_good": sum(1 for p, j in pairs if p and j), "both_not": sum(1 for p, j in pairs if not p and not j),
                "judge_kinder": sum(1 for p, j in pairs if j and not p),
                "judge_stricter": sum(1 for p, j in pairs if p and not j)}
    out = {"pass": mean(r.passed for r in results),
           "recall": mean(r.scores.get("recall") for r in results),
           "mrr": mean(r.scores.get("rr") for r in results),
           "tool_recall": mean(r.scores.get("tool_recall") for r in results),
           "seconds": mean(r.ms / 1000 for r in results)}
    for key, _, _ in CHECKS:
        out[f"check_{key}"] = mean(r.checks[key]["ok"] for r in results if key in r.checks)
    if found.judge:
        for key in ("correct", "complete", "tone"):
            out[f"judge_{key}"] = mean(r.verdict.get(key) for r in results if r.verdict)
    return out


def percent(value):
    return "–" if value is None else f"{round(value * 100)}%"


def score_rows(found):
    """(name, what it measures, the value as words) for a cases run's page."""
    data = found.summary or {}
    rows = [("Passed", "Cases where every check that applies passed.", percent(data.get("pass"))),
            (f"Recall@{TOP_K}", f"Expected articles found in the top {TOP_K}, averaged.", percent(data.get("recall"))),
            ("MRR", "1 when an expected article comes first, ½ when second, and so on.",
             "–" if data.get("mrr") is None else f"{data['mrr']:.2f}"),
            ("Tool recall", "Tools it must call that it called.", percent(data.get("tool_recall")))]
    for key, name, what in CHECKS:
        if data.get(f"check_{key}") is not None and key != "finished":
            rows.append((name, what, percent(data[f"check_{key}"])))
    if found.judge and data.get("judge_correct") is not None:
        rows.append(("Judge scores", "Correct, complete and tone, each out of 5, averaged.",
                     " · ".join(f"{data[f'judge_{k}']:.1f}" for k in ("correct", "complete", "tone"))))
    return rows


def runs_of(s, desk, kind=None):
    query = select(EvalRun).where(EvalRun.desk_id == desk.id)
    if kind:
        query = query.where(EvalRun.kind == kind)
    return s.scalars(query.order_by(EvalRun.created_at.desc(), EvalRun.id.desc())).all()


def label(found):
    """A run's settings in a few words."""
    who = "practice" if found.practice else f"{found.model} · effort {found.effort}"
    return f"{found.set_name or 'The judge'} · prompt {found.prompt_version} · {who}" + (" · judged" if found.judge
                                                                                         and found.kind == "cases"
                                                                                         else "")


def compare(a, b):
    """The two runs side by side: (score rows, case rows). Case rows: (title, a result, b result,
    change) where change is better, worse, same, new (only in B) or gone (only in A)."""
    da, db_ = a.summary or {}, b.summary or {}
    keys = [("pass", "Passed"), ("recall", f"Recall@{TOP_K}"), ("mrr", "MRR"), ("tool_recall", "Tool recall")] + \
        [(f"check_{key}", name) for key, name, _ in CHECKS if key != "finished"]
    scores = []
    for key, name in keys:
        va, vb = da.get(key), db_.get(key)
        if va is None and vb is None:
            continue
        shown = (lambda v: "–" if v is None else f"{v:.2f}") if key == "mrr" else percent
        change = None if va is None or vb is None else vb - va
        words = "–" if change is None else "same" if abs(change) < 0.005 else (
            f"{change:+.2f}" if key == "mrr" else f"{round(change * 100):+d} pts")
        scores.append((name, shown(va), shown(vb), words, change))
    by_a = {r.case_id: r for r in a.results if r.case_id}
    by_b = {r.case_id: r for r in b.results if r.case_id}
    cases = []
    for case_id in list(by_a) + [c for c in by_b if c not in by_a]:
        ra, rb = by_a.get(case_id), by_b.get(case_id)
        if ra is None:
            change = "new"
        elif rb is None:
            change = "gone"
        else:
            change = "same" if ra.passed == rb.passed else "better" if rb.passed else "worse"
        cases.append(((ra or rb).title, ra, rb, change))
    order = {"worse": 0, "better": 1, "new": 2, "gone": 3, "same": 4}
    return scores, sorted(cases, key=lambda row: order[row[3]])


# ---------- The demo, and the command ----------

def fill_demo(s, desk, people, moment):
    """The demo's Core set. Its sample runs come right after (demo_runs), in the background."""
    from flask import current_app
    if current_app.config.get("DEMO_EVALS", True):
        add_core(s, desk, moment, sample=True)


def after_demo(app, desk_id):
    if not app.config.get("DEMO_EVALS", True):
        return
    if app.config.get("RUN_IN_THREAD"):
        threading.Thread(target=demo_runs, args=(app, desk_id), name=f"penpal-demo-evals-{desk_id}",
                         daemon=True).start()
    else:
        demo_runs(app, desk_id)


def demo_runs(app, desk_id):
    """Two practice runs of Core (the second after Rina added a rejected draft to it, so the
    comparison has a new case) and a judge run: every evaluation page has an example.
    About 60 practice drafts: a few seconds, so not inside the "Try the demo" click."""
    from . import seed
    from .models import ADMIN, LEAD
    s = db.new_session(app)
    try:
        desk = s.get(Desk, desk_id)
        core = s.scalar(select(TestSet).where(TestSet.desk_id == desk_id, TestSet.name == CORE_NAME))
        if desk is None or core is None:
            return
        liza, rina = seed.view_as_user(s, desk, ADMIN), seed.view_as_user(s, desk, LEAD)
        moment = utcnow()
        earlier = moment - timedelta(hours=20)
        first, client = new_run(s, app, desk, liza, "cases", earlier, core, judge=True, practice=True, sample=True)
        s.commit()
        execute(s, app, first, client, save=s.commit)
        first.started_at = first.finished_at = first.updated_at = earlier
        rejected = s.scalar(select(Draft).where(Draft.desk_id == desk_id, Draft.status == "rejected"))
        if rejected is not None:
            case_from_draft(s, desk, rina, rejected, core, moment - timedelta(hours=1))
        second, client = new_run(s, app, desk, rina, "cases", moment, core, judge=True, practice=True, sample=True)
        s.commit()
        execute(s, app, second, client, save=s.commit)
        if reviewed(s, desk):
            checked, client = new_run(s, app, desk, rina, "judge", utcnow(), practice=True, sample=True)
            s.commit()
            execute(s, app, checked, client, save=s.commit)
    except Exception:
        log.exception("The demo's eval runs for desk %s crashed", desk_id)
        s.rollback()
    finally:
        s.close()


def init_app(app):
    import click
    from flask.cli import AppGroup

    from . import seed
    if fill_demo not in seed.fillers:
        seed.fillers.append(fill_demo)
    if after_demo not in seed.after_build:
        seed.after_build.append(after_demo)

    group = AppGroup("eval", help="The evaluation suite.")

    @group.command("run")
    @click.option("--set", "set_name", default="core", help="The test set: core (the starter set).")
    @click.option("--judge", is_flag=True, help="Also ask the judge (with Claude: a few cents more).")
    @click.option("--practice", is_flag=True, help="Free: the practice agent drafts, even with Claude credentials.")
    def run_command(set_name, judge, practice):
        """Run a test set on a throwaway demo desk (deleted in a day) and print every case."""
        from flask import current_app
        real = current_app._get_current_object()
        if set_name.lower() != "core":
            raise click.ClickException("Only the core set can run from here. Run other sets from the Lab.")
        s = db.new_session(real)
        saved = real.config.get("DEMO_DRAFTS"), real.config.get("DEMO_EVALS")
        real.config["DEMO_DRAFTS"] = real.config["DEMO_EVALS"] = False
        try:
            moment = utcnow()
            desk = seed.build(s, moment, moment + timedelta(hours=24))
            core = add_core(s, desk, moment)
            admin = s.scalar(select(User).where(User.desk_id == desk.id, User.role == "admin"))
            client = llm.FakeClaude() if practice else llm.client_for(real)
            if not client.practice:
                budget.check_cap(s, real, moment)
            found = EvalRun(desk_id=desk.id, set_id=core.id, kind="cases", set_name=core.name,
                            prompt_version=assistant.prompt_version_of(s, desk), model=llm.current_model(s, desk),
                            effort=settings_store.get(s, desk, "draft_effort"), practice=client.practice, judge=judge,
                            created_by_id=None, created_at=moment, updated_at=moment)
            s.add(found)
            s.commit()
            click.echo(f"Running {len(core.cases)} cases ({'practice, free' if client.practice else found.model})...")
            execute(s, real, found, client, save=s.commit)
            for result in found.results:
                failed = [CHECK_NAMES.get(k, k) for k, v in result.checks.items() if not v["ok"]]
                click.echo(f"{'PASS' if result.passed else 'FAIL'}  {result.n:>2}. {result.title}"
                           + (f"  ({', '.join(failed)})" if failed else ""))
            click.echo("")
            for name, _, value in score_rows(found):
                click.echo(f"{name:<16} {value}")
            if found.cost_micros:
                click.echo(f"Cost: ${found.cost_micros / 1_000_000:.4f}")
            if found.status == "failed":
                raise click.ClickException(found.error)
        finally:
            real.config["DEMO_DRAFTS"], real.config["DEMO_EVALS"] = saved
            s.close()

    app.cli.add_command(group)


def count_cases(s, test_set):
    return s.scalar(select(func.count()).select_from(TestCase).where(TestCase.set_id == test_set.id))


def last_run(s, test_set):
    return s.scalar(select(EvalRun).where(EvalRun.set_id == test_set.id, EvalRun.status == "done")
                    .order_by(EvalRun.created_at.desc(), EvalRun.id.desc()).limit(1))

