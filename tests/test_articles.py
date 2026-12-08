"""Help articles: the safe Markdown, versions and publishing, who may change them, the sample shelf."""
from sqlalchemy import select

from penpal import articles, audit, db
from penpal.desks import main_desk
from penpal.models import AGENT, Article, ArticleCategory, AuditEvent, User

from .conftest import browser, make_user, post, text, words


# ---------- The Markdown ----------

def test_render_makes_headings_lists_and_paragraphs():
    html = str(articles.render("## Refund Times\n\n- GCash: 1 to 3 days\n- Cards: 5 to 10 days\n\n"
                               "1. Pack it\n2. Send it\n\nWe refund **fast**.\nReally."))
    assert '<h2 id="refund-times">Refund Times</h2>' in html
    assert "<ul><li>GCash: 1 to 3 days</li><li>Cards: 5 to 10 days</li></ul>" in html
    assert "<ol><li>Pack it</li><li>Send it</li></ol>" in html
    assert "<p>We refund <strong>fast</strong>. Really.</p>" in html


def test_render_escapes_html_and_keeps_only_safe_links():
    html = str(articles.render('<script>alert(1)</script> [ok](https://habi.example/a?x=1&y=2) [in](/help/a/x) '
                               '[bad](javascript:alert(1)) [other](//evil.example)'))
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert '<a href="https://habi.example/a?x=1&amp;y=2" rel="noopener noreferrer" target="_blank">ok</a>' in html
    assert '<a href="/help/a/x">in</a>' in html
    assert 'href="javascript' not in html and 'href="//evil' not in html


def test_clean_body_and_slugs():
    assert articles.clean_body("a  \r\n\r\n\r\n\r\nb\r\n") == "a\n\nb"
    assert articles.slugify("Returns & Refunds!") == "returns-refunds"
    assert articles.summary("## Head\n\nFirst **bold** words. [More](/x) here.") == "First bold words. More here."


# ---------- Versions ----------

def make_article(app, title="Our Return Policy", body="You can return items within 30 days.", publish=True):
    user_id = make_user(app, "Ben Torres", role="lead", email=f"ben{title[:3].lower()}@example.com")
    with app.app_context():
        s = db.session()
        desk, user = main_desk(s), s.get(User, user_id)
        article = articles.create(s, desk, user, title, body, None, articles_now())
        if publish:
            articles.publish(s, article, user, articles_now())
        s.commit()
        return article.id, user_id


def articles_now():
    from penpal.dates import utcnow
    return utcnow()


def test_publishing_makes_numbered_versions_and_saving_never_changes_them(app):
    article_id, user_id = make_article(app)
    with app.app_context():
        s = db.session()
        article, user = s.get(Article, article_id), s.get(User, user_id)
        assert article.status == "live" and article.latest.number == 1
        articles.save(article, user, article.title, "You can return items within 60 days.", None, articles_now())
        assert article.status == "changed" and "30 days" in article.latest.body
        articles.publish(s, article, user, articles_now(), note="Longer window")
        s.commit()
        assert [v.number for v in article.versions] == [2, 1] and "60 days" in article.latest.body
        assert articles.publish(s, article, user, articles_now()).number == 2  # nothing new: no version 3
        articles.restore(article, articles.version_of(article, 1), user, articles_now())
        assert "30 days" in article.body and article.status == "changed"


def test_customers_see_only_published_live_text(app, client):
    article_id, user_id = make_article(app)
    page = words(client.get("/help/a/our-return-policy"))
    assert "within 30 days" in page
    with app.app_context():
        s = db.session()
        article = s.get(Article, article_id)
        articles.save(article, s.get(User, user_id), article.title, "SECRET new text.", None, articles_now())
        s.commit()
    assert "SECRET" not in text(client.get("/help/a/our-return-policy"))
    with app.app_context():
        s = db.session()
        articles.unpublish(s.get(Article, article_id))
        s.commit()
    assert client.get("/help/a/our-return-policy").status_code == 404


def test_a_draft_is_never_public(app, client):
    make_article(app, "Holiday Dates", "Order by December 18.", publish=False)
    assert client.get("/help/a/holiday-dates").status_code == 404
    assert "Holiday" not in text(client.get("/help/search?q=holiday december"))


# ---------- The team's pages ----------

def test_a_lead_writes_and_publishes_an_article(app, lead):
    client, _ = lead
    response = post(client, "/articles/new", {"title": "Pet-Safe Baskets", "body": "## Safe?\n\nYes, all dyes are natural.",
                                              "category_id": "", "publish": "0"})
    assert response.status_code == 302
    with app.app_context():
        article = db.session().scalar(select(Article).where(Article.slug == "pet-safe-baskets"))
        article_id = article.id
        assert article.status == "draft"
    post(client, f"/articles/{article_id}/publish", {"note": "First"})
    assert "all dyes are natural" in words(client.get("/help/a/pet-safe-baskets"))
    with app.app_context():
        line = db.session().scalar(select(AuditEvent).where(AuditEvent.verb == audit.ARTICLE_PUBLISHED))
        assert line.note == "Pet-Safe Baskets" and line.new_value == "1"
    assert "published version 1" in words(client.get("/settings/history"))


def test_the_form_checks_the_title_and_body(lead):
    client, _ = lead
    response = post(client, "/articles/new", {"title": "", "body": ""})
    assert response.status_code == 400
    assert "Give the article a title." in text(response) and "Write the article." in text(response)


def test_agents_read_articles_but_cant_change_them(app, agent):
    article_id, _ = make_article(app)
    client, _ = agent
    assert client.get("/articles").status_code == 200
    assert client.get(f"/articles/{article_id}").status_code == 200
    assert client.get("/articles/new").status_code == 403
    assert client.get(f"/articles/{article_id}/edit").status_code == 403
    for action in ("publish", "unpublish", "delete"):
        assert post(client, f"/articles/{article_id}/{action}").status_code == 403
    assert "New article" not in text(client.get("/articles"))


def test_another_desks_article_is_not_found(app, lead):
    from penpal import desks
    client, _ = lead
    with app.app_context():
        s = db.session()
        other = desks.create_desk(s, name="Other")
        article = articles.create(s, other, None, "Theirs", "Their text.", None, articles_now())
        s.commit()
        article_id = article.id
    assert client.get(f"/articles/{article_id}").status_code == 404
    assert post(client, f"/articles/{article_id}/delete").status_code == 404


def test_delete_an_article_with_its_versions(app, lead):
    client, _ = lead
    article_id, _ = make_article(app)
    post(client, f"/articles/{article_id}/delete")
    with app.app_context():
        assert db.session().get(Article, article_id) is None


def test_categories_add_rename_and_delete(app, lead):
    client, _ = lead
    post(client, "/articles/categories", {"action": "add", "name": "Payments", "description": "GCash and cards"})
    with app.app_context():
        category_id = db.session().scalar(select(ArticleCategory.id))
    post(client, "/articles/new", {"title": "Paying by GCash", "body": "Scan the code.", "category_id": category_id})
    post(client, "/articles/categories", {"action": "rename", "category_id": category_id, "name": "Paying",
                                          "description": ""})
    assert "Paying" in text(client.get("/articles/categories"))
    post(client, "/articles/categories", {"action": "delete", "category_id": category_id})
    with app.app_context():
        s = db.session()
        assert s.get(ArticleCategory, category_id) is None
        assert s.scalar(select(Article)).category_id is None  # the article stays
    assert post(client, "/articles/categories", {"action": "add", "name": ""}).status_code == 400


def test_an_empty_desk_can_add_the_sample_shelf(app, lead):
    client, _ = lead
    assert "Add the sample articles" in text(client.get("/articles"))
    post(client, "/articles/samples")
    with app.app_context():
        s = db.session()
        assert articles.count_live(s, main_desk(s)) == len(articles.read_samples()) >= 20
    assert post(client, "/articles/samples").status_code == 409


def test_every_sample_article_reads_cleanly():
    samples = articles.read_samples()
    assert len({sample.slug for sample in samples}) == len(samples)
    names = {name for name, _ in articles.SAMPLE_CATEGORIES}
    for sample in samples:
        assert sample.category in names, sample.slug
        assert articles.blocks(sample.body)[0][0] == "p", sample.slug  # starts with words, not a heading
        for link in articles.LINK.findall(sample.body):
            if link[1].startswith("/help/a/"):
                assert link[1].removeprefix("/help/a/") in {other.slug for other in samples}, (sample.slug, link)


# ---------- The demo ----------

def test_the_demo_has_the_shelf_a_second_version_an_unpublished_edit_and_a_draft(app, demo):
    client, _ = demo
    page = words(client.get("/articles"))
    assert "Shipping Times and Fees" in page and "Sample" in page
    assert "Unpublished changes" in page and "Draft" in page
    help_page = words(client.get("/help"))
    assert "How Can We Help?" in help_page and "Returns and Refunds" in help_page
    assert "₱99 per order" in words(client.get("/help/a/gift-wrapping-and-messages"))
    with app.app_context():
        s = db.session()
        shipping = s.scalar(select(Article).where(Article.slug == "shipping-times-and-fees",
                                                  Article.is_sample.is_(True)))
        assert shipping.latest.number == 2 and "7 to 12" in shipping.versions[1].body
