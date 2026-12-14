import os

# Pin every setting the tests depend on, so they pass no matter what is in your .env
# (environment variables take priority over .env). Individual tests override these
# with monkeypatch when they need something different.
os.environ.update({
    "RETRIEVER": "bm25",              # hybrid downloads a model; keep tests offline and fast
    "USE_RERANKER": "false",
    "PRICE_IN_PER_MTOK": "0.30",
    "PRICE_OUT_PER_MTOK": "2.50",
    "MAX_AGENT_STEPS": "8",
    "MAX_COST_PER_RUN_USD": "0.05",
    "REFUND_LIMIT_USD": "100",
    "RETURN_WINDOW_DAYS": "30",
    "LLM_REQUESTS_PER_MINUTE": "0",   # never slow the tests with the rate limiter
})