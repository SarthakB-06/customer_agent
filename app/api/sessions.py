"""In-memory session store for the demo API.

Design notes (read these before wiring this into anything that matters):

- A session is created by POST /login and identified by an opaque token the client
  sends back as a Bearer header. The customer's email lives only on the server-side
  Session object — /chat never takes an email from the client, so there is no way
  to impersonate another customer by editing the request body.
- History is condensed to plain Human/AI text turns (no tool payloads, no raw LLM
  messages) and trimmed to the last `max_history_turns` turns. This keeps the
  session small and makes sure nothing sensitive that passed through a tool call
  lingers in memory longer than the conversation itself.
- `allow()` is a sliding-window rate limiter per session (not global), so one noisy
  customer can't starve others.
- This is a single-process, in-memory store. It does not survive a restart and
  does not work across multiple worker processes — fine for a demo, not fine for
  production. Run uvicorn with a single worker, or swap this for Redis later.
"""
from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from app.guardrails.pii import redact_for_logs


@dataclass
class Turn:
    role: str  # "human" | "ai"
    text: str


@dataclass
class Session:
    token: str
    email: str
    name: str
    created_at: float
    last_seen: float
    max_history_turns: int = 10
    rate_limit_per_minute: int = 10
    history: list[Turn] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _request_times: list[float] = field(default_factory=list, repr=False)
    _busy: bool = field(default=False, repr=False)

    def touch(self, now: float) -> None:
        self.last_seen = now

    def add_turn(self, role: str, text: str) -> None:
        # Redact before it ever sits in memory, not just before logging.
        self.history.append(Turn(role=role, text=redact_for_logs(text)))
        max_entries = self.max_history_turns * 2  # human + ai per turn
        if len(self.history) > max_entries:
            self.history = self.history[-max_entries:]

    def history_as_pairs(self) -> list[tuple[str, str]]:
        return [(t.role, t.text) for t in self.history]

    def allow(self, now: float) -> bool:
        """Sliding 60s window rate limit. Returns False if the session is over budget."""
        window_start = now - 60
        self._request_times = [t for t in self._request_times if t > window_start]
        if len(self._request_times) >= self.rate_limit_per_minute:
            return False
        self._request_times.append(now)
        return True

    def try_acquire(self) -> bool:
        """Prevents two concurrent /chat calls on the same session from both
        driving the agent at once (the agent loop and the DB locking inside it
        are not designed for concurrent callers on one session)."""
        with self._lock:
            if self._busy:
                return False
            self._busy = True
            return True

    def release(self) -> None:
        with self._lock:
            self._busy = False


class SessionStore:
    """TTL + LRU-capped store. `clock` is injectable so tests can control time
    without sleeping."""

    def __init__(
        self,
        ttl_minutes: int = 30,
        max_sessions: int = 1000,
        max_history_turns: int = 10,
        rate_limit_per_minute: int = 10,
        clock=time.time,
    ) -> None:
        self.ttl_seconds = ttl_minutes * 60
        self.max_sessions = max_sessions
        self.max_history_turns = max_history_turns
        self.rate_limit_per_minute = rate_limit_per_minute
        self.clock = clock
        self._sessions: "OrderedDict[str, Session]" = OrderedDict()
        self._lock = threading.Lock()

    def create(self, email: str, name: str) -> Session:
        now = self.clock()
        token = secrets.token_urlsafe(32)
        session = Session(
            token=token,
            email=email,
            name=name,
            created_at=now,
            last_seen=now,
            max_history_turns=self.max_history_turns,
            rate_limit_per_minute=self.rate_limit_per_minute,
        )
        with self._lock:
            self._evict_expired(now)
            if len(self._sessions) >= self.max_sessions:
                self._sessions.popitem(last=False)  # LRU: drop the oldest
            self._sessions[token] = session
        return session

    def get(self, token: str) -> Session | None:
        now = self.clock()
        with self._lock:
            session = self._sessions.get(token)
            if session is None:
                return None
            if now - session.last_seen > self.ttl_seconds:
                del self._sessions[token]
                return None
            session.touch(now)
            self._sessions.move_to_end(token)
            return session

    def delete(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)

    def _evict_expired(self, now: float) -> None:
        expired = [tok for tok, s in self._sessions.items() if now - s.last_seen > self.ttl_seconds]
        for tok in expired:
            del self._sessions[tok]

    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)