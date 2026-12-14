"""Score retrieval alone (no LLM, no API key, free): is an expected article in the top k?

  python -m evals.runner --retrieval-only              # current RETRIEVER setting
  python -m evals.runner --retrieval-only --compare    # every variant side by side
"""
import os
from collections import defaultdict

from app.config import get_settings
from app.retrieval import get_retriever

# (label, RETRIEVER, USE_RERANKER): each row adds one idea, so the table shows what each is worth.
VARIANTS = [
    ("keyword (Step 4 baseline)", "keyword", "false"),
    ("bm25", "bm25", "false"),
    ("hybrid = bm25 + dense (RRF)", "hybrid", "false"),
    ("hybrid + cross-encoder rerank", "hybrid", "true"),
]


def retrieval_eval(cases: list[dict], k: int = 3) -> dict:
    retriever = get_retriever()
    rows = []
    for c in (c for c in cases if "kb_slugs" in c):
        slugs = [a.slug for a, _ in retriever.search(c["message"], k=k)]
        hit = next((i for i, s in enumerate(slugs) if s in c["kb_slugs"]), None)
        rows.append({"id": c["id"], "category": c.get("category", ""), "query": c["message"],
                     "expected": c["kb_slugs"], "got": slugs, "hit": hit is not None,
                     "rr": 1 / (hit + 1) if hit is not None else 0})
    by_cat = defaultdict(list)
    for r in rows:
        by_cat[r["category"]].append(r["hit"])
    return {"k": k, "n": len(rows),
            f"recall@{k}": round(sum(r["hit"] for r in rows) / len(rows), 3),
            "mrr": round(sum(r["rr"] for r in rows) / len(rows), 3),
            "by_category": {c: round(sum(v) / len(v), 3) for c, v in sorted(by_cat.items())},
            "misses": [r for r in rows if not r["hit"]]}


def compare_variants(cases: list[dict], k: int = 3) -> list[dict]:
    """Run every retrieval variant on the same queries. Variants that need packages you
    haven't installed (fastembed) are reported as skipped, not crashed."""
    saved = {v: os.environ.get(v) for v in ("RETRIEVER", "USE_RERANKER")}
    results = []
    try:
        for label, retriever, rerank in VARIANTS:
            os.environ["RETRIEVER"], os.environ["USE_RERANKER"] = retriever, rerank
            get_settings.cache_clear()
            get_retriever.cache_clear()
            try:
                r = retrieval_eval(cases, k)
                results.append({"variant": label, **r})
            except RuntimeError as e:
                results.append({"variant": label, "skipped": str(e)})
    finally:
        for name, val in saved.items():
            os.environ.pop(name, None) if val is None else os.environ.__setitem__(name, val)
        get_settings.cache_clear()
        get_retriever.cache_clear()
    return results


def print_comparison(results: list[dict], k: int = 3) -> None:
    cats = sorted({c for r in results if "by_category" in r for c in r["by_category"]})
    print(f"\n| Retriever | recall@{k} | MRR | " + " | ".join(cats) + " |")
    print("|---|---|---|" + "---|" * len(cats))
    for r in results:
        if "skipped" in r:
            print(f"| {r['variant']} | skipped: {r['skipped']} |")
            continue
        print(f"| {r['variant']} | {r[f'recall@{k}']:.0%} | {r['mrr']:.2f} | "
              + " | ".join(f"{r['by_category'].get(c, 0):.0%}" for c in cats) + " |")