"""Retrievers for the help-center knowledge base, from simple to sophisticated:

  keyword  word-overlap scoring (the Step 4 baseline)
  bm25     BM25 ranking: rare words count more, repeats saturate
  hybrid   BM25 + dense embeddings fused with Reciprocal Rank Fusion (RRF)
  (+ optional cross-encoder reranker on top of any of them)

Each article is one chunk, so there is no chunking step yet.
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import numpy as np
from rank_bm25 import BM25Okapi

from app.config import get_settings
from app.retrieval.text import tokens


@dataclass(frozen=True)
class Article:
    slug: str
    title: str
    text: str

    @property
    def full_text(self) -> str:
        return f"{self.title}. {self.text}"


def load_articles(kb_dir: Path) -> list[Article]:
    out = []
    for path in sorted(kb_dir.glob("*.md")):
        title, _, body = path.read_text(encoding="utf-8").partition("\n\n")
        out.append(Article(path.stem, title.lstrip("# ").strip(), body.strip()))
    return out


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> np.ndarray: ...  # (n, d), rows L2-normalized


class Reranker(Protocol):
    def score(self, query: str, docs: list[str]) -> list[float]: ...


def rrf(rankings: list[list[int]], k: int = 60) -> dict[int, float]:
    """Reciprocal Rank Fusion: each ranker votes 1/(k+rank) for every doc it returns.
    Only ranks matter, so BM25 scores and cosine similarities (different scales) can be mixed."""
    fused: dict[int, float] = {}
    for ranking in rankings:
        for pos, doc in enumerate(ranking, start=1):
            fused[doc] = fused.get(doc, 0.0) + 1.0 / (k + pos)
    return fused


class KeywordRetriever:
    def __init__(self, articles: list[Article]):
        self.articles = articles
        self._title = [set(tokens(a.title)) for a in articles]
        self._body = [set(tokens(a.text)) for a in articles]

    def search(self, query: str, k: int = 3) -> list[tuple[Article, float]]:
        q = set(tokens(query))
        scored = [(2 * len(q & t) + len(q & b), a)
                  for a, t, b in zip(self.articles, self._title, self._body)]
        scored = sorted((s for s in scored if s[0] > 0), key=lambda s: -s[0])
        return [(a, float(s)) for s, a in scored[:k]]


class BM25Retriever:
    TITLE_WEIGHT = 2  # the title is the densest summary of an article, so repeat it

    def __init__(self, articles: list[Article]):
        self.articles = articles
        corpus = [tokens(a.title) * self.TITLE_WEIGHT + tokens(a.text) for a in articles]
        self.bm25 = BM25Okapi(corpus)

    def scores(self, query: str) -> np.ndarray:
        return np.asarray(self.bm25.get_scores(tokens(query)), dtype=float)

    def search(self, query: str, k: int = 3) -> list[tuple[Article, float]]:
        s = self.scores(query)
        order = [i for i in np.argsort(-s) if s[i] > 0]
        return [(self.articles[i], float(s[i])) for i in order[:k]]


class HybridRetriever:
    def __init__(self, articles: list[Article], embedder: Embedder, reranker: Reranker | None = None,
                 pool: int = 10, rerank_candidates: int = 6, dense_min_score: float = 0.0):
        self.articles = articles
        self.bm25 = BM25Retriever(articles)
        self.embedder, self.reranker = embedder, reranker
        self.pool, self.rerank_candidates, self.dense_min = pool, rerank_candidates, dense_min_score
        self.doc_vecs = embedder.embed([a.full_text for a in articles])

    def explain(self, query: str) -> dict:
        """Per-ranker scores, for debugging and for calibrating dense_min_score."""
        return {"bm25": self.bm25.scores(query), "dense": self.doc_vecs @ self.embedder.embed([query])[0]}

    def search(self, query: str, k: int = 3) -> list[tuple[Article, float]]:
        ex = self.explain(query)
        bm, dn = ex["bm25"], ex["dense"]
        bm_rank = [i for i in np.argsort(-bm) if bm[i] > 0][: self.pool]
        dn_rank = [i for i in np.argsort(-dn) if dn[i] >= self.dense_min][: self.pool]
        fused = rrf([bm_rank, dn_rank])
        top = sorted(fused, key=fused.get, reverse=True)

        if self.reranker and top:
            cand = top[: self.rerank_candidates]
            rs = self.reranker.score(query, [self.articles[i].full_text for i in cand])
            ranked = sorted(zip(cand, rs), key=lambda x: -x[1])
            return [(self.articles[i], float(s)) for i, s in ranked[:k]]
        return [(self.articles[i], fused[i]) for i in top[:k]]


class RerankedRetriever:
    """Adds a cross-encoder rerank on top of a retriever that has no reranker built in."""

    def __init__(self, base, reranker: Reranker, candidates: int = 6):
        self.base, self.reranker, self.candidates = base, reranker, candidates

    def search(self, query: str, k: int = 3) -> list[tuple[Article, float]]:
        cand = [a for a, _ in self.base.search(query, k=self.candidates)]
        if not cand:
            return []
        rs = self.reranker.score(query, [a.full_text for a in cand])
        return [(a, float(s)) for a, s in sorted(zip(cand, rs), key=lambda x: -x[1])[:k]]


class FastEmbedder:
    """Dense embeddings via fastembed (ONNX, no PyTorch needed). Downloads the model once."""

    def __init__(self, model_name: str):
        try:
            from fastembed import TextEmbedding
        except ImportError as e:
            raise RuntimeError("Dense retrieval needs fastembed: pip install fastembed") from e
        try:
            self.model = TextEmbedding(model_name=model_name)
        except Exception as e:  # download blocked, offline, unknown model name...
            raise RuntimeError(f"Could not load embedding model '{model_name}': {e}") from e

    def embed(self, texts: list[str]) -> np.ndarray:
        vecs = np.array(list(self.model.embed(texts)), dtype=np.float32)
        return vecs / np.linalg.norm(vecs, axis=1, keepdims=True)


class FastReranker:
    """Cross-encoder reranker: reads the query and an article TOGETHER, so it is more
    accurate than comparing two separate embeddings, but slower (fine for a handful of docs)."""

    def __init__(self, model_name: str):
        try:
            from fastembed.rerank.cross_encoder import TextCrossEncoder
        except ImportError as e:
            raise RuntimeError("Reranking needs a recent fastembed: pip install -U fastembed") from e
        try:
            self.model = TextCrossEncoder(model_name=model_name)
        except Exception as e:
            raise RuntimeError(f"Could not load reranker model '{model_name}': {e}") from e

    def score(self, query: str, docs: list[str]) -> list[float]:
        return [float(s) for s in self.model.rerank(query, docs)]


@lru_cache
def get_retriever():
    """Build the retriever chosen in settings. Cached; call get_retriever.cache_clear() after
    changing settings or the knowledge base."""
    s = get_settings()
    articles = load_articles(s.kb_dir)
    if s.retriever == "keyword":
        base = KeywordRetriever(articles)
    elif s.retriever == "bm25":
        base = BM25Retriever(articles)
    elif s.retriever == "hybrid":
        return HybridRetriever(
            articles, FastEmbedder(s.embed_model),
            FastReranker(s.rerank_model) if s.use_reranker else None,
            pool=s.rrf_pool, rerank_candidates=s.rerank_candidates, dense_min_score=s.dense_min_score)
    else:
        raise ValueError(f"Unknown RETRIEVER '{s.retriever}'. Use keyword, bm25, or hybrid.")
    return RerankedRetriever(base, FastReranker(s.rerank_model), s.rerank_candidates) if s.use_reranker else base