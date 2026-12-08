"""Retrieval: passages, embeddings, BM25 and RRF by hand, the weak floor, indexing on publish,
Voyage (faked: tests never call it), and Find Passages."""
import math

import numpy as np
import pytest
from sqlalchemy import func, select

from penpal import articles, chunking, db, embeddings, indexing, retrieval, sentences
from penpal.dates import utcnow
from penpal.desks import main_desk
from penpal.models import Article, Chunk, UsageEntry, User

from .conftest import make_app, make_user, post, text, words


# ---------- Cutting ----------

def test_a_heading_starts_a_new_passage_and_lists_keep_their_lines():
    body = ("Intro words here.\n\n## Refund Times\n\n- **GCash**: 1 to 3 days\n- Cards: 5 to 10 days\n\n"
            "Ask us after 10 days.\n\n## Return Shipping\n\nIt costs ₱150. See [this](/help/a/x).")
    pieces = chunking.chunk(body)
    assert [piece.heading for piece in pieces] == ["", "Refund Times", "Return Shipping"]
    assert pieces[1].text == "- GCash: 1 to 3 days\n- Cards: 5 to 10 days\n\nAsk us after 10 days."
    assert pieces[2].text == "It costs ₱150. See this."
    assert [piece.position for piece in pieces] == [1, 2, 3]


def test_a_long_section_is_split_under_the_size():
    body = "## Long\n\n" + "\n\n".join(f"Paragraph {n} says something about baskets and weaving." for n in range(80))
    pieces = chunking.chunk(body, size=100)
    assert len(pieces) > 5 and all(piece.tokens <= 100 for piece in pieces)
    assert all(piece.heading == "Long" for piece in pieces)


def test_sentences_skip_list_marks_and_short_forms():
    assert sentences.split("- GCash: 1 to 3 days\n2. Pack it. Then send it.") == \
        ["GCash: 1 to 3 days", "Pack it.", "Then send it."]
    assert sentences.split("Pay e.g. by GCash. It works.") == ["Pay e.g. by GCash.", "It works."]


def test_every_sample_article_cuts_cleanly():
    for sample in articles.read_samples():
        pieces = chunking.chunk(sample.body)
        assert pieces and all(piece.text.strip() and piece.tokens <= chunking.SIZE + 50 for piece in pieces), sample.slug


# ---------- The maths ----------

def make_data(texts):
    rows = [type("Row", (), {"id": n, "title": "", "heading": "", "text": text, "embed_model": "x",
                             "embedding": None}) for n, text in enumerate(texts)]
    return retrieval.make_index(rows, "x", 4)


def test_bm25_by_hand():
    data = make_data(["refund gcash", "refund card card", "basket care"])
    scores = retrieval.bm25_scores(data, ["gcash"])
    # one passage of 3 holds "gcash": idf = ln(1 + (3 - 1 + .5) / (1 + .5)); it has 2 terms, the average is 7/3
    idf = math.log(1 + 2.5 / 1.5)
    expected = idf * 1 * 2.2 / (1 + 1.2 * (1 - 0.75 + 0.75 * 2 / (7 / 3)))
    assert scores[0] == pytest.approx(expected, rel=1e-5)
    assert scores[1] == 0 and scores[2] == 0


def test_rrf_adds_up_ranks():
    fused = retrieval.rrf([5, 7], [7, 9])
    assert fused[7] == pytest.approx(1 / 62 + 1 / 61)
    assert fused[5] == pytest.approx(1 / 61) and fused[9] == pytest.approx(1 / 62)
    assert max(fused, key=fused.get) == 7  # near the top of both lists wins


def test_practice_vectors_have_length_one_and_like_shared_words():
    embedder = embeddings.PracticeEmbedder()
    vectors = embedder.embed(["refund by GCash", "GCash refunds", "woven basket care"]).vectors
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1)
    assert vectors[0] @ vectors[1] > vectors[0] @ vectors[2]


# ---------- Searching the desk ----------

def shelf(app):
    with app.app_context():
        s = db.session()
        articles.add_samples(s, main_desk(s), None, utcnow())
        indexing.reindex_desk(s, app, main_desk(s), None, utcnow())
        s.commit()


def search(app, query, mode="hybrid", k=5):
    with app.app_context():
        s = db.session()
        result = retrieval.search(s, app, main_desk(s), None, query, mode, k)
        return result, [(hit.article.slug, hit.chunk.heading) for hit in result.hits]


@pytest.mark.parametrize("question, slug", [
    ("How long does a GCash refund take?", "when-will-i-get-my-refund"),
    ("Can I return a basket I bought 3 weeks ago?", "our-return-policy"),
    ("my package says delivered but it isn't here", "late-or-missing-packages"),
    ("how do I wash an inabel blanket", "washing-throws-and-table-linens"),
    ("pwede ba COD?", "payment-methods"),
])
def test_the_right_article_comes_first(app, question, slug):
    shelf(app)
    for mode in ("hybrid", "keyword"):
        _, found = search(app, question, mode)
        assert slug in [found_slug for found_slug, _ in found[:2]], (mode, found)


def test_every_hit_keeps_its_scores_and_its_source_key(app):
    shelf(app)
    result, _ = search(app, "How long does a GCash refund take?")
    hit = result.hits[0]
    assert hit.vector is not None and hit.keyword is not None and hit.fused is not None
    assert hit.chunk.source == f"when-will-i-get-my-refund#p{hit.chunk.position}"
    assert not result.weak and result.searched > 60 and result.waiting == 0


def test_a_question_no_article_answers_is_weak(app):
    shelf(app)
    result, _ = search(app, "What is the capital of Mongolia?")
    assert result.weak


def test_only_this_desks_published_passages_are_searched(app):
    from penpal import desks
    shelf(app)
    with app.app_context():
        s = db.session()
        other = desks.create_desk(s, name="Other")
        article = articles.create(s, other, None, "Secret GCash refunds", "Refunds by GCash take 1 minute.", None,
                                  utcnow())
        articles.publish(s, article, None, utcnow())
        indexing.index_article(s, app, other, article, None, utcnow())
        s.commit()
    _, found = search(app, "GCash refund minute", k=10)
    assert all(slug != "secret-gcash-refunds" for slug, _ in found)


# ---------- Indexing follows publishing ----------

def chunk_count(app, slug=None):
    with app.app_context():
        query = select(func.count(Chunk.id))
        if slug:
            query = query.join(Article).where(Article.slug == slug)
        return db.session().scalar(query)


def test_publish_indexes_and_unpublish_and_delete_remove_the_passages(app, lead):
    client, _ = lead
    post(client, "/articles/new", {"title": "Pet-Safe Dyes", "body": "## Safe\n\nAll our dyes are plant based.",
                                   "publish": "0"})
    assert chunk_count(app, "pet-safe-dyes") == 0  # a draft isn't searched
    with app.app_context():
        article_id = db.session().scalar(select(Article.id).where(Article.slug == "pet-safe-dyes"))
    post(client, f"/articles/{article_id}/publish")
    assert chunk_count(app, "pet-safe-dyes") == 1
    _, found = search(app, "are the dyes plant based")
    assert found[0][0] == "pet-safe-dyes"
    post(client, f"/articles/{article_id}/edit", {"title": "Pet-Safe Dyes", "body": "Changed, not published.",
                                                  "publish": "0"})
    with app.app_context():
        assert "plant based" in db.session().scalar(select(Chunk.text))  # still the published text
    post(client, f"/articles/{article_id}/unpublish")
    assert chunk_count(app) == 0
    post(client, f"/articles/{article_id}/publish")
    assert chunk_count(app) == 1
    post(client, f"/articles/{article_id}/delete")
    assert chunk_count(app) == 0


def test_the_demo_comes_indexed(app, demo):
    client, _ = demo
    page = words(client.get("/lab/passages"))
    assert "An example search" in page and "When Will I Get My Refund?" in page
    assert "Practice embedder" in page


# ---------- Voyage, faked ----------

class FakeVoyage(embeddings.PracticeEmbedder):
    """Stands in for Voyage: real-looking 1024-number vectors, a token count, a price."""
    model, dims, practice = "voyage-4", 1024, False

    def __init__(self, fail=False):
        self.fail, self.calls = fail, 0

    def embed(self, texts, input_type="document"):
        self.calls += 1
        if self.fail:
            raise embeddings.EmbedError("Voyage is busy right now.", retry=True)
        return super().embed(texts, input_type)


@pytest.fixture
def voyage_app(tmp_path):
    app = make_app(tmp_path, VOYAGE_API_KEY="test-key")
    app.extensions["embedders"] = {"voyage-4": FakeVoyage()}
    return app


def test_the_real_desk_uses_voyage_when_there_is_a_key_and_pays_for_it(voyage_app):
    shelf(voyage_app)
    result, found = search(voyage_app, "How long does a GCash refund take?")
    assert result.embed_model == "voyage-4" and found[0][0] == "when-will-i-get-my-refund"
    with voyage_app.app_context():
        s = db.session()
        services = set(s.scalars(select(UsageEntry.what).where(UsageEntry.service == "voyage")))
    assert "index" in services


def test_when_voyage_fails_the_passages_wait_and_words_still_find_them(voyage_app):
    voyage_app.extensions["embedders"]["voyage-4"] = FakeVoyage(fail=True)
    shelf(voyage_app)
    with voyage_app.app_context():
        s = db.session()
        assert indexing.status(s, voyage_app, main_desk(s))["waiting"] > 60
    _, found = search(voyage_app, "GCash refund", "keyword")
    assert found[0][0] == "when-will-i-get-my-refund"
    with pytest.raises(retrieval.SearchProblem):
        search(voyage_app, "GCash refund", "hybrid")
    voyage_app.extensions["embedders"]["voyage-4"] = FakeVoyage()
    with voyage_app.app_context():
        s = db.session()
        assert indexing.embed_waiting(s, voyage_app, main_desk(s), None, utcnow()) is None
        s.commit()
        assert indexing.status(s, voyage_app, main_desk(s))["waiting"] == 0


def test_an_admin_switches_the_embedder_and_everything_is_indexed_again(voyage_app):
    from .conftest import browser
    shelf(voyage_app)
    admin_id = make_user(voyage_app, "Sam Rivera", role="admin")
    client = browser(voyage_app, admin_id)
    response = post(client, "/settings/desk", {"action": "search", "embed_model": embeddings.PRACTICE_MODEL})
    assert response.status_code == 302
    with voyage_app.app_context():
        s = db.session()
        assert set(s.scalars(select(Chunk.embed_model).distinct())) == {embeddings.PRACTICE_MODEL}
    assert "Search embedder" in words(client.get("/settings/history"))
    assert post(client, "/settings/desk", {"action": "search", "embed_model": "nope"}).status_code == 400


def test_the_demo_never_uses_voyage(voyage_app):
    from .conftest import browser
    client = browser(voyage_app)
    post(client, "/demo")
    with voyage_app.app_context():
        assert set(db.session().scalars(select(Chunk.embed_model).distinct())) == {embeddings.PRACTICE_MODEL}
    assert voyage_app.extensions["embedders"]["voyage-4"].calls == 0


def test_try_voyage_says_when_there_is_no_key(app):
    result = app.test_cli_runner().invoke(args=["try-voyage"])
    assert result.exit_code != 0 and "VOYAGE_API_KEY" in result.output


def test_try_voyage_with_the_fake(voyage_app):
    result = voyage_app.test_cli_runner().invoke(args=["try-voyage"])
    assert result.exit_code == 0 and "Voyage works" in result.output


# ---------- Find Passages ----------

def test_find_passages_shows_scores_and_marks_the_words(app, agent):
    shelf(app)
    client, _ = agent
    page = text(client.get("/lab/passages?q=GCash+refund&mode=hybrid&k=3"))
    assert "Fused (RRF)" in page and "when-will-i-get-my-refund#p" in page and "<mark>GCash</mark>" in page
    assert "An example search" not in page


def test_find_passages_says_when_a_match_is_weak(app, agent):
    shelf(app)
    client, _ = agent
    assert "A weak match." in words(client.get("/lab/passages?q=capital+of+Mongolia&mode=vector"))


def test_agents_cant_start_embedding(app, agent):
    client, _ = agent
    assert post(client, "/lab/passages/embed").status_code == 403
