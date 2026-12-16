"""FastAPI backend for the support agent demo.

Key design decisions:

- `create_app(agent=None)` takes the agent function as a dependency instead of
  importing `run_agent` at module load time. Tests pass in a fake agent (no LLM,
  no network, deterministic) and get a fully wired app without needing API keys.
  The real server (`uvicorn app.api.main:app`) uses the module-level `app`
  object below, which lazily imports and wires the real `run_agent`.
- The customer's email is only ever read from the session, which was created by
  `/login` after checking the customers table. `/chat` takes no email field at
  all, so there's no request parameter that could be edited to impersonate
  another customer.
- `/chat` is `def`, not `async def`. The agent call is blocking (sync LLM calls,
  sync sqlite), and FastAPI runs blocking `def` routes in a thread pool, so one
  slow agent turn doesn't block the event loop for other customers.
- Errors from the agent are caught and turned into a generic 503. The real
  exception is logged server-side only — a stray exception message can contain
  SQL fragments, file paths, or provider error bodies, none of which should go
  to the client.
"""
from __future__ import annotations

import time
from unittest import result
import uuid
from pathlib import Path
from typing import Callable

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.request_log import log_event, setup_logging
from app.api.schemas import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    LoginRequest,
    LoginResponse,
)
from app.api.sessions import Session, SessionStore
from app.config import get_settings
from app.db import connect

from langchain_core.messages import AIMessage, HumanMessage
from app.guardrails.pii import redact_for_logs

import threading
from collections import deque


STATIC_DIR = Path(__file__).resolve().parent / "static"

AgentFn = Callable[[str, list[tuple[str, str]], str], object]
# (customer_email, history_pairs, message) -> result with .reply/.escalated/.tool_calls/.guardrails/.ticket_id attrs or dict keys


def _default_agent() -> AgentFn:
    """Imported lazily so the module can be imported (and tested) without the
    real agent's dependencies (an LLM provider key, langgraph, etc.) present."""
    from app.agent.graph import run_agent

    def run(customer_email: str, history: list[tuple[str, str]], message: str):
        messages = [
            HumanMessage(content=text) if role == "human"
            else AIMessage(content=text)
            for role, text in history
        ]
        return run_agent(
            message=message,
            customer_email=customer_email,
            history=messages,
        )

    return run


def _field(result, name: str, default):
    """`run_agent` results have been a dataclass-ish object in this codebase; tests
    may use a plain dict. Accept either."""
    if isinstance(result, dict):
        return result.get(name, default)
    return getattr(result, name, default)


def create_app(agent: AgentFn | None = None) -> FastAPI:
    settings = get_settings()
    logger = setup_logging()
    agent_fn = agent or _default_agent()

    store = SessionStore(
        ttl_minutes=settings.session_ttl_minutes,
        max_sessions=settings.max_sessions,
        max_history_turns=settings.max_history_turns,
        rate_limit_per_minute=settings.rate_limit_per_minute,
    )

    app = FastAPI(title="Support Agent Demo")
    trace_lock = threading.Lock()
    recent_traces = deque(maxlen=200)

    @app.get("/api/traces")
    def get_traces():
        with trace_lock:
            return {"results": list(recent_traces)}

    @app.get("/traces")
    def traces_page():
        return FileResponse(STATIC_DIR / "traces.html")

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # ---- middleware: request id + security headers -------------------------------

    @app.middleware("http")
    async def add_headers(request: Request, call_next):
        request_id = str(uuid.uuid4())
        start = time.time()
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        # Only the UI needs a CSP; a permissive one on the JSON API would do nothing
        # useful and could break API clients that don't expect the header.
        if request.url.path == "/" or request.url.path.startswith("/static"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self'; script-src 'self'"
            )
        log_event(
            logger,
            "request",
            path=request.url.path,
            method=request.method,
            status=response.status_code,
            request_id=request_id,
            latency_ms=round((time.time() - start) * 1000, 1),
        )
        return response

    # ---- auth dependency -----------------------------------------------------------

    def get_session(authorization: str | None = Header(default=None)) -> Session:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="missing bearer token")
        token = authorization.removeprefix("Bearer ").strip()
        session = store.get(token)
        if session is None:
            raise HTTPException(status_code=401, detail="session expired or invalid")
        return session

    # ---- routes ----------------------------------------------------------------

    @app.post("/login", response_model=LoginResponse)
    def login(body: LoginRequest):
        email = body.email.strip().lower()
        try:
            with connect() as conn:
                row = conn.execute(
                    "SELECT email, name FROM customers WHERE lower(email) = ?", (email,)
                ).fetchone()
        except Exception:
            log_event(logger, "login_error", email=email)
            raise HTTPException(status_code=503, detail="could not reach customer records")
        if row is None:
            raise HTTPException(status_code=401, detail="no account with that email")
        session = store.create(email=row["email"], name=row["name"])
        log_event(logger, "login", email=row["email"], session_token=session.token)
        return LoginResponse(token=session.token, name=row["name"], email=row["email"])

    @app.post("/logout")
    def logout(session: Session = Depends(get_session)):
        store.delete(session.token)
        log_event(logger, "logout", session_token=session.token)
        return {"ok": True}

    @app.post("/chat", response_model=ChatResponse)
    def chat(body: ChatRequest, session: Session = Depends(get_session)):
        now = time.time()
        if not session.allow(now):
            raise HTTPException(status_code=429, detail="too many messages — please slow down")
        if not session.try_acquire():
            raise HTTPException(status_code=409, detail="a previous message is still being handled")

        try:
            history = session.history_as_pairs()
            agent_started = time.perf_counter()
            result = agent_fn(session.email, history, body.message)
            duration_ms = round((time.perf_counter() - agent_started) * 1000, 1)
            # result = agent_fn(session.email, history, body.message)

            reply = _field(result, "reply", "")
            escalated = bool(_field(result, "escalated", False))
            # tool_calls = _field(result, "tool_calls", []) or []
            tool_calls = _field(result, "tool_calls", []) or []
            tool_names = [
                call["name"] if isinstance(call, dict) else str(call)
                for call in tool_calls
            ]
            guardrails = _field(result, "guardrails", []) or []


            with trace_lock:
                recent_traces.appendleft({
                    "time": time.time(),
                    "duration_ms": duration_ms,
                    "steps": _field(result, "steps", 0),
                    "tools": tool_names,
                    "guardrails": list(guardrails),
                    "escalated": escalated,
                })



            tickets = []

            # Preserve compatibility with your fake-agent tests.
            ticket_id = _field(result, "ticket_id", None)
            if ticket_id:
                tickets.append(ticket_id)

            # The real run_agent() puts ticket IDs in tool results.
            for call in tool_calls:
                if not isinstance(call, dict):
                    continue
                tool_result = call.get("result")
                if isinstance(tool_result, dict) and tool_result.get("ticket_id"):
                    tickets.append(tool_result["ticket_id"])

            tickets = list(dict.fromkeys(tickets))

            session.add_turn("human", body.message)
            session.add_turn("ai", reply)

            log_event(
                logger,
                "chat",
                session_token=session.token,
                email=session.email,
                escalated=escalated,
                tools=tool_names,
                guardrails=guardrails,
                message=redact_for_logs(body.message) if settings.log_messages else None,
                reply=redact_for_logs(reply) if settings.log_messages else None,
            )

            return ChatResponse(
                reply=reply,
                escalated=escalated,
                tickets=tickets,
                tools=tool_names,
                guardrails=list(guardrails),
            )
        except HTTPException:
            raise
        except Exception:
            log_event(logger, "chat_error", session_token=session.token, email=session.email)
            raise HTTPException(status_code=503, detail="the assistant is temporarily unavailable, please try again")
        finally:
            session.release()

    @app.get("/health", response_model=HealthResponse)
    def health():
        db_ok = settings.db_path.exists()
        kb_ok = settings.kb_dir.exists() and any(settings.kb_dir.iterdir()) if settings.kb_dir.exists() else False
        status = "ok" if db_ok and kb_ok else "degraded"
        payload = HealthResponse(status=status, db=db_ok, kb=kb_ok)
        if status != "ok":
            return JSONResponse(status_code=503, content=payload.model_dump())
        return payload

    if settings.demo_mode:

        @app.get("/demo/customers")
        def demo_customers():
            with connect() as conn:
                rows = conn.execute(
                    "SELECT email, name FROM customers ORDER BY name LIMIT 20"
                ).fetchall()
            return [{"email": r["email"], "name": r["name"]} for r in rows]

    @app.get("/")
    def index():
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="UI not built")
        return FileResponse(index_path)

    return app


app = create_app()