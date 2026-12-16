"""Structured JSON request logging.

Named `request_log` instead of `logging` so it doesn't shadow the stdlib module
when something in this package does `import logging`.

What gets logged is deliberately conservative: a hashed session id (never the raw
token, which is also the bearer credential), a hashed email (never the plaintext
address), status code, latency, and — only if `log_messages` is on — the message
text, and even then only after guardrail redaction. This means a log leak can't
hand someone a live session token or a customer's email address.
"""
from __future__ import annotations

import hashlib
import json
import logging as _stdlib_logging
import sys
import time
from typing import Any


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def setup_logging(level: int = _stdlib_logging.INFO) -> _stdlib_logging.Logger:
    logger = _stdlib_logging.getLogger("support_agent.api")
    logger.setLevel(level)
    if not logger.handlers:
        handler = _stdlib_logging.StreamHandler(sys.stdout)
        handler.setFormatter(_stdlib_logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    logger.propagate = False
    return logger


def log_event(logger: _stdlib_logging.Logger, event: str, **fields: Any) -> None:
    """Emit one JSON line. Call sites pass raw session/email values under the
    `session_token=` / `email=` keywords and this function hashes them; every
    other keyword is logged as given, so callers are responsible for not passing
    raw secrets or message text under other names."""
    record: dict[str, Any] = {"ts": time.time(), "event": event}
    for key, value in fields.items():
        if value is None:
            continue
        if key == "session_token":
            record["session_id"] = _hash(value)
        elif key == "email":
            record["email_hash"] = _hash(value)
        else:
            record[key] = value
    logger.info(json.dumps(record, default=str))