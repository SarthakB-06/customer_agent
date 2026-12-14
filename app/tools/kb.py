from app.retrieval import get_retriever

# Older tests call `_load_kb.cache_clear()`; it now clears the cached retriever.
_load_kb = get_retriever


def search_kb(query: str, k: int = 3) -> dict:
    """Search help-center articles with the retriever chosen by the RETRIEVER setting."""
    hits = get_retriever().search(query, k=k)
    return {"ok": True, "results": [
        {"slug": a.slug, "title": a.title, "text": a.text, "score": round(score, 4)}
        for a, score in hits
    ]}