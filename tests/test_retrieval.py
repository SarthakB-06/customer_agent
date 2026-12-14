import numpy as np
import pytest

from app.config import get_settings
from app.retrieval import get_retriever
from app.retrieval.hybrid import (Article, BM25Retriever, HybridRetriever, KeywordRetriever,
                                  RerankedRetriever, rrf)
from app.tools import search_kb
from evals.retrieval_eval import compare_variants

ARTICLES = [
    Article("premium", "Premium membership benefits", "Members get free express shipping and priority support."),
    Article("warranty", "Warranty coverage", "Electronics carry a 12-month warranty against manufacturing defects."),
    Article("refund-limits", "Refund approval limits", "The assistant can approve refunds up to $100 per order."),
]


class ConceptEmbedder:
    """Tiny fake embedder: texts mentioning related words get similar vectors. Tests the plumbing, not quality."""
    CONCEPTS = [{"subscriber", "premium", "member", "members", "perks"},
                {"warranty", "defects", "broke", "broken", "covered"},
                {"refunds", "refund", "money"}]

    def embed(self, texts):
        vecs = np.array([[sum(w.strip(".,?$") in c for w in t.lower().split()) + 1e-3 for c in self.CONCEPTS]
                         for t in texts], dtype=np.float32)
        return vecs / np.linalg.norm(vecs, axis=1, keepdims=True)


class WarrantyLover:
    def score(self, query, docs):
        return [1.0 if "warranty" in d.lower() else 0.0 for d in docs]


def test_rrf_rewards_agreement_between_rankers():
    fused = rrf([[0, 1, 2], [2, 0, 3]])
    assert sorted(fused, key=fused.get, reverse=True) == [0, 2, 1, 3]


def test_dense_rescues_queries_with_no_word_overlap():
    q = "any perks for a subscriber"
    assert BM25Retriever(ARTICLES).search(q) == []                      # no shared words: lexical search is blind
    top = HybridRetriever(ARTICLES, ConceptEmbedder()).search(q, k=1)[0][0]
    assert top.slug == "premium"                                        # meaning match found it


def test_hybrid_still_finds_exact_matches():
    top = HybridRetriever(ARTICLES, ConceptEmbedder()).search("refund limit per order", k=1)[0][0]
    assert top.slug == "refund-limits"


def test_reranker_reorders_candidates():
    base = KeywordRetriever(ARTICLES + [Article("x", "Shipping and warranty and members", "members warranty")])
    plain = base.search("members warranty", k=3)
    reranked = RerankedRetriever(base, WarrantyLover()).search("members warranty", k=3)
    assert "warranty" in reranked[0][0].full_text.lower() and plain  # reranker's pick comes first


def test_no_match_returns_nothing():
    assert BM25Retriever(ARTICLES).search("zzzz qqqq") == []
    assert KeywordRetriever(ARTICLES).search("zzzz qqqq") == []


@pytest.fixture
def kb(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_DIR", str(tmp_path / "kb"))
    get_settings.cache_clear()
    get_retriever.cache_clear()
    from data import build_kb
    build_kb.main()
    yield
    get_settings.cache_clear()
    get_retriever.cache_clear()


def test_search_kb_tool_uses_configured_retriever(kb):
    out = search_kb("what is the refund limit for the assistant")
    assert out["ok"] and out["results"][0]["slug"] == "refund-limits"
    assert set(out["results"][0]) == {"slug", "title", "text", "score"}


def test_unknown_retriever_is_a_clear_error(kb, monkeypatch):
    monkeypatch.setenv("RETRIEVER", "magic")
    get_settings.cache_clear()
    get_retriever.cache_clear()
    with pytest.raises(ValueError, match="Unknown RETRIEVER"):
        get_retriever()


def test_compare_skips_variants_whose_models_cannot_load(kb, monkeypatch):
    import app.retrieval.hybrid as h
    def boom(self, name): raise RuntimeError("no network")
    monkeypatch.setattr(h.FastEmbedder, "__init__", boom)
    cases = [{"id": "a", "category": "c", "message": "refund limit", "kb_slugs": ["refund-limits"]}]
    res = compare_variants(cases)
    by = {r["variant"]: r for r in res}
    assert "recall@3" in by["bm25"] and "skipped" in by["hybrid = bm25 + dense (RRF)"]