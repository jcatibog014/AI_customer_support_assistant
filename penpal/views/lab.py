"""The Lab: tools for seeing how Pen Pal works and how well.

Stage 3 adds Find Passages: search the published articles the way Pen Pal's
`search_help_articles` tool does, and see every passage's scores. Stage 5 adds
Pen Pal's Tools: every tool with the exact schema Claude is given. Later stages add
the Evaluation Suite and Replay and Compare to `tools`.
"""
from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for

from .. import auth, db, indexing, retrieval
from .. import permissions as can
from ..dates import utcnow

bp = Blueprint("lab", __name__, url_prefix="/lab")
# (endpoint, title, icon, what it does): later stages add theirs.
tools = [("lab.passages", "Find Passages", "find",
          "Search the help articles the way Pen Pal does, and see why each passage came up."),
         ("lab.tool_list", "Pen Pal's Tools", "tool",
          "Every tool Claude may call while drafting, with the exact schema it is given.")]
EXAMPLE = "How long does a GCash refund take?"


@bp.get("")
@auth.login_required
def index():
    return render_template("lab.html", tools=tools)


@bp.get("/passages")
@auth.login_required
def passages():
    s = db.session()
    app = current_app._get_current_object()
    asked = request.args.get("q", "").strip()
    query = asked or EXAMPLE
    mode = request.args.get("mode", "hybrid")
    try:
        k = int(request.args.get("k", retrieval.DEFAULT_K))
    except ValueError:
        k = retrieval.DEFAULT_K
    result, problem = None, None
    try:
        result = retrieval.search(s, app, g.desk, g.user, query, mode, k)
        s.commit()
    except retrieval.SearchProblem as stop:
        problem = str(stop)
    return render_template("lab_passages.html", query=query, example=not asked, mode=result.mode if result else mode,
                           k=result.k if result else k, result=result, problem=problem,
                           status=indexing.status(s, app, g.desk), modes=retrieval.MODES,
                           mode_notes=retrieval.MODE_NOTES, top_ks=retrieval.TOP_KS,
                           highlight=retrieval.highlight)


@bp.post("/passages/embed")
@auth.login_required
def embed_waiting():
    auth.require(can.can_edit_articles(g.user), "Only a Team Lead or an Admin can index the articles.")
    s = db.session()
    problem = indexing.embed_waiting(s, current_app._get_current_object(), g.desk, g.user, utcnow())
    s.commit()
    flash(f"The passages couldn't be embedded: {problem}" if problem else "Every passage has its vector now.",
          "error" if problem else "message")
    return redirect(url_for("lab.passages"))


@bp.get("/tools")
@auth.login_required
def tool_list():
    """The tools exactly as Claude gets them (tools.definitions), grouped by kind."""
    import json

    from .. import assistant
    from .. import tools as registry
    rows = [(tool, json.dumps(tool.definition(), indent=2, ensure_ascii=False)) for tool in registry.TOOLS]
    return render_template("lab_tools.html", rows=rows, kind_names=registry.KIND_NAMES,
                           max_steps=assistant.MAX_STEPS)
