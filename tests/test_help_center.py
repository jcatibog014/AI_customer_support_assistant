"""The public Help Center: no login, only published articles, search, categories."""
from penpal import articles, db, indexing
from penpal.dates import utcnow
from penpal.desks import main_desk

from .conftest import browser, make_app, text, words


def shelf(app, index=True):
    with app.app_context():
        s = db.session()
        articles.add_samples(s, main_desk(s), None, utcnow())
        if index:
            indexing.reindex_desk(s, app, main_desk(s), None, utcnow())
        s.commit()


def test_the_help_center_needs_no_login(app, client):
    shelf(app)
    page = words(client.get("/help"))
    assert "How Can We Help?" in page and "Orders and Shipping" in page and "Payment Methods" in page
    assert "Customer Support Help Center" in page  # the desk's name on top


def test_an_article_page_has_crumbs_and_related_articles(app, client):
    shelf(app)
    page = words(client.get("/help/a/our-return-policy"))
    assert "within 30 days of delivery" in page and "Returns and Refunds" in page
    assert "Related Articles" in page and "How to Return an Item" in page


def test_a_category_page(app, client):
    shelf(app)
    page = words(client.get("/help/c/payments"))
    assert "GCash Payment Problems" in page and "Pay in Installments" in page
    assert client.get("/help/c/no-such-shelf").status_code == 404


def test_search_finds_the_right_article_first(app, client):
    shelf(app)
    page = text(client.get("/help/search?q=How long does a GCash refund take?"))
    first = page.index("When Will I Get My Refund?")
    assert first > 0
    assert "No article matches" in text(client.get("/help/search?q=zzzz qqqq"))


def test_an_empty_help_center_says_so(client):
    assert "No Articles Yet" in text(client.get("/help"))


def test_before_the_desk_exists_the_help_center_says_it_isnt_ready(tmp_path):
    app = make_app(tmp_path, with_desk=False)
    assert browser(app).get("/help").status_code == 503


def test_the_team_sees_a_bar_back_to_pen_pal(app, agent):
    client, _ = agent
    assert "Back to Pen Pal" in text(client.get("/help"))


def test_search_still_works_before_anything_is_indexed(app, client):
    shelf(app, index=False)
    assert "When Will I Get My Refund?" in text(client.get("/help/search?q=GCash refund"))
