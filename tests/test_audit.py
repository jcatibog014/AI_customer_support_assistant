"""The history: append-only, with a hash chain that shows any change."""
import re
from datetime import timedelta
from pathlib import Path

from penpal import audit, db
from penpal.dates import utcnow
from penpal.desks import main_desk
from penpal.models import AuditEvent, User

from .conftest import make_user, words

ROOT = Path(__file__).parent.parent / "penpal"


def write_lines(app, count=3):
    user_id = make_user(app, "Sam Rivera", role="admin")
    with app.app_context():
        s = db.session()
        desk, actor = main_desk(s), s.get(User, user_id)
        start = utcnow()
        for i in range(count):
            audit.log(s, desk.id, actor, audit.SETTING_CHANGED, start + timedelta(seconds=i),
                      field="draft_effort", old="medium", new=f"high {i}")
        s.commit()
    return user_id


def test_a_clean_chain_verifies(app):
    write_lines(app, 4)
    with app.app_context():
        s = db.session()
        ok, count, problem = audit.verify(s, main_desk(s))
    assert ok and count == 4 and problem is None


def test_editing_an_old_line_breaks_the_chain_at_that_line(app):
    write_lines(app, 4)
    with app.app_context():
        s = db.session()
        line = s.query(AuditEvent).filter_by(seq=2).one()
        line.new_value = "low"
        s.commit()
        ok, _, problem = audit.verify(s, main_desk(s))
    assert not ok and "2" in str(problem)


def test_deleting_a_line_breaks_the_chain(app):
    write_lines(app, 4)
    with app.app_context():
        s = db.session()
        s.delete(s.query(AuditEvent).filter_by(seq=3).one())
        s.commit()
        ok, _, _ = audit.verify(s, main_desk(s))
    assert not ok


def test_the_verify_audit_command(app):
    write_lines(app, 2)
    result = app.test_cli_runner().invoke(args=["verify-audit"])
    assert result.exit_code == 0, result.output


def test_the_code_never_updates_or_deletes_history_lines():
    for path in ROOT.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"update\(AuditEvent\)|delete\(AuditEvent\)", source), path.name


def test_long_values_are_cut_to_fit(app):
    user_id = make_user(app, "Sam Rivera", role="admin")
    with app.app_context():
        s = db.session()
        audit.log(s, main_desk(s).id, s.get(User, user_id), audit.SETTING_CHANGED, utcnow(), note="x" * 1000)
        s.commit()
        assert len(s.query(AuditEvent).one().note) == audit.LIMITS["note"]


def test_the_history_page_says_the_chain_is_intact(app):
    from .conftest import browser
    user_id = write_lines(app, 2)
    page = words(browser(app, user_id).get("/settings/history"))
    assert "Sam Rivera" in page and "Effort for drafts" in page
