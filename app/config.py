from functools import lru_cache
from pathlib import Path
from datetime import date
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM
    google_api_key: str = ""
    llm_model: str = "gemini-2.5-flash"
    llm_provider: str = "groq"          # gemini | groq | ollama
    llm_max_retries: int = 0   
    llm_requests_per_minute: int = 9      # 0 = unlimited; set below your provider's limit
    groq_api_key: str = ""
    ollama_base_url: str = "http://localhost:11434"

    price_in_per_mtok: float = 0.30
    price_out_per_mtok: float = 2.50

    # Safety limits: enforced in code, so a jailbroken prompt can't raise them
    max_agent_steps: int = 8
    max_cost_per_run_usd: float = 0.05
    refund_limit_usd: float = 100.0

    return_window_days: int = 30

    # Fixed "today" so day-based rules are reproducible in evals. Change for production.
    reference_date: date = date(2026, 11, 1)

    # Paths
    db_path: Path = ROOT_DIR / "data" / "orders.db"
    kb_dir: Path = ROOT_DIR / "data" / "kb"


    # Retrieval
    retriever: str = "hybrid"            # keyword | bm25 | hybrid
    use_reranker: bool = False           # cross-encoder rerank on top of the chosen retriever
    embed_model: str = "BAAI/bge-small-en-v1.5"
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    dense_min_score: float = 0.0         # drop dense hits below this cosine (0 = keep all)
    rrf_pool: int = 10                   # how many hits each ranker contributes to fusion
    rerank_candidates: int = 6    
    
    
    # API / web UI
    demo_mode: bool = True               # exposes GET /demo/customers for the UI's login dropdown
    session_ttl_minutes: int = 30
    max_sessions: int = 1000
    max_history_turns: int = 10          # conversation turns kept per session (human+ai pairs)
    rate_limit_per_minute: int = 10      # per-session chat requests
    log_messages: bool = False           # if True, logs redacted message text; if False, logs metadata only       # how many fused hits the reranker re-scores


@lru_cache
def get_settings() -> Settings:
    return Settings()