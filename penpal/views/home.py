"""Home: where you land after logging in. The three steps of a reply (a customer
writes in, Pen Pal drafts, a person signs); later stages add panels under them
(drafts waiting for review, new tickets)."""
from flask import Blueprint, current_app, g, render_template

from .. import db, llm
from ..auth import login_required

bp = Blueprint("home", __name__)
# Later stages add panels: (template name, function(s, user) -> dict of template values)
panels = []


@bp.get("/home")
@login_required
def index():
    s = db.session()
    values = {}
    for _, values_of in panels:
        values.update(values_of(s, g.user))
    return render_template("home.html", home_panels=[name for name, _ in panels],
                           practice=llm.is_practice(current_app), **values)
