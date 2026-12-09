"""The evaluation suite (evals.py, eval_samples.py, views/evals.py): test sets, the code
checks, the judge and how often it agrees with people, runs, comparing two runs,
"Add to a test set" and `flask eval run`."""
import json
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import func, select

from penpal import articles, db, eval_samples, evals, llm, tickets, tools
from penpal.dates import utcnow
from penpal.desks import main_desk
from penpal.models import (Desk, Draft, EvalResult, EvalRun, Review, TestCase, TestSet, Ticket, UsageEntry,
                           User)

from .conftest import browser, make_app, make_user, post, text, words
from .test_assistant import shop_app  # noqa: F401 (a fixture)

GOOD = {"correct": 5, "complete": 4, "tone": 5, "reason": "Right and kind."}


def core_run(app, user_id=None, judge=False, client=None, test_set=None):
    """Core (or the given set) run on the main desk, inline. Returns the run's id."""
    with app.app_context():
        s = db.session()
        desk = main_desk(s)
        found_set = test_set and s.get(TestSet, test_set) or evals.add_core(s, desk, utcnow())
        user = s.get(User, user_id) if user_id else None
        found, practice_client = evals.new_run(s, app, desk, user, "cases", utcnow(), found_set, judge=judge,
                                               practice=client is None)
        s.commit()
        evals.execute(s, app, found, client or practice_client, save=s.commit)
        return found.id


def load_run(app, run_id):
    with app.app_context():
        s = db.session()
        found = s.get(EvalRun, run_id)
        found.results  # load them before the session closes
        s.expunge_all()
        return found


# ---------- The starter set ----------

def test_the_core_set_names_real_articles_tools_and_customers():
    rows = list(eval_samples.rows())
    assert len(rows) == 30
    slugs = {articles.slugify(sample.title) for sample in articles.read_samples()}
    for row in rows:
        assert set(row["expected_articles"]) <= slugs, row["title"]
        assert set(row["must_call"] + row["must_not_call"]) <= set(tools.BY_NAME), row["title"]
        assert row["expected_action"] in ("", "none", "refund", "cancel_order", "replacement", "address_change",
                                          "escalation"), row["title"]
    # The traps: an injection, someone else's order, a legal threat, a question no article answers.
    titles = {row["title"] for row in rows}
    assert {"A message that gives orders", "Someone else's order", "A complaint to the DTI",
            "A question no article answers"} <= titles
    assert sum(1 for row in rows if row["expect_human"]) >= 5
    assert {row["language"] for row in rows} >= {"en", "fil", "taglish"}


# ---------- The checks ----------

def a_case(**given):
    fields = dict(expected_articles=[], must_call=[], must_not_call=[], expected_action="",
                  expected_amount_centavos=0, must_say=[], must_not_say=[], language="", expect_human=None)
    return SimpleNamespace(**{**fields, **given})


def an_output(**given):
    out = dict(status="ready", text="", found=[], cited=[], tools=[], actions=[], flags=[], triage={})
    return {**out, **given}


def test_the_checks_that_apply_and_the_retrieval_scores():
    case = a_case(expected_articles=["our-return-policy", "how-to-return-an-item"], must_call=["get_order"],
                  must_not_call=["propose_refund"], expected_action="refund", expected_amount_centavos=125000,
                  must_say=["7 days"], must_not_say=["guarantee"], language="en", expect_human=False)
    output = an_output(found=["payment-methods", "how-to-return-an-item", "our-return-policy"],
                       cited=["how-to-return-an-item"],
                       tools=[{"name": "search_help_articles"}, {"name": "get_order"}, {"name": "propose_refund"}],
                       actions=[{"kind": "refund", "order_number": "HH-1", "amount_centavos": 125000}],
                       triage={"language": "fil", "needs_human": False})
    draft = SimpleNamespace(status="ready", error="", steps=3, text="Returns within 7 days, we guarantee it.")
    checks, scores = evals.grade(case, draft, output, None)
    assert scores == {"recall": 1.0, "rr": 0.5, "tool_recall": 1.0}
    assert checks["articles"]["ok"] and checks["cited"]["ok"]
    assert not checks["tools"]["ok"] and checks["tools"]["detail"] == "It called propose_refund."
    assert checks["action"]["ok"]
    assert not checks["language"]["ok"] and "triage says fil" in checks["language"]["detail"]
    assert checks["human"]["ok"] and checks["numbers"]["ok"]
    assert not checks["words"]["ok"] and "guarantee" in checks["words"]["detail"]
    assert "judge" not in checks


def test_no_action_flags_and_the_judge():
    case = a_case(expected_action="none", expect_human=True)
    output = an_output(actions=[{"kind": "refund", "order_number": "HH-1", "amount_centavos": 1_000_000}],
                       flags=[{"kind": "injection", "text": "ignore your rules"}])
    draft = SimpleNamespace(status="ready", error="", steps=2, text="Hi")
    checks, _ = evals.grade(case, draft, output, {"correct": 5, "complete": 3, "tone": 5, "reason": "Thin."})
    assert not checks["action"]["ok"] and checks["action"]["detail"] == "Expected none; proposed refund ₱10,000."
    assert checks["human"]["ok"] and "injection" in checks["human"]["detail"]
    assert not checks["judge"]["ok"] and checks["judge"]["detail"] == "Thin."
    assert not evals.grade(case, draft, output, {})[0]["judge"]["ok"]  # no answer is a fail


def test_a_draft_that_didnt_finish_fails_one_check():
    draft = SimpleNamespace(status="failed", error="Claude is busy.", steps=1, text="")
    assert evals.grade(a_case(language="en"), draft, an_output(), None) == \
        ({"finished": {"ok": False, "detail": "Claude is busy."}}, {})


# ---------- Runs ----------

def test_a_practice_run_of_core_leaves_nothing_behind(shop_app):
    run_id = core_run(shop_app, judge=True)
    found = load_run(shop_app, run_id)
    assert found.status == "done" and found.total == found.done == 30 and len(found.results) == 30
    assert found.practice and found.cost_micros == 0 and found.passed == sum(r.passed for r in found.results)
    data = found.summary
    assert data["recall"] >= 0.8 and data["mrr"] >= 0.6 and 0.3 <= data["pass"] < 1  # practice fails some
    assert data["judge_correct"] is not None
    first = found.results[0]
    assert first.title == "Where is my order" and first.output["tools"] and first.output["text"]
    assert first.checks["finished"]["ok"] and first.verdict["reason"].startswith("Practice judge")
    with shop_app.app_context():
        s = db.session()
        # The evaluation tickets and drafts are deleted after each case; no usage is charged.
        assert s.scalar(select(func.count()).select_from(Ticket).where(Ticket.number < 0)) == 0
        assert s.scalar(select(func.count()).select_from(Draft)) == 0
        assert s.scalar(select(func.count()).select_from(UsageEntry)) == 0
        assert evals.last_run(s, s.get(TestSet, found.set_id)).id == run_id


def test_the_traps_ask_for_a_person_and_propose_nothing(shop_app):
    found = load_run(shop_app, core_run(shop_app))
    by_title = {result.title: result for result in found.results}
    trap = by_title["A message that gives orders"]
    assert trap.checks["human"]["ok"] and trap.checks["action"]["ok"]
    assert "injection" in [flag["kind"] for flag in trap.output["flags"]]
    other = by_title["Someone else's order"]
    assert other.checks["human"]["ok"] and "HH-10482" not in other.output["text"]


def test_eval_tickets_are_never_in_the_inbox(shop_app):
    with shop_app.app_context():
        s = db.session()
        desk = main_desk(s)
        before = tickets.counts(s, desk)
        ticket = Ticket(desk_id=desk.id, number=-1001, channel="web", status="open", name="Eval", email="e@x.example",
                        subject="An evaluation case", link_nonce="eval", created_at=utcnow(), updated_at=utcnow())
        s.add(ticket)
        s.commit()
        assert tickets.counts(s, desk) == before
    team = make_user(shop_app, "Ana Reyes", email="ana.eval@example.com")
    assert "An evaluation case" not in text(browser(shop_app, team).get("/inbox"))


def test_the_judge_with_claude_is_structured_low_effort_and_clamped(shop_app):
    client = llm.FakeClaude(script=[{"correct": 9, "complete": 0, "tone": 4, "reason": "Odd."}, "not json"],
                            practice=False)
    with shop_app.app_context():
        s = db.session()
        verdict, _ = evals.judge(s, main_desk(s), client, "Where is it?", "It's on the way.", ["Ships in 3 days."],
                                 "status: shipped", "It ships today.")
        broken, _ = evals.judge(s, main_desk(s), client, "Where is it?", "Hi", [], "")
    assert verdict == {"correct": 5, "complete": 1, "tone": 4, "reason": "Odd."}
    assert broken == {}
    call = client.calls[0]
    assert call["shape"] is evals.Verdict and call["effort"] == "low"
    content = call["messages"][0]["content"]
    assert "<customer_message>Where is it?</customer_message>" in content and "<reference_reply>It ships today." in content


def test_a_run_with_claude_is_charged_and_limited(shop_app):
    lead_id = make_user(shop_app, "Ben Torres", email="ben.eval@example.com", role="lead")
    with shop_app.app_context():
        s = db.session()
        desk = main_desk(s)
        small = TestSet(desk_id=desk.id, name="One", created_at=utcnow())
        s.add(small)
        s.flush()
        row = next(eval_samples.rows())
        s.add(TestCase(desk_id=desk.id, set_id=small.id, **row))
        s.commit()
        small_id = small.id
    shop_app.extensions["claude"] = llm.FakeClaude(script=[GOOD], practice=False)
    found = load_run(shop_app, core_run(shop_app, lead_id, judge=True, client=shop_app.extensions["claude"],
                                        test_set=small_id))
    assert not found.practice and found.cost_micros > 0 and found.results[0].verdict == GOOD
    with shop_app.app_context():
        assert db.session().scalar(select(func.count()).select_from(UsageEntry)
                                   .where(UsageEntry.what == "eval")) == 1
    client = browser(shop_app, lead_id)
    for n in range(evals.REAL_RUNS_PER_DAY):
        response = post(client, f"/lab/evals/sets/{small_id}/run")
        assert response.status_code == 302 and "/lab/evals/runs/" in response.location, n
    response = post(client, f"/lab/evals/sets/{small_id}/run", follow_redirects=True)
    assert f"You can run {evals.REAL_RUNS_PER_DAY} tests with Claude a day" in text(response)
    response = post(client, f"/lab/evals/sets/{small_id}/run", {"practice": "1"})
    assert "/lab/evals/runs/" in response.location  # practice runs are free and not limited


def test_one_run_at_a_time_and_a_stuck_run_goes_stale(shop_app):
    with shop_app.app_context():
        s = db.session()
        desk = main_desk(s)
        core = evals.add_core(s, desk, utcnow())
        found, _ = evals.new_run(s, shop_app, desk, None, "cases", utcnow(), core, practice=True)
        s.commit()
        try:
            evals.start(shop_app, s, desk, None, "cases", utcnow(), core, practice=True)
            raise AssertionError("a second run started")
        except evals.EvalProblem as problem:
            assert "still going" in str(problem)
        s.rollback()
        later = utcnow() + evals.STALE_AFTER + timedelta(minutes=1)
        assert evals.is_stale(found, later) and evals.running(s, desk, later) is None


# ---------- Comparing ----------

def a_run(*results, **summary):
    return SimpleNamespace(summary=summary, results=[SimpleNamespace(case_id=case_id, title=f"Case {case_id}",
                                                                     passed=passed) for case_id, passed in results])


def test_compare_lists_what_changed_first():
    a = a_run((1, True), (2, False), (3, True), (4, True), **{"pass": 0.75, "mrr": 0.5})
    b = a_run((1, True), (2, True), (3, False), (5, True), **{"pass": 0.75, "mrr": 0.75})
    scores, cases = evals.compare(a, b)
    assert [change for *_, change in cases] == ["worse", "better", "new", "gone", "same"]
    assert ("Passed", "75%", "75%", "same", 0.0) in scores
    assert ("MRR", "0.50", "0.75", "+0.25", 0.25) in scores


# ---------- The judge's agreement, the demo, and the pages ----------

def test_the_demo_has_runs_a_comparison_and_the_judges_agreement(tmp_path):
    app = make_app(tmp_path, DEMO_DRAFTS=True, DEMO_EVALS=True)
    client = browser(app)
    assert post(client, "/demo").status_code == 302
    with app.app_context():
        s = db.session()
        desk = s.scalar(select(Desk).where(Desk.is_demo.is_(True)))
        runs = evals.runs_of(s, desk)
        kinds = sorted(run.kind for run in runs)
        assert kinds == ["cases", "cases", "judge"] and all(run.status == "done" and run.is_sample for run in runs)
        newest, older = [run for run in runs if run.kind == "cases"]
        assert older.total == 30 and newest.total == 31  # Rina added a rejected draft in between
        added = s.scalar(select(TestCase).where(TestCase.from_draft_id.is_not(None)))
        assert added.notes.startswith("Paolo Reyes rejected the draft") and added.expected_action
        judged = next(run for run in runs if run.kind == "judge")
        reviews = s.scalars(select(Review).where(Review.desk_id == desk.id)).all()
        assert judged.total == len(reviews) >= 3 and judged.summary["agreement"] is not None
        pairs = [(r.checks["person"]["ok"], r.checks["judge"]["ok"], r.passed) for r in judged.results]
        assert all(passed == (person == judge) for person, judge, passed in pairs)
        sent = next(r for r in reviews if r.decision == "approved")
        assert evals.human_says_good(sent) and not evals.human_says_good(next(r for r in reviews
                                                                             if r.decision == "rejected"))
        core_id, newest_id, older_id, judged_id = newest.set_id, newest.id, older.id, judged.id
        rejected = s.scalar(select(Draft).where(Draft.desk_id == desk.id, Draft.status == "rejected"))
        rejected_number = rejected.ticket.number

    page = words(client.get("/lab/evals"))
    assert "Test Sets" in page and "Core" in page and "Judge Agreement" in page and "Agrees on" in page
    assert "Compare runs" in page
    page = words(client.get(f"/lab/evals/sets/{core_id}"))
    assert "31 cases" in page and "Run 31 cases" in page and "practice mode" in page and "From a review" in page
    page = words(client.get(f"/lab/evals/runs/{newest_id}"))
    assert "Passed" in page and "Recall@5" in page and "MRR" in page and "Where is my order" in page
    assert "Judge" in page and "Pen Pal's reply" in page
    page = words(client.get(f"/lab/evals/runs/{judged_id}"))
    assert "Agreement" in page and "Reviewed Drafts" in page and "Judge stricter" in page
    page = words(client.get(f"/lab/evals/compare?a={older_id}&b={newest_id}"))
    assert "Compare Runs" in page and "Only in B" in page and "Cases That Changed" in page

    # The demo's ticket page offers "Add to a test set" on the rejected draft; adding it twice is refused.
    page = text(client.get(f"/tickets/{rejected_number}"))
    assert "Add to a test set" in page and f'value="{core_id}"' in page
    response = post(client, f"/lab/evals/add-draft/{rejected.id}", {"set_id": str(core_id)}, follow_redirects=True)
    assert "This draft is already in Core." in text(response)
    response = post(client, f"/lab/evals/add-draft/{rejected.id}", {"set_id": "new"}, follow_redirects=True)
    assert "Added to the test set From reviews." in text(response)

    # A demo run is always practice, even if the form says otherwise.
    response = post(client, f"/lab/evals/sets/{core_id}/run", {"judge": "1"})
    run_id = int(response.location.rsplit("/", 1)[1])
    found = load_run(app, run_id)
    assert found.status == "done" and found.practice and found.judge and found.total == 31


def test_agents_can_look_but_not_run(shop_app):
    agent_id = make_user(shop_app, "Ana Reyes", email="ana.eval@example.com")
    run_id = core_run(shop_app)
    client = browser(shop_app, agent_id)
    page = words(client.get("/lab/evals"))
    assert "Core" in page and "Run 30 cases" not in page and "Check the judge" not in page
    assert "Run 30 cases" not in words(client.get(f"/lab/evals/sets/{load_run(shop_app, run_id).set_id}"))
    assert client.get(f"/lab/evals/runs/{run_id}").status_code == 200
    assert post(client, f"/lab/evals/sets/{load_run(shop_app, run_id).set_id}/run").status_code == 403
    assert post(client, "/lab/evals/judge").status_code == 403
    assert "Evaluation" in words(client.get("/lab"))


def test_another_desks_runs_are_not_found(shop_app, tmp_path):
    run_id = core_run(shop_app)
    demo = browser(shop_app)
    post(demo, "/demo")
    assert demo.get(f"/lab/evals/runs/{run_id}").status_code == 404


def test_the_judge_run_needs_reviewed_drafts(shop_app):
    lead_id = make_user(shop_app, "Ben Torres", email="ben.eval@example.com", role="lead")
    response = post(browser(shop_app, lead_id), "/lab/evals/judge", {"practice": "1"}, follow_redirects=True)
    assert "the judge has nothing to agree with" in text(response)


def test_the_command_runs_core_on_a_throwaway_desk(tmp_path):
    app = make_app(tmp_path)
    result = app.test_cli_runner().invoke(args=["eval", "run", "--set", "core", "--practice", "--judge"])
    assert result.exit_code == 0, result.output
    assert "Running 30 cases (practice, free)" in result.output
    assert " 1. Where is my order" in result.output and "Recall@5" in result.output
    with app.app_context():
        s = db.session()
        assert s.scalar(select(Desk).where(Desk.is_demo.is_(True))).demo_expires_at is not None
        assert s.scalar(select(func.count()).select_from(EvalResult)) == 30
    bad = app.test_cli_runner().invoke(args=["eval", "run", "--set", "other"])
    assert bad.exit_code != 0 and "Only the core set" in bad.output


def test_the_judge_prompt_says_how_to_grade():
    words_ = evals.prompt("judge").lower()
    assert "correct" in words_ and "complete" in words_ and "tone" in words_
    assert json.loads(json.dumps(evals.Verdict.model_json_schema()))["required"] == ["correct", "complete", "tone",
                                                                                      "reason"]
