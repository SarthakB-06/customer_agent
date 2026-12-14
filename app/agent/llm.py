from langchain_core.language_models.chat_models import BaseChatModel

from app.config import get_settings


def get_llm() -> BaseChatModel:
    """Build the chat model for the configured provider. Imports are lazy so you only
    need the package for the provider you actually use."""
    s = get_settings()
    provider = s.llm_provider.lower()

    limiter = None
    if s.llm_requests_per_minute > 0:
        from langchain_core.rate_limiters import InMemoryRateLimiter
        # max_bucket_size=1: no bursts, calls are evenly spaced.
        limiter = InMemoryRateLimiter(requests_per_second=s.llm_requests_per_minute / 60,
                                      max_bucket_size=1)

    # temperature=0: support answers should be as repeatable as possible, which also
    # makes eval runs less noisy.
    if provider == "gemini":
        if not s.google_api_key:
            raise RuntimeError("GOOGLE_API_KEY is not set.")
        from langchain_google_genai import ChatGoogleGenerativeAI
        return ChatGoogleGenerativeAI(model=s.llm_model, google_api_key=s.google_api_key, temperature=0,
                                      max_retries=s.llm_max_retries, rate_limiter=limiter)

    if provider == "groq":
        if not s.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is not set.")
        from langchain_groq import ChatGroq
        return ChatGroq(model=s.llm_model, api_key=s.groq_api_key, temperature=0,
                        max_retries=s.llm_max_retries, rate_limiter=limiter)

    # if provider == "ollama":
    #     from langchain_ollama import ChatOllama
    #     return ChatOllama(model=s.llm_model, base_url=s.ollama_base_url, temperature=0,
    #                       rate_limiter=limiter)

    raise ValueError(f"Unknown LLM_PROVIDER '{s.llm_provider}'. Use gemini, groq, or ollama.")