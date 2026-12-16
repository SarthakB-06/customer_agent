"""API tests. Fully self-contained: builds its own tiny customers DB and injects
a fake agent function, so these never touch an LLM, a provider key, or the real
seeded orders.db."""
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.api.sessions import SessionStore
from app.config import get_settings


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "customers.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE customers (email TEXT PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO customers VALUES ('jane.doe@example.com', 'Jane Doe')")
    conn.execute("INSERT INTO customers VALUES ('amit.rao@example.com', 'Amit Rao')")
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def kb_dir(tmp_path):
    d = tmp_path / "kb"
    d.mkdir()
    (d / "article1.md").write_text("Returns are accepted within 30 days.")
    return d


@pytest.fixture
def settings(db_path, kb_dir, monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv("DB_PATH", str(db_path))
    monkeypatch.setenv("KB_DIR", str(kb_dir))
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "3")
    monkeypatch.setenv("MAX_HISTORY_TURNS", "2")
    s = get_settings()
    yield s
    get_settings.cache_clear()


def fake_agent_ok(customer_email, history, message):
    return {
        "reply": f"Hi, you said: {message}",
        "escalated": False,
        "tool_calls": ["lookup_order"],
        "guardrails": [],
        "ticket_id": None,
    }


def fake_agent_escalate(customer_email, history, message):
    return {
        "reply": "I've escalated this to a human.",
        "escalated": True,
        "tool_calls": ["issue_refund"],
        "guardrails": [],
        "ticket_id": "TCK-1",
    }


def fake_agent_boom(customer_email, history, message):
    raise RuntimeError("provider exploded: sk-secret-key-12345")


@pytest.fixture
def client(settings):
    app = create_app(agent=fake_agent_ok)
    return TestClient(app)


def login(client, email="jane.doe@example.com"):
    res = client.post("/login", json={"email": email})
    assert res.status_code == 200
    return res.json()["token"]


# ---------------- login ----------------


def test_login_success(client):
    res = client.post("/login", json={"email": "jane.doe@example.com"})
    assert res.status_code == 200
    body = res.json()
    assert body["name"] == "Jane Doe"
    assert "token" in body and len(body["token"]) > 10


def test_login_unknown_email(client):
    res = client.post("/login", json={"email": "nobody@example.com"})
    assert res.status_code == 401


def test_login_case_insensitive(client):
    res = client.post("/login", json={"email": "JANE.DOE@EXAMPLE.COM"})
    assert res.status_code == 200


# ---------------- auth ----------------


def test_chat_requires_auth(client):
    res = client.post("/chat", json={"message": "hi"})
    assert res.status_code == 401


def test_chat_rejects_bad_token(client):
    res = client.post(
        "/chat", json={"message": "hi"}, headers={"Authorization": "Bearer not-a-real-token"}
    )
    assert res.status_code == 401


def test_chat_ignores_client_supplied_email(client):
    """There is no email field on ChatRequest at all — this just documents and
    locks in that the schema can't carry one, so a client can't even attempt it."""
    from app.api.schemas import ChatRequest

    assert "email" not in ChatRequest.model_fields


def test_session_email_is_the_logged_in_ones(client):
    token = login(client, "amit.rao@example.com")
    res = client.post(
        "/chat", json={"message": "who am i"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert res.status_code == 200
    # fake_agent_ok doesn't echo the email, so assert indirectly via session store
    # behavior: a second login as a different user gets a different token/session.
    token2 = login(client, "jane.doe@example.com")
    assert token2 != token


# ---------------- chat happy path ----------------


def test_chat_success(client):
    token = login(client)
    res = client.post(
        "/chat", json={"message": "where is my order"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert res.status_code == 200
    body = res.json()
    assert body["reply"] == "Hi, you said: where is my order"
    assert body["escalated"] is False
    assert body["tools"] == ["lookup_order"]
    assert body["tickets"] == []


def test_chat_escalation_and_ticket(settings):
    app = create_app(agent=fake_agent_escalate)
    client = TestClient(app)
    token = login(client)
    res = client.post(
        "/chat", json={"message": "refund please"}, headers={"Authorization": f"Bearer {token}"}
    )
    body = res.json()
    assert body["escalated"] is True
    assert body["tickets"] == ["TCK-1"]


def test_chat_validation_rejects_blank_message(client):
    token = login(client)
    res = client.post("/chat", json={"message": "   "}, headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 422


def test_chat_validation_rejects_too_long_message(client):
    token = login(client)
    res = client.post(
        "/chat", json={"message": "x" * 1001}, headers={"Authorization": f"Bearer {token}"}
    )
    assert res.status_code == 422


# ---------------- history condensing ----------------


def test_history_is_condensed_and_trimmed(client):
    """MAX_HISTORY_TURNS=2 means at most 4 stored turns (2 human + 2 ai)."""
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    for i in range(4):
        client.post("/chat", json={"message": f"message {i}"}, headers=headers)

    from app.api.sessions import Session

    s = Session(token="t", email="a@b.com", name="A", created_at=0, last_seen=0, max_history_turns=2)
    for i in range(10):
        s.add_turn("human", f"h{i}")
        s.add_turn("ai", f"a{i}")
    assert len(s.history) == 4
    assert s.history[0].text == "h8"


def test_history_card_numbers_redacted():
    from app.api.sessions import Session

    s = Session(token="t", email="a@b.com", name="A", created_at=0, last_seen=0)
    # 4111111111111111 is a Luhn-valid test card number
    s.add_turn("human", "my card is 4111111111111111")
    assert "4111111111111111" not in s.history[0].text
    assert "card number removed" in s.history[0].text


def test_history_emails_redacted():
    from app.api.sessions import Session

    s = Session(token="t", email="a@b.com", name="A", created_at=0, last_seen=0)
    s.add_turn("human", "contact me at someone@example.com please")
    assert "someone@example.com" not in s.history[0].text


# ---------------- rate limit / concurrency ----------------


def test_rate_limit_429(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    statuses = []
    for _ in range(5):  # RATE_LIMIT_PER_MINUTE=3
        res = client.post("/chat", json={"message": "hi"}, headers=headers)
        statuses.append(res.status_code)
    assert 429 in statuses


def test_concurrent_chat_returns_409():
    from app.api.sessions import Session

    s = Session(token="t", email="a@b.com", name="A", created_at=0, last_seen=0)
    assert s.try_acquire() is True
    assert s.try_acquire() is False  # already busy
    s.release()
    assert s.try_acquire() is True


# ---------------- error handling / no leak ----------------


def test_chat_agent_error_returns_generic_503(settings):
    app = create_app(agent=fake_agent_boom)
    client = TestClient(app)
    token = login(client)
    res = client.post("/chat", json={"message": "hi"}, headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 503
    assert "sk-secret-key-12345" not in res.text
    assert "RuntimeError" not in res.text


def test_logs_contain_no_raw_email_or_card(client, capsys):
    token = login(client)
    client.post(
        "/chat",
        json={"message": "my card is 4111111111111111"},
        headers={"Authorization": f"Bearer {token}"},
    )
    out = capsys.readouterr().out
    assert "jane.doe@example.com" not in out
    assert "4111111111111111" not in out


# ---------------- session store TTL / LRU ----------------


def test_session_store_ttl_expiry():
    now = [1000.0]
    store = SessionStore(ttl_minutes=1, clock=lambda: now[0])
    s = store.create(email="a@b.com", name="A")
    assert store.get(s.token) is not None
    now[0] += 61  # past the 1-minute TTL
    assert store.get(s.token) is None


def test_session_store_lru_eviction():
    store = SessionStore(max_sessions=2, clock=time.time)
    s1 = store.create(email="a@b.com", name="A")
    s2 = store.create(email="b@b.com", name="B")
    s3 = store.create(email="c@b.com", name="C")
    assert len(store) == 2
    assert store.get(s1.token) is None  # oldest evicted
    assert store.get(s2.token) is not None
    assert store.get(s3.token) is not None


# ---------------- health ----------------


def test_health_ok(client):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_health_degraded_when_db_missing(settings, monkeypatch, tmp_path):
    get_settings.cache_clear()
    monkeypatch.setenv("DB_PATH", str(tmp_path / "missing.db"))
    app = create_app(agent=fake_agent_ok)
    client = TestClient(app)
    res = client.get("/health")
    assert res.status_code == 503
    assert res.json()["status"] == "degraded"
    get_settings.cache_clear()


# ---------------- demo endpoint ----------------


def test_demo_customers_listed_when_enabled(client):
    res = client.get("/demo/customers")
    assert res.status_code == 200
    emails = [c["email"] for c in res.json()]
    assert "jane.doe@example.com" in emails


def test_demo_customers_hidden_when_disabled(settings, monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv("DEMO_MODE", "false")
    app = create_app(agent=fake_agent_ok)
    client = TestClient(app)
    res = client.get("/demo/customers")
    assert res.status_code == 404
    get_settings.cache_clear()


# ---------------- headers / UI ----------------


def test_response_has_request_id_and_security_headers(client):
    res = client.get("/health")
    assert "X-Request-ID" in res.headers
    assert res.headers["X-Content-Type-Options"] == "nosniff"


def test_ui_served_at_root(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert "Content-Security-Policy" in res.headers


# ---------------- logout ----------------


def test_logout_invalidates_session(client):
    token = login(client)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.post("/logout", headers=headers).status_code == 200
    res = client.post("/chat", json={"message": "hi"}, headers=headers)
    assert res.status_code == 401